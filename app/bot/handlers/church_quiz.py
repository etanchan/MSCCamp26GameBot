"""
bot/handlers/church_quiz.py – QR-triggered Church Upgrade quiz flow.

Scoring:
  - Right answer:    +5% population (sequential, capped at target tier max occupancy)
  - Wrong answer:    -2% population (sequential, floor at 10)
  - Timeout (30s):   -2% population (same as wrong, auto-advances)
  - Completing all questions always upgrades the group's church tier.

Questions are loaded from app/config/church_upgrade_quizzes.json.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time
from datetime import datetime
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal
from app.models import (
    ChatState,
    Group,
    GroupStationProgress,
    GroupUpgradeQuizState,
    StationLevel,
)
from app.services import auth, game_logic
from app.services.ai_news import trigger_event_broadcast

logger = logging.getLogger(__name__)
router = Router()

QUESTION_TIME_LIMIT = 30
CORRECT_MULTIPLIER = 1.05
WRONG_MULTIPLIER = 0.98
MIN_POPULATION_FLOOR = 10.0


def _load_quizzes() -> dict[int, list[dict]]:
    candidates = [
        Path(__file__).resolve().parents[2] / "config" / "church_upgrade_quizzes.json",
        Path("app") / "config" / "church_upgrade_quizzes.json",
    ]
    for path in candidates:
        if path.exists():
            with path.open(encoding="utf-8") as f:
                raw = json.load(f)
            return {int(k): v for k, v in raw.items()}
    logger.error("church_upgrade_quizzes.json not found! Checked: %s", candidates)
    return {}


QUIZZES: dict[int, list[dict]] = _load_quizzes()

# In-memory per-question timer state keyed by group_id
_question_timers: dict[int, asyncio.Task] = {}
_question_sent_at: dict[int, float] = {}


def _question_keyboard(
    station_level_id: int, question_index: int, question: dict
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for letter, text in question["options"].items():
        builder.button(
            text=f"{letter}: {text}",
            callback_data=f"uquiz_ans:{station_level_id}:{question_index}:{letter}",
        )
    builder.adjust(1)
    return builder.as_markup()


def _format_question(
    level_number: int,
    question_index: int,
    total_questions: int,
    correct: int,
    wrong: int,
    current_pop: int,
    remaining_seconds: int = QUESTION_TIME_LIMIT,
) -> str:
    q = QUIZZES[level_number][question_index]
    tier_name = html.escape(game_logic.get_church_tier_name(level_number))
    filled_blocks = max(0, min(10, round((remaining_seconds / QUESTION_TIME_LIMIT) * 10)))
    bar = f"[{'█' * filled_blocks}{'░' * (10 - filled_blocks)}]"

    return (
        f"🏛️ <b>Church Upgrade Quiz — {tier_name} (Level {level_number})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"Question <b>{question_index + 1}</b> of <b>{total_questions}</b>  "
        f"│  ✅ {correct}  ❌ {wrong}  │  👥 {current_pop:,}\n"
        f"⏱️ <b>Time Remaining:</b> <code>{bar}</code> <b>{remaining_seconds}s</b>\n\n"
        f"<b>{html.escape(q['question'])}</b>"
    )


def _cancel_question_timer(group_id: int) -> None:
    task = _question_timers.pop(group_id, None)
    if task and not task.done():
        task.cancel()
    _question_sent_at.pop(group_id, None)


def _start_question_timer(
    bot: Bot,
    group_id: int,
    station_level_id: int,
    level_number: int,
    question_index: int,
    message_id: int,
    chat_id: str,
) -> None:
    existing = _question_timers.get(group_id)
    if existing and not existing.done():
        existing.cancel()
    _question_sent_at[group_id] = time.time()
    _question_timers[group_id] = asyncio.create_task(
        _question_timeout_task(
            bot,
            group_id,
            station_level_id,
            level_number,
            question_index,
            message_id,
            chat_id,
        )
    )


async def _notify_other_group_chats(
    bot: Bot,
    group_id: int,
    exclude_chat_id: str,
    text: str,
) -> None:
    try:
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(ChatState.chat_id).where(ChatState.group_id == group_id)
                )
            ).scalars().all()
        for cid in rows:
            if cid == exclude_chat_id:
                continue
            try:
                await bot.send_message(chat_id=cid, text=text)
                await asyncio.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Group notify failed for chat %s: %s", cid, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed notifying group %d chats: %s", group_id, exc)


async def _finalize_church_upgrade(
    bot: Bot,
    leader_chat_id: str,
    group_id: int,
    station_level_id: int,
    correct_count: int,
    wrong_count: int,
) -> None:
    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()
            group_name = group.name if group else "Unknown Group"

            try:
                result = await game_logic.apply_level_upgrade(
                    db,
                    group_id,
                    station_level_id,
                    recorded_by=leader_chat_id,
                    skip_min_pop_check=True,
                )
            except (ValueError, IntegrityError) as exc:
                await db.rollback()
                logger.warning("Finalize church upgrade skipped for group %d: %s", group_id, exc)
                await bot.send_message(
                    chat_id=leader_chat_id,
                    text=f"ℹ️ {html.escape(str(exc))}",
                )
                return

    asyncio.create_task(
        trigger_event_broadcast(
            "church_upgrade",
            {
                "group_name": group_name,
                "station_name": result["station_name"],
                "level_number": result["level_number"],
                "old_population": result["old_population"],
                "new_population": result["new_population"],
                "tier_name": result.get("tier_name"),
            },
        )
    )

    tier_name = html.escape(str(result.get("tier_name", "Next Tier")))
    summary = (
        f"🏛️ <b>Church Upgraded Successfully!</b> 🏛️\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🎉 <b>{html.escape(group_name)}</b> is now a <b>{tier_name}</b> "
        f"(Level {result['level_number']})!\n\n"
        f"📜 Quiz Score: ✅ <b>{correct_count}</b>  │  ❌ <b>{wrong_count}</b>\n"
        f"👥 Max Occupancy: <b>{result['max_occupancy']:,}</b>\n"
        f"📈 Station Earning Bonus: <b>+{result['bonus_pct']}%</b>\n"
        f"👥 Current Population: <b>{int(result['new_population']):,}</b> members"
    )
    await bot.send_message(chat_id=leader_chat_id, text=summary)

    group_notice = (
        f"🏛️ <b>{html.escape(group_name)} Upgraded!</b>\n"
        f"Your church is now a <b>{tier_name}</b> (Level {result['level_number']})!\n"
        f"👥 Max Occupancy: <b>{result['max_occupancy']:,}</b>  │  "
        f"📈 Bonus: <b>+{result['bonus_pct']}%</b>"
    )
    asyncio.create_task(
        _notify_other_group_chats(bot, group_id, leader_chat_id, group_notice)
    )


async def _question_timeout_task(
    bot: Bot,
    group_id: int,
    station_level_id: int,
    level_number: int,
    question_index: int,
    message_id: int,
    chat_id: str,
) -> None:
    current_task = asyncio.current_task()
    try:
        remaining = float(QUESTION_TIME_LIMIT)
        while remaining > 0:
            sleep_step = min(3.0, remaining)
            await asyncio.sleep(sleep_step)
            remaining -= sleep_step
            if remaining <= 0:
                break

            async with AsyncSessionLocal() as db:
                quiz_state = (
                    await db.execute(
                        select(GroupUpgradeQuizState).where(
                            GroupUpgradeQuizState.group_id == group_id,
                            GroupUpgradeQuizState.station_level_id == station_level_id,
                        )
                    )
                ).scalar_one_or_none()
                if (
                    not quiz_state
                    or quiz_state.completed
                    or quiz_state.current_question_index != question_index
                ):
                    return

                group = (
                    await db.execute(select(Group).where(Group.id == group_id))
                ).scalar_one_or_none()
                if not group:
                    return

                correct_count = quiz_state.correct_count
                wrong_count = quiz_state.wrong_count
                current_pop = int(group.population)

            questions = QUIZZES.get(level_number, [])
            if question_index >= len(questions):
                return

            text = _format_question(
                level_number,
                question_index,
                len(questions),
                correct_count,
                wrong_count,
                current_pop,
                remaining_seconds=int(remaining),
            )
            kb = _question_keyboard(station_level_id, question_index, questions[question_index])
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    reply_markup=kb,
                )
            except Exception as exc:  # noqa: BLE001
                err_str = str(exc).lower()
                if "message to edit not found" in err_str:
                    break
                if "message is not modified" not in err_str:
                    logger.warning(
                        "Failed to update upgrade quiz countdown for group %d: %s",
                        group_id,
                        exc,
                    )

        questions = QUIZZES.get(level_number, [])
        if question_index >= len(questions):
            return

        async with game_logic.get_group_lock(group_id):
            async with AsyncSessionLocal() as db:
                quiz_state = (
                    await db.execute(
                        select(GroupUpgradeQuizState).where(
                            GroupUpgradeQuizState.group_id == group_id,
                            GroupUpgradeQuizState.station_level_id == station_level_id,
                        )
                    )
                ).scalar_one_or_none()
                if (
                    not quiz_state
                    or quiz_state.completed
                    or quiz_state.current_question_index != question_index
                ):
                    return

                group = (
                    await db.execute(select(Group).where(Group.id == group_id))
                ).scalar_one_or_none()
                if not group:
                    return

                old_pop = int(group.population)
                new_pop = round(max(MIN_POPULATION_FLOOR, group.population * WRONG_MULTIPLIER))
                group.population = new_pop

                quiz_state.wrong_count += 1
                quiz_state.current_question_index += 1
                is_last = quiz_state.current_question_index >= len(questions)
                if is_last:
                    quiz_state.completed = True

                correct_count = quiz_state.correct_count
                wrong_count = quiz_state.wrong_count
                next_q_idx = quiz_state.current_question_index
                await db.commit()

        q = questions[question_index]
        correct_ans = q["answer"]
        correct_text = html.escape(q["options"][correct_ans])
        delta = new_pop - old_pop

        expired_text = (
            f"⏰ <b>Time's up! (-2%)</b>\n"
            f"Correct answer: <b>{correct_ans}: {correct_text}</b>\n"
            f"👥 Population: <b>{old_pop:,}</b> → <b>{new_pop:,}</b> ({delta:,})"
        )
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=expired_text,
                reply_markup=None,
            )
        except Exception:  # noqa: BLE001
            await bot.send_message(chat_id=chat_id, text=expired_text)

        if is_last:
            await _finalize_church_upgrade(
                bot, chat_id, group_id, station_level_id, correct_count, wrong_count
            )
        else:
            sent_msg = await bot.send_message(
                chat_id=chat_id,
                text=_format_question(
                    level_number,
                    next_q_idx,
                    len(questions),
                    correct_count,
                    wrong_count,
                    new_pop,
                ),
                reply_markup=_question_keyboard(
                    station_level_id, next_q_idx, questions[next_q_idx]
                ),
            )
            _start_question_timer(
                bot,
                group_id,
                station_level_id,
                level_number,
                next_q_idx,
                sent_msg.message_id,
                chat_id,
            )
    except asyncio.CancelledError:
        raise
    finally:
        if _question_timers.get(group_id) is current_task:
            _question_timers.pop(group_id, None)
            _question_sent_at.pop(group_id, None)


async def start_upgrade_quiz_from_scan(
    message: Message,
    chat_id: str,
    group_id: int,
    level: StationLevel,
) -> None:
    """Validate Church Upgrade eligibility and show the quiz briefing or resume."""
    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()
            if not group:
                await message.answer("⚠️ Your selected group was not found.")
                return

            tier_name = game_logic.get_church_tier_name(level.level_number)
            already = (
                await db.execute(
                    select(GroupStationProgress).where(
                        GroupStationProgress.group_id == group_id,
                        GroupStationProgress.station_level_id == level.id,
                    )
                )
            ).scalar_one_or_none()
            if already or group.church_level >= level.level_number:
                await message.answer(
                    f"✅ <b>{html.escape(group.name)}</b> has already upgraded to "
                    f"<b>{html.escape(tier_name)}</b> (Level {level.level_number})!"
                )
                return

            if level.level_number != group.church_level + 1:
                next_lvl = group.church_level + 1
                next_tier = game_logic.get_church_tier_name(next_lvl)
                await message.answer(
                    f"🔒 <b>Not unlocked yet!</b>\n\n"
                    f"You must upgrade to <b>{html.escape(next_tier)} (Level {next_lvl})</b> "
                    f"before attempting Level {level.level_number}."
                )
                return

            questions = QUIZZES.get(level.level_number, [])
            if not questions:
                await message.answer(
                    "⚠️ Quiz questions for this upgrade level are not configured. "
                    "Please contact an admin."
                )
                return

            quiz_state = (
                await db.execute(
                    select(GroupUpgradeQuizState).where(
                        GroupUpgradeQuizState.group_id == group_id,
                        GroupUpgradeQuizState.station_level_id == level.id,
                    )
                )
            ).scalar_one_or_none()

            if quiz_state and quiz_state.completed:
                correct_count = quiz_state.correct_count
                wrong_count = quiz_state.wrong_count
                mode = "finalize"
            elif quiz_state:
                q_idx = quiz_state.current_question_index
                correct_count = quiz_state.correct_count
                wrong_count = quiz_state.wrong_count
                current_pop = int(group.population)
                mode = "resume"
            else:
                min_pop = game_logic.get_church_min_pop(level.level_number)
                if group.population < min_pop:
                    await message.answer(
                        f"❌ <b>Not enough congregation members!</b>\n\n"
                        f"To upgrade to <b>{html.escape(tier_name)} (Level {level.level_number})</b>, "
                        f"your group needs at least <b>{min_pop:,}</b> members.\n"
                        f"👥 Current Population: <b>{int(group.population):,}</b>"
                    )
                    return
                current_pop = int(group.population)
                new_max = game_logic.get_max_occupancy(level.level_number)
                mode = "briefing"

    if mode == "finalize":
        await _finalize_church_upgrade(
            message.bot, chat_id, group_id, level.id, correct_count, wrong_count
        )
        return

    if mode == "resume":
        if q_idx >= len(questions):
            await _finalize_church_upgrade(
                message.bot, chat_id, group_id, level.id, correct_count, wrong_count
            )
            return
        sent_msg = await message.answer(
            _format_question(
                level.level_number,
                q_idx,
                len(questions),
                correct_count,
                wrong_count,
                current_pop,
            ),
            reply_markup=_question_keyboard(level.id, q_idx, questions[q_idx]),
        )
        _start_question_timer(
            message.bot,
            group_id,
            level.id,
            level.level_number,
            q_idx,
            sent_msg.message_id,
            chat_id,
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="🚀 Start Quiz Now", callback_data=f"uquiz_start:{level.id}")
    builder.button(text="❌ Cancel", callback_data="scan_cancel")
    builder.adjust(1)

    await message.answer(
        f"🏛️ <b>Church Upgrade Quiz — {html.escape(tier_name)} (Level {level.level_number})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"Answer <b>{len(questions)} questions</b> to upgrade your church!\n\n"
        f"⏱️ <b>Time limit:</b> {QUESTION_TIME_LIMIT} seconds per question\n"
        f"✅ <b>Correct answer:</b> +5% congregation members\n"
        f"❌ <b>Wrong answer / timeout:</b> -2% congregation members\n\n"
        f"👥 Current Population: <b>{current_pop:,}</b>\n"
        f"🏛️ New Max Occupancy: <b>{new_max:,}</b>\n\n"
        f"Ready to start?",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.startswith("uquiz_start:"))
async def cb_uquiz_start(callback: CallbackQuery) -> None:
    station_level_id = int(callback.data.split(":")[1])
    chat_id = str(callback.message.chat.id)

    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)

    if group_id is None:
        await callback.answer("No group selected.", show_alert=True)
        return
    if role != "leader":
        await callback.answer("⛔ Only your group's leader can start the quiz.", show_alert=True)
        return

    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            level = (
                await db.execute(
                    select(StationLevel)
                    .options(selectinload(StationLevel.station))
                    .where(StationLevel.id == station_level_id)
                )
            ).scalar_one_or_none()
            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()

            if not level or not group or not level.station or level.station.name != "Church Upgrade":
                await callback.answer("Upgrade level not found.", show_alert=True)
                return

            if group.church_level >= level.level_number:
                await callback.answer("Your church has already reached this level.", show_alert=True)
                return

            if level.level_number != group.church_level + 1:
                await callback.answer("You must complete the previous church level first.", show_alert=True)
                return

            questions = QUIZZES.get(level.level_number, [])
            if not questions:
                await callback.answer("Quiz questions not configured.", show_alert=True)
                return

            quiz_state = (
                await db.execute(
                    select(GroupUpgradeQuizState).where(
                        GroupUpgradeQuizState.group_id == group_id,
                        GroupUpgradeQuizState.station_level_id == station_level_id,
                    )
                )
            ).scalar_one_or_none()

            if not quiz_state:
                min_pop = game_logic.get_church_min_pop(level.level_number)
                if group.population < min_pop:
                    await callback.answer(
                        f"Need at least {min_pop:,} members to start!",
                        show_alert=True,
                    )
                    return
                quiz_state = GroupUpgradeQuizState(
                    group_id=group_id,
                    station_level_id=station_level_id,
                    level_number=level.level_number,
                    current_question_index=0,
                    correct_count=0,
                    wrong_count=0,
                    completed=False,
                    started_at=datetime.utcnow(),
                )
                db.add(quiz_state)
                await db.commit()
            elif quiz_state.completed:
                await callback.answer("This quiz is already completed.", show_alert=True)
                return

            q_idx = quiz_state.current_question_index
            correct_count = quiz_state.correct_count
            wrong_count = quiz_state.wrong_count
            current_pop = int(group.population)
            level_number = level.level_number

    if q_idx >= len(questions):
        await callback.answer("Completing upgrade…")
        await _finalize_church_upgrade(
            callback.bot, chat_id, group_id, station_level_id, correct_count, wrong_count
        )
        return

    await callback.message.edit_text(
        _format_question(
            level_number,
            q_idx,
            len(questions),
            correct_count,
            wrong_count,
            current_pop,
        ),
        reply_markup=_question_keyboard(station_level_id, q_idx, questions[q_idx]),
    )
    _start_question_timer(
        callback.bot,
        group_id,
        station_level_id,
        level_number,
        q_idx,
        callback.message.message_id,
        chat_id,
    )
    await callback.answer("📜 Quiz started! 30 seconds per question.")


@router.callback_query(F.data.startswith("uquiz_ans:"))
async def cb_uquiz_answer(callback: CallbackQuery) -> None:
    _, level_id_str, q_idx_str, selected = callback.data.split(":")
    station_level_id = int(level_id_str)
    question_index = int(q_idx_str)
    chat_id = str(callback.message.chat.id)

    async with AsyncSessionLocal() as db:
        group_id = await auth.get_current_group_id(db, chat_id)
        role = await auth.get_role(db, chat_id)

    if group_id is None:
        await callback.answer("No group selected.", show_alert=True)
        return
    if role != "leader":
        await callback.answer("⛔ Only your group's leader can answer.", show_alert=True)
        return

    async with game_logic.get_group_lock(group_id):
        async with AsyncSessionLocal() as db:
            quiz_state = (
                await db.execute(
                    select(GroupUpgradeQuizState).where(
                        GroupUpgradeQuizState.group_id == group_id,
                        GroupUpgradeQuizState.station_level_id == station_level_id,
                    )
                )
            ).scalar_one_or_none()

            if not quiz_state or quiz_state.completed:
                await callback.answer("Quiz already completed or not started.", show_alert=True)
                return

            if quiz_state.current_question_index != question_index:
                await callback.answer("Please answer the current question.", show_alert=True)
                return

            sent_at = _question_sent_at.get(group_id)
            if sent_at is not None and (time.time() - sent_at) > QUESTION_TIME_LIMIT:
                await callback.answer("⏰ Time already expired for this question!", show_alert=True)
                return

            group = (
                await db.execute(select(Group).where(Group.id == group_id))
            ).scalar_one_or_none()
            if not group:
                await callback.answer("Group not found.", show_alert=True)
                return

            questions = QUIZZES.get(quiz_state.level_number, [])
            if question_index >= len(questions):
                await callback.answer("Invalid question index.", show_alert=True)
                return

            _cancel_question_timer(group_id)

            q = questions[question_index]
            correct_answer = q["answer"]
            is_correct = selected == correct_answer
            old_pop = group.population
            target_max_occ = game_logic.get_max_occupancy(quiz_state.level_number)

            if is_correct:
                new_pop = round(min(float(target_max_occ), old_pop * CORRECT_MULTIPLIER))
                quiz_state.correct_count += 1
            else:
                new_pop = round(max(MIN_POPULATION_FLOOR, old_pop * WRONG_MULTIPLIER))
                quiz_state.wrong_count += 1

            group.population = new_pop
            quiz_state.current_question_index += 1
            is_last = quiz_state.current_question_index >= len(questions)
            if is_last:
                quiz_state.completed = True

            level_number = quiz_state.level_number
            correct_count = quiz_state.correct_count
            wrong_count = quiz_state.wrong_count
            next_q_idx = quiz_state.current_question_index
            await db.commit()

    result_icon = "✅" if is_correct else "❌"
    result_label = "Correct! (+5%)" if is_correct else "Wrong! (-2%)"
    correct_option = html.escape(q["options"][correct_answer])
    delta = new_pop - int(old_pop)
    delta_str = f"+{delta:,}" if delta >= 0 else f"{delta:,}"

    await callback.message.edit_text(
        f"{result_icon} <b>{result_label}</b>\n"
        f"Correct answer: <b>{correct_answer}: {correct_option}</b>\n"
        f"👥 Population: <b>{int(old_pop):,}</b> → <b>{new_pop:,}</b> ({delta_str})",
        reply_markup=None,
    )

    if is_last:
        await _finalize_church_upgrade(
            callback.bot, chat_id, group_id, station_level_id, correct_count, wrong_count
        )
    else:
        sent_msg = await callback.message.answer(
            _format_question(
                level_number,
                next_q_idx,
                len(questions),
                correct_count,
                wrong_count,
                new_pop,
            ),
            reply_markup=_question_keyboard(
                station_level_id, next_q_idx, questions[next_q_idx]
            ),
        )
        _start_question_timer(
            callback.bot,
            group_id,
            station_level_id,
            level_number,
            next_q_idx,
            sent_msg.message_id,
            chat_id,
        )

    await callback.answer()
