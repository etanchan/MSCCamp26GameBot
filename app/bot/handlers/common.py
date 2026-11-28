"""
bot/handlers/common.py – /start, deep-link scan handling, /changegroup, Leaderboard, guides.
"""
from __future__ import annotations

import html
import os

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, Message

from app.bot.handlers.station_scan import process_station_scan
from app.bot.keyboards import groups_inline_keyboard, main_menu_keyboard
from app.database import AsyncSessionLocal
from app.services import auth, game_logic

router = Router()


# ---------------------------------------------------------------------------
# /start (handles optional deep-link QR payload)
# ---------------------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    chat_id = str(message.chat.id)
    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)
        groups = await game_logic.list_groups(db) if group_id is None else []

    if command.args:
        if group_id is None:
            await message.answer(
                "⛪ <b>Welcome to Build the Biggest Church!</b>\n\n"
                "Before recording a station, please choose which group you belong to:",
                reply_markup=groups_inline_keyboard(groups),
            )
            return
        await process_station_scan(message, chat_id, command.args)
        return

    if group_id is None:
        await message.answer(
            "⛪ <b>Welcome to Build the Biggest Church!</b>\n\n"
            "Before we start, please choose which group you belong to:",
            reply_markup=groups_inline_keyboard(groups),
        )
        return

    await message.answer(
        "⛪ <b>Welcome back to Build the Biggest Church!</b>\n\n"
        "Use the buttons below to navigate.",
        reply_markup=main_menu_keyboard(role),
    )


# ---------------------------------------------------------------------------
# Leaderboard
# ---------------------------------------------------------------------------

@router.message(F.text == "🏆 Leaderboard")
async def handle_leaderboard(message: Message) -> None:
    chat_id = str(message.chat.id)
    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)
        board = await game_logic.get_leaderboard(db)

    if not board:
        await message.answer("No groups found yet.")
        return

    lines = ["🏆 <b>Leaderboard</b>\n"]
    medals = ["🥇", "🥈", "🥉"]
    for entry in board:
        medal = medals[entry["rank"] - 1] if entry["rank"] <= 3 else f"{entry['rank']}."
        lines.append(
            f"{medal} <b>{html.escape(str(entry['name']))}</b> — {int(entry['population']):,} people"
        )

    await message.answer("\n".join(lines))


# ---------------------------------------------------------------------------
# /changegroup – password-protected slash command fallback
# ---------------------------------------------------------------------------

@router.message(Command("changegroup"))
async def handle_change_group(message: Message) -> None:
    chat_id = str(message.chat.id)
    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        if group_id is not None:
            await auth.set_awaiting(db, chat_id, "change_group_password")
            await message.answer(
                "🔑 <b>Changing your group requires the leader password.</b>\n\n"
                "Please enter the password:",
            )
            return

        groups = await game_logic.list_groups(db)

    if not groups:
        await message.answer("No groups available yet. Ask the admin to add some.")
        return

    await message.answer(
        "Select your group:",
        reply_markup=groups_inline_keyboard(groups),
    )


# ---------------------------------------------------------------------------
# Group selection callback
# ---------------------------------------------------------------------------

@router.callback_query(F.data.startswith("select_group:"))
async def cb_select_group(callback: CallbackQuery) -> None:
    chat_id = str(callback.message.chat.id)
    group_id = int(callback.data.split(":")[1])

    async with AsyncSessionLocal() as db:
        await auth.set_current_group(db, chat_id, group_id)
        groups = await game_logic.list_groups(db)
        role = await auth.get_role(db, chat_id)

    group_name = next((g["name"] for g in groups if g["id"] == group_id), "Unknown")

    await callback.message.edit_text(
        f"✅ You are now in <b>{html.escape(group_name)}</b>.",
    )
    await callback.answer("Group updated!", show_alert=False)
    await callback.message.answer(
        "⛪ <b>Welcome to Build the Biggest Church!</b>\n\n"
        "Use the buttons below to navigate.",
        reply_markup=main_menu_keyboard(role),
    )


# ---------------------------------------------------------------------------
# "Back to Main Menu" callback
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: CallbackQuery) -> None:
    chat_id = str(callback.message.chat.id)
    async with AsyncSessionLocal() as db:
        role = await auth.get_role(db, chat_id)

    await callback.message.edit_text("Returning to main menu…")
    await callback.message.answer("Main Menu", reply_markup=main_menu_keyboard(role))
    await callback.answer()


# ---------------------------------------------------------------------------
# Help and Guides Handlers (Direct HTML Document Uploads)
# ---------------------------------------------------------------------------

def _get_help_file_path(filename: str) -> str | None:
    """Resolve the help HTML guide path under assets/guides/."""
    _here = os.path.dirname(os.path.abspath(__file__))
    _project_root = os.path.abspath(os.path.join(_here, "..", "..", ".."))
    path = os.path.join(_project_root, "assets", "guides", filename)
    return path if os.path.exists(path) else None


@router.message(Command("help", "guides"))
async def handle_help_guides(message: Message) -> None:
    """Send both help files when user runs /help or /guides."""
    bothelp_path = _get_help_file_path("bothelp.html")
    gamehelp_path = _get_help_file_path("gamehelp.html")

    sent_any = False

    if bothelp_path:
        await message.answer_document(
            document=FSInputFile(bothelp_path),
            caption="🤖 <b>Bot Help &amp; Commands</b>\nHere is the guide for using the Telegram Bot.",
        )
        sent_any = True

    if gamehelp_path:
        await message.answer_document(
            document=FSInputFile(gamehelp_path),
            caption="🎮 <b>Game Guide &amp; Rules</b>\nHere is the guide for the Church Game rules.",
        )
        sent_any = True

    if not sent_any:
        await message.answer("⚠️ Help files were not found on the server.")


@router.message(Command("bothelp"))
async def handle_bothelp_command(message: Message) -> None:
    """Send only bothelp.html."""
    bothelp_path = _get_help_file_path("bothelp.html")

    if bothelp_path:
        await message.answer_document(
            document=FSInputFile(bothelp_path),
            caption="🤖 <b>Bot Help &amp; Commands</b>\nHere is the guide for using the Telegram Bot.",
        )
    else:
        await message.answer("⚠️ Bot Help file was not found on the server.")


@router.message(Command("gamehelp"))
async def handle_gamehelp_command(message: Message) -> None:
    """Send only gamehelp.html."""
    gamehelp_path = _get_help_file_path("gamehelp.html")

    if gamehelp_path:
        await message.answer_document(
            document=FSInputFile(gamehelp_path),
            caption="🎮 <b>Game Guide &amp; Rules</b>\nHere is the guide for the Church Game rules.",
        )
    else:
        await message.answer("⚠️ Game Guide file was not found on the server.")
