"""
bot/handlers/station_scan.py – Unified QR scan / deep-link / short-code station handler.
"""
from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.bot.handlers.church_quiz import start_upgrade_quiz_from_scan
from app.bot.keyboards import capped_confirm_keyboard, main_menu_keyboard
from app.database import AsyncSessionLocal
from app.models import ChatState, Group, GroupStationProgress, StationLevel
from app.services import auth, game_logic, qr_tokens
from app.services.ai_news import trigger_event_broadcast

logger = logging.getLogger(__name__)
router = Router()


async def _notify_other_group_chats(
    bot: Bot,
    group_id: int,
    exclude_chat_id: str,
    text: str,
) -> None:
    try:
        async with AsyncSessionLocal() as db:
            chat_ids = (
                await db.execute(
                    select(ChatState.chat_id).where(ChatState.group_id == group_id)
                )
            ).scalars().all()
        for cid in chat_ids:
            if cid == exclude_chat_id:
                continue
            try:
                await bot.send_message(chat_id=cid, text=text)
                await asyncio.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Group notify failed for chat %s: %s", cid, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed notifying group %d chats: %s", group_id, exc)


async def _apply_standard_station(
    bot: Bot,
    chat_id: str,
    group_id: int,
    group_name: str,
    station_level_id: int,
) -> tuple[bool, str]:
    """
    Apply a standard (non-Church-Upgrade) station upgrade inside an open lock.
    Returns (success, formatted_html_message).
    """
    async with AsyncSessionLocal() as db:
        try:
            result = await game_logic.apply_level_upgrade(
                db,
                group_id,
                station_level_id,
                recorded_by=chat_id,
            )
        except (ValueError, IntegrityError) as exc:
            await db.rollback()
            return (False, f"ℹ️ {html.escape(str(exc))}")

    asyncio.create_task(
        trigger_event_broadcast(
            "upgrade",
            {
                "group_name": group_name,
                "station_name": result["station_name"],
                "level_number": result["level_number"],
                "old_population": result["old_population"],
                "new_population": result["new_population"],
            },
        )
    )

    station_escaped = html.escape(str(result["station_name"]))
    group_escaped = html.escape(group_name)
    text = (
        f"✅ <b>Station Completed!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 <b>{group_escaped}</b>\n"
        f"🔹 <b>{station_escaped} – Level {result['level_number']}</b>\n"
        f"👥 Population: <b>{result['old_population']:,.0f}</b> → "
        f"<b>{result['new_population']:,.0f}</b> 🎉"
    )
    if result.get("capped"):
        text += (
            "\n\n⚠️ <b>WARNING:</b> Population capped at max occupancy! "
            "Upgrade your church to continue growing."
        )

    group_notice = (
        f"✅ <b>{group_escaped}</b> completed <b>{station_escaped} – Level {result['level_number']}</b>!\n"
        f"👥 Population: <b>{result['old_population']:,.0f}</b> → "
        f"<b>{result['new_population']:,.0f}</b> 🎉"
    )
    asyncio.create_task(_notify_other_group_chats(bot, group_id, chat_id, group_notice))
    return (True, text)


