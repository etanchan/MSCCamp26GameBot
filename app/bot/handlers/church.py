"""
bot/handlers/church.py – My Church dashboard & timeline handler.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select

from app.bot.utils import require_group
from app.database import AsyncSessionLocal
from app.models import Group, GroupStationProgress, Station, StationLevel
from app.services import auth, game_logic

router = Router()

_MINISTRY_EMOJIS = {
    "Social Media": "📱",
    "Worship Team": "🎸",
    "Sound Crew": "🎚️",
    "Powerpoint Team": "💻",
    "Preachers": "📣",
    "Welcome Team / Ushers": "🤝",
    "Children Ministry": "👶",
    "Finance": "💰",
}


@router.message(F.text == "⛪ My Church")
@router.message(Command("journey"))
async def handle_my_church(message: Message) -> None:
    chat_id = str(message.chat.id)
    group_id = await require_group(message, chat_id)
    if group_id is None:
        return

    async with AsyncSessionLocal() as db:
        await auth.set_awaiting(db, chat_id, None)
        group = (
            await db.execute(select(Group).where(Group.id == group_id))
        ).scalar_one_or_none()
        if group is None:
            await message.answer("⚠️ Your selected group was not found.")
            return

        tier_name = game_logic.get_church_tier_name(group.church_level)
        max_occupancy = game_logic.get_max_occupancy(group.church_level)

        stations = (
            await db.execute(
                select(Station)
                .where(Station.name != "Church Upgrade")
                .order_by(Station.sort_order, Station.id)
            )
        ).scalars().all()

        completed_rows = (
            await db.execute(
                select(Station.name, StationLevel.level_number)
                .join(StationLevel, StationLevel.station_id == Station.id)
                .join(
                    GroupStationProgress,
                    GroupStationProgress.station_level_id == StationLevel.id,
                )
                .where(GroupStationProgress.group_id == group_id)
            )
        ).all()

        completed_levels_map: dict[str, int] = {}
        for s_name, lv_num in completed_rows:
            completed_levels_map[s_name] = max(completed_levels_map.get(s_name, 0), lv_num)

        history = await game_logic.get_journey(db, group_id)

    percentage = min(1.0, group.population / max_occupancy)
    filled_blocks = round(percentage * 10)
    bar = f"[{'█' * filled_blocks}{'░' * (10 - filled_blocks)}]"

    ministry_lines = []
    for s in stations:
        emoji = _MINISTRY_EMOJIS.get(s.name, "🛠️")
        lv = completed_levels_map.get(s.name, 0)
        ministry_lines.append(f"  {emoji} <b>{html.escape(s.name)}:</b> Level {lv}")

    lines = [
        f"⛪ <b>{html.escape(group.name)}</b>",
        "━━━━━━━━━━━━━━━━━━━",
        f"🏛️ <b>Church Tier:</b> {html.escape(tier_name)} (Level {group.church_level})",
        f"👥 <b>Population:</b> <code>{bar}</code> <b>{int(group.population):,}/{max_occupancy:,}</b>",
    ]
    if group.population >= max_occupancy:
        lines.append("⚠️ <b>Max Occupancy reached!</b> Upgrade your church to expand capacity.")

    next_level = group.church_level + 1
    if next_level <= 3:
        next_tier_name = game_logic.get_church_tier_name(next_level)
        min_pop = game_logic.get_church_min_pop(next_level)
        eligible_now = group.population >= min_pop
        status_symbol = "✅" if eligible_now else "❌"
        lines.append(
            f"\n💡 <b>Next Upgrade: {html.escape(next_tier_name)} (Level {next_level})</b>\n"
            f"  • {status_symbol} Required population: <b>{min_pop:,}</b> "
            f"(Current: <b>{int(group.population):,}</b>)"
        )
        if eligible_now:
            lines.append(
                f"  • 📷 Ready! Head to the Church Upgrade station and have your leader "
                f"scan the Level {next_level} QR code!"
            )
    else:
        lines.append(
            "\n🎉 <b>Maximum Church Tier reached!</b> You have unlocked the legendary Giga Church."
        )

    lines.extend(
        [
            "",
            "🛠️ <b>Ministry Levels:</b>",
        ]
        + ministry_lines
        + [
            "━━━━━━━━━━━━━━━━━━━",
            "📜 <b>TIMELINE</b>",
        ]
    )

    if not history:
        lines.append("<i>No history recorded yet.</i>")
    else:
        for i, entry in enumerate(history, 1):
            dt = datetime.strptime(entry["completed_at"], "%Y-%m-%d %H:%M UTC")
            gmt8_dt = dt + timedelta(hours=8)
            time_str = gmt8_dt.strftime("%H:%M")

            if i > 1:
                lines.append("  │")

            icon = "🏛️" if entry["station_name"] == "Church Upgrade" else "🔹"
            lines.append(
                f"{icon} <b>{i}. {html.escape(str(entry['station_name']))} – Level {entry['level_number']}</b>\n"
                f"  ├ 🕒 <code>{time_str}</code>\n"
                f"  └ 👥 Population: <code>{int(entry['population_after']):,}</code>"
            )

    await message.answer("\n".join(lines))
