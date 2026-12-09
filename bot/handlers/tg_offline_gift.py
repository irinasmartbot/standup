"""Зальный розыгрыш подарка в Telegram: ?start=offline_gift."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatMemberStatus
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import CHANNEL_LINK, CHANNEL_USERNAME, ROZYGRYSH_SKIP_SUB_CHECK, bot
from bot.db.crud import (
    clear_tg_offline_gift_pending,
    clear_tg_offline_gift_timer,
    get_offline_gift_today_events,
    get_tg_offline_gift_pending,
    has_offline_gift_entry,
    pop_due_tg_offline_gift_timers,
    record_offline_gift_entry,
    remove_offline_gift_entries_for_telegram,
    resolve_offline_gift_join_target,
    schedule_tg_offline_gift_timer,
    set_tg_offline_gift_pending,
)
from bot.handlers.offline_gift import _event_label
from bot.utils.telegram_unreachable import telegram_user_unreachable
from bot.utils.ticket import now_msk

router = Router()
logger = logging.getLogger(__name__)

OFFLINE_GIFT_START_KEYS = frozenset({"offline_gift", "gift", "podarok"})
_CHOOSE_REMIND_SEC = 300.0
_SUB_CHECK_SEC = 120.0
_TIMER_POLL_SEC = 15.0
_HALL_NOTICE_HOUR_START = 19
_HALL_NOTICE_HOUR_END = 22  # exclusive, как VK 19–22 МСК


def should_notify_hall_unsubscribe(
    event_dates: list[str],
    when: datetime | None = None,
) -> bool:
    """Писать «тебя убрали» только в день шоу, с 19:00 до 22:00 МСК."""
    now = when or now_msk()
    if not (_HALL_NOTICE_HOUR_START <= int(now.hour) < _HALL_NOTICE_HOUR_END):
        return False
    today = now.strftime("%d.%m.%Y")
    return today in {(date or "").strip() for date in event_dates}


def _user_name(message_or_user) -> str:
    user = getattr(message_or_user, "from_user", None) or message_or_user
    parts = [getattr(user, "first_name", None) or "", getattr(user, "last_name", None) or ""]
    name = " ".join(part for part in parts if part).strip()
    return name or (f"@{user.username}" if getattr(user, "username", None) else "")


async def _is_channel_subscribed(telegram_id: int) -> bool:
    """Реальная подписка на канал скринов. Username-исключения розыгрыша сюда не входят."""
    if ROZYGRYSH_SKIP_SUB_CHECK:
        logger.info("ROZYGRYSH_SKIP_SUB_CHECK=1 — skip hall channel check for %s", telegram_id)
        return True
    try:
        member = await bot.get_chat_member(f"@{CHANNEL_USERNAME}", telegram_id)
        return member.status in {
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
            ChatMemberStatus.RESTRICTED,
        }
    except Exception:
        logger.exception("Hall gift subscription check failed for %s", telegram_id)
        return False


def _username(message_or_user) -> str | None:
    user = getattr(message_or_user, "from_user", None) or message_or_user
    raw = getattr(user, "username", None) or ""
    return raw.lstrip("@") or None


def _events_kb(events: list[dict]):
    kb = InlineKeyboardBuilder()
    for event in events[:20]:
        kb.button(
            text=_event_label(event),
            callback_data=f"tgog_join:{event['id']}",
        )
    kb.adjust(1)
    return kb.as_markup()


def _join_kb(event_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="Участвовать в розыгрыше", callback_data=f"tgog_join:{event_id}")
    kb.adjust(1)
    return kb.as_markup()


def _subscribe_kb(event_id: int, attempts: int = 0):
    kb = InlineKeyboardBuilder()
    kb.button(text="Подписаться на канал", url=CHANNEL_LINK)
    kb.button(text="Подписка есть", callback_data=f"tgog_sub:{event_id}:{attempts}")
    kb.adjust(1)
    return kb.as_markup()


def _success_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="В главное меню", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


async def send_guest_start(message: Message) -> None:
    telegram_id = int(message.from_user.id)
    clear_tg_offline_gift_pending(telegram_id)
    clear_tg_offline_gift_timer(telegram_id)
    events = get_offline_gift_today_events()
    if not events:
        await message.answer(
            "🎁 <b>Розыгрыш подарка на шоу</b>\n\n"
            "На сегодня активных шоу не найдено. "
            "Покажи это сообщение администратору или попробуй позже.",
            parse_mode="HTML",
        )
        return
    if len(events) == 1:
        event = events[0]
        await message.answer(
            "🎁 <b>Розыгрыш подарка на шоу</b>\n\n"
            f"<b>Сегодня:</b> {escape(_event_label(event))}\n\n"
            "Нажми кнопку ниже, чтобы попасть в список участников.",
            reply_markup=_join_kb(int(event["id"])),
            parse_mode="HTML",
        )
        schedule_tg_offline_gift_timer(
            telegram_id=telegram_id,
            kind="sub_check",
            delay_sec=_SUB_CHECK_SEC,
            event_id=int(event["id"]),
        )
        return
    await message.answer(
        "🎁 <b>Розыгрыш подарка на шоу</b>\n\n"
        "Выбери шоу, на котором ты сейчас находишься, "
        "чтобы мы внесли тебя в нужный список:",
        reply_markup=_events_kb(events),
        parse_mode="HTML",
    )
    schedule_tg_offline_gift_timer(
        telegram_id=telegram_id,
        kind="choose",
        delay_sec=_CHOOSE_REMIND_SEC,
    )


async def _send_not_subscribed(chat_id: int, event: dict, event_id: int, *, remind: bool) -> None:
    set_tg_offline_gift_pending(telegram_id=int(chat_id), event_id=int(event_id))
    schedule_tg_offline_gift_timer(
        telegram_id=int(chat_id),
        kind="sub_check",
        delay_sec=_SUB_CHECK_SEC,
        event_id=int(event_id),
    )
    lead = (
        "Ты ещё не подписался на канал. Без подписки в список участников не попадёшь."
        if remind
        else "Ты не подписан на наш канал. Для участия в розыгрыше нужно подписаться."
    )
    await bot.send_message(
        chat_id,
        (
            f"🎁 <b>{lead}</b>\n\n"
            f"<b>Шоу:</b> {escape(_event_label(event))}\n"
            f"Канал: <a href=\"{escape(CHANNEL_LINK)}\">@{escape(CHANNEL_USERNAME)}</a>\n\n"
            "Подпишись и нажми «Подписка есть»."
        ),
        reply_markup=_subscribe_kb(int(event_id)),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def _complete_entry(
    chat_id: int,
    *,
    telegram_id: int,
    event_id: int,
    full_name: str,
    username: str | None,
) -> None:
    from bot.db.crud import get_offline_gift_event

    event, today, how = resolve_offline_gift_join_target(event_id)
    if not event:
        if today:
            await bot.send_message(
                chat_id,
                "🎁 Это шоу уже прошло. Выбери шоу, на котором ты сейчас находишься 👇",
                reply_markup=_events_kb(today),
                parse_mode="HTML",
            )
            schedule_tg_offline_gift_timer(
                telegram_id=telegram_id,
                kind="choose",
                delay_sec=_CHOOSE_REMIND_SEC,
            )
            return
        await bot.send_message(
            chat_id,
            "🎁 <b>Розыгрыш подарка</b>\n\n"
            "На сегодня активных шоу не найдено. "
            "Покажи это сообщение администратору или попробуй позже.",
            parse_mode="HTML",
        )
        return
    if how == "fallback_today":
        logger.info(
            "TG offline gift recovered stale event_id=%s → %s telegram_id=%s",
            event_id,
            event.get("id"),
            telegram_id,
        )
    event_id = int(event["id"])
    result = record_offline_gift_entry(
        event_id=event_id,
        telegram_id=int(telegram_id),
        full_name=full_name,
        username=username,
    )
    clear_tg_offline_gift_pending(int(telegram_id))
    clear_tg_offline_gift_timer(int(telegram_id))
    if not result:
        await bot.send_message(
            chat_id,
            "Не удалось добавить в список. Покажи это администратору.",
        )
        return
    live = result.get("event") or get_offline_gift_event(event_id) or event
    count = int((live or {}).get("entries_count") or 0)
    status = (
        "Ты в списке участников ✅"
        if result.get("inserted")
        else "Ты уже в списке участников ✅"
    )
    await bot.send_message(
        chat_id,
        (
            f"🎁 <b>{status}</b>\n\n"
            f"<b>Шоу:</b> {escape(_event_label(event))}\n"
            f"<b>Имя:</b> {escape(full_name or 'TG ' + str(telegram_id))}\n"
            f"<b>Участников сейчас:</b> {count}\n\n"
            "Ведущий выберет победителя во время шоу. Удачи!"
        ),
        reply_markup=_success_kb(),
        parse_mode="HTML",
    )


async def _join_event(
    chat_id: int,
    *,
    telegram_id: int,
    event_id: int,
    full_name: str,
    username: str | None,
    remind: bool = False,
) -> None:
    if not full_name or not username:
        try:
            chat = await bot.get_chat(telegram_id)
            if not full_name:
                full_name = " ".join(
                    part
                    for part in [getattr(chat, "first_name", None), getattr(chat, "last_name", None)]
                    if part
                )
            if not username:
                username = getattr(chat, "username", None)
        except Exception:
            logger.info("TG offline gift get_chat failed telegram_id=%s", telegram_id)

    event, today, how = resolve_offline_gift_join_target(event_id)
    if not event:
        if today:
            await bot.send_message(
                chat_id,
                "🎁 Это шоу уже прошло. Выбери шоу, на котором ты сейчас находишься 👇",
                reply_markup=_events_kb(today),
                parse_mode="HTML",
            )
            schedule_tg_offline_gift_timer(
                telegram_id=telegram_id,
                kind="choose",
                delay_sec=_CHOOSE_REMIND_SEC,
            )
            return
        await bot.send_message(
            chat_id,
            "🎁 <b>Розыгрыш подарка</b>\n\n"
            "На сегодня активных шоу не найдено. "
            "Покажи это сообщение администратору или попробуй позже.",
            parse_mode="HTML",
        )
        return
    _ = how
    event_id = int(event["id"])
    if await _is_channel_subscribed(telegram_id):
        await _complete_entry(
            chat_id,
            telegram_id=telegram_id,
            event_id=event_id,
            full_name=full_name,
            username=username,
        )
        return
    await _send_not_subscribed(chat_id, event, event_id, remind=remind)


@router.callback_query(F.data.startswith("tgog_join:"))
async def tgog_join(call: CallbackQuery):
    event_id = int(call.data.split(":", 1)[1])
    await call.answer()
    await _join_event(
        call.message.chat.id,
        telegram_id=int(call.from_user.id),
        event_id=event_id,
        full_name=_user_name(call),
        username=_username(call),
    )


@router.callback_query(F.data.startswith("tgog_sub:"))
async def tgog_sub(call: CallbackQuery):
    parts = call.data.split(":")
    event_id = int(parts[1])
    attempts = int(parts[2]) if len(parts) > 2 else 0
    telegram_id = int(call.from_user.id)
    username = _username(call)
    if await _is_channel_subscribed(telegram_id):
        await call.answer()
        try:
            await call.message.delete()
        except Exception:
            pass
        await _complete_entry(
            call.message.chat.id,
            telegram_id=telegram_id,
            event_id=event_id,
            full_name=_user_name(call),
            username=username,
        )
        return
    next_attempts = attempts + 1
    kb = _subscribe_kb(event_id, next_attempts)
    text = (
        "🎁 <b>Ты всё ещё не подписан на канал.</b>\n\n"
        f"Канал: <a href=\"{escape(CHANNEL_LINK)}\">@{escape(CHANNEL_USERNAME)}</a>\n"
        "Подпишись и нажми «Подписка есть»."
    )
    try:
        await call.message.edit_text(
            text,
            reply_markup=kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception:
        await call.message.answer(
            text,
            reply_markup=kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    await call.answer("Подписка пока не видна")


@router.chat_member()
async def tgog_channel_member(event: ChatMemberUpdated):
    username = (event.chat.username or "").lower()
    if username != CHANNEL_USERNAME.lower():
        raise SkipHandler()
    user_id = int(event.new_chat_member.user.id)
    old = event.old_chat_member.status
    new = event.new_chat_member.status
    was_in = old in {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.RESTRICTED,
    }
    is_in = new in {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.RESTRICTED,
    }
    if was_in and not is_in:
        removed_dates = remove_offline_gift_entries_for_telegram(user_id)
        if removed_dates:
            logger.info(
                "TG offline gift channel leave telegram_id=%s removed=%s dates=%s",
                user_id,
                len(removed_dates),
                removed_dates,
            )
            if should_notify_hall_unsubscribe(removed_dates):
                kb = InlineKeyboardBuilder()
                kb.button(text="Подписаться на канал", url=CHANNEL_LINK)
                kb.adjust(1)
                try:
                    await bot.send_message(
                        user_id,
                        "🎁 Ты отписался от канала, поэтому тебя нет в списке участников.\n\n"
                        "Чтобы снова участвовать — подпишись и заново нажми "
                        "«Участвовать в розыгрыше».",
                        reply_markup=kb.as_markup(),
                    )
                except Exception as exc:
                    if not telegram_user_unreachable(exc):
                        logger.exception(
                            "Failed to tell TG hall gift leave telegram_id=%s", user_id
                        )
        raise SkipHandler()
    if not (not was_in and is_in):
        raise SkipHandler()
    pending = get_tg_offline_gift_pending(user_id)
    if not pending:
        raise SkipHandler()
    user = event.new_chat_member.user
    logger.info("TG offline gift channel join telegram_id=%s event_id=%s", user_id, pending)
    await _complete_entry(
        user_id,
        telegram_id=user_id,
        event_id=int(pending),
        full_name=_user_name(user),
        username=_username(user),
    )
    raise SkipHandler()


async def _fire_timer(timer: dict) -> None:
    telegram_id = int(timer["telegram_id"])
    kind = timer.get("kind")
    event_id = timer.get("event_id")
    try:
        if kind == "choose":
            events = get_offline_gift_today_events()
            if len(events) <= 1:
                return
            await bot.send_message(
                telegram_id,
                "🎁 Напоминаем: выбери шоу, на котором ты сейчас находишься, "
                "чтобы мы внесли тебя в нужный список 👇",
                reply_markup=_events_kb(events),
                parse_mode="HTML",
            )
            return
        if kind == "sub_check":
            if not event_id:
                return
            if has_offline_gift_entry(telegram_id=telegram_id, event_id=int(event_id)):
                return
            await _join_event(
                telegram_id,
                telegram_id=telegram_id,
                event_id=int(event_id),
                full_name="",
                username=None,
                remind=True,
            )
            return
        logger.warning("Unknown TG offline gift timer kind=%s telegram_id=%s", kind, telegram_id)
    except Exception as exc:
        if telegram_user_unreachable(exc):
            logger.info(
                "TG offline gift timer skipped unreachable telegram_id=%s kind=%s",
                telegram_id,
                kind,
            )
            clear_tg_offline_gift_pending(telegram_id)
            clear_tg_offline_gift_timer(telegram_id)
            return
        raise


async def process_due_tg_offline_gift_timers() -> None:
    for timer in pop_due_tg_offline_gift_timers():
        try:
            await _fire_timer(timer)
        except Exception:
            logger.exception(
                "TG offline gift timer fire failed kind=%s telegram_id=%s",
                timer.get("kind"),
                timer.get("telegram_id"),
            )


async def tg_offline_gift_timer_loop() -> None:
    while True:
        try:
            await process_due_tg_offline_gift_timers()
        except Exception:
            logger.exception("TG offline gift timer loop iteration failed")
        await asyncio.sleep(_TIMER_POLL_SEC)