async def process_station_scan(message: Message, chat_id: str, raw_payload: str) -> None:
    """Resolve and process a scanned QR payload, deep-link token, or short code."""
    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)

    if group_id is None:
        await message.answer(
            "⚠️ You haven't selected a group yet.\n"
            "Send /start to pick your group first.",
        )
        return

    if role != "leader":
        await message.answer(
            "⛔ Only your group's leader can complete stations.\n"
            "Ask your leader to tap <b>📷 Complete Station</b>!",
            reply_markup=main_menu_keyboard(role),
        )
        return

    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)
        level = await qr_tokens.resolve_station_level(db, raw_payload)

    if level is None:
        await message.answer(
            "❌ Unrecognized QR code or station code.\n"
            "Please scan an official station QR card or double-check the 6-character code.",
            reply_markup=main_menu_keyboard("leader"),
        )
        return

    if level.station and level.station.name == "Church Upgrade":
        await start_upgrade_quiz_from_scan(message, chat_id, group_id, level)
        return

    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()
            if group is None:
                await message.answer("⚠️ Your selected group was not found.")
                return

            already = (
                await db.execute(
                    select(GroupStationProgress).where(
                        GroupStationProgress.group_id == group_id,
                        GroupStationProgress.station_level_id == level.id,
                    )
                )
            ).scalar_one_or_none()
            if already is not None:
                await message.answer(
                    f"✅ <b>{html.escape(group.name)}</b> has already completed "
                    f"<b>{html.escape(level.station.name)} – Level {level.level_number}</b>!"
                )
                return

            missing = await game_logic.get_missing_prereqs(db, group_id, level.id)
            if missing:
                missing_list = ", ".join(
                    f"<b>{html.escape(m['station_name'])} – Level {m['level_number']}</b>"
                    for m in missing
                )
                await message.answer(
                    f"🔒 <b>Not unlocked yet!</b>\n\n"
                    f"You must complete {missing_list} before attempting "
                    f"<b>{html.escape(level.station.name)} – Level {level.level_number}</b>."
                )
                return

            earned = group.population * (level.reward_multiplier - 1.0)
            bonus_pct = await game_logic.get_group_church_bonus(db, group_id)
            total_earned = earned * (1.0 + bonus_pct)
            projected_pop = round(group.population + total_earned)
            max_occ = game_logic.get_max_occupancy(group.church_level)
            capped = projected_pop > max_occ

            group_name = group.name
            current_pop = int(group.population)

        if capped:
            await message.answer(
                f"⚠️ <b>Max Occupancy Warning!</b>\n\n"
                f"Station: <b>{html.escape(level.station.name)} – Level {level.level_number}</b>\n"
                f"👥 Current Population: <b>{current_pop:,}</b> / {max_occ:,}\n"
                f"📈 Uncapped New Population: <b>{projected_pop:,}</b>\n\n"
                f"Your church is at or near its limit of <b>{max_occ:,}</b> members, "
                f"so some or all of this reward will be capped!\n"
                f"Record anyway, or Cancel to upgrade your church first?",
                reply_markup=capped_confirm_keyboard(level.id),
            )
            return

        _, result_text = await _apply_standard_station(
            message.bot, chat_id, group_id, group_name, level.id
        )

    await message.answer(result_text, reply_markup=main_menu_keyboard("leader"))


@router.message(F.web_app_data)
async def handle_web_app_data(message: Message) -> None:
    """Receive scanned QR text sent from the Telegram Mini App scanner."""
    data = message.web_app_data.data if message.web_app_data else ""
    await process_station_scan(message, str(message.chat.id), data)


@router.message(F.text == "📷 Complete Station")
async def handle_complete_station_fallback(message: Message) -> None:
    """Fallback when WEBAPP_URL is not configured as an HTTPS Mini App button."""
    chat_id = str(message.chat.id)
    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)

    if group_id is None:
        await message.answer("⚠️ You haven't selected a group yet. Send /start to choose one.")
        return

    if role != "leader":
        await message.answer(
            "⛔ Only your group's leader can complete stations.",
            reply_markup=main_menu_keyboard(role),
        )
        return

    await message.answer(
        "📷 <b>Scan Station QR Code</b>\n\n"
        "The in-app camera scanner is not enabled yet (<code>WEBAPP_URL</code> is not set).\n"
        "You can still:\n"
        "• Scan the Station Master's QR code with your phone camera, <b>or</b>\n"
        "• Type the <b>6-character code</b> printed on the station card directly into this chat!",
        reply_markup=main_menu_keyboard("leader"),
    )


@router.callback_query(F.data.startswith("scan_confirm_capped:"))
async def cb_scan_confirm_capped(callback: CallbackQuery) -> None:
    level_id = int(callback.data.split(":")[1])
    chat_id = str(callback.message.chat.id)

    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)

    if group_id is None:
        await callback.answer("No group selected.", show_alert=True)
        return
    if role != "leader":
        await callback.answer("⛔ Only your group's leader can confirm.", show_alert=True)
        return

    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()
            level = (
                await db.execute(
                    select(StationLevel)
                    .options(selectinload(StationLevel.station))
                    .where(StationLevel.id == level_id)
                )
            ).scalar_one_or_none()

        if group is None or level is None:
            await callback.answer("Station or group not found.", show_alert=True)
            return

        if level.station and level.station.name == "Church Upgrade":
            await callback.answer("Please scan the Church Upgrade QR code to start its quiz.", show_alert=True)
            return

        success, result_text = await _apply_standard_station(
            callback.bot, chat_id, group_id, group.name, level_id
        )

    await callback.message.edit_text(result_text, reply_markup=None)
    await callback.answer("Station recorded!" if success else "Could not record.")


@router.callback_query(F.data == "scan_cancel")
async def cb_scan_cancel(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Cancelled.", reply_markup=None)
    await callback.answer()
