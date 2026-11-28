"""
bot/keyboards.py – reusable keyboard builders for the Telegram bot.
"""
from __future__ import annotations

from aiogram.types import (
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import settings


# ---------------------------------------------------------------------------
# Reply keyboard (main menu)
# ---------------------------------------------------------------------------

def main_menu_keyboard(role: str = "normal") -> ReplyKeyboardMarkup:
    """Build the persistent reply keyboard based on the chat's current role."""
    top_row = [KeyboardButton(text="⛪ My Church"), KeyboardButton(text="🏆 Leaderboard")]

    if role == "leader":
        if settings.WEBAPP_URL.startswith("https://"):
            complete_btn = KeyboardButton(
                text="📷 Complete Station",
                web_app=WebAppInfo(url=settings.WEBAPP_URL),
            )
        else:
            complete_btn = KeyboardButton(text="📷 Complete Station")
        bottom_row = [complete_btn, KeyboardButton(text="✏️ Rename Church")]
    else:
        bottom_row = [KeyboardButton(text="👑 Become Leader")]

    return ReplyKeyboardMarkup(keyboard=[top_row, bottom_row], resize_keyboard=True)


# ---------------------------------------------------------------------------
# Inline keyboards – Group Selection & Scan Confirmation
# ---------------------------------------------------------------------------

def groups_inline_keyboard(groups: list[dict]) -> InlineKeyboardMarkup:
    """One button per group for initial selection or /changegroup."""
    builder = InlineKeyboardBuilder()
    for g in groups:
        builder.button(
            text=g["name"],
            callback_data=f"select_group:{g['id']}",
        )
    builder.adjust(2)
    return builder.as_markup()


def capped_confirm_keyboard(level_id: int) -> InlineKeyboardMarkup:
    """Confirmation prompt when recording a station will hit max occupancy."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Record Anyway",
        callback_data=f"scan_confirm_capped:{level_id}",
    )
    builder.button(text="❌ Cancel", callback_data="scan_cancel")
    builder.adjust(1)
    return builder.as_markup()
