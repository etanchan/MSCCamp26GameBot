"""
bot/handlers/leader.py – Become Leader flow, Rename Church, and text input fallback.
"""
from __future__ import annotations

import asyncio
import html

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select

from app.bot.handlers.station_scan import process_station_scan
from app.bot.keyboards import groups_inline_keyboard, main_menu_keyboard
from app.bot.utils import require_group
from app.config import settings
from app.database import AsyncSessionLocal
from app.models import Group
from app.services import auth, game_logic, qr_tokens
from app.services.ai_news import trigger_event_broadcast

router = Router()


# ---------------------------------------------------------------------------
# Become Leader – trigger
# ---------------------------------------------------------------------------

@router.message(F.text == "👑 Become Leader")
async def handle_become_leader(message: Message) -> None:
    chat_id = str(message.chat.id)
    group_id = await require_group(message, chat_id)
    if group_id is None:
        return

    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, "leader_password")

    await message.answer("🔑 Please enter the leader password:")


# ---------------------------------------------------------------------------
# Rename Church – direct Reply Keyboard trigger (leader only)
# ---------------------------------------------------------------------------

@router.message(F.text == "✏️ Rename Church")
async def handle_rename_church(message: Message) -> None:
    chat_id = str(message.chat.id)
    group_id = await require_group(message, chat_id)
    if group_id is None:
        return

    async with AsyncSessionLocal() as db:
        role = await auth.get_role(db, chat_id)
        if role != "leader":
            await message.answer(
                "⛔ Only your group's leader can rename the church.",
                reply_markup=main_menu_keyboard(role),
            )
            return
        await auth.set_awaiting(db, chat_id, "rename_church")

    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Cancel", callback_data="rename_cancel")

    await message.answer(
        "✏️ <b>Rename Church</b>\n\nPlease enter the new name for your church:",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data == "rename_cancel")
async def cb_rename_cancel(callback: CallbackQuery) -> None:
    chat_id = str(callback.message.chat.id)
    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)

    await callback.message.edit_text("Rename cancelled.", reply_markup=None)
    await callback.answer()


# ---------------------------------------------------------------------------
# Catch-all text input (awaiting states + typed station short-code fallback)
# NOTE: keep this router registered LAST in bot_runner.py.
# ---------------------------------------------------------------------------

@router.message(F.text)
async def handle_text_input(message: Message) -> None:
    """Handle pending text prompts, typed station fallback codes, or unknown text."""
    chat_id = str(message.chat.id)

    async with AsyncSessionLocal() as db:
        awaiting = await auth.get_awaiting(db, chat_id)

    if awaiting == "leader_password":
        await _process_leader_password(message, chat_id, message.text or "")
        return
    if awaiting == "change_group_password":
        await _process_change_group_password(message, chat_id, message.text or "")
        return
    if awaiting == "rename_church":
        await _process_rename_church(message, chat_id, message.text or "")
        return

    raw_text = message.text or ""
    token, short_code = qr_tokens.extract_token_or_code(raw_text)
    if token is not None:
        await process_station_scan(message, chat_id, raw_text)
        return
    if short_code is not None:
        if "-" in raw_text:
            await process_station_scan(message, chat_id, raw_text)
            return
        async with AsyncSessionLocal() as db:
            matched = await qr_tokens.resolve_station_level(db, raw_text)
        if matched is not None:
            await process_station_scan(message, chat_id, raw_text)
            return

    async with AsyncSessionLocal() as db:
        role = await auth.get_role(db, chat_id)
    await message.answer(
        "Use the buttons below to navigate.",
        reply_markup=main_menu_keyboard(role),
    )


async def _process_leader_password(
    message: Message, chat_id: str, password: str
) -> None:
    async with AsyncSessionLocal() as db:
        success = await auth.become_leader(db, chat_id, password)
        role = await auth.get_role(db, chat_id)

    if success:
        await message.answer(
            "✅ <b>You are now a Leader!</b>\n"
            "You can now tap <b>📷 Complete Station</b> to scan station QR codes "
            "or <b>✏️ Rename Church</b>.",
            reply_markup=main_menu_keyboard("leader"),
        )
    else:
        await message.answer(
            "❌ Incorrect password. Please try again or tap another button.",
            reply_markup=main_menu_keyboard(role),
        )


async def _process_change_group_password(
    message: Message, chat_id: str, password: str
) -> None:
    if password != settings.LEADER_PASSWORD:
        async with AsyncSessionLocal() as db:
            role = await auth.get_role(db, chat_id)
        await message.answer(
            "❌ Incorrect password. Please try again or tap another button.",
            reply_markup=main_menu_keyboard(role),
        )
        return

    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)
        groups = await game_logic.list_groups(db)

    if not groups:
        await message.answer("No groups available yet. Ask the admin to add some.")
        return

    await message.answer(
        "Select your group:",
        reply_markup=groups_inline_keyboard(groups),
    )


async def _process_rename_church(
    message: Message, chat_id: str, new_name: str
) -> None:
    new_name = new_name.strip()
    if not new_name:
        await message.answer(
            "⚠️ The church name cannot be empty. Please enter a valid name:"
        )
        return

    if len(new_name) > 100:
        await message.answer(
            "⚠️ The name is too long. Please keep it under 100 characters:"
        )
        return

    async with AsyncSessionLocal() as db:
        existing_group = (
            await db.execute(select(Group).where(Group.name == new_name))
        ).scalar_one_or_none()

        if existing_group:
            builder = InlineKeyboardBuilder()
            builder.button(text="❌ Cancel", callback_data="rename_cancel")
            await message.answer(
                f"⚠️ The name <b>{html.escape(new_name)}</b> is already taken by another church. "
                "Please choose a different name:",
                reply_markup=builder.as_markup(),
            )
            return

        group_id = await auth.get_current_group_id(db, chat_id)
        if group_id is None:
            await auth.set_awaiting(db, chat_id, None)
            await message.answer("⚠️ No group selected.")
            return

        group = (
            await db.execute(select(Group).where(Group.id == group_id))
        ).scalar_one_or_none()
        if group is None:
            await auth.set_awaiting(db, chat_id, None)
            await message.answer("⚠️ Selected group not found.")
            return

        old_name = group.name
        group.name = new_name
        await auth.set_awaiting(db, chat_id, None)
        await db.commit()

    asyncio.create_task(
        trigger_event_broadcast("rename", {"old_name": old_name, "new_name": new_name})
    )

    await message.answer(
        f"✅ <b>Church renamed successfully!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"Old Name: <b>{html.escape(old_name)}</b>\n"
        f"New Name: <b>{html.escape(new_name)}</b>",
        reply_markup=main_menu_keyboard("leader"),
    )
