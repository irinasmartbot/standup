import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from bot.config import BOT_TOKEN, DATABASE_URL, EVENTS_SOURCE, HELP_CHAT_ID
from bot.db.analytics import (
    EVENT_BOT_START,
    EVENT_BRANCH_BEST,
    EVENT_BRANCH_ELKA,
    EVENT_BRANCH_HITLOTO,
    EVENT_BRANCH_PROVERKA,
    EVENT_BRANCH_RESIDENTS,
    EVENT_BOOKING_START,
    EVENT_BROWSE_DATES,
    EVENT_BROWSE_VENUES,
    EVENT_CMD_BUY_TICKET,
    EVENT_CMD_CHANNEL,
    EVENT_CMD_HELP,
    EVENT_CMD_MAIN_MENU,
    EVENT_CMD_MY_BOOKINGS,
    EVENT_HELP_QUESTION,
    EVENT_RAFFLE_BRANCH,
    EVENT_RAFFLE_ENTER,
    EVENT_RAFFLE_SCREENSHOT,
    EVENT_RAFFLE_SUB_FAILED,
    EVENT_RAFFLE_SUBSCRIBED,
    EVENT_SHOW_CARD,
    track_event,
)
from bot.db.crud import (
    create_help_request,
    ensure_help_tables,
    ensure_user,
    get_booking,
    get_last_phone,
    has_pdn_consent,
    set_pdn_consent,
    update_booking_status,
    vk_protected_chat_message_ids,
)
from bot.pdn_consent import CONSENT_TEXT, VK_CMD_CONSENT
from bot.handlers.booking import BOOKING_RULES_TEXT as TG_BOOKING_RULES_TEXT
from bot.handlers.formats import (
    BUY_TICKET_TEXT as TG_BUY_TICKET_TEXT,
    FORMATS_TEXT as TG_FORMATS_TEXT,
    FREE_FORMATS_TEXT as TG_FREE_FORMATS_TEXT,
    RULES_TEXT as TG_RULES_TEXT,
    VENUE_CARDS,
    VENUES_INTRO_TEXT as TG_VENUES_INTRO_TEXT,
)
from bot.services.sheets import load_events
from bot.utils.booking_texts import same_day_booking_warning
from bot.utils.show_formats import RESIDENTS_BUTTON, RESIDENTS_LABEL_SHORT
from bot.utils.free_text import is_meaningful_free_text
from bot.utils.phone import normalize_phone
from bot.utils.ticket import MONTHS, format_date, now_msk
from bot.vk import booking as vk_booking
from bot.vk import my_bookings as vk_mb
from bot.vk import raffle as vk_raffle
from bot.vk.client import VKAPIError, VKClient
from bot.vk.config import VKSettings, VK_MANAGER_DIALOG_URL
from bot.vk.event_texts import best_event_text as _best_event_text_vk
from bot.vk.event_texts import event_card_text as _event_text
from bot.vk.event_texts import hitloto_event_text as _hitloto_event_text_vk
from bot.vk.keyboards import VKKeyboardBuilder, empty_inline_keyboard, empty_keyboard
from bot.vk.media import (
    VKRemoteImageCache,
    VKSystemImageCache,
    load_vk_system_images_cache,
    resolve_image_attachment,
    resolve_vk_system_images_cache_path,
)

import aiohttp

logger = logging.getLogger(__name__)

DATES_PAGE_SIZE = 6
VK_CHANNEL = "vkontakte"
# Deep link: vk.com/write-{group_id}?ref=standup_rozygr или vk.me/{screen_name}?ref=...
# (ссылка вида vk.com/club...?ref= НЕ передаёт ref в message_new).
_RAFFLE_REF_VALUES = frozenset({"standup_rozygr", "rozygrysh", "raffle", "розыгрыш"})
_BOOKING_REF_VALUES = frozenset({"standup_book", "booking", "book", "бронь", "proverka"})
_RESIDENTS_REF_VALUES = frozenset({"standup_residents", "residents", "rezidenty"})
_PLATKA_REF_VALUES = frozenset({"standup_platka", "platka", "paid", "buy_ticket"})
_BOOKING_BEST_REF_VALUES = frozenset({"standup_booking_best", "booking_best"})
_EXPIRED_SHOW_REF_VALUES = frozenset({
    "standup_booking_resident",
    "booking_resident",
    "standup_pushkin",
    "pushkin",
})
_OFFLINE_GIFT_REF_VALUES = frozenset({"offline_gift", "gift"})
_GET_GIFT_REF_VALUES = frozenset({"get_gift", "standup_get_gift"})
_CHECK_LIST_REF_VALUES = frozenset({"chek_list", "check_list", "checklist"})
_STATA_ALL_REF_VALUES = frozenset({"new_stata_all", "newstataall", "stata_all"})
_START_MENU_REF_VALUES = frozenset({"standup_start", "start", "menu", "main_menu"})
_STATA_ALL_CMDS = frozenset({
    "new_stata_all",
    "nsta_date",
    "nsta_back",
    "nsta_page",
})
_STATA_ALL_DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
STATA_ALL_DATES_PAGE_SIZE = 8
_CHECK_LIST_CMDS = frozenset({
    "chek_list",
    "check_list",
    "og_dates",
    "og_date",
    "og_event",
    "og_draw",
    "og_redraw",
    "og_refresh",
    "og_back_event",
    "og_dates_page",
})
CHECK_LIST_DATES_PAGE_SIZE = 8
CHECK_LIST_DATES_TEXT = "🎁 <b>Чек-лист участников</b>\n\nВыберите дату:"
_BOOKING_REF_SOURCE_PREFIXES = (
    "standup_book_source_",
    "standup_book_src_",
    "booking_source_",
    "booking_src_",
)
_RAFFLE_REF_SOURCE_PREFIXES = (
    "standup_rozygr_source_",
    "standup_rozygr_src_",
    "raffle_source_",
    "raffle_src_",
)
_OFFLINE_GIFT_REF_SOURCE_PREFIXES = (
    "offline_gift_source_",
    "offline_gift_src_",
)


def _is_expired_show_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _EXPIRED_SHOW_REF_VALUES


def _is_residents_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _RESIDENTS_REF_VALUES


def _is_platka_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _PLATKA_REF_VALUES


def _is_booking_best_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _BOOKING_BEST_REF_VALUES


def _is_booking_ref(ref: str) -> bool:
    value = (ref or "").strip().casefold()
    if value in _BOOKING_REF_VALUES:
        return True
    # go-лендинг: write-?ref=standup_book_c{ClientID}
    return (
        value.startswith("standup_book_c")
        or value.startswith("booking_c")
        or value.startswith(_BOOKING_REF_SOURCE_PREFIXES)
    )


def _is_raffle_ref(ref: str) -> bool:
    value = (ref or "").strip().casefold()
    if value in _RAFFLE_REF_VALUES:
        return True
    return (
        value.startswith("standup_rozygr_c")
        or value.startswith("raffle_c")
        or value.startswith(_RAFFLE_REF_SOURCE_PREFIXES)
    )


def _metrika_cid_from_ref(ref: str) -> str:
    value = (ref or "").strip()
    for prefix in ("standup_book_c", "booking_c", "standup_rozygr_c", "raffle_c", "offline_gift_c"):
        if value.casefold().startswith(prefix):
            return value[len(prefix) :].strip()
    return ""


def _source_from_ref(ref: str) -> str:
    value = (ref or "").strip()
    value_cf = value.casefold()
    for prefix in (
        *_BOOKING_REF_SOURCE_PREFIXES,
        *_RAFFLE_REF_SOURCE_PREFIXES,
        *_OFFLINE_GIFT_REF_SOURCE_PREFIXES,
    ):
        if value_cf.startswith(prefix):
            return value[len(prefix) :].strip()
    return ""


def _entry_props(ref: str, *, fallback_payload: str, source: str = "") -> dict[str, Any]:
    cid = _metrika_cid_from_ref(ref) or None
    source_value = (source or _source_from_ref(ref) or "").strip() or None
    return {
        "payload": ref or fallback_payload,
        "via": "deeplink",
        "cid": cid,
        "source": source_value,
    }


def raffle_entry_link(settings: VKSettings) -> str:
    """Рабочая ссылка входа в розыгрыш (ref доходит до бота только через write-/vk.me)."""
    if settings.group_id:
        return f"https://vk.com/write-{int(settings.group_id)}?ref=standup_rozygr"
    link = (settings.community_link or "").strip().rstrip("/")
    if link:
        # best-effort: screen_name из community_link
        name = link.rsplit("/", 1)[-1]
        if name and not name.startswith("club") and name not in {"vk.com", "vk.ru"}:
            return f"https://vk.me/{name}?ref=standup_rozygr"
    return "напиши «розыгрыш»"


def booking_entry_link(settings: VKSettings) -> str:
    """Вход в бесплатную бронь с лендинга go…/vk/booking."""
    if settings.group_id:
        return f"https://vk.com/write-{int(settings.group_id)}?ref=standup_book"
    link = (settings.community_link or "").strip().rstrip("/")
    if link:
        name = link.rsplit("/", 1)[-1]
        if name and not name.startswith("club") and name not in {"vk.com", "vk.ru"}:
            return f"https://vk.me/{name}?ref=standup_book"
    return "напиши «забронировать места»"


def residents_entry_link(settings: VKSettings) -> str:
    """Мобильный вход в резидентов: сразу диалог приложения, не mini app в браузере."""
    if settings.group_id:
        return f"https://vk.com/write-{int(settings.group_id)}?ref=standup_residents"
    link = (settings.community_link or "").strip().rstrip("/")
    if link:
        name = link.rsplit("/", 1)[-1]
        if name and not name.startswith("club") and name not in {"vk.com", "vk.ru"}:
            return f"https://vk.me/{name}?ref=standup_residents"
    return "напиши «резиденты»"


def start_menu_entry_link(settings: VKSettings) -> str:
    """Мобильный вход в главное меню: сразу диалог, не mini app в браузере."""
    if settings.group_id:
        return f"https://vk.com/write-{int(settings.group_id)}?ref=standup_start"
    link = (settings.community_link or "").strip().rstrip("/")
    if link:
        name = link.rsplit("/", 1)[-1]
        if name and not name.startswith("club") and name not in {"vk.com", "vk.ru"}:
            return f"https://vk.me/{name}?ref=standup_start"
    return "напиши «начать»"


def platka_entry_link(settings: VKSettings) -> str:
    """Мобильный вход в платные билеты: сразу диалог, не mini app в браузере."""
    if settings.group_id:
        return f"https://vk.com/write-{int(settings.group_id)}?ref=standup_platka"
    link = (settings.community_link or "").strip().rstrip("/")
    if link:
        name = link.rsplit("/", 1)[-1]
        if name and not name.startswith("club") and name not in {"vk.com", "vk.ru"}:
            return f"https://vk.me/{name}?ref=standup_platka"
    return "напиши «купить билет»"


def _offline_gift_event_id_from_ref(ref: str) -> int | None:
    value = (ref or "").strip().casefold()
    for prefix in ("offline_gift_", "gift_"):
        if value.startswith(prefix):
            raw = value[len(prefix) :]
            return int(raw) if raw.isdigit() else None
    return None


def _is_offline_gift_ref(ref: str) -> bool:
    value = (ref or "").strip().casefold()
    return value in _OFFLINE_GIFT_REF_VALUES or _offline_gift_event_id_from_ref(value) is not None


def _is_get_gift_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _GET_GIFT_REF_VALUES


def _is_check_list_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _CHECK_LIST_REF_VALUES


def _is_stata_all_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _STATA_ALL_REF_VALUES


def _is_start_menu_ref(ref: str) -> bool:
    return (ref or "").strip().casefold() in _START_MENU_REF_VALUES


def _gift_format_label(value: str) -> str:
    return {
        "proverka": "Проверка",
        "residents": "Сольники",
        "best": "BEST",
        "hitloto": "Хитлото",
        "elka": "Елка для взрослых",
    }.get(value or "", value or "Шоу")


def _gift_event_label(event: dict[str, Any]) -> str:
    return " · ".join(
        part
        for part in [
            event.get("time") or "",
            event.get("location") or "",
            _gift_format_label(event.get("format") or ""),
        ]
        if part
    )


def _offline_gift_pending_text(event: dict[str, Any], *, still_waiting: bool) -> str:
    _ = still_waiting
    show = html.escape(_gift_event_label(event))
    return (
        "🎁 <b>Выполни задание ведущего и снова нажми кнопку Готово.</b>\n\n"
        f"<b>Шоу:</b> {show}"
    )


def _offline_gift_success_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def _check_list_btn_label(text: str, limit: int = 40) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _check_list_dates_keyboard(dates: list[dict[str, Any]], page: int = 0) -> str:
    kb = VKKeyboardBuilder(inline=True)
    page = max(0, int(page or 0))
    start = page * CHECK_LIST_DATES_PAGE_SIZE
    chunk = dates[start : start + CHECK_LIST_DATES_PAGE_SIZE]
    for item in chunk:
        label = str(item.get("date") or "")
        if int(item.get("events_count") or 0) > 1:
            label += f" · {item['events_count']} шоу"
        kb.button(
            _check_list_btn_label(label),
            _payload("og_date", date=str(item.get("date") or "")),
            color="primary",
        )
    kb.adjust(2)
    has_prev = page > 0
    has_next = start + CHECK_LIST_DATES_PAGE_SIZE < len(dates)
    if has_prev or has_next:
        kb.row()
        if has_prev:
            kb.button("◀️", _payload("og_dates_page", page=page - 1))
        if has_next:
            kb.button("▶️", _payload("og_dates_page", page=page + 1))
    return kb.as_json()


def _check_list_events_keyboard(events: list[dict[str, Any]]) -> str:
    from bot.handlers.offline_gift import _event_label

    kb = VKKeyboardBuilder(inline=True)
    for event in events[:5]:
        count = int(event.get("entries_count") or 0)
        kb.button(
            _check_list_btn_label(f"{_event_label(event)} · {count} чел."),
            _payload("og_event", event_id=int(event["id"])),
            color="primary",
        )
    kb.button("⬅️ К датам", _payload("og_dates"))
    kb.adjust(1)
    return kb.as_json()


def _check_list_event_keyboard(
    event_id: int,
    *,
    has_winner: bool = False,
    show_back_to_shows: bool = True,
) -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button(
        "🎁 Выбрать победителя",
        _payload("og_draw", event_id=int(event_id)),
        color="primary",
    )
    if has_winner:
        kb.button("🔁 Перевыбрать", _payload("og_redraw", event_id=int(event_id)))
    kb.button("🔄 Обновить", _payload("og_refresh", event_id=int(event_id)))
    if show_back_to_shows:
        kb.button("⬅️ К шоу", _payload("og_back_event", event_id=int(event_id)))
    kb.button("⬅️ К датам", _payload("og_dates"))
    kb.adjust(1)
    return kb.as_json()


async def send_start_menu_message(client: VKClient, vk_id: int, settings: VKSettings) -> None:
    """Главное меню как Telegram ?start=start — без вечернего офлайн-розыгрыша."""
    show_my_bookings = False
    try:
        show_my_bookings = bool(vk_mb.list_rows(int(vk_id)))
    except Exception:
        logger.exception("Failed to check VK bookings for start menu vk_id=%s", vk_id)
    await client.send_message(
        vk_id,
        WELCOME_TEXT,
        keyboard=main_menu_keyboard(settings, show_my_bookings=show_my_bookings),
    )


async def send_check_list_start_message(client: VKClient, vk_id: int) -> None:
    from bot.db.crud import get_offline_gift_dates

    dates = get_offline_gift_dates()
    if not dates:
        await client.send_message(vk_id, "Пока нет активных шоу в афише.")
        return
    await client.send_message(
        vk_id,
        CHECK_LIST_DATES_TEXT,
        keyboard=_check_list_dates_keyboard(dates, 0),
    )


def _stata_all_dates_keyboard(dates: list[str], page: int = 0) -> str:
    kb = VKKeyboardBuilder(inline=True)
    page = max(0, int(page or 0))
    start = page * STATA_ALL_DATES_PAGE_SIZE
    chunk = dates[start : start + STATA_ALL_DATES_PAGE_SIZE]
    for day in chunk:
        kb.button(str(day), _payload("nsta_date", date=str(day)), color="primary")
    kb.adjust(2)
    has_prev = page > 0
    has_next = start + STATA_ALL_DATES_PAGE_SIZE < len(dates)
    if has_prev or has_next:
        kb.row()
        if has_prev:
            kb.button("◀️", _payload("nsta_page", page=page - 1))
        if has_next:
            kb.button("▶️", _payload("nsta_page", page=page + 1))
    return kb.as_json()


def _stata_all_back_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("⬅️ Назад к датам", _payload("nsta_back"))
    kb.adjust(1)
    return kb.as_json()


def _stata_all_choose_text(dates: list[str]) -> str:
    from bot.handlers.manager_stata import CHOOSE_DATE_TEXT_ALL

    text = CHOOSE_DATE_TEXT_ALL
    if not dates:
        text += "\n\n(В афише пока нет ближайших дат — напиши дату вручную.)"
    return text


async def send_manager_stata_all_start_message(client: VKClient, vk_id: int) -> None:
    from bot.handlers.manager_stata import _dates_for_mode

    dates = _dates_for_mode("all")
    keyboard = _stata_all_dates_keyboard(dates, 0) if dates else None
    await client.send_message(vk_id, _stata_all_choose_text(dates), keyboard=keyboard)


# HTML с <b>/<i> — client.send_message сам соберёт VK format_data.
WELCOME_TEXT = (
    "🎭 <b>Moscow StandUp Show</b>\n\n"
    "Привет! Мы делаем шоу в различных заведениях в центре Москвы каждый день. 🏙\n\n"
    "✨ Только опытные комики, участники проектов ТНТ и YouTube, "
    "харизматичные ведущие, интерактив со зрителями, атмосферные залы "
    "и подарки на каждом мероприятии — это всё мы!\n\n"
    "📍 <b>Здесь можно</b>\n"
    "🎟 Забронировать места на <b>бесплатные шоу</b>\n"
    "⭐ Купить билеты на <b>StandUp BEST</b>, <b>Хитлото</b> и <b>Елку для взрослых</b>"
)
# Вечернее окно шоу (МСК): «Начать» и слово «подарок» → розыгрыш подарка на шоу.
_EVENING_GIFT_HINT_HOUR_START = 19
_EVENING_GIFT_HINT_HOUR_END = 22  # exclusive
EVENING_GIFT_HINT_TEXT = (
    "С 19:00 до 22:00 «Начать» открывает розыгрыш подарка на шоу."
)


def in_evening_offline_gift_window(when: datetime | None = None) -> bool:
    """True с 19:00 до 22:00 по Москве (час шоу / офлайн-розыгрыша)."""
    dt = when or now_msk()
    return _EVENING_GIFT_HINT_HOUR_START <= int(dt.hour) < _EVENING_GIFT_HINT_HOUR_END


FORMATS_TEXT = TG_FORMATS_TEXT
FREE_FORMATS_TEXT = TG_FREE_FORMATS_TEXT
BUY_TICKET_TEXT = TG_BUY_TICKET_TEXT
RULES_TEXT = TG_RULES_TEXT
BOOKING_RULES_TEXT = TG_BOOKING_RULES_TEXT
VENUES_INTRO_TEXT = TG_VENUES_INTRO_TEXT

CHECK_ENTRY_TEXT = (
    "Привет! 😊 Я помогу тебе забронировать места на <b>Проверку материала</b> "
    "от Moscow StandUp Show 🎤\n\nВыбирай формат поиска мероприятий 👇"
)
BEST_ENTRY_TEXT = (
    "Привет 😊 Я помогу тебе выбрать билеты на <b>StandUp BEST</b> "
    "от Moscow StandUp Show 🎤\n\nВыбирай формат поиска мероприятий 👇"
)
HITLOTO_ENTRY_TEXT = (
    "Привет 😊 Я помогу тебе выбрать билеты на <b>Хитлото</b> "
    "от Moscow StandUp Show 🎤\n\nВыбирай дату 👇"
)
ELKA_ENTRY_TEXT = (
    "Привет 😊 Я помогу тебе выбрать билеты на <b>Елку для взрослых</b> "
    "от Moscow StandUp Show 🎤\n\nВыбирай дату 👇"
)
RESIDENTS_ENTRY_TEXT = (
    f"Привет 😊 Я помогу тебе забронировать места на <b>{RESIDENTS_LABEL_SHORT}</b> "
    "Moscow StandUp Show 🎤\n\nВыбирай дату 👇"
)
RESIDENTS_EMPTY_TEXT = "Скоро даты появятся 😊"


def _keyboard_has_menu_labeled_book(keyboard: Any) -> bool:
    """True, если на клавиатуре «В главное меню» на самом деле cmd=book."""
    if isinstance(keyboard, str):
        try:
            keyboard = json.loads(keyboard)
        except (TypeError, json.JSONDecodeError):
            return False
    if not isinstance(keyboard, dict):
        return False
    for row in keyboard.get("buttons") or []:
        if not isinstance(row, list):
            continue
        for btn in row:
            if not isinstance(btn, dict):
                continue
            action = btn.get("action") or {}
            if not isinstance(action, dict):
                continue
            label = str(action.get("label") or "").strip().casefold()
            if label not in {"в главное меню", "⬅️ в главное меню"}:
                continue
            payload = _parse_payload(action.get("payload"))
            if payload.get("cmd") == "book":
                return True
    return False


_TICKET_KEEP_CMDS = frozenset(
    {
        "booking_get_ticket",
        "mb_cancel_confirm",
        "mb_cancel_do",
        "mb_ticket",
        "mb_change_date_confirm",
        "mb_change_guests_confirm",
        "rz_not_alone",
    }
)


def _keyboard_is_main_menu(keyboard: Any) -> bool:
    """Клавиатура главного меню VK — её вывод ничего не удаляет."""
    cmds = _keyboard_cmds(keyboard)
    return "book" in cmds and "buy_ticket" in cmds


def _keyboard_cmds(keyboard: Any) -> set[str]:
    if isinstance(keyboard, str):
        try:
            keyboard = json.loads(keyboard)
        except (TypeError, json.JSONDecodeError):
            return set()
    if not isinstance(keyboard, dict):
        return set()
    cmds: set[str] = set()
    for row in keyboard.get("buttons") or []:
        if not isinstance(row, list):
            continue
        for btn in row:
            if not isinstance(btn, dict):
                continue
            action = btn.get("action") or {}
            if not isinstance(action, dict):
                continue
            payload = _parse_payload(action.get("payload"))
            cmd = str(payload.get("cmd") or "").strip()
            if cmd:
                cmds.add(cmd)
    return cmds


def message_is_issued_ticket(message: dict[str, Any] | None) -> bool:
    """Сообщение билета / «Отлично + Получить билет» — нельзя стирать навигацией."""
    if not isinstance(message, dict):
        return False
    return bool(_keyboard_cmds(message.get("keyboard")) & _TICKET_KEEP_CMDS)


def _payload(value: str, **extra) -> dict[str, Any]:
    return {"cmd": value, **extra}


def clicked_ref_is_protected(
    protected_ids: set[int],
    *,
    cmid: int | None,
    message: dict[str, Any] | None = None,
) -> bool:
    """True, если клик по сообщению билета/подтверждения брони — его нельзя удалять."""
    ids = set()
    for raw in protected_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value:
            ids.add(value)
    if not ids:
        return False
    try:
        if cmid and int(cmid) in ids:
            return True
    except (TypeError, ValueError):
        pass
    if not message:
        return False
    for key in ("id", "conversation_message_id"):
        try:
            value = int(message.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value and value in ids:
            return True
    return False


def filter_deletable_message_ids(
    message_ids: list[int] | tuple[int, ...] | set[int],
    protected_ids: set[int],
) -> list[int]:
    """Убирает id билета/подтверждения из списка на удаление."""
    protected: set[int] = set()
    for raw in protected_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value:
            protected.add(value)
    unique: list[int] = []
    for mid in message_ids:
        try:
            value = int(mid)
        except (TypeError, ValueError):
            continue
        if value and value not in unique and value not in protected:
            unique.append(value)
    return unique


def _parse_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _date_label(date: str) -> str:
    try:
        d = datetime.strptime(date, "%d.%m.%Y")
        return d.strftime("%d ") + MONTHS[d.strftime("%B")]
    except Exception:
        return date


def main_menu_keyboard(
    settings: VKSettings, *, show_my_bookings: bool = False, show_rules: bool = True
) -> str:
    """Главное меню VK. Лимит API: max 6 рядов.

    Без «Мои брони» (6 рядов): бронь / купить / форматы / площадки|правила / канал / менеджер.
    С «Мои брони» (тоже 6 рядов): канал и менеджер в одном ряду — иначе не влезает.
    В разделе «Правила» кнопку «Правила» не показываем (show_rules=False).
    """
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Забронировать места", _payload("book"), color="primary")
    kb.button("Купить билет", _payload("buy_ticket"), color="primary")
    kb.button("Наши форматы шоу", _payload("formats"))
    if show_my_bookings:
        kb.button("Мои брони", _payload("my_bookings"))
    kb.button("Площадки", _payload("venues"))
    if show_rules:
        kb.button("Правила", _payload("rules"))
    # Callback + open_link в event answer — иначе клик по open_link бот не видит и аналитика пустая.
    kb.button("Канал анонсов", _payload("channel"))
    # В паре с каналом длинная подпись снова обрежется — короче только в этом случае.
    manager_label = "Менеджеру" if show_my_bookings else "Задать вопрос менеджеру"
    kb.button(manager_label, _payload("manager"))
    # Онлайн-розыгрыш за репост — слово «розыгрыш» или ссылка raffle.
    if show_my_bookings:
        if show_rules:
            # 1,1,1,1,2,2 — канал|менеджер рядом из‑за лимита 6 рядов
            kb.adjust(1, 1, 1, 1, 2, 2)
        else:
            kb.adjust(1, 1, 1, 1, 1, 2)
    elif show_rules:
        kb.adjust(1, 1, 1, 2, 1, 1)
    else:
        kb.adjust(1, 1, 1, 1, 1, 1)
    return kb.as_json()


def _venues_intro_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Узнать подробнее", _payload("venues_details"), color="primary")
    kb.button("⬅️ В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def _venues_card_keyboard(index: int) -> str:
    next_index = (int(index) + 1) % len(VENUE_CARDS)
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Смотреть ещё", _payload("venues_card", index=next_index), color="primary")
    kb.button("⬅️ В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def _venue_card_attachment_key(card: dict[str, Any]) -> str:
    return str(card.get("file") or "").rsplit(".", 1)[0]


def formats_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("STANDUP BEST", _payload("best"), color="primary")
    kb.button("Хитлото", _payload("hitloto"), color="primary")
    kb.button("🎄 Елка для взрослых", _payload("elka"), color="primary")
    kb.button("StandUp Проверка материала", _payload("check"), color="primary")
    kb.button("StandUp Сольники от резидентов", _payload("residents"), color="primary")
    kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def paid_formats_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("STANDUP BEST", _payload("best"), color="primary")
    kb.button("Хитлото", _payload("hitloto"), color="primary")
    kb.button("🎄 Елка для взрослых", _payload("elka"), color="primary")
    kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def free_formats_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Проверка материала", _payload("check"), color="primary")
    kb.button(RESIDENTS_BUTTON, _payload("residents"), color="primary")
    kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def event_search_keyboard(
    dates_cmd: str,
    venues_cmd: str,
    *,
    dates_label: str = "📅 Выбрать по дате",
    venues_label: str = "📍 Выбор по площадке",
    include_menu: bool = True,
    payload_extra: dict[str, Any] | None = None,
) -> str:
    extra = payload_extra or {}
    kb = VKKeyboardBuilder(inline=True)
    kb.button(dates_label, _payload(dates_cmd, **extra), color="primary")
    kb.button(venues_label, _payload(venues_cmd, **extra), color="primary")
    if include_menu:
        kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def _dates_keyboard(
    dates: list[str],
    command_prefix: str,
    page: int,
    back_cmd: str,
    venues_cmd: str | None = None,
    back_label: str = "В главное меню",
    payload_extra: dict[str, Any] | None = None,
    include_back: bool = True,
) -> str:
    start = page * DATES_PAGE_SIZE
    end = start + DATES_PAGE_SIZE
    shown = dates[start:end]
    extra = payload_extra or {}
    kb = VKKeyboardBuilder(inline=True)
    for date in shown:
        kb.button(
            _date_label(date),
            _payload(command_prefix, date=date, **extra),
            color="primary",
        )
    if page > 0:
        kb.button("⬅️", _payload(f"{command_prefix}_page", page=page - 1, **extra))
    if end < len(dates):
        kb.button("➡️", _payload(f"{command_prefix}_page", page=page + 1, **extra))
    if venues_cmd:
        kb.button("🗓 Выбрать по площадкам", _payload(venues_cmd, **extra))
    if include_back:
        kb.button(back_label, _payload(back_cmd, **extra))
    widths = [2] * (len(shown) // 2)
    if len(shown) % 2:
        widths.append(1)
    nav_count = int(page > 0) + int(end < len(dates))
    if nav_count:
        widths.append(nav_count)
    if venues_cmd:
        widths.append(1)
    if include_back:
        widths.append(1)
    kb.adjust(*widths)
    return kb.as_json()


def _venue_dates_keyboard(dates: list[str], command: str, venue: str, back_cmd: str) -> str:
    shown = dates[:8]
    kb = VKKeyboardBuilder(inline=True)
    for date in shown:
        kb.button(_date_label(date), _payload(command, venue=venue, date=date), color="primary")
    kb.button("Назад к площадкам", _payload(back_cmd))
    kb.button("В главное меню", _payload("main_menu"))
    widths = [2] * (len(shown) // 2)
    if len(shown) % 2:
        widths.append(1)
    widths.extend([1, 1])
    kb.adjust(*widths)
    return kb.as_json()


def _events_keyboard(
    events: list[dict[str, Any]],
    command: str,
    back_cmd: str,
    **back_extra: Any,
) -> str:
    """Кнопки выбора шоу, когда на одну дату несколько слотов."""
    kb = VKKeyboardBuilder(inline=True)
    dates = {e.get("date") for e in events[:8]}
    multi_date = len(dates) > 1
    for event in events[:8]:
        time_part = (event.get("time") or "").strip()
        location = (event.get("location") or "").strip()
        if multi_date:
            label = f"{_date_label(event.get('date') or '')} {time_part}".strip()
        else:
            # На одной дате разные площадки/слоты — не дублируем одно и то же «19:00 - Escobar».
            label = time_part or location or "Шоу"
            if location and time_part and location not in label:
                # Если времена совпадают, отличим по площадке.
                same_time = sum(
                    1
                    for other in events[:8]
                    if (other.get("time") or "").strip() == time_part
                )
                if same_time > 1:
                    label = f"{time_part} · {location}"
        kb.button(label or "Шоу", _payload(command, event_id=event["id"]), color="primary")
    kb.button("Назад", _payload(back_cmd, **back_extra))
    kb.adjust(1)
    return kb.as_json()


def _venues_keyboard(
    venues: list[str],
    command: str,
    back_cmd: str,
    *,
    inline: bool = True,
    include_menu: bool = True,
    payload_extra: dict[str, Any] | None = None,
) -> str:
    extra = payload_extra or {}
    kb = VKKeyboardBuilder(inline=inline)
    for venue in venues[:8]:
        kb.button(venue, _payload(command, venue=venue, **extra), color="primary")
    kb.button("Назад к датам", _payload(back_cmd, **extra))
    if include_menu:
        kb.button("В главное меню", _payload("main_menu"))
    kb.adjust(1)
    return kb.as_json()


def _best_carousel_keyboard(
    venue: str,
    index: int,
    total: int,
    *,
    payment_url: str = "",
    manager_link: str = "",
    include_menu: bool = True,
    payload_extra: dict[str, Any] | None = None,
) -> str:
    extra = payload_extra or {}
    kb = VKKeyboardBuilder(inline=True)
    if payment_url:
        kb.button("Купить билет", link=payment_url, color="primary")
    else:
        kb.button(
            "Задать вопрос менеджеру",
            link=manager_link or VK_MANAGER_DIALOG_URL,
            color="primary",
        )

    nav_count = 0
    if index > 0:
        kb.button(
            "⬅️",
            _payload("best_carousel", venue=venue, index=index - 1, **extra),
            color="primary",
        )
        nav_count += 1
    kb.button(
        f"{index + 1}/{total}",
        _payload("best_carousel_pos", venue=venue, index=index, **extra),
    )
    nav_count += 1
    if index < total - 1:
        kb.button(
            "➡️",
            _payload("best_carousel", venue=venue, index=index + 1, **extra),
            color="primary",
        )
        nav_count += 1

    kb.button("Назад", _payload("best_venues", **extra))
    if include_menu:
        kb.button("В главное меню", _payload("main_menu"))
        kb.adjust(1, nav_count, 1, 1)
    else:
        kb.adjust(1, nav_count, 1)
    return kb.as_json()


class VKBotApp:
    def __init__(self, client: VKClient, settings: VKSettings):
        self.client = client
        self.settings = settings
        self.images = load_vk_system_images_cache(settings.system_images_cache)
        remote_cache = resolve_vk_system_images_cache_path(settings.system_images_cache).with_name(
            "vk_event_images.json"
        )
        self.event_images = VKRemoteImageCache(str(remote_cache))
        self.peer_context: dict[int, str] = {}
        self.peer_browse: dict[int, str] = {}
        # Deep link / mini app #flow=residents → «В главное меню»; из меню → «◀️ Назад».
        self.peer_residents_from_deeplink: dict[int, bool] = {}
        # #flow=booking_best / ref=standup_booking_best — без «В главное меню».
        self.peer_best_from_deeplink: dict[int, bool] = {}
        # Кнопка рассылки «Выбрать дату»: даты без картинки, письмо не удаляем.
        self.peer_residents_from_mailing: dict[int, bool] = {}
        self.booking_sessions: dict[int, dict] = {}
        self.manage_sessions: dict[int, dict] = {}
        # Розыгрыш: kind / awaiting screenshot (до шага модерации).
        self.raffle_sessions: dict[int, dict[str, Any]] = {}
        # attachment последнего сообщения с кнопками розыгрыша (чтобы edit не стирал фото).
        self.raffle_msg_attachment: dict[int, str] = {}
        # Антиспам: несколько фото подряд после «кидай скрин».
        self._raffle_photo_burst: dict[int, float] = {}
        self._ticket_in_progress: set[int] = set()
        self._ticket_retry_tasks: dict[int, asyncio.Task] = {}
        self.peer_nav_message_ids: dict[int, list[int]] = {}
        self.peer_keep_message_ids: dict[int, set[int]] = {}
        self._pending_delete_ids: dict[int, list[int]] = {}
        self.peer_carousel_message_ids: dict[int, int] = {}
        self.peer_my_bookings_message_ids: dict[int, int] = {}
        self.peer_dates_message_ids: dict[int, int] = {}
        # Keep dates-card photo across page edits: VK strips attachment if omitted.
        self.peer_dates_attachments: dict[int, str] = {}
        self.peer_venues_message_ids: dict[int, int] = {}
        self.peer_offline_gift_message_ids: dict[int, int] = {}
        self._vk_name_cache: dict[int, str] = {}
        # Офлайн-розыгрыш: время запуска воронки и отложенные напоминания.
        self._offline_gift_launch_at: dict[int, float] = {}
        self._offline_gift_timer_tasks: dict[int, asyncio.Task] = {}
        self._offline_gift_await_choice: set[int] = set()
        self._stata_all_await_date: set[int] = set()
        # cmid кнопки из текущего message_event — переживает рестарт бота.
        self._peer_event_cmid: dict[int, int] = {}
        self._seen_event_ids: dict[str, float] = {}
        self._seen_message_ids: dict[int, float] = {}
        self._peer_cmd_cooldown: dict[tuple[int, str], float] = {}
        self._peer_locks: dict[int, asyncio.Lock] = {}

    _OFFLINE_GIFT_ANTIDUPE_SEC = 1800.0
    _OFFLINE_GIFT_START_WINDOW_SEC = 3600.0
    _OFFLINE_GIFT_CHOOSE_REMIND_SEC = 300.0
    _OFFLINE_GIFT_SUB_CHECK_SEC = 120.0

    def _vk_id(self, message: dict[str, Any], peer_id: int) -> int:
        from_id = message.get("from_id")
        try:
            return int(from_id if from_id is not None else peer_id)
        except (TypeError, ValueError):
            return int(peer_id)

    def _track(self, vk_id: int, name: str, **kwargs) -> None:
        track_event(name, vk_id=vk_id, channel=VK_CHANNEL, **kwargs)
        if name != EVENT_BOT_START:
            return
        props = kwargs.get("props") or {}
        cid = str((props or {}).get("cid") or "").strip()
        if not cid:
            return
        try:
            from bot.services.metrika import queue_bot_open_goal

            queue_bot_open_goal(
                client_id=cid,
                channel="vkontakte",
                context={
                    "vk_id": int(vk_id),
                    "payload": (props or {}).get("payload") or "",
                    "source": (props or {}).get("source") or "",
                    "via": (props or {}).get("via") or "",
                },
            )
        except Exception:
            logger.exception("queue bot_open_goal failed vk_id=%s", vk_id)

    async def _ensure_user(self, vk_id: int) -> None:
        """Создаёт/обновляет users и подтягивает имя из VK (с кэшем на процесс)."""
        vid = int(vk_id)
        name = self._vk_name_cache.get(vid) or ""
        if not name:
            try:
                name = (await self.client.get_user_display_name(vid)) or ""
            except Exception:
                logger.exception("VK users.get for profile sync failed vk_id=%s", vid)
                name = ""
            if name:
                self._vk_name_cache[vid] = name
        ensure_user(
            vk_id=vid,
            name=name or None,
            source=VK_CHANNEL,
        )

    def _main_menu_kb(self, vk_id: int | None = None, *, show_rules: bool = True) -> str:
        show_my_bookings = False
        if vk_id is not None:
            try:
                show_my_bookings = bool(vk_mb.list_rows(int(vk_id)))
            except Exception:
                logger.exception("Failed to check VK bookings for menu vk_id=%s", vk_id)
        return main_menu_keyboard(
            self.settings,
            show_my_bookings=show_my_bookings,
            show_rules=show_rules,
        )

    def _cover_attachment(self, *keys: str) -> str | None:
        for key in keys:
            attachment = self.images.get(key)
            if attachment:
                return attachment
        return None

    def _random_cover_attachment(self, *, exclude: str | None = None) -> str | None:
        """Случайная обложка шоу из кэша (без upload)."""
        from bot.vk.media import random_show_cover_attachment

        return random_show_cover_attachment(
            self.images, exclude=exclude
        ) or self._cover_attachment("show_cover")

    async def _ensure_cover_attachment(
        self,
        peer_id: int,
        *keys: str,
    ) -> str | None:
        """Кэш → upload из фото/ (app или vk-app) → случайная обложка."""
        from bot.vk.media import resolve_booking_cover_attachment, resolve_local_image_attachment

        cached = self._cover_attachment(*keys) if keys else self._random_cover_attachment()
        if cached:
            return cached
        file_map = {
            "hitloto_start": "hitloto_start.png",
            "elka_start": "elka_start.png",
            "residents_start": "residents_start.jpg",
            "rozygrysh_otzyv_1": "rozygrysh_otzyv_1.jpg",
            "rozygrysh_otzyv_2": "rozygrysh_otzyv_2.jpg",
            "show_cover": "show_01.jpg",
            "temple_bar": "temple_bar.jpg",
            "escobar": "escobar.jpg",
            "nebar": "nebar.jpg",
        }
        for key in keys:
            file_name = file_map.get(key) or f"{key}.jpg"
            uploaded = await resolve_local_image_attachment(
                self.client,
                peer_id,
                key=key,
                file_name=file_name,
                cache=self.images,
            )
            if uploaded:
                logger.warning(
                    "VK cover uploaded on demand peer_id=%s key=%s file=%s",
                    peer_id,
                    key,
                    file_name,
                )
                return uploaded
        if keys:
            logger.warning(
                "VK requested cover missing peer_id=%s keys=%s",
                peer_id,
                keys,
            )
            return None
        att = await resolve_booking_cover_attachment(self.client, peer_id, self.settings)
        if not att:
            logger.warning(
                "VK cover missing peer_id=%s keys=%s cache_items=%s",
                peer_id,
                keys,
                len(self.images.all()),
            )
        return att

    async def _event_poster_attachment(
        self,
        peer_id: int,
        event: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> str | None:
        """Только постер из image_url мероприятия — без случайных обложек."""
        url = (event.get("image") or "").strip()
        attachment = await resolve_image_attachment(
            self.client,
            peer_id,
            url,
            self.event_images,
            force_refresh=force_refresh,
        )
        logger.warning(
            "event_poster peer_id=%s event_id=%s has_att=%s url=%s",
            peer_id,
            event.get("id"),
            bool(attachment),
            url[:100],
        )
        return attachment

    def _queue_delete(self, peer_id: int, *message_ids: Any) -> None:
        bucket = self._pending_delete_ids.setdefault(int(peer_id), [])
        for mid in message_ids:
            try:
                value = int(mid)
            except (TypeError, ValueError):
                continue
            if value and value not in bucket:
                bucket.append(value)

    def _protected_chat_ids(self, peer_id: int) -> set[int]:
        protected = set(self.peer_keep_message_ids.get(int(peer_id), set()))
        try:
            protected.update(vk_protected_chat_message_ids(int(peer_id)))
        except Exception:
            logger.exception("vk_protected_chat_message_ids failed peer_id=%s", peer_id)
        return protected

    def _remember_keep_ids(self, peer_id: int, *message_ids: Any) -> None:
        keep = self.peer_keep_message_ids.setdefault(int(peer_id), set())
        for mid in message_ids:
            try:
                value = int(mid)
            except (TypeError, ValueError):
                continue
            if value:
                keep.add(value)

    def _forget_keep_ids(self, peer_id: int, *message_ids: Any) -> None:
        keep = self.peer_keep_message_ids.get(int(peer_id))
        if not keep:
            return
        for mid in message_ids:
            try:
                value = int(mid)
            except (TypeError, ValueError):
                continue
            if value:
                keep.discard(value)

    async def _safe_delete_messages(self, peer_id: int, message_ids: list[int] | tuple[int, ...]) -> None:
        """Удаляет сообщения навигации, но никогда не трогает билет."""
        protected = self._protected_chat_ids(peer_id)
        unique = filter_deletable_message_ids(message_ids, protected)
        skipped: list[int] = []
        for mid in message_ids:
            try:
                value = int(mid)
            except (TypeError, ValueError):
                continue
            if value and value in protected:
                skipped.append(value)
        if skipped:
            logger.info(
                "Skip VK delete of ticket/confirm peer_id=%s ids=%s",
                peer_id,
                skipped,
            )
        if unique:
            await self.client.delete_messages(int(peer_id), unique)

    async def _delete_nav(self, peer_id: int, *, extra_ids: list[int] | None = None) -> None:
        peer = int(peer_id)
        ids = list(self.peer_nav_message_ids.pop(peer, []))
        ids.extend(self._pending_delete_ids.pop(peer, []))
        if extra_ids:
            ids.extend(extra_ids)
        # Не чистим всю историю с клавиатурами: после рестарта память пустая,
        # и такой wipe убивал старые меню — кнопки «мертвели», пока пользователь
        # снова не писал «Начать».
        await self._safe_delete_messages(peer, ids)

    async def _clicked_message_is_protected(self, peer_id: int, cmid: int | None) -> bool:
        """Билет и текст «Отлично» после брони не стираем навигацией."""
        if not cmid:
            return False
        protected = self._protected_chat_ids(peer_id)
        if clicked_ref_is_protected(protected, cmid=cmid):
            return True
        item = await self.client.get_message_by_cmid(peer_id, int(cmid))
        if item:
            if clicked_ref_is_protected(protected, cmid=cmid, message=item):
                return True
            if message_is_issued_ticket(item):
                self._remember_keep_ids(
                    peer_id,
                    item.get("id"),
                    item.get("conversation_message_id"),
                )
                return True
            return False
        # cmid ≠ сохранённый message_id, а запрос сообщения не удался —
        # лучше оставить клик, чем стереть билет розыгрыша.
        return bool(protected)

    def _callback_cmid(self, peer_id: int) -> int | None:
        value = self._peer_event_cmid.get(int(peer_id))
        return int(value) if value else None

    async def _book_click_is_fake_main_menu(
        self, peer_id: int, vk_id: int, cmid: int | None
    ) -> bool:
        """Старые карточки дат сольников: «В главное меню» слала cmd=book.

        «◀️ Назад» из меню бота не трогаем — это шаг к выбору форматов.
        """
        del vk_id
        if not cmid:
            return False
        item = await self.client.get_message_by_cmid(peer_id, int(cmid))
        return bool(item and _keyboard_has_menu_labeled_book(item.get("keyboard")))

    async def _disable_callback_buttons(
        self,
        peer_id: int,
        text: str,
        *,
        attachment: str | None = None,
    ) -> bool:
        """Оставляет сообщение и вложения, убирает только inline-кнопки."""
        peer = int(peer_id)
        if attachment is None:
            keep_att = self.raffle_msg_attachment.get(peer)
        else:
            keep_att = attachment or None
        return await self._edit_card(
            peer_id,
            text,
            stored_message_id=None,
            keyboard=empty_inline_keyboard(),
            attachment=keep_att,
        )

    def _remember_raffle_attachment(self, peer_id: int, attachment: str | None) -> None:
        peer = int(peer_id)
        if attachment:
            self.raffle_msg_attachment[peer] = attachment
        else:
            self.raffle_msg_attachment.pop(peer, None)

    async def _edit_card(
        self,
        peer_id: int,
        text: str,
        *,
        stored_message_id: int | None,
        keyboard: str | None = None,
        attachment: str | None = None,
    ) -> bool:
        """Edit by remembered message_id or by cmid from the clicked button."""
        cmid = self._callback_cmid(peer_id)
        if stored_message_id:
            ok = await self.client.edit_message(
                peer_id,
                text,
                message_id=int(stored_message_id),
                keyboard=keyboard,
                attachment=attachment,
            )
            if ok:
                await self._delete_pending(peer_id)
                return True
        if cmid:
            ok = await self.client.edit_message(
                peer_id,
                text,
                conversation_message_id=int(cmid),
                keyboard=keyboard,
                attachment=attachment,
            )
            if ok:
                await self._delete_pending(peer_id)
                return True
        return False

    async def _delete_pending(self, peer_id: int) -> None:
        peer = int(peer_id)
        ids = self._pending_delete_ids.pop(peer, [])
        if ids:
            await self._safe_delete_messages(peer, ids)

    def _remember_nav(self, peer_id: int, message_id: int | None) -> None:
        if not message_id:
            return
        peer = int(peer_id)
        bucket = self.peer_nav_message_ids.setdefault(peer, [])
        mid = int(message_id)
        if mid not in bucket:
            bucket.append(mid)
        # Keep only recent nav messages to avoid huge delete batches.
        if len(bucket) > 6:
            self.peer_nav_message_ids[peer] = bucket[-6:]

    async def _clear_reply_keyboard(self, peer_id: int) -> int | None:
        """Сбрасывает нижнюю reply-клавиатуру. Возвращает id служебного сообщения."""
        try:
            return await self.client.send_message(
                peer_id,
                "\u2060",
                keyboard=empty_keyboard(),
            )
        except Exception:
            logger.exception("Failed to clear VK reply keyboard peer_id=%s", peer_id)
            return None

    def _keyboard_is_inline(self, keyboard: str | None) -> bool:
        if not keyboard:
            return False
        try:
            data = json.loads(keyboard)
        except (TypeError, json.JSONDecodeError):
            return False
        return bool(isinstance(data, dict) and data.get("inline"))

    async def _send_text(
        self,
        peer_id: int,
        text: str,
        *,
        keyboard: str | None = None,
        attachment: str | None = None,
        replace_nav: bool = True,
        force_new: bool = False,
        dont_parse_links: bool = False,
    ) -> int | None:
        if _keyboard_is_main_menu(keyboard):
            replace_nav = False
            force_new = True
        cmid = self._callback_cmid(peer_id) if replace_nav else None
        peer = int(peer_id)
        # Карточка дат с фото (в т.ч. от mini app) не становится меню через edit:
        # VK оставляет постер, кнопки часто не меняются.
        from_dates_photo = bool(
            self.peer_dates_attachments.get(peer) or self.peer_dates_message_ids.get(peer)
        )
        # Callback-кнопка: правим то же сообщение, без delete+send (иначе мигает «два экрана»).
        # Edit без attachment НЕ снимает фото — годится только для текстовых экранов.
        # С новым attachment in-place edit часто оставляет СТАРОЕ фото (hitloto на BEST).
        if (
            replace_nav
            and cmid
            and self._keyboard_is_inline(keyboard)
            and not attachment
            and not force_new
            and not from_dates_photo
        ):
            ok = await self.client.edit_message(
                peer_id,
                text,
                conversation_message_id=int(cmid),
                keyboard=keyboard,
                attachment=None,
            )
            if ok:
                peer = int(peer_id)
                self.peer_nav_message_ids.pop(peer, None)
                # Не чистим peer_dates_attachments: иначе листание дат теряет фото.
                self.peer_dates_message_ids.pop(peer, None)
                await self._delete_pending(peer_id)
                return None

        if replace_nav:
            await self._delete_nav(peer_id)
            # Сообщение с кнопкой часто не в peer_nav_message_ids (dates-card / после рестарта).
            # Без удаления по cmid старый постер хитлото остаётся в чате над новым экраном.
            # Карточки дат убираем; билет и «Отлично» не стираем ни с меню, ни с других экранов.
            if cmid:
                if await self._clicked_message_is_protected(peer_id, cmid):
                    logger.info(
                        "Skip VK delete of ticket/confirm peer_id=%s cmid=%s",
                        peer_id,
                        cmid,
                    )
                else:
                    await self.client.delete_by_cmids(peer_id, [int(cmid)])
                    self._clear_dates_card(peer_id)
        clear_id: int | None = None
        # Сброс reply-клавиатуры только вне callback: иначе лишний flash-сообщение.
        if self._keyboard_is_inline(keyboard) and not cmid:
            # Важно: сброс reply-клавиатуры должен остаться до отправки inline-карточки.
            # Если удалить служебное сообщение слишком рано, VK снова показывает старое меню.
            clear_id = await self._clear_reply_keyboard(peer_id)
        message_id: int | None = None
        try:
            message_id = await self.client.send_message(
                peer_id,
                text,
                keyboard=keyboard,
                attachment=attachment,
                dont_parse_links=dont_parse_links,
            )
        except Exception as exc:
            if not attachment:
                raise
            # Не ретраить сетевые обрывы после успешной отправки — будет дубль.
            # Только явная ошибка VK API по вложению.
            if not isinstance(exc, VKAPIError):
                raise
            logger.exception(
                "Failed to send VK message with attachment, retrying without it peer_id=%s att=%s",
                peer_id,
                attachment,
            )
            message_id = await self.client.send_message(
                peer_id,
                text,
                keyboard=keyboard,
                dont_parse_links=dont_parse_links,
            )
        if clear_id:
            try:
                await asyncio.sleep(0.25)
                await self._safe_delete_messages(peer_id, [int(clear_id)])
            except Exception:
                logger.exception("Failed to delete VK reply-keyboard clear message peer_id=%s", peer_id)
        if replace_nav:
            self._remember_nav(peer_id, message_id)
        return message_id

    def _remember_dates_attachment(self, peer_id: int, attachment: str | None) -> None:
        peer = int(peer_id)
        if attachment:
            self.peer_dates_attachments[peer] = attachment
        else:
            self.peer_dates_attachments.pop(peer, None)

    def _clear_dates_card(self, peer_id: int) -> None:
        peer = int(peer_id)
        self.peer_dates_message_ids.pop(peer, None)
        self.peer_dates_attachments.pop(peer, None)

    async def _send_or_edit_dates_card(
        self,
        peer_id: int,
        text: str,
        *,
        keyboard: str,
        attachment: str | None = None,
        edit: bool = False,
    ) -> None:
        """Карточка дат с фото.

        Не используем messages.edit: у VK edit с attachment то снимает фото,
        то оставляет старое. Листание = удалить старую карточку и прислать новую
        (с новым random, если передан). Параметр edit сохранён для совместимости вызовов.
        """
        del edit  # листание больше не через in-place edit
        peer = int(peer_id)
        prev_att = (self.peer_dates_attachments.get(peer) or "").strip()
        keep_att = attachment
        if keep_att is None:
            # Проверка / BEST: каждый заход на даты, в том числе «Назад» с шоу.
            keep_att = self._random_cover_attachment(exclude=prev_att)
        if not keep_att:
            keep_att = await self._ensure_cover_attachment(peer_id)
        if keep_att:
            self._remember_dates_attachment(peer, keep_att)
        else:
            logger.warning("dates card without photo peer_id=%s", peer_id)

        # Явно убираем предыдущую dates-карточку, если помним message_id
        # (кнопочный cmid дополнительно чистит _send_text).
        existing_id = self.peer_dates_message_ids.pop(peer, None)
        if existing_id:
            try:
                await self._safe_delete_messages(peer, [int(existing_id)])
            except Exception:
                logger.exception("Failed to delete previous dates card peer_id=%s", peer_id)

        mid = await self._send_text(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=keep_att,
            force_new=True,
        )
        if keep_att:
            self._remember_dates_attachment(peer, keep_att)
        if mid:
            self.peer_dates_message_ids[peer] = int(mid)

    async def _load_events(self, event_format: str) -> list[dict[str, Any]]:
        if EVENTS_SOURCE != "postgres" or not DATABASE_URL:
            raise RuntimeError(
                "VK bot requires EVENTS_SOURCE=postgres and DATABASE_URL. "
                "Google Sheets is not used for VK."
            )
        return await load_events(event_format)

    async def _load_public_check_events(self) -> list[dict[str, Any]]:
        from bot.utils.elka_rehearsal import without_elka_rehearsal

        return without_elka_rehearsal(await self._load_events("proverka"))

    async def send_menu(
        self,
        peer_id: int,
        *,
        vk_id: int | None = None,
        is_start: bool = False,
        replace_nav: bool = False,
        include_evening_hint: bool = True,
    ) -> None:
        user_id = vk_id or peer_id
        await self._ensure_user(user_id)
        vk_booking.clear_session(self.booking_sessions, user_id)
        vk_mb.clear_manage_session(self.manage_sessions, user_id)
        self._clear_raffle_screenshot_wait(int(user_id))
        self.peer_carousel_message_ids.pop(int(peer_id), None)
        self.peer_my_bookings_message_ids.pop(int(peer_id), None)
        self.peer_venues_message_ids.pop(int(peer_id), None)
        self.peer_residents_from_deeplink.pop(int(peer_id), None)
        self.peer_residents_from_mailing.pop(int(peer_id), None)
        self.peer_best_from_deeplink.pop(int(peer_id), None)
        self._stata_all_await_date.discard(int(user_id))
        from bot.vk.entry_dedupe import clear_flow_send

        clear_flow_send(int(user_id), "new_stata_all")
        if is_start:
            self._track(user_id, EVENT_BOT_START)
        else:
            self._track(user_id, EVENT_CMD_MAIN_MENU)
        text = WELCOME_TEXT
        if is_start and include_evening_hint and in_evening_offline_gift_window():
            text = f"{WELCOME_TEXT}\n\n{EVENING_GIFT_HINT_TEXT}"
        del replace_nav  # главное меню никогда не удаляет предыдущие сообщения
        await self._send_text(
            peer_id,
            text,
            keyboard=self._main_menu_kb(user_id),
            replace_nav=False,
            force_new=True,
        )
        self._clear_dates_card(peer_id)

    async def _leave_offline_gift_to_menu(self, peer_id: int, vk_id: int) -> None:
        """Подтверждение участия оставляем в чате; меню — отдельным сообщением."""
        peer = int(peer_id)
        cmid = self._callback_cmid(peer)
        if cmid:
            try:
                await self.client.edit_keyboard_only(
                    peer,
                    empty_inline_keyboard(),
                    conversation_message_id=int(cmid),
                )
            except Exception:
                logger.exception(
                    "Failed to strip offline gift menu button peer_id=%s cmid=%s",
                    peer,
                    cmid,
                )
        self._peer_event_cmid.pop(peer, None)
        self.peer_offline_gift_message_ids.pop(peer, None)
        await self.send_menu(peer, vk_id=vk_id, replace_nav=False)

    async def _start_check_booking(self, peer_id: int, vk_id: int, event_id: Any) -> None:
        event = await vk_booking.find_event(event_id)
        if not event:
            await self._send_text(
                peer_id,
                "Мероприятие уже недоступно.",
                keyboard=self._main_menu_kb(peer_id),
            )
            return

        event_date = event.get("date") or ""
        event_time = event.get("time") or ""
        from bot.utils.elka_rehearsal import is_elka_rehearsal_event
        from bot.utils.ticket import event_already_passed

        if is_elka_rehearsal_event(event) and event_already_passed(event_date, event_time):
            from bot.db.mailing import FOLLOWUP_EXPIRED_TEXT

            await self._send_text(
                peer_id,
                FOLLOWUP_EXPIRED_TEXT,
                keyboard=self._main_menu_kb(peer_id),
            )
            return
        try:
            if datetime.strptime(event_date, "%d.%m.%Y").date() < now_msk().date():
                await self._send_text(
                    peer_id,
                    "Это мероприятие уже прошло 😊 Выбери новую дату!",
                    keyboard=self._main_menu_kb(peer_id),
                )
                return
        except Exception:
            pass

        # Как в TG: нельзя повторно на тот же слот (дата+время).
        existing = get_booking(None, event_date, event_time, vk_id=vk_id)
        if existing:
            from bot.utils.elka_rehearsal import rehearsal_time_line

            date_str = format_date(event_date)
            await self._send_text(
                peer_id,
                (
                    "⚠️ <b>ВНИМАНИЕ</b>, мы уже внесли Вас в списки гостей:\n\n"
                    f"<b>Дата:</b> {date_str}\n"
                    f"<b>Время:</b> {rehearsal_time_line(event_date, event_time, existing[8])}\n"
                    f"<b>Локация:</b> {existing[8]}\n"
                    f"<b>Количество гостей:</b> {existing[9]} чел.\n\n"
                    "Вы не можете забронировать повторный билет на данное мероприятие"
                ),
                keyboard=vk_booking.already_booked_keyboard(int(existing[0])),
            )
            return

        vk_booking.start_session(self.booking_sessions, vk_id, event)
        self._track(
            vk_id,
            EVENT_BOOKING_START,
            event_id=event.get("id"),
            props={
                "format": event.get("format") or "proverka",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event_date,
                "time": event_time,
                "location": event.get("location"),
            },
        )

        # Как в TG: на ту же дату другое шоу — предупреждаем, но бронировать можно.
        same_day_alert = same_day_booking_warning(
            None,
            event_date,
            exclude_time=event_time,
            for_alert=True,
            vk_id=vk_id,
        )
        if same_day_alert:
            await self.client.send_message(peer_id, same_day_alert)

        session = self.booking_sessions[vk_id]
        if not await self._maybe_ask_pdn_consent(peer_id, vk_id, session):
            return
        await self._ask_name(peer_id, vk_id, session)

    async def _maybe_ask_pdn_consent(
        self, peer_id: int, vk_id: int, session: dict
    ) -> bool:
        """False = показали экран согласия, цепочку пока не продолжаем."""
        if has_pdn_consent(vk_id=vk_id):
            return True
        session["step"] = "waiting_pdn_consent"
        await self._send_text(
            peer_id,
            CONSENT_TEXT,
            keyboard=vk_booking.pdn_consent_keyboard(),
            replace_nav=False,
        )
        return False

    async def _ask_name(self, peer_id: int, vk_id: int, session: dict) -> None:
        """Как в TG: предложить имя из профиля VK или попросить ввести."""
        session["step"] = vk_booking.STEP_NAME
        try:
            name = (await self.client.get_user_display_name(vk_id) or "").strip()
        except Exception:
            logger.exception("Failed to load VK display name vk_id=%s", vk_id)
            name = ""
        if name:
            session["name"] = name
            await self._send_text(
                peer_id,
                vk_booking.name_confirm_text(name),
                keyboard=vk_booking.name_confirm_keyboard(name),
                replace_nav=False,
            )
            return
        session["name"] = ""
        await self._send_text(peer_id, vk_booking.NAME_ASK_TEXT, replace_nav=False)

    async def _ask_phone(self, peer_id: int, vk_id: int, session: dict) -> None:
        saved = vk_booking.saved_phone_for(vk_id)
        if saved:
            session["phone"] = saved
            session["step"] = vk_booking.STEP_PHONE
            await self.client.send_message(
                peer_id,
                f"Ваш номер телефона: {saved}\nИспользовать его?",
                keyboard=vk_booking.phone_saved_keyboard(saved),
            )
            return
        session["step"] = vk_booking.STEP_PHONE
        await self.client.send_message(
            peer_id,
            vk_booking.PHONE_ASK_TEXT,
        )

    async def _ask_guests(self, peer_id: int, session: dict) -> None:
        session["step"] = vk_booking.STEP_GUESTS
        name = session.get("name") or ""
        await self.client.send_message(
            peer_id,
            f"{name}, напишите цифрой или выберите кнопкой, на какое количество человек бронируете?\n\n"
            "<b>Внимание:</b> бронь на один билет максимум <b>4 человека</b>.",
            keyboard=vk_booking.guests_keyboard(),
        )

    async def _finish_booking(self, peer_id: int, vk_id: int, session: dict, guests: int) -> None:
        try:
            await vk_booking.complete_booking(
                client=self.client,
                peer_id=peer_id,
                vk_id=vk_id,
                session=session,
                guests=guests,
                manager_link=self.settings.manager_link,
                community_link=self.settings.community_link,
            )
        except RuntimeError as exc:
            msg = str(exc)
            if msg == "no_seats":
                await self.client.send_message(
                    peer_id,
                    "К сожалению, на это мероприятие места закончились. Выбери другую дату.",
                    keyboard=self._main_menu_kb(peer_id),
                )
                vk_booking.clear_session(self.booking_sessions, vk_id)
                return
            if msg == "already_booked":
                existing = get_booking(
                    None,
                    session.get("event_date"),
                    session.get("event_time"),
                    vk_id=vk_id,
                )
                if existing:
                    await self.client.send_message(
                        peer_id,
                        (
                            "⚠️ <b>ВНИМАНИЕ</b>, мы уже внесли Вас в списки гостей.\n"
                            "Вы не можете забронировать повторный билет на данное мероприятие"
                        ),
                        keyboard=vk_booking.already_booked_keyboard(int(existing[0])),
                    )
                else:
                    await self.client.send_message(
                        peer_id,
                        "Вы уже забронировали это мероприятие.",
                        keyboard=self._main_menu_kb(peer_id),
                    )
                vk_booking.clear_session(self.booking_sessions, vk_id)
                return
            if msg.startswith("only:"):
                available = msg.split(":", 1)[1]
                await self.client.send_message(
                    peer_id,
                    f"К сожалению, доступно только {available} мест. Укажите меньшее количество гостей.",
                    keyboard=vk_booking.guests_keyboard(),
                )
                return
            raise
        except Exception:
            logger.exception("VK booking create failed vk_id=%s", vk_id)
            await self.client.send_message(
                peer_id,
                "Не удалось создать бронь. Попробуй ещё раз чуть позже.",
                keyboard=self._main_menu_kb(peer_id),
            )
        vk_booking.clear_session(self.booking_sessions, vk_id)

    async def _strip_inline_keyboard(
        self,
        peer_id: int,
        message_ref: int | None = None,
        *,
        conversation_message_id: int | None = None,
    ) -> bool:
        """Убрать inline-кнопки: по сохранённому id и/или по cmid клика."""
        cmid = conversation_message_id
        if cmid is None:
            cmid = self._callback_cmid(peer_id)
        try:
            return await vk_booking.clear_inline_keyboard(
                self.client,
                peer_id,
                message_ref,
                conversation_message_id=cmid,
            )
        except Exception:
            logger.exception("Failed to strip VK inline keyboard peer_id=%s", peer_id)
            return False

    async def _issue_ticket(self, peer_id: int, booking_id: int) -> None:
        if booking_id in self._ticket_in_progress:
            await self.client.send_message(peer_id, "Билет уже формируется.")
            return
        self._ticket_in_progress.add(booking_id)
        cmid = self._callback_cmid(peer_id)
        try:
            await vk_booking.issue_ticket(
                client=self.client,
                peer_id=peer_id,
                booking_id=booking_id,
                manager_link=self.settings.manager_link,
                community_link=self.settings.community_link,
                conversation_message_id=cmid,
            )
            try:
                from bot.db.crud import get_active_booking_by_id

                row = get_active_booking_by_id(int(booking_id))
                keep_ids = []
                for idx in (15, 16):
                    if row and len(row) > idx and row[idx]:
                        keep_ids.append(int(row[idx]))
                self._remember_keep_ids(int(peer_id), *keep_ids)
                for mid in keep_ids:
                    item = await self.client.get_message_by_id(int(mid))
                    if not item:
                        continue
                    self._remember_keep_ids(
                        int(peer_id),
                        item.get("id"),
                        item.get("conversation_message_id"),
                    )
            except Exception:
                logger.exception(
                    "Failed to remember VK ticket message ids booking_id=%s",
                    booking_id,
                )
            # Успех — отменяем отложенные ретраи, если были.
            task = self._ticket_retry_tasks.pop(int(booking_id), None)
            if task and not task.done():
                task.cancel()
        except Exception as exc:
            logger.exception("VK ticket issue failed booking_id=%s", booking_id)
            if self._vk_ticket_already_delivered(int(booking_id)):
                logger.info(
                    "VK ticket already in chat after issue error booking_id=%s, skip fail notice",
                    booking_id,
                )
                task = self._ticket_retry_tasks.pop(int(booking_id), None)
                if task and not task.done():
                    task.cancel()
                return
            try:
                from bot.utils.tech_alerts import alert_ticket_failure

                alert_ticket_failure(
                    channel="vk",
                    booking_id=int(booking_id),
                    user_id=int(peer_id),
                    error=f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                pass
            scheduled = self._schedule_ticket_retry(peer_id, booking_id)
            # Не пугаем гостя: билет часто уже в чате или придёт с автоповтора.
            # Сообщение только если повторять уже нечего.
            if not scheduled:
                await self.client.send_message(
                    peer_id,
                    "Не удалось отправить билет картинкой. Напишите менеджеру — поможем вручную.",
                    keyboard=self._main_menu_kb(peer_id),
                )
        finally:
            self._ticket_in_progress.discard(booking_id)

    @staticmethod
    def _vk_ticket_already_delivered(booking_id: int) -> bool:
        """True, если билет уже записан или бронь подтверждена — гость его видел."""
        try:
            from bot.db.crud import get_active_booking_by_id

            row = get_active_booking_by_id(int(booking_id))
        except Exception:
            logger.exception(
                "VK ticket delivered check failed booking_id=%s", booking_id
            )
            return False
        if not row:
            return False
        status = row[10] if len(row) > 10 else ""
        ticket_mid = row[15] if len(row) > 15 else None
        return bool(ticket_mid) or status == "confirmed"

    def _schedule_ticket_retry(self, peer_id: int, booking_id: int) -> bool:
        """Фоновые повторы выдачи билета после сбоя upload (empty photo и т.п.)."""
        bid = int(booking_id)
        existing = self._ticket_retry_tasks.get(bid)
        if existing and not existing.done():
            return True

        delays = (20, 60, 180)

        async def _runner() -> None:
            try:
                for attempt, delay in enumerate(delays, start=1):
                    await asyncio.sleep(delay)
                    # Уже подтвердили с билетом — не дублируем.
                    try:
                        from bot.db.crud import get_active_booking_by_id

                        row = get_active_booking_by_id(bid)
                        if not row:
                            return
                        ticket_mid = row[15] if len(row) > 15 else None
                        if ticket_mid:
                            return
                    except Exception:
                        logger.exception(
                            "VK ticket retry status check failed booking_id=%s", bid
                        )
                    if bid in self._ticket_in_progress:
                        continue
                    self._ticket_in_progress.add(bid)
                    try:
                        logger.info(
                            "VK ticket auto-retry attempt=%s booking_id=%s peer_id=%s",
                            attempt,
                            bid,
                            peer_id,
                        )
                        await vk_booking.issue_ticket(
                            client=self.client,
                            peer_id=int(peer_id),
                            booking_id=bid,
                            manager_link=self.settings.manager_link,
                            community_link=self.settings.community_link,
                        )
                        logger.info(
                            "VK ticket auto-retry succeeded booking_id=%s attempt=%s",
                            bid,
                            attempt,
                        )
                        return
                    except Exception as exc:
                        logger.warning(
                            "VK ticket auto-retry failed booking_id=%s attempt=%s: %s",
                            bid,
                            attempt,
                            exc,
                        )
                        if attempt == len(delays):
                            try:
                                from bot.utils.tech_alerts import alert_ticket_failure

                                alert_ticket_failure(
                                    channel="vk_retry",
                                    booking_id=bid,
                                    user_id=int(peer_id),
                                    error=f"all retries failed: {type(exc).__name__}: {exc}",
                                )
                            except Exception:
                                pass
                            try:
                                await self.client.send_message(
                                    int(peer_id),
                                    "Автоповтор не помог отправить билет картинкой. "
                                    "Напишите менеджеру — выдадим вручную.",
                                    keyboard=self._main_menu_kb(int(peer_id)),
                                )
                            except Exception:
                                logger.exception(
                                    "VK ticket retry final notice failed booking_id=%s",
                                    bid,
                                )
                    finally:
                        self._ticket_in_progress.discard(bid)
            finally:
                self._ticket_retry_tasks.pop(bid, None)

        self._ticket_retry_tasks[bid] = asyncio.create_task(
            _runner(), name=f"vk-ticket-retry-{bid}"
        )
        return True

    async def _send_my_bookings(
        self,
        peer_id: int,
        vk_id: int,
        *,
        page: int = 0,
        edit: bool = False,
    ) -> None:
        vk_booking.clear_session(self.booking_sessions, vk_id)
        vk_mb.clear_manage_session(self.manage_sessions, vk_id)
        # Не путаем с BEST-каруселью: у каждой свой message_id для edit.
        self.peer_carousel_message_ids.pop(int(peer_id), None)
        rows = vk_mb.list_rows(vk_id)
        if not rows:
            self.peer_my_bookings_message_ids.pop(int(peer_id), None)
            await self._send_text(
                peer_id,
                vk_mb.empty_bookings_text(),
                keyboard=self._main_menu_kb(vk_id),
            )
            return
        page = page % len(rows)
        text = vk_mb.booking_card_text(rows[page], page=page, total=len(rows))
        keyboard = vk_mb.bookings_keyboard(rows[page], page=page, total=len(rows))
        peer = int(peer_id)
        existing_id = self.peer_my_bookings_message_ids.get(peer)

        if edit and await self._edit_card(
            peer_id,
            text,
            stored_message_id=existing_id,
            keyboard=keyboard,
        ):
            if existing_id:
                self.peer_my_bookings_message_ids[peer] = int(existing_id)
            return
        if edit and (existing_id or self._callback_cmid(peer_id)):
            logger.warning(
                "My bookings carousel edit failed peer_id=%s msg_id=%s cmid=%s, falling back to send",
                peer_id,
                existing_id,
                self._callback_cmid(peer_id),
            )

        mid = await self._send_text(peer_id, text, keyboard=keyboard)
        if mid:
            self.peer_my_bookings_message_ids[peer] = int(mid)

    async def _send_my_booking_ticket(self, peer_id: int, vk_id: int, page: int) -> None:
        rows = vk_mb.list_rows(vk_id)
        if not rows:
            await self._send_text(
                peer_id,
                vk_mb.empty_bookings_text(),
                keyboard=self._main_menu_kb(vk_id),
            )
            return
        page = page % len(rows)
        row = rows[page]
        if row[1] == "certificate":
            from bot.services.cert_texts import NO_TICKET_TEXT

            await self.client.send_message(peer_id, NO_TICKET_TEXT)
            return
        if row[2] != "confirmed":
            await self.client.send_message(peer_id, "Билет ещё не подтверждён.")
            return
        attachment = await self.client.upload_message_photo(
            peer_id,
            vk_mb.ticket_bytes(row),
            filename=f"ticket_{row[0]}.jpg",
        )
        # Не через _send_text: при ошибке вложения он шлёт текст без фото.
        msg_id = await self.client.send_message(
            peer_id,
            vk_mb.ticket_caption(row),
            keyboard=vk_mb.ticket_view_keyboard(page),
            attachment=attachment,
        )
        await self.client.require_sent_photo(msg_id, peer_id=peer_id)
        self._remember_keep_ids(peer_id, msg_id)

    async def _mb_actionable(self, peer_id: int, vk_id: int, booking_id: int):
        booking, err = vk_mb.actionable_booking(booking_id, vk_id)
        if err == "past":
            await self._strip_inline_keyboard(peer_id)
            kb = VKKeyboardBuilder(inline=True)
            kb.button("📅 Посмотреть актуальные даты", _payload("check_date_page"))
            kb.button("В главное меню", _payload("main_menu"))
            kb.adjust(1)
            await self._send_text(
                peer_id,
                "К сожалению, это мероприятие уже прошло. Посмотри актуальное расписание 👇",
                keyboard=kb.as_json(),
            )
            return None
        if err or not booking:
            await self._strip_inline_keyboard(peer_id)
            await self.client.send_message(peer_id, err or "Эта бронь уже отменена или не найдена.")
            return None
        return booking

    async def _handle_my_bookings_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        text: str,
        cmd: str | None,
        payload: dict[str, Any],
    ) -> bool:
        manage = self.manage_sessions.get(vk_id)

        if cmd == "my_bookings":
            self._track(vk_id, EVENT_CMD_MY_BOOKINGS)
            await self._send_my_bookings(
                peer_id,
                vk_id,
                page=int(payload.get("page") or 0),
                edit=False,
            )
            return True
        if cmd == "mb_noop":
            return True
        if cmd == "mb_page":
            await self._send_my_bookings(
                peer_id,
                vk_id,
                page=int(payload.get("page") or 0),
                edit=True,
            )
            return True
        if cmd == "mb_ticket":
            await self._send_my_booking_ticket(peer_id, vk_id, int(payload.get("page") or 0))
            return True

        if cmd == "mb_cancel_confirm":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            # Карточка брони / билет + текущий клик — убрать кнопки сразу.
            confirm_mid = booking[16] if len(booking) > 16 else None
            ticket_mid = booking[15] if len(booking) > 15 else None
            click_cmid = self._callback_cmid(peer_id)
            stripped = await self._strip_inline_keyboard(peer_id, confirm_mid)
            if ticket_mid and ticket_mid != confirm_mid:
                await self._strip_inline_keyboard(peer_id, ticket_mid)
            if not stripped and click_cmid:
                logger.warning(
                    "VK cancel strip missed peer_id=%s booking_id=%s confirm_mid=%s cmid=%s",
                    peer_id,
                    booking_id,
                    confirm_mid,
                    click_cmid,
                )
            date_label = f"{format_date(booking[5])} {booking[6]}"
            await self._send_text(
                peer_id,
                f"Для подтверждения отмены брони на <b>{date_label}</b> нажмите кнопку ниже",
                keyboard=vk_mb.confirm_keyboard("mb_cancel_do", booking_id),
                replace_nav=False,
            )
            return True
        if cmd == "mb_cancel_do":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            confirm_mid = booking[16] if len(booking) > 16 else None
            ticket_mid = booking[15] if len(booking) > 15 else None
            if ticket_mid:
                await vk_mb.delete_ticket_message(self.client, peer_id, booking_id)
                self._forget_keep_ids(peer_id, ticket_mid)
            from bot.db.crud import get_booking_format, clear_raffle_after_user_cancel

            booking_format = (get_booking_format(booking_id) or "").strip().lower()
            if booking_format == "certificate":
                from bot.vk.certificate import cancel_booking_message

                await cancel_booking_message(self.client, peer_id, vk_id, booking_id)
                return True
            was_raffle = booking_format == "rozygrysh"
            update_booking_status(booking_id, "cancelled")
            if was_raffle:
                try:
                    clear_raffle_after_user_cancel(vk_id=vk_id)
                except Exception:
                    logger.exception("Failed to clear raffle entitlement after cancel vk_id=%s", vk_id)
            vk_mb.clear_manage_session(self.manage_sessions, vk_id)
            # Снимаем и диалог подтверждения (cmid клика), и карточку брони/билета.
            await self._strip_inline_keyboard(peer_id, confirm_mid)
            if ticket_mid and ticket_mid != confirm_mid:
                await self._strip_inline_keyboard(peer_id, ticket_mid)
            cancel_text = vk_mb.cancel_done_text(
                community_link=self.settings.community_link,
                manager_link=self.settings.manager_link,
            )
            if was_raffle:
                cancel_text += (
                    "\n\nЧтобы снова участвовать в розыгрыше — отправьте скрин заново."
                )
            await self._send_text(
                peer_id,
                cancel_text,
                keyboard=vk_mb.after_cancel_keyboard(self.settings.community_link),
            )
            return True

        if cmd == "mb_change_date_confirm":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

            if not allow_change_date(booking_id=booking_id):
                await self._send_text(peer_id, ELKA_REHEARSAL_NO_CHANGE_DATE)
                return True
            confirm_mid = booking[16] if len(booking) > 16 else None
            ticket_mid = booking[15] if len(booking) > 15 else None
            await self._strip_inline_keyboard(peer_id, confirm_mid)
            if ticket_mid and ticket_mid != confirm_mid:
                await self._strip_inline_keyboard(peer_id, ticket_mid)
            date_label = f"{format_date(booking[5])} {booking[6]}"
            await self._send_text(
                peer_id,
                f"Для подтверждения изменения даты брони на <b>{date_label}</b> нажмите кнопку ниже",
                keyboard=vk_mb.confirm_keyboard("mb_change_date_do", booking_id),
                replace_nav=False,
            )
            return True
        if cmd == "mb_change_date_do":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

            if not allow_change_date(booking_id=booking_id):
                await self._send_text(peer_id, ELKA_REHEARSAL_NO_CHANGE_DATE)
                return True
            confirm_mid = booking[16] if len(booking) > 16 else None
            ticket_mid = booking[15] if len(booking) > 15 else None
            if ticket_mid:
                await vk_mb.delete_ticket_message(self.client, peer_id, booking_id)
                self._forget_keep_ids(peer_id, ticket_mid)
            from bot.db.crud import get_booking_format

            if (get_booking_format(booking_id) or "").strip().lower() == "certificate":
                await self._send_text(
                    peer_id,
                    "Дату сертификата меняем кнопкой «Перенести дату».",
                )
                return True
            update_booking_status(booking_id, "cancelled")
            await self._strip_inline_keyboard(peer_id, confirm_mid)
            if ticket_mid and ticket_mid != confirm_mid:
                await self._strip_inline_keyboard(peer_id, ticket_mid)
            vk_mb.clear_manage_session(self.manage_sessions, vk_id)
            from bot.db.crud import get_booking_format as _gbf

            fmt = (_gbf(booking_id) or "").strip().lower()
            if fmt == "residents":
                self._track(vk_id, EVENT_BRANCH_RESIDENTS, props={"via": "change_date"})
                await self._send_residents_dates(
                    peer_id, 0, entry=False, vk_id=vk_id, from_deep_link=False
                )
            else:
                self.peer_context[peer_id] = "check"
                self._track(vk_id, EVENT_BRANCH_PROVERKA, props={"via": "change_date"})
                await self._send_text(
                    peer_id,
                    "Бронь отменена. Выбери новую дату 👇",
                    keyboard=event_search_keyboard(
                        "check_date_page",
                        "check_venues",
                        dates_label="📅 Выбрать по дате",
                        venues_label="📍 Выбор по площадке",
                    ),
                )
            return True

        if cmd == "mb_change_guests_confirm":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            from bot.db.crud import get_booking_format

            guests_fmt = (get_booking_format(booking_id) or "").strip().lower()
            if guests_fmt == "rozygrysh":
                await self._send_text(
                    peer_id,
                    "В розыгрыше бронь только на 1 гостя — изменить количество нельзя.",
                    replace_nav=False,
                )
                return True
            if guests_fmt == "certificate":
                await self._send_text(
                    peer_id,
                    "По сертификату всегда двое гостей — изменить количество нельзя.",
                    replace_nav=False,
                )
                return True
            await self._strip_inline_keyboard(peer_id)
            date_label = f"{format_date(booking[5])} {booking[6]}"
            await self._send_text(
                peer_id,
                (
                    f"Для подтверждения изменения количества гостей на бронь <b>{date_label}</b> "
                    "нажмите кнопку ниже 👇"
                ),
                keyboard=vk_mb.confirm_keyboard("mb_change_guests_do", booking_id),
                replace_nav=False,
            )
            return True
        if cmd == "mb_change_guests_do":
            booking_id = int(payload.get("booking_id") or 0)
            booking = await self._mb_actionable(peer_id, vk_id, booking_id)
            if not booking:
                return True
            from bot.db.crud import get_booking_format

            guests_fmt = (get_booking_format(booking_id) or "").strip().lower()
            if guests_fmt == "rozygrysh":
                await self._send_text(
                    peer_id,
                    "В розыгрыше бронь только на 1 гостя — изменить количество нельзя.",
                    replace_nav=False,
                )
                return True
            if guests_fmt == "certificate":
                await self._send_text(
                    peer_id,
                    "По сертификату всегда двое гостей — изменить количество нельзя.",
                    replace_nav=False,
                )
                return True
            vk_booking.clear_session(self.booking_sessions, vk_id)
            self.manage_sessions[vk_id] = {
                "step": vk_mb.STEP_NEW_GUESTS,
                "booking_id": booking_id,
            }
            await self._send_text(
                peer_id,
                (
                    f"{booking[3]}, напишите пожалуйста цифрой, на какое количество человек бронируете?\n\n"
                    f"<b>Внимание, бронь на один билет максимум 4 человека</b>"
                ),
                keyboard=vk_mb.guests_pick_keyboard(booking_id),
            )
            return True
        if cmd == "mb_change_guests_set":
            booking_id = int(payload.get("booking_id") or 0)
            guests = int(payload.get("guests") or 0)
            if not await self._mb_actionable(peer_id, vk_id, booking_id):
                return True
            ok, msg = await vk_mb.apply_new_guests(booking_id=booking_id, guests=guests)
            if not ok:
                await self.client.send_message(
                    peer_id,
                    msg,
                    keyboard=vk_mb.guests_pick_keyboard(booking_id),
                )
                return True
            vk_mb.clear_manage_session(self.manage_sessions, vk_id)
            await self._after_guests_changed(peer_id, vk_id, booking_id, msg)
            return True

        if manage and manage.get("step") == vk_mb.STEP_NEW_GUESTS and text:
            booking_id = int(manage.get("booking_id") or 0)
            if not text.isdigit():
                await self.client.send_message(
                    peer_id,
                    "Пожалуйста, напишите цифрой количество гостей (от 1 до 4) или нажмите кнопку.",
                    keyboard=vk_mb.guests_pick_keyboard(booking_id),
                )
                return True
            guests = int(text)
            if not await self._mb_actionable(peer_id, vk_id, booking_id):
                vk_mb.clear_manage_session(self.manage_sessions, vk_id)
                return True
            ok, msg = await vk_mb.apply_new_guests(booking_id=booking_id, guests=guests)
            if not ok:
                await self.client.send_message(
                    peer_id,
                    msg,
                    keyboard=vk_mb.guests_pick_keyboard(booking_id),
                )
                return True
            vk_mb.clear_manage_session(self.manage_sessions, vk_id)
            await self._after_guests_changed(peer_id, vk_id, booking_id, msg)
            return True

        return False

    async def _after_guests_changed(
        self,
        peer_id: int,
        vk_id: int,
        booking_id: int,
        msg: str,
    ) -> None:
        from bot.db.analytics import EVENT_BOOKING_GUESTS_CHANGED
        from bot.db.crud import get_active_booking_by_id
        from bot.utils.booking_texts import ticket_window_open

        booking = get_active_booking_by_id(booking_id)
        self._track(
            vk_id,
            EVENT_BOOKING_GUESTS_CHANGED,
            booking_id=booking_id,
            props={"guests": booking[9] if booking else None},
        )
        status = (booking[10] if booking else "") or ""
        event_date = booking[5] if booking else ""
        has_ticket = status == "confirmed"
        offer_ticket = bool(event_date) and ticket_window_open(event_date) and not has_ticket
        await self._send_text(
            peer_id,
            msg,
            keyboard=vk_mb.change_guests_done_keyboard(booking_id, offer_ticket=offer_ticket),
        )
        if has_ticket:
            await self._issue_ticket(peer_id, booking_id)

    async def _handle_booking_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        text: str,
        cmd: str | None,
        payload: dict[str, Any],
    ) -> bool:
        session = self.booking_sessions.get(vk_id)
        if cmd == "booking_cancel":
            vk_booking.clear_session(self.booking_sessions, vk_id)
            await self.send_menu(peer_id, vk_id=vk_id)
            return True
        if cmd == "booking_get_ticket":
            await self._issue_ticket(peer_id, int(payload.get("booking_id") or 0))
            return True
        if cmd == "pdn_consent_done":
            return True
        if cmd == VK_CMD_CONSENT:
            if not session:
                await self._send_text(
                    peer_id,
                    "Сессия бронирования сброшена. Выбери дату ещё раз 😊",
                    replace_nav=False,
                )
                return True
            set_pdn_consent(vk_id=vk_id, source=VK_CHANNEL)
            await self._send_text(
                peer_id,
                CONSENT_TEXT,
                keyboard=vk_booking.pdn_consent_accepted_keyboard(),
                replace_nav=True,
            )
            await self._ask_name(peer_id, vk_id, session)
            return True
        if cmd in {"booking_name_ok", "booking_name_change"}:
            if not session:
                await self._send_text(
                    peer_id,
                    "Сессия бронирования сброшена. Выбери дату ещё раз 😊",
                    replace_nav=False,
                )
                return True
            if cmd == "booking_name_change":
                session["name"] = ""
                session["step"] = vk_booking.STEP_NAME
                await self._send_text(peer_id, vk_booking.NAME_ASK_TEXT, replace_nav=False)
                return True
            name = (payload.get("name") or session.get("name") or "").strip()
            if not name:
                session["step"] = vk_booking.STEP_NAME
                await self._send_text(peer_id, vk_booking.NAME_ASK_TEXT, replace_nav=False)
                return True
            session["name"] = name
            try:
                await self._ask_phone(peer_id, vk_id, session)
            except Exception:
                logger.exception("ask_phone failed after name_ok vk_id=%s", vk_id)
                await self._send_text(
                    peer_id,
                    vk_booking.PHONE_ASK_TEXT,
                    replace_nav=False,
                )
                session["step"] = vk_booking.STEP_PHONE
            return True
        if await self._handle_my_bookings_flow(
            peer_id,
            vk_id,
            text=text,
            cmd=cmd,
            payload=payload,
        ):
            # «Мои брони» не должны оставлять зависший ввод имени/телефона.
            if session and session.get("step") in {
                vk_booking.STEP_NAME,
                vk_booking.STEP_PHONE,
                vk_booking.STEP_GUESTS,
                "waiting_pdn_consent",
            }:
                vk_booking.clear_session(self.booking_sessions, vk_id)
            return True
        if cmd == "check_booking_start":
            await self._start_check_booking(peer_id, vk_id, payload.get("event_id"))
            return True
        if not session:
            return False

        # Любая кнопка вне формы брони — выход из ввода имени/телефона.
        if cmd and cmd not in vk_booking.FORM_CMDS and cmd != VK_CMD_CONSENT:
            vk_booking.clear_session(self.booking_sessions, vk_id)
            return False

        if cmd == "booking_phone_use":
            phone = normalize_phone(session.get("phone"))
            if not phone:
                await self.client.send_message(
                    peer_id,
                    vk_booking.PHONE_INVALID_TEXT,
                )
                session["step"] = vk_booking.STEP_PHONE
                return True
            session["phone"] = phone
            if session.get("guests_fixed") == 1 or session.get("booking_format") == "rozygrysh":
                await self._finish_booking(peer_id, vk_id, session, 1)
            else:
                await self._ask_guests(peer_id, session)
            return True
        if cmd == "booking_phone_change":
            session["phone"] = ""
            session["step"] = vk_booking.STEP_PHONE
            await self.client.send_message(
                peer_id,
                vk_booking.PHONE_ASK_TEXT,
            )
            return True
        if cmd == "booking_guests":
            guests = int(payload.get("guests") or 0)
            if guests < 1 or guests > 4:
                await self.client.send_message(
                    peer_id,
                    "Максимум 4 человека на одну бронь. Выберите число от 1 до 4.",
                    keyboard=vk_booking.guests_keyboard(),
                )
                return True
            await self._finish_booking(peer_id, vk_id, session, guests)
            return True

        step = session.get("step")
        if step == "waiting_pdn_consent":
            if text:
                vk_booking.clear_session(self.booking_sessions, vk_id)
                return False
            await self._send_text(
                peer_id,
                CONSENT_TEXT,
                keyboard=vk_booking.pdn_consent_keyboard(),
                replace_nav=False,
            )
            return True
        if step == vk_booking.STEP_NAME and text:
            session["name"] = text.strip()
            await self._ask_phone(peer_id, vk_id, session)
            return True
        if step == vk_booking.STEP_PHONE and text:
            phone = normalize_phone(text)
            if not phone:
                await self.client.send_message(
                    peer_id,
                    vk_booking.PHONE_INVALID_TEXT,
                )
                return True
            session["phone"] = phone
            if session.get("guests_fixed") == 1 or session.get("booking_format") == "rozygrysh":
                await self._finish_booking(peer_id, vk_id, session, 1)
            else:
                await self._ask_guests(peer_id, session)
            return True
        if step == vk_booking.STEP_GUESTS and text:
            if not text.isdigit():
                await self.client.send_message(
                    peer_id,
                    "Пожалуйста, напишите цифрой количество гостей (от 1 до 4) или нажмите кнопку.",
                    keyboard=vk_booking.guests_keyboard(),
                )
                return True
            guests = int(text)
            if guests < 1 or guests > 4:
                await self.client.send_message(
                    peer_id,
                    "Максимум 4 человека на одну бронь. Напишите цифру от 1 до 4.",
                    keyboard=vk_booking.guests_keyboard(),
                )
                return True
            await self._finish_booking(peer_id, vk_id, session, guests)
            return True

        if step == vk_booking.STEP_NAME:
            await self.client.send_message(
                peer_id,
                vk_booking.NAME_ASK_TEXT,
            )
            return True
        if step == vk_booking.STEP_PHONE:
            await self.client.send_message(
                peer_id,
                vk_booking.PHONE_ASK_TEXT,
            )
            return True
        if step == vk_booking.STEP_GUESTS:
            await self.client.send_message(
                peer_id,
                "Выберите количество гостей кнопкой или цифрой от 1 до 4.",
                keyboard=vk_booking.guests_keyboard(),
            )
            return True
        return False

    def _peer_lock(self, peer_id: int) -> asyncio.Lock:
        peer = int(peer_id)
        lock = self._peer_locks.get(peer)
        if lock is None:
            lock = asyncio.Lock()
            self._peer_locks[peer] = lock
        return lock

    def _prune_seen(self, now: float) -> None:
        ttl = 120.0
        if len(self._seen_event_ids) > 500:
            self._seen_event_ids = {k: v for k, v in self._seen_event_ids.items() if now - v < ttl}
        if len(self._seen_message_ids) > 500:
            self._seen_message_ids = {k: v for k, v in self._seen_message_ids.items() if now - v < ttl}
        if len(self._peer_cmd_cooldown) > 500:
            self._peer_cmd_cooldown = {
                k: v for k, v in self._peer_cmd_cooldown.items() if now - v < ttl
            }

    def _already_handled(self, update: dict[str, Any], message: dict[str, Any]) -> bool:
        now = time.monotonic()
        self._prune_seen(now)
        event_id = str(update.get("event_id") or "").strip()
        if event_id:
            if event_id in self._seen_event_ids:
                return True
            self._seen_event_ids[event_id] = now
        try:
            mid = int(message.get("id") or 0)
        except (TypeError, ValueError):
            mid = 0
        if mid:
            if mid in self._seen_message_ids:
                return True
            self._seen_message_ids[mid] = now
        return False

    def _cmd_on_cooldown(self, peer_id: int, cmd: str | None) -> bool:
        if not cmd:
            return False
        # Листание карусели / броней / дат должно быть мгновенным.
        if cmd in {
            "best_carousel",
            "best_carousel_pos",
            "mb_page",
            "mb_noop",
            "check_date_page",
            "best_date_page",
            "hitloto_date_page",
            "rz_dates_page",
            "booking_name_ok",
            "booking_name_change",
            "booking_phone_use",
            "booking_phone_change",
            "rz_not_alone",
            "ogift_event",
            "ogift_sub_check",
            "ogift_today",
            "og_dates",
            "og_date",
            "og_event",
            "og_draw",
            "og_redraw",
            "og_refresh",
            "og_back_event",
            "og_dates_page",
            "nsta_date",
            "nsta_back",
            "nsta_page",
            "venues_details",
            "venues_card",
        }:
            return False
        now = time.monotonic()
        key = (int(peer_id), str(cmd))
        prev = self._peer_cmd_cooldown.get(key)
        self._peer_cmd_cooldown[key] = now
        return prev is not None and (now - prev) < 1.5

    async def _enrich_message_ref(self, message: dict[str, Any]) -> dict[str, Any]:
        """Long Poll часто без ref — подтянуть через messages.getById."""
        mid = message.get("id")
        if mid is None:
            return message
        full = await self.client.get_message_by_id(int(mid))
        if not full:
            return message
        ref = full.get("ref")
        if not ref:
            logger.info(
                "VK getById id=%s has no ref (keys=%s)",
                mid,
                sorted(str(k) for k in full.keys()),
            )
            return message
        enriched = dict(message)
        enriched["ref"] = ref
        if full.get("ref_source") is not None:
            enriched["ref_source"] = full.get("ref_source")
        logger.info("VK getById enriched id=%s ref=%r", mid, ref)
        return enriched

    async def handle_update(self, update: dict[str, Any]) -> None:
        utype = update.get("type")
        if utype == "message_event":
            await self._handle_message_event(update)
            return
        if utype == "group_join":
            await self._handle_group_join(update)
            return
        if utype == "group_leave":
            await self._handle_group_leave(update)
            return
        if utype != "message_new":
            return
        obj = update.get("object") or {}
        message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        if not isinstance(message, dict):
            return
        try:
            if int(message.get("out") or 0) == 1:
                return
        except (TypeError, ValueError):
            pass
        try:
            from_id = int(message.get("from_id") or 0)
        except (TypeError, ValueError):
            from_id = 0
        if from_id < 0:
            return
        if self._already_handled(update, message):
            logger.info(
                "Skip duplicate VK update event_id=%s msg_id=%s",
                update.get("event_id"),
                message.get("id"),
            )
            return
        peer_id = message.get("peer_id")
        if not peer_id:
            return
        async with self._peer_lock(peer_id):
            await self._dispatch_message(message, int(peer_id))

    async def _handle_message_event(self, update: dict[str, Any]) -> None:
        """Callback-кнопки: без сообщения «➡️» в чате."""
        obj = update.get("object") or {}
        if not isinstance(obj, dict):
            return
        dedupe_key = str(update.get("event_id") or obj.get("event_id") or "").strip()
        if dedupe_key:
            now = time.monotonic()
            self._prune_seen(now)
            if dedupe_key in self._seen_event_ids:
                return
            self._seen_event_ids[dedupe_key] = now

        event_id = str(obj.get("event_id") or "").strip()
        try:
            peer_id = int(obj.get("peer_id") or 0)
            user_id = int(obj.get("user_id") or peer_id)
        except (TypeError, ValueError):
            return
        if not peer_id or not event_id:
            return

        raw_payload = obj.get("payload")
        if isinstance(raw_payload, dict):
            payload = raw_payload
        else:
            payload = _parse_payload(raw_payload if isinstance(raw_payload, str) else None)

        # Канал / менеджер: трек в аналитику и сразу открыть ссылку (без лишнего сообщения).
        link_cmd = str(payload.get("cmd") or "").strip()
        if link_cmd in {"channel", "manager"}:
            await self._ensure_user(user_id)
            if link_cmd == "channel":
                link = (self.settings.community_link or "").strip()
                self._track(user_id, EVENT_CMD_CHANNEL, props={"via": "menu"})
            else:
                link = (self.settings.manager_link or "").strip()
                self._track(user_id, EVENT_CMD_HELP, props={"via": "menu_manager"})
            event_data = None
            if link:
                event_data = {"type": "open_link", "link": link}
            try:
                await self.client.send_message_event_answer(
                    event_id, user_id, peer_id, event_data=event_data
                )
            except Exception:
                logger.exception(
                    "sendMessageEventAnswer open_link failed peer_id=%s cmd=%s",
                    peer_id,
                    link_cmd,
                )
            return

        # Always answer quickly so VK stops the loading animation on the button.
        try:
            await self.client.send_message_event_answer(event_id, user_id, peer_id)
        except Exception:
            logger.exception("sendMessageEventAnswer failed peer_id=%s", peer_id)

        try:
            cmid = int(obj.get("conversation_message_id") or 0) or None
        except (TypeError, ValueError):
            cmid = None
        message = {
            "peer_id": peer_id,
            "from_id": user_id,
            "text": "",
            "payload": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            "id": None,
            "conversation_message_id": cmid,
        }
        async with self._peer_lock(peer_id):
            if cmid:
                self._peer_event_cmid[peer_id] = cmid
            try:
                await self._dispatch_message(message, peer_id)
            finally:
                self._peer_event_cmid.pop(peer_id, None)

    async def _dispatch_message(self, message: dict[str, Any], peer_id: int) -> None:
        vk_id = self._vk_id(message, peer_id)
        await self._ensure_user(vk_id)
        text = (message.get("text") or "").strip()
        payload = _parse_payload(message.get("payload"))
        cmd = payload.get("cmd")
        # Button clicks create a user message — remove it with previous bot nav screens.
        if payload.get("cmd") and message.get("id") is not None:
            self._queue_delete(peer_id, message.get("id"))
        text_key = text.casefold()
        if text_key in {"сброс розыгрыш", "сброс розыгрыша", "/reset_rozygrysh"}:
            await self._reset_raffle_for_test(peer_id, vk_id)
            return
        # ref логируем ниже после разбора; cmd/text — сразу.
        logger.info("VK message peer_id=%s vk_id=%s cmd=%s text=%r", peer_id, vk_id, cmd, text[:80])
        if cmd == "mail_fu":
            import asyncio

            from bot.db.mailing import (
                FOLLOWUP_EXPIRED_TEXT,
                claim_mail_followup_send,
                followup_is_booking_flow,
                followup_is_elka_rehearsal_flow,
                followup_is_raffle_flow,
                followup_is_residents_dates_flow,
                get_campaign_followup,
                parse_mailing_residents_event_id,
            )

            try:
                cid = int(payload.get("cid") or 0)
            except (TypeError, ValueError):
                cid = 0
            follow = (
                await asyncio.to_thread(get_campaign_followup, cid) if cid else None
            )
            if followup_is_residents_dates_flow(follow):
                if not claim_mail_followup_send(user_id=int(vk_id), text=follow or ""):
                    logger.info(
                        "Skip duplicate mailing residents dates peer_id=%s vk_id=%s cid=%s",
                        peer_id,
                        vk_id,
                        cid,
                    )
                    return
                await self._send_residents_dates(
                    peer_id,
                    0,
                    entry=True,
                    vk_id=vk_id,
                    from_mailing=True,
                )
                return
            if followup_is_raffle_flow(follow):
                if not claim_mail_followup_send(user_id=int(vk_id), text=follow or ""):
                    logger.info(
                        "Skip duplicate mailing raffle peer_id=%s vk_id=%s cid=%s",
                        peer_id,
                        vk_id,
                        cid,
                    )
                    return
                await self._send_raffle_start(peer_id, vk_id)
                return
            if followup_is_elka_rehearsal_flow(follow):
                from bot.utils.elka_rehearsal import (
                    ELKA_REHEARSAL_MISSING_TEXT,
                    find_elka_rehearsal_event,
                )

                event = await find_elka_rehearsal_event()
                if not event:
                    await self._send_text(
                        peer_id,
                        ELKA_REHEARSAL_MISSING_TEXT,
                        keyboard=self._main_menu_kb(peer_id),
                    )
                    return
                await self._start_check_booking(peer_id, vk_id, event["id"])
                return
            residents_event_id = parse_mailing_residents_event_id(follow)
            if residents_event_id:
                if not claim_mail_followup_send(user_id=int(vk_id), text=follow or ""):
                    logger.info(
                        "Skip duplicate mailing residents booking peer_id=%s vk_id=%s cid=%s",
                        peer_id,
                        vk_id,
                        cid,
                    )
                    return
                await self._start_check_booking(peer_id, vk_id, residents_event_id)
                return
            if followup_is_booking_flow(follow):
                follow = FOLLOWUP_EXPIRED_TEXT
            if follow:
                if not claim_mail_followup_send(user_id=int(vk_id), text=follow):
                    logger.info(
                        "Skip duplicate mailing followup peer_id=%s vk_id=%s cid=%s",
                        peer_id,
                        vk_id,
                        cid,
                    )
                    return
                await self._send_text(peer_id, follow, replace_nav=False)
            else:
                unavailable = "Сообщение недоступно."
                if not claim_mail_followup_send(user_id=int(vk_id), text=unavailable):
                    return
                await self.client.send_message(peer_id, unavailable)
            return
        if not cmd:
            context = self.peer_context.get(peer_id)
            text_commands = {
                "забронировать места": "book",
                "купить билет": "buy_ticket",
                "наши форматы шоу": "formats",
                "форматы шоу": "formats",
                "наши площадки": "venues",
                "площадки": "venues",
                "правила посещения шоу": "rules",
                "правила посещения": "rules",
                "правила бронирования": "booking_rules",
                "standup best": "best",
                "хитлото": "hitloto",
                "елка": "elka",
                "ёлка": "elka",
                "елка для взрослых": "elka",
                "ёлка для взрослых": "elka",
                "standup проверка материала": "check",
                "📅 даты best": "best_date_page",
                "даты best": "best_date_page",
                "📍 площадки best": "best_venues",
                "площадки best": "best_venues",
                "📅 даты проверки": "check_date_page",
                "даты проверки": "check_date_page",
                "📍 площадки проверки": "check_venues",
                "площадки проверки": "check_venues",
                "в главное меню": "main_menu",
                "⬅️ в главное меню": "main_menu",
                "вернуться в меню": "main_menu",
                "вернуться в меню ↩️": "main_menu",
                "вернуться в меню 🔄": "main_menu",
                "меню": "main_menu",
                "мои брони": "my_bookings",
                "розыгрыш": "raffle",
                "участвовать в розыгрыше": "raffle",
                "chek_list": "chek_list",
                "check_list": "chek_list",
                "чек лист": "chek_list",
                "чек-лист": "chek_list",
                "new_stata_all": "new_stata_all",
                # Старые текстовые кнопки Salebot → наши сценарии
                "отменить бронь": "my_bookings",
                "изменить дату": "my_bookings",
                "изменить количество гостей": "my_bookings",
                "получить билет": "my_bookings",
                "🎟 получить билет": "my_bookings",
                "посмотреть анонсы": "channel",
            }
            cmd = text_commands.get(text_key)
            # Слово «подарок»: подарок на шоу только с 19:00 до 22:00.
            # В другое время подарок на шоу — только ссылка offline_gift.
            if not cmd and text_key == "подарок" and in_evening_offline_gift_window():
                cmd = "offline_gift"
            if not cmd and text_key in {
                "📅 выбрать по дате",
                "выбрать по дате",
                "📅 выбор по дате",
                "выбор по дате",
                "выбор по датам",
                "выбрать по датам",
            }:
                cmd = f"{context}_date_page" if context in {"best", "check", "hitloto", "elka", "residents"} else "check_date_page"
            if not cmd and text_key in {
                "📍 выбор по площадке",
                "выбор по площадке",
                "📍 выбор по локации",
                "выбор по локации",
            }:
                cmd = f"{context}_venues" if context in {"best", "check"} else "check_venues"

        # Deep link резидентов: не путать с «Назад» на выбор форматов (cmd=book).
        if payload.get("rdl"):
            self.peer_residents_from_deeplink[int(peer_id)] = True
        if payload.get("rml"):
            self.peer_residents_from_mailing[int(peer_id)] = True
        if cmd in {"residents_home"} or (cmd == "book" and payload.get("rdl")):
            cmd = "main_menu"
        elif cmd == "book":
            cmid = self._callback_cmid(peer_id)
            if not cmid:
                try:
                    cmid = int(message.get("conversation_message_id") or 0) or None
                except (TypeError, ValueError):
                    cmid = None
            if await self._book_click_is_fake_main_menu(peer_id, vk_id, cmid):
                cmd = "main_menu"

        if self._cmd_on_cooldown(peer_id, cmd):
            logger.info("Skip VK cmd cooldown peer_id=%s cmd=%s", peer_id, cmd)
            return

        from bot.vk import card_gift as vk_card_gift

        if await vk_card_gift.handle_command(
            self.client,
            peer_id,
            vk_id,
            cmd,
            community_link=self.settings.community_link,
        ):
            return

        if not cmd:
            if await vk_card_gift.handle_photo(self.client, peer_id, vk_id, message):
                return

        from bot.vk.certificate import handle_incoming

        if await handle_incoming(
            self.client,
            peer_id,
            vk_id,
            message=message,
            text=text,
            cmd=str(cmd) if cmd else None,
            payload=payload if isinstance(payload, dict) else {},
        ):
            return

        if await self._handle_booking_flow(
            peer_id,
            vk_id,
            text=text,
            cmd=cmd,
            payload=payload,
        ):
            return

        if await self._handle_check_list_flow(
            peer_id,
            vk_id,
            cmd=cmd,
            payload=payload,
        ):
            return

        if await self._handle_manager_stata_all_flow(
            peer_id,
            vk_id,
            cmd=cmd,
            payload=payload,
            text=text,
        ):
            return

        if await self._handle_offline_gift_flow(
            peer_id,
            vk_id,
            cmd=cmd,
            payload=payload,
        ):
            return

        if not cmd:
            kind = self._resolve_raffle_screenshot_kind(vk_id)
            if kind:
                await self._handle_raffle_screenshot(peer_id, vk_id, message)
                return
            # VK часто шлёт альбом отдельными message_new — после первого скрина
            # остальные в окне 8с просто игнорируем (уже ответили / на модерации).
            if vk_raffle.count_image_attachments(message) > 0:
                last_burst = self._raffle_photo_burst.get(int(vk_id)) or 0.0
                if time.monotonic() - last_burst < 8.0:
                    return

        # Deep link (write-/vk.me?ref=...):
        # - кнопка Start: payload command=start + ref;
        # - или текст «начать»/start при том же ref (у кого уже был диалог,
        #   синей «Начать» часто нет — человек пишет слово).
        # Нельзя брать голый message.ref на любой текст: VK «липко» таскает ref
        # дальше (фото/кнопки). Кнопки с cmd (бронь и т.п.) сюда не попадают.
        payload_command = str(payload.get("command") or "").strip().casefold()
        is_start_entry = payload_command == "start" or text_key in {
            "/start",
            "start",
            "начать",
            "старт",
        }
        # Long Poll часто не кладёт ref в event — добираем через messages.getById.
        if is_start_entry and not cmd and not (message.get("ref") or payload.get("ref")):
            message = await self._enrich_message_ref(message)
        raw_ref = str(message.get("ref") or payload.get("ref") or "").strip()
        ref = raw_ref.casefold()
        ref_source = str(message.get("ref_source") or payload.get("ref_source") or "").strip()
        source = _source_from_ref(raw_ref)
        if is_start_entry and not cmd:
            from bot.vk.certificate import begin_from_ref, is_certificate_ref

            if is_certificate_ref(raw_ref, ref_source):
                await begin_from_ref(self.client, peer_id, vk_id, raw_ref, ref_source)
                return
        if is_start_entry:
            logger.info(
                (
                    "VK start_entry peer_id=%s vk_id=%s ref=%r ref_source=%r "
                    "payload_command=%r cmd=%s msg_id=%s payload_keys=%s cid=%r source=%r"
                ),
                peer_id,
                vk_id,
                raw_ref,
                ref_source,
                payload_command,
                cmd,
                message.get("id"),
                sorted(str(k) for k in payload.keys()),
                _metrika_cid_from_ref(raw_ref) or "",
                source,
            )
        is_start_menu_deeplink = _is_start_menu_ref(ref) and is_start_entry and not cmd
        if cmd == "start_menu" or is_start_menu_deeplink:
            from bot.vk.entry_dedupe import claim_flow_send

            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="start", source=source),
            )
            self._offline_gift_launch_at.pop(int(vk_id), None)
            self._offline_gift_await_choice.discard(int(vk_id))
            self._cancel_offline_gift_timers(vk_id)
            # Чтобы следом идущее голое «Начать» в 19–22 не перебило меню подарком.
            claim_flow_send(int(vk_id), "start")
            await self.send_menu(
                peer_id,
                vk_id=vk_id,
                is_start=True,
                include_evening_hint=False,
            )
            return
        is_get_gift_deeplink = _is_get_gift_ref(ref) and is_start_entry and not cmd
        if cmd == "get_gift" or is_get_gift_deeplink:
            from bot.vk import card_gift as vk_card_gift

            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="get_gift", source=source),
            )
            await vk_card_gift.send_start(
                self.client, vk_id, community_link=self.settings.community_link
            )
            return

        is_gift_deeplink = _is_offline_gift_ref(ref) and is_start_entry and not cmd
        # Ссылка offline_gift работает всегда, и днём тоже.
        # Обычное «Начать» без этой ссылки: 19–22 → подарок на шоу, иначе меню.
        if cmd == "offline_gift" or is_gift_deeplink:
            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="offline_gift", source=source),
            )
            event_id = _offline_gift_event_id_from_ref(ref)
            if event_id:
                self._cancel_offline_gift_timers(vk_id)
                self._offline_gift_await_choice.discard(int(vk_id))
                await self._join_offline_gift_event(peer_id, vk_id, event_id)
            else:
                await self._send_offline_gift_events(peer_id, vk_id=vk_id)
            return

        is_raffle_deeplink = _is_raffle_ref(ref) and is_start_entry and not cmd
        if cmd == "raffle" or is_raffle_deeplink:
            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="raffle", source=source),
            )
            await self._send_raffle_start(peer_id, vk_id)
            return

        is_expired_show_deeplink = _is_expired_show_ref(ref) and is_start_entry and not cmd
        if cmd in {
            "booking_resident",
            "pushkin",
            "standup_booking_resident",
            "standup_pushkin",
        } or is_expired_show_deeplink:
            from bot.db.mailing import FOLLOWUP_EXPIRED_TEXT

            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="booking_resident", source=source),
            )
            await self._send_text(
                peer_id,
                FOLLOWUP_EXPIRED_TEXT,
                keyboard=self._main_menu_kb(peer_id),
            )
            return

        is_residents_deeplink = _is_residents_ref(ref) and is_start_entry and not cmd
        if cmd == "residents" or is_residents_deeplink:
            if is_residents_deeplink:
                self._track(
                    vk_id,
                    EVENT_BOT_START,
                    props=_entry_props(raw_ref, fallback_payload="residents", source=source),
                )
            await self._send_residents_dates(
                peer_id,
                0,
                entry=True,
                vk_id=vk_id,
                from_deep_link=bool(is_residents_deeplink or (cmd == "residents" and is_start_entry)),
            )
            return

        is_check_list_deeplink = _is_check_list_ref(ref) and is_start_entry and not cmd
        if cmd in {"chek_list", "check_list"} or is_check_list_deeplink:
            if is_check_list_deeplink:
                self._track(
                    vk_id,
                    EVENT_BOT_START,
                    props=_entry_props(raw_ref, fallback_payload="chek_list", source=source),
                )
            await self._send_check_list_dates(peer_id, 0)
            return

        is_stata_all_deeplink = _is_stata_all_ref(ref) and is_start_entry and not cmd
        if cmd == "new_stata_all" or is_stata_all_deeplink:
            if is_stata_all_deeplink:
                self._track(
                    vk_id,
                    EVENT_BOT_START,
                    props=_entry_props(raw_ref, fallback_payload="new_stata_all", source=source),
                )
            await self._send_stata_all_dates(peer_id, vk_id, 0)
            return

        is_booking_best_deeplink = _is_booking_best_ref(ref) and is_start_entry and not cmd
        if cmd == "booking_best" or is_booking_best_deeplink:
            if is_booking_best_deeplink:
                self._track(
                    vk_id,
                    EVENT_BOT_START,
                    props=_entry_props(raw_ref, fallback_payload="booking_best", source=source),
                )
            self.peer_best_from_deeplink[int(peer_id)] = True
            self.peer_context[peer_id] = "best"
            self._clear_dates_card(peer_id)
            self._track(vk_id, EVENT_BRANCH_BEST)
            await self._send_text(
                peer_id,
                BEST_ENTRY_TEXT,
                keyboard=event_search_keyboard(
                    "best_date_page",
                    "best_venues",
                    dates_label="📅 Выбрать по дате",
                    venues_label="📍 Выбор по площадке",
                    include_menu=False,
                    payload_extra={"bdl": 1},
                ),
                attachment=await self._ensure_cover_attachment(peer_id),
            )
            return

        is_platka_deeplink = _is_platka_ref(ref) and is_start_entry and not cmd
        if cmd == "platka" or is_platka_deeplink:
            if is_platka_deeplink:
                self._track(
                    vk_id,
                    EVENT_BOT_START,
                    props=_entry_props(raw_ref, fallback_payload="platka", source=source),
                )
            self._track(vk_id, EVENT_CMD_BUY_TICKET, props={"via": "deeplink"})
            await self._send_text(peer_id, BUY_TICKET_TEXT, keyboard=paid_formats_keyboard())
            return

        is_booking_deeplink = _is_booking_ref(ref) and is_start_entry and not cmd
        if is_booking_deeplink:
            # Ссылка /vk/booking по-прежнему сразу открывает проверку.
            self._track(
                vk_id,
                EVENT_BOT_START,
                props=_entry_props(raw_ref, fallback_payload="booking", source=source),
            )
            self.peer_context[peer_id] = "check"
            self._track(vk_id, EVENT_BRANCH_PROVERKA)
            await self._send_text(
                peer_id,
                CHECK_ENTRY_TEXT,
                keyboard=event_search_keyboard(
                    "check_date_page",
                    "check_venues",
                    dates_label="📅 Выбрать по дате",
                    venues_label="📍 Выбор по площадке",
                ),
                attachment=await self._ensure_cover_attachment(peer_id),
            )
            return
        if cmd == "book":
            await self._send_text(
                peer_id,
                FREE_FORMATS_TEXT,
                keyboard=free_formats_keyboard(),
                attachment=await self._ensure_cover_attachment(peer_id),
            )
            return

        if (
            text.lower() in {"/start", "start", "начать", "старт"}
            or cmd == "main_menu"
            or payload_command == "start"
        ):
            is_start_text = (
                text.lower() in {"/start", "start", "начать", "старт"}
                or payload_command == "start"
            )
            # В вечернее окно «Начать» = офлайн-подарок. После 22:00 — обычное меню.
            # Ссылка #flow=start / ref=standup_start меню уже отправила: не перебивать.
            if cmd != "main_menu" and is_start_text and in_evening_offline_gift_window():
                from bot.vk.entry_dedupe import recent_flow_send

                if recent_flow_send(int(vk_id), "start", within_sec=45.0):
                    logger.info(
                        "VK skip evening gift after start-menu link peer_id=%s vk_id=%s",
                        peer_id,
                        vk_id,
                    )
                    return
                await self._send_offline_gift_events(peer_id, vk_id=vk_id)
                return
            if cmd != "main_menu" and is_start_text:
                self._offline_gift_launch_at.pop(int(vk_id), None)
                self._offline_gift_await_choice.discard(int(vk_id))
                self._cancel_offline_gift_timers(vk_id)
            if cmd == "main_menu" and int(peer_id) in self.peer_offline_gift_message_ids:
                await self._leave_offline_gift_to_menu(peer_id, vk_id)
                return
            await self.send_menu(
                peer_id,
                vk_id=vk_id,
                is_start=text.lower() in {"/start", "start", "начать", "старт"}
                or payload_command == "start",
            )
            return
        if cmd == "formats":
            await self._send_text(peer_id, FORMATS_TEXT, keyboard=formats_keyboard())
            return
        if cmd == "buy_ticket":
            self._track(vk_id, EVENT_CMD_BUY_TICKET, props={"via": "menu"})
            await self._send_text(peer_id, BUY_TICKET_TEXT, keyboard=paid_formats_keyboard())
            return
        if cmd == "rules":
            await self._send_text(
                peer_id,
                RULES_TEXT,
                keyboard=self._main_menu_kb(peer_id, show_rules=False),
            )
            return
        if cmd == "booking_rules":
            event_id = payload.get("event_id")
            kb = VKKeyboardBuilder(inline=True)
            back_cmd = "residents_event" if self.peer_context.get(peer_id) == "residents" else "check_event"
            if event_id is not None:
                kb.button("Назад к карточке", _payload(back_cmd, event_id=event_id))
            else:
                kb.button("Назад", _payload("residents" if back_cmd == "residents_event" else "check"))
            kb.adjust(1)
            # Keep event card visible, like Telegram; only remove the button-click message.
            await self._delete_pending(peer_id)
            await self._send_text(peer_id, BOOKING_RULES_TEXT, keyboard=kb.as_json(), replace_nav=False)
            return
        if cmd == "venues":
            await self._send_venues(peer_id)
            return
        if cmd == "venues_details":
            await self._send_venue_card(peer_id, 0, edit=False)
            return
        if cmd == "venues_card":
            await self._send_venue_card(
                peer_id,
                int(payload.get("index") or 0),
                edit=True,
            )
            return
        if cmd in {"check", "check_date_page"}:
            page = int(payload.get("page") or 0)
            if cmd == "check":
                self.peer_context[peer_id] = "check"
                self.peer_browse[peer_id] = "date"
                self._clear_dates_card(peer_id)
                self._track(vk_id, EVENT_BRANCH_PROVERKA)
                await self._send_text(
                    peer_id,
                    CHECK_ENTRY_TEXT,
                    keyboard=event_search_keyboard(
                        "check_date_page",
                        "check_venues",
                        dates_label="📅 Выбрать по дате",
                        venues_label="📍 Выбор по площадке",
                    ),
                    attachment=await self._ensure_cover_attachment(peer_id),
                )
                return
            self.peer_browse[peer_id] = "date"
            await self._send_check_dates(peer_id, page, edit="page" in payload)
            return
        if cmd == "check_venues":
            self.peer_browse[peer_id] = "venue"
            self._clear_dates_card(peer_id)
            await self._send_check_venues(peer_id)
            return
        if cmd == "check_venue":
            self.peer_browse[peer_id] = "venue"
            await self._send_check_venue(peer_id, payload.get("venue") or "", vk_id=vk_id)
            return
        if cmd == "check_venue_date":
            self.peer_browse[peer_id] = "venue"
            await self._send_check_venue_date(
                peer_id,
                payload.get("venue") or "",
                payload.get("date") or "",
                vk_id=vk_id,
            )
            return
        if cmd == "check_date":
            self.peer_browse[peer_id] = "date"
            self._clear_dates_card(peer_id)
            await self._send_check_date(peer_id, payload.get("date") or "", vk_id=vk_id)
            return
        if cmd == "check_event":
            await self._send_check_event(peer_id, payload.get("event_id"), vk_id=vk_id)
            return
        if cmd in {"best", "best_date_page"}:
            page = int(payload.get("page") or 0)
            if cmd == "best" and not payload.get("bdl"):
                self.peer_best_from_deeplink.pop(int(peer_id), None)
            if payload.get("bdl"):
                self.peer_best_from_deeplink[int(peer_id)] = True
            hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
            extra = {"bdl": 1} if hide_menu else {}
            if cmd == "best":
                self.peer_context[peer_id] = "best"
                self._clear_dates_card(peer_id)
                self._track(vk_id, EVENT_BRANCH_BEST)
                await self._send_text(
                    peer_id,
                    BEST_ENTRY_TEXT,
                    keyboard=event_search_keyboard(
                        "best_date_page",
                        "best_venues",
                        dates_label="📅 Выбрать по дате",
                        venues_label="📍 Выбор по площадке",
                        include_menu=not hide_menu,
                        payload_extra=extra or None,
                    ),
                    attachment=await self._ensure_cover_attachment(peer_id),
                )
                return
            await self._send_best_dates(peer_id, page, edit="page" in payload)
            return
        if cmd == "best_venues":
            if payload.get("bdl"):
                self.peer_best_from_deeplink[int(peer_id)] = True
            self.peer_browse[peer_id] = "venue"
            self._clear_dates_card(peer_id)
            await self._send_best_venues(peer_id)
            return
        if cmd == "best_venue":
            if payload.get("bdl"):
                self.peer_best_from_deeplink[int(peer_id)] = True
            self.peer_browse[peer_id] = "venue"
            await self._send_best_venue(peer_id, payload.get("venue") or "", vk_id=vk_id)
            return
        if cmd == "best_carousel":
            if payload.get("bdl"):
                self.peer_best_from_deeplink[int(peer_id)] = True
            self.peer_browse[peer_id] = "venue"
            await self._send_best_venue_carousel(
                peer_id,
                payload.get("venue") or "",
                int(payload.get("index") or 0),
                vk_id=vk_id,
                edit=True,
            )
            return
        if cmd == "best_carousel_pos":
            # Position marker button — keep current card.
            await self._delete_pending(peer_id)
            return
        if cmd == "best_venue_date":
            # Legacy path: open carousel around that date instead of a flat list.
            self.peer_browse[peer_id] = "venue"
            venue = payload.get("venue") or ""
            date = payload.get("date") or ""
            events = await self._best_venue_events(venue)
            index = next((i for i, e in enumerate(events) if e.get("date") == date), 0)
            await self._send_best_venue_carousel(peer_id, venue, index, vk_id=vk_id, edit=False)
            return
        if cmd == "best_date":
            if payload.get("bdl"):
                self.peer_best_from_deeplink[int(peer_id)] = True
            self.peer_browse[peer_id] = "date"
            self._clear_dates_card(peer_id)
            await self._send_best_date(peer_id, payload.get("date") or "", vk_id=vk_id)
            return
        if cmd == "best_event":
            await self._send_best_event(peer_id, payload.get("event_id"), vk_id=vk_id)
            return
        if cmd in {"hitloto", "hitloto_date_page"}:
            page = int(payload.get("page") or 0)
            if cmd == "hitloto":
                self.peer_context[peer_id] = "hitloto"
                self.peer_browse[peer_id] = "date"
                self._clear_dates_card(peer_id)
                self._track(vk_id, EVENT_BRANCH_HITLOTO)
                await self._send_hitloto_dates(peer_id, page, entry=True, edit=False)
                return
            await self._send_hitloto_dates(peer_id, page, edit="page" in payload)
            return
        if cmd == "hitloto_date":
            self.peer_browse[peer_id] = "date"
            self._clear_dates_card(peer_id)
            await self._send_hitloto_date(peer_id, payload.get("date") or "", vk_id=vk_id)
            return
        if cmd == "hitloto_event":
            await self._send_hitloto_event(peer_id, payload.get("event_id"), vk_id=vk_id)
            return
        if cmd in {"elka", "elka_date_page"}:
            page = int(payload.get("page") or 0)
            if cmd == "elka":
                self.peer_context[peer_id] = "elka"
                self.peer_browse[peer_id] = "date"
                self._clear_dates_card(peer_id)
                self._track(vk_id, EVENT_BRANCH_ELKA)
                await self._send_elka_dates(peer_id, page, entry=True, edit=False)
                return
            await self._send_elka_dates(peer_id, page, edit="page" in payload)
            return
        if cmd == "elka_date":
            self.peer_browse[peer_id] = "date"
            self._clear_dates_card(peer_id)
            await self._send_elka_date(peer_id, payload.get("date") or "", vk_id=vk_id)
            return
        if cmd == "elka_event":
            await self._send_elka_event(peer_id, payload.get("event_id"), vk_id=vk_id)
            return
        if cmd in {"residents_date_page"}:
            page = int(payload.get("page") or 0)
            from_dl = True if payload.get("rdl") else None
            from_mail = True if payload.get("rml") else None
            await self._send_residents_dates(
                peer_id,
                page,
                edit="page" in payload,
                vk_id=vk_id,
                from_deep_link=from_dl,
                from_mailing=from_mail,
            )
            return
        if cmd == "residents_date":
            self.peer_browse[peer_id] = "date"
            self._clear_dates_card(peer_id)
            if payload.get("rdl"):
                self.peer_residents_from_deeplink[peer_id] = True
            if payload.get("rml"):
                self.peer_residents_from_mailing[peer_id] = True
            await self._send_residents_date(peer_id, payload.get("date") or "", vk_id=vk_id)
            return
        if cmd == "residents_event":
            await self._send_residents_event(peer_id, payload.get("event_id"), vk_id=vk_id)
            return

        if await self._handle_raffle_flow(peer_id, vk_id, cmd=cmd, payload=payload):
            return

        # Как в TG:
        # — неизвестные /команды и чужие кнопки (payload) → главное меню
        # — слова «розыгрыш» / «подарок» / «старт» уже разобраны выше как cmd
        # — абракадабра / короткий спам → молчим
        # — осмысленный свободный текст (≥10) → в HELP_CHAT без ответа клиенту
        if cmd:
            logger.info("Unknown VK cmd=%s → menu peer_id=%s", cmd, peer_id)
            await self.send_menu(peer_id, vk_id=vk_id)
            return
        if text:
            if text.lstrip().startswith("/"):
                await self.send_menu(peer_id, vk_id=vk_id)
                return
            await self._handle_unknown_free_text(peer_id, vk_id, text)
            return
        if payload:
            # Кнопка с чужим payload без cmd (старые цепочки Salebot и т.п.)
            logger.info("Unknown VK payload → menu peer_id=%s payload=%r", peer_id, payload)
            await self.send_menu(peer_id, vk_id=vk_id)

    def _stata_all_is_awaiting(self, vk_id: int) -> bool:
        if int(vk_id) in self._stata_all_await_date:
            return True
        from bot.vk.entry_dedupe import recent_flow_send

        return recent_flow_send(int(vk_id), "new_stata_all", within_sec=3600.0)

    async def _handle_manager_stata_all_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        cmd: str | None,
        payload: dict[str, Any] | None = None,
        text: str = "",
    ) -> bool:
        payload = payload or {}
        if cmd in _STATA_ALL_CMDS:
            if cmd in {"new_stata_all", "nsta_back"}:
                await self._send_stata_all_dates(peer_id, vk_id, 0)
                return True
            if cmd == "nsta_page":
                try:
                    page = int(payload.get("page") or 0)
                except (TypeError, ValueError):
                    page = 0
                await self._send_stata_all_dates(peer_id, vk_id, page)
                return True
            event_date = str(payload.get("date") or "").strip()
            if not _STATA_ALL_DATE_RE.match(event_date):
                await self._send_stata_all_dates(peer_id, vk_id, 0)
                return True
            await self._send_stata_all_report(peer_id, vk_id, event_date)
            return True

        raw = (text or "").strip()
        if cmd or not raw or not _STATA_ALL_DATE_RE.match(raw):
            return False
        if not self._stata_all_is_awaiting(vk_id):
            return False
        await self._send_stata_all_report(peer_id, vk_id, raw)
        return True

    async def _send_stata_all_dates(self, peer_id: int, vk_id: int, page: int = 0) -> None:
        from bot.handlers.manager_stata import _dates_for_mode

        self._stata_all_await_date.add(int(vk_id))
        dates = _dates_for_mode("all")
        keyboard = _stata_all_dates_keyboard(dates, page) if dates else None
        await self._send_text(peer_id, _stata_all_choose_text(dates), keyboard=keyboard)

    async def _send_stata_all_report(self, peer_id: int, vk_id: int, event_date: str) -> None:
        from bot.db.crud import get_manager_stata_bookings_for_date
        from bot.handlers.manager_stata import (
            EMPTY_TEXT_ALL,
            _split_text,
            build_stata_report_all,
        )
        from bot.utils.show_formats import MANAGER_STATA_BOOKING_FORMATS, MANAGER_STATA_FORMATS

        self._stata_all_await_date.add(int(vk_id))
        rows = get_manager_stata_bookings_for_date(
            event_date,
            booking_format="proverka",
            event_format="proverka",
            statuses=("booked", "confirmed"),
            event_formats=MANAGER_STATA_FORMATS,
            booking_formats=MANAGER_STATA_BOOKING_FORMATS,
        )
        chunks = _split_text(build_stata_report_all(rows, empty_text=EMPTY_TEXT_ALL))
        from bot.handlers.manager_stata import build_stata_report

        cert_rows = get_manager_stata_bookings_for_date(
            event_date,
            booking_format="certificate",
            event_format="best",
            statuses=("confirmed",),
            event_formats=("best", "hitloto", "elka"),
            booking_formats=("certificate",),
        )
        cert_text = "<b>Сертификаты</b>\n\n" + build_stata_report(
            cert_rows,
            empty_text="Нет подтверждённых броней по сертификату на указанную дату",
        )
        back = _stata_all_back_keyboard()
        if len(chunks) == 1:
            await self._send_text(peer_id, chunks[0])
        else:
            await self._send_text(peer_id, chunks[0])
            for chunk in chunks[1:]:
                await self._send_text(peer_id, chunk, replace_nav=False)
        await self._send_text(peer_id, cert_text, keyboard=back, replace_nav=False)

    async def _handle_check_list_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        cmd: str | None,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        del vk_id
        payload = payload or {}
        if cmd not in _CHECK_LIST_CMDS:
            return False

        if cmd in {"chek_list", "check_list", "og_dates"}:
            await self._send_check_list_dates(peer_id, 0)
            return True

        if cmd == "og_dates_page":
            try:
                page = int(payload.get("page") or 0)
            except (TypeError, ValueError):
                page = 0
            await self._send_check_list_dates(peer_id, page)
            return True

        if cmd == "og_date":
            event_date = str(payload.get("date") or "").strip()
            if not event_date:
                await self._send_check_list_dates(peer_id, 0)
                return True
            await self._send_check_list_events(peer_id, event_date)
            return True

        try:
            event_id = int(payload.get("event_id") or 0)
        except (TypeError, ValueError):
            event_id = 0
        if not event_id:
            await self._send_check_list_dates(peer_id, 0)
            return True

        if cmd == "og_back_event":
            from bot.db.crud import get_offline_gift_event

            event = get_offline_gift_event(event_id)
            if not event:
                await self._send_text(peer_id, "Шоу не найдено.")
                return True
            await self._send_check_list_events(peer_id, str(event.get("date") or ""))
            return True

        if cmd in {"og_draw", "og_redraw"}:
            from bot.db.crud import draw_offline_gift_winner, get_offline_gift_entries

            redraw = cmd == "og_redraw"
            if redraw:
                entries = get_offline_gift_entries(event_id)
                if not entries:
                    await self._send_check_list_entries(peer_id, event_id)
                    return True
            winner = draw_offline_gift_winner(event_id, redraw=redraw)
            if not winner:
                await self._send_check_list_entries(peer_id, event_id)
                return True
            await self._send_check_list_entries(peer_id, event_id)
            return True

        await self._send_check_list_entries(peer_id, event_id)
        return True

    async def _send_check_list_dates(self, peer_id: int, page: int = 0) -> None:
        from bot.db.crud import get_offline_gift_dates

        dates = get_offline_gift_dates()
        if not dates:
            await self._send_text(peer_id, "Пока нет активных шоу в афише.")
            return
        await self._send_text(
            peer_id,
            CHECK_LIST_DATES_TEXT,
            keyboard=_check_list_dates_keyboard(dates, page),
        )

    async def _send_check_list_events(self, peer_id: int, event_date: str) -> None:
        from bot.db.crud import get_offline_gift_events_for_date

        events = get_offline_gift_events_for_date(event_date)
        if not events:
            await self._send_text(peer_id, "На эту дату нет активных шоу.")
            return
        if len(events) == 1:
            await self._send_check_list_entries(peer_id, int(events[0]["id"]))
            return
        await self._send_text(
            peer_id,
            f"Выберите шоу на <b>{html.escape(event_date)}</b>:",
            keyboard=_check_list_events_keyboard(events),
        )

    async def _send_check_list_entries(self, peer_id: int, event_id: int) -> None:
        from bot.db.crud import get_offline_gift_entries, get_offline_gift_event
        from bot.handlers.offline_gift import _date_has_multiple_shows, _entries_text

        event = get_offline_gift_event(event_id)
        if not event:
            await self._send_text(peer_id, "Шоу не найдено.")
            return
        entries = get_offline_gift_entries(event_id)
        await self._send_text(
            peer_id,
            _entries_text(event, entries),
            keyboard=_check_list_event_keyboard(
                event_id,
                has_winner=bool(event.get("winner_name")),
                show_back_to_shows=_date_has_multiple_shows(event.get("date") or ""),
            ),
        )

    async def _handle_offline_gift_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        cmd: str | None,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        payload = payload or {}
        if cmd not in {"offline_gift", "ogift_event", "ogift_sub_check", "ogift_today"}:
            return False

        if cmd == "offline_gift" or cmd == "ogift_today":
            from bot.db.crud import clear_offline_gift_pending

            clear_offline_gift_pending(int(vk_id))
            await self._send_offline_gift_events(peer_id, vk_id=vk_id)
            return True

        try:
            event_id = int(payload.get("event_id") or 0)
        except (TypeError, ValueError):
            event_id = 0

        self._cancel_offline_gift_timers(vk_id)
        self._offline_gift_await_choice.discard(int(vk_id))
        logger.info(
            "Offline gift cmd=%s vk_id=%s event_id=%s",
            cmd,
            vk_id,
            event_id,
        )
        await self._join_offline_gift_event(
            peer_id,
            vk_id,
            event_id,
            still_waiting=(cmd == "ogift_sub_check"),
        )
        return True

    def _offline_gift_events_keyboard(self, events: list[dict]) -> str:
        kb = VKKeyboardBuilder(inline=True)
        for event in events[:10]:
            kb.button(
                _gift_event_label(event),
                _payload("ogift_event", event_id=int(event["id"])),
                color="primary",
            )
        kb.adjust(1)
        return kb.as_json()

    def _cancel_offline_gift_timers(self, vk_id: int) -> None:
        task = self._offline_gift_timer_tasks.pop(int(vk_id), None)
        if task and not task.done():
            task.cancel()
        try:
            from bot.db.crud import clear_offline_gift_timer

            clear_offline_gift_timer(int(vk_id))
        except Exception:
            logger.exception("Failed to clear offline gift timer vk_id=%s", vk_id)

    def _offline_gift_in_start_window(self, vk_id: int) -> bool:
        # После 22:00 МСК «Начать» снова обычное меню, даже если воронку
        # открывали раньше вечером.
        if not in_evening_offline_gift_window():
            return False
        launched = self._offline_gift_launch_at.get(int(vk_id))
        if launched and (time.time() - launched) < self._OFFLINE_GIFT_START_WINDOW_SEC:
            return True
        # Запуск мог прийти из admin/mini-app в другом процессе.
        from bot.vk.entry_dedupe import recent_flow_send

        return recent_flow_send(
            int(vk_id),
            "offline_gift",
            within_sec=self._OFFLINE_GIFT_START_WINDOW_SEC,
        )

    async def _offline_gift_repeat_action(self, peer_id: int, vk_id: int) -> None:
        """Повторный запуск / «Начать» в окне воронки: участвовать или выбрать шоу."""
        from bot.db.crud import get_offline_gift_today_events

        events = get_offline_gift_today_events()
        if not events:
            await self._send_text(
                peer_id,
                (
                    "🎁 <b>Розыгрыш подарка</b>\n\n"
                    "На сегодня активных шоу не найдено. "
                    "Покажи это сообщение администратору или попробуй позже."
                ),
                replace_nav=False,
            )
            return
        if len(events) == 1:
            await self._join_offline_gift_event(peer_id, vk_id, int(events[0]["id"]))
            return
        await self._send_text(
            peer_id,
            (
                "🎁 Чтобы попасть в список участников, выберите мероприятие, "
                "на котором вы сейчас находитесь 👇"
            ),
            keyboard=self._offline_gift_events_keyboard(events),
            replace_nav=False,
        )
        self._offline_gift_await_choice.add(int(vk_id))
        self._schedule_offline_gift_choose_remind(peer_id, vk_id)

    def _schedule_offline_gift_choose_remind(self, peer_id: int, vk_id: int) -> None:
        """~5 мин: напоминание выбрать шоу. Пишем в БД — переживает рестарт VK-бота."""
        self._cancel_offline_gift_timers(vk_id)
        try:
            from bot.db.crud import schedule_offline_gift_timer

            schedule_offline_gift_timer(
                vk_id=int(vk_id),
                kind="choose",
                delay_sec=self._OFFLINE_GIFT_CHOOSE_REMIND_SEC,
            )
        except Exception:
            logger.exception(
                "Failed to persist offline gift choose-remind vk_id=%s", vk_id
            )

    def _schedule_offline_gift_sub_check(self, peer_id: int, vk_id: int, event_id: int) -> None:
        """~2 мин: если не нажали «Участвовать» — join / задание ведущего. В БД."""
        self._cancel_offline_gift_timers(vk_id)
        try:
            from bot.db.crud import schedule_offline_gift_timer

            schedule_offline_gift_timer(
                vk_id=int(vk_id),
                kind="sub_check",
                delay_sec=self._OFFLINE_GIFT_SUB_CHECK_SEC,
                event_id=int(event_id),
            )
        except Exception:
            logger.exception(
                "Failed to persist offline gift sub-check vk_id=%s event_id=%s",
                vk_id,
                event_id,
            )

    async def _fire_offline_gift_timer(self, timer: dict) -> None:
        vk_id = int(timer["vk_id"])
        peer_id = vk_id  # личка = peer_id
        kind = timer.get("kind")
        event_id = timer.get("event_id")
        if not in_evening_offline_gift_window():
            logger.info(
                "Skip offline gift timer outside 19–22 MSK vk_id=%s kind=%s",
                vk_id,
                kind,
            )
            self._offline_gift_launch_at.pop(int(vk_id), None)
            self._offline_gift_await_choice.discard(int(vk_id))
            return
        try:
            if kind == "choose":
                from bot.db.crud import get_offline_gift_today_events

                events = get_offline_gift_today_events()
                if len(events) <= 1:
                    return
                self._offline_gift_await_choice.add(int(vk_id))
                await self._send_text(
                    peer_id,
                    (
                        "🎁 Напоминаем: выберите шоу, на котором вы сейчас находитесь, "
                        "чтобы мы внесли вас в нужный список 👇"
                    ),
                    keyboard=self._offline_gift_events_keyboard(events),
                    replace_nav=False,
                )
                return
            if kind == "sub_check":
                if not event_id:
                    return
                from bot.db.crud import has_offline_gift_entry

                if has_offline_gift_entry(vk_id=int(vk_id), event_id=int(event_id)):
                    return
                await self._join_offline_gift_event(
                    peer_id,
                    vk_id,
                    int(event_id),
                    still_waiting=False,
                )
                return
            logger.warning("Unknown offline gift timer kind=%s vk_id=%s", kind, vk_id)
        except Exception:
            logger.exception(
                "Offline gift timer fire failed kind=%s vk_id=%s", kind, vk_id
            )

    async def process_due_offline_gift_timers(self) -> None:
        from bot.db.crud import pop_due_offline_gift_timers

        due = pop_due_offline_gift_timers()
        for timer in due:
            await self._fire_offline_gift_timer(timer)
    async def _send_offline_gift_events(
        self,
        peer_id: int,
        *,
        vk_id: int | None = None,
        force_new: bool = False,
    ) -> None:
        from bot.db.crud import get_offline_gift_today_events
        from bot.vk.entry_dedupe import claim_flow_send

        vid = int(vk_id or peer_id)
        if not force_new and not claim_flow_send(
            vid,
            "offline_gift",
            ttl_sec=self._OFFLINE_GIFT_ANTIDUPE_SEC,
        ):
            logger.info("Offline gift launch deduped → participate action vk_id=%s", vid)
            await self._offline_gift_repeat_action(peer_id, vid)
            return

        await self._delete_offline_gift_card(peer_id)
        events = get_offline_gift_today_events()
        self._offline_gift_launch_at[vid] = time.time()
        if not events:
            await self._send_text(
                peer_id,
                (
                    "🎁 <b>Розыгрыш подарка</b>\n\n"
                    "На сегодня активных шоу не найдено. "
                    "Покажи это сообщение администратору или попробуй позже."
                ),
                replace_nav=False,
            )
            return
        if len(events) == 1:
            event = events[0]
            kb = VKKeyboardBuilder(inline=True)
            kb.button(
                "Участвовать в розыгрыше",
                _payload("ogift_event", event_id=int(event["id"])),
                color="primary",
            )
            kb.adjust(1)
            mid = await self._send_text(
                peer_id,
                (
                    "🎁 <b>Розыгрыш подарка на шоу</b>\n\n"
                    f"<b>Сегодня:</b> {html.escape(_gift_event_label(event))}\n\n"
                    "Нажми кнопку ниже, чтобы попасть в список участников."
                ),
                keyboard=kb.as_json(),
                replace_nav=False,
            )
            if mid:
                self.peer_offline_gift_message_ids[int(peer_id)] = int(mid)
            self._offline_gift_await_choice.discard(vid)
            self._schedule_offline_gift_sub_check(peer_id, vid, int(event["id"]))
            return
        mid = await self._send_text(
            peer_id,
            (
                "🎁 <b>Розыгрыш подарка на шоу</b>\n\n"
                "Чтобы мы могли внести вас в нужный список, выберите мероприятие, "
                "на котором вы сейчас находитесь:"
            ),
            keyboard=self._offline_gift_events_keyboard(events),
            replace_nav=False,
        )
        if mid:
            self.peer_offline_gift_message_ids[int(peer_id)] = int(mid)
        self._offline_gift_await_choice.add(vid)
        self._schedule_offline_gift_choose_remind(peer_id, vid)

    async def _handle_group_join(self, update: dict[str, Any]) -> None:
        """После вступления в сообщество — автодобавление в офлайн-розыгрыш."""
        from bot.db.crud import pop_offline_gift_pending

        obj = update.get("object") or {}
        if not isinstance(obj, dict):
            return
        try:
            vk_id = int(obj.get("user_id") or 0)
        except (TypeError, ValueError):
            return
        if not vk_id:
            return
        event_id = pop_offline_gift_pending(vk_id)
        if not event_id:
            return
        logger.info("Offline gift group_join vk_id=%s event_id=%s", vk_id, event_id)
        await self._complete_offline_gift_entry(vk_id, vk_id, event_id)

    async def _handle_group_leave(self, update: dict[str, Any]) -> None:
        """Отписка до конца розыгрыша — тихо выбывает из чек-листа (без сообщения)."""
        from bot.db.crud import remove_offline_gift_entries_for_vk

        obj = update.get("object") or {}
        if not isinstance(obj, dict):
            return
        try:
            vk_id = int(obj.get("user_id") or 0)
        except (TypeError, ValueError):
            return
        if not vk_id:
            return
        deleted = remove_offline_gift_entries_for_vk(vk_id)
        if not deleted:
            return
        logger.info("Offline gift group_leave vk_id=%s removed_entries=%s", vk_id, deleted)
        await self._delete_offline_gift_card(vk_id)

    async def _delete_offline_gift_card(self, peer_id: int) -> None:
        peer = int(peer_id)
        prev = self.peer_offline_gift_message_ids.pop(peer, None)
        if not prev:
            return
        try:
            await self._safe_delete_messages(peer, [int(prev)])
        except Exception:
            logger.exception(
                "Failed to delete offline gift card peer_id=%s msg_id=%s",
                peer,
                prev,
            )

    async def _send_offline_gift_pending_hint(
        self,
        peer_id: int,
        event: dict,
        event_id: int,
        *,
        still_waiting: bool = False,
    ) -> None:
        from bot.db.crud import set_offline_gift_pending

        set_offline_gift_pending(vk_id=int(peer_id), event_id=int(event_id))
        kb = VKKeyboardBuilder(inline=True)
        if self.settings.community_link:
            kb.button("Перейти в сообщество", link=self.settings.community_link)
        kb.button(
            "Готово",
            _payload("ogift_sub_check", event_id=int(event_id)),
            color="primary",
        )
        kb.adjust(1)
        text = _offline_gift_pending_text(event, still_waiting=still_waiting)
        await self._delete_offline_gift_card(peer_id)
        mid = await self._send_text(
            peer_id,
            text,
            keyboard=kb.as_json(),
            replace_nav=False,
        )
        if mid:
            self.peer_offline_gift_message_ids[int(peer_id)] = int(mid)

    async def _offline_gift_subscribed(self, vk_id: int) -> bool | None:
        """True/False if VK answered; None if API failed both attempts."""
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return await self.client.is_group_member(vk_id)
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Offline gift isMember attempt %s failed vk_id=%s: %s",
                    attempt + 1,
                    vk_id,
                    exc,
                )
                await asyncio.sleep(0.4)
        logger.exception(
            "Offline gift subscription check failed vk_id=%s",
            vk_id,
            exc_info=last_exc,
        )
        return None

    async def _recover_offline_gift_event(
        self, peer_id: int, vk_id: int, event_id: int
    ) -> dict | None:
        from bot.db.crud import resolve_offline_gift_join_target

        event, today, how = resolve_offline_gift_join_target(event_id)
        if event:
            if how == "fallback_today":
                logger.info(
                    "Offline gift recovered stale event_id=%s → %s vk_id=%s",
                    event_id,
                    event.get("id"),
                    vk_id,
                )
            return event
        if today:
            self._offline_gift_await_choice.add(int(vk_id))
            await self._send_text(
                peer_id,
                (
                    "🎁 Это шоу уже прошло. Выбери шоу, на котором ты сейчас находишься 👇"
                ),
                keyboard=self._offline_gift_events_keyboard(today),
                replace_nav=False,
            )
            self._schedule_offline_gift_choose_remind(peer_id, vk_id)
            return None
        await self._send_text(
            peer_id,
            (
                "🎁 <b>Розыгрыш подарка</b>\n\n"
                "На сегодня активных шоу не найдено. "
                "Покажи это сообщение администратору или попробуй позже."
            ),
            replace_nav=False,
        )
        return None

    async def _complete_offline_gift_entry(
        self, peer_id: int, vk_id: int, event_id: int
    ) -> None:
        from bot.db.crud import (
            clear_offline_gift_pending,
            record_offline_gift_entry,
        )

        event = await self._recover_offline_gift_event(peer_id, vk_id, event_id)
        if not event:
            return
        event_id = int(event["id"])

        try:
            full_name = await self.client.get_user_display_name(vk_id)
        except Exception:
            logger.exception("VK users.get failed for offline gift vk_id=%s", vk_id)
            full_name = ""
        result = record_offline_gift_entry(
            event_id=int(event_id),
            vk_id=int(vk_id),
            full_name=full_name,
        )
        clear_offline_gift_pending(int(vk_id))
        self._cancel_offline_gift_timers(vk_id)
        self._offline_gift_await_choice.discard(int(vk_id))
        await self._delete_offline_gift_card(peer_id)
        if not result:
            await self._send_text(peer_id, "Не удалось добавить в список. Покажи это администратору.")
            return
        count = int((result.get("event") or {}).get("entries_count") or 0)
        status = (
            "Зафиксировал в списке участников ✅"
            if result.get("inserted")
            else "Уже зафиксировал в списке участников ✅"
        )
        mid = await self._send_text(
            peer_id,
            (
                f"🎁 <b>{status}</b>\n\n"
                f"<b>Шоу:</b> {html.escape(_gift_event_label(event))}\n"
                f"<b>Имя:</b> {html.escape(full_name or 'VK ' + str(vk_id))}\n"
                f"<b>Участников сейчас:</b> {count}\n\n"
                "Ведущий выберет победителя во время шоу. Удачи!"
            ),
            keyboard=_offline_gift_success_keyboard(),
            replace_nav=False,
        )
        if mid:
            self.peer_offline_gift_message_ids[int(peer_id)] = int(mid)

    async def _join_offline_gift_event(
        self,
        peer_id: int,
        vk_id: int,
        event_id: int,
        *,
        still_waiting: bool = False,
    ) -> None:
        event = await self._recover_offline_gift_event(peer_id, vk_id, event_id)
        if not event:
            return
        event_id = int(event["id"])

        subscribed = await self._offline_gift_subscribed(vk_id)
        if subscribed is None:
            logger.warning("Offline gift isMember unknown vk_id=%s event_id=%s", vk_id, event_id)
            await self._send_offline_gift_pending_hint(
                peer_id,
                event,
                event_id,
                still_waiting=True,
            )
            return
        if not subscribed:
            await self._send_offline_gift_pending_hint(
                peer_id,
                event,
                event_id,
                still_waiting=still_waiting,
            )
            return

        await self._complete_offline_gift_entry(peer_id, vk_id, event_id)

    async def _handle_raffle_flow(
        self,
        peer_id: int,
        vk_id: int,
        *,
        cmd: str | None,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        payload = payload or {}
        if cmd not in {
            "raffle",
            "rz_not_alone",
            "rz_post",
            "rz_review",
            "rz_post_cross",
            "rz_post_screen",
            "rz_review_send",
            "rz_sub_check",
            "rz_dates",
            "rz_dates_page",
            "rz_date",
            "rz_event",
            "rz_book",
            "rz_rules",
        }:
            return False

        await self._ensure_user(vk_id)

        if cmd == "raffle":
            await self._send_raffle_start(peer_id, vk_id)
            return True

        if cmd == "rz_not_alone":
            paid = getattr(self.settings, "paid_booking_link", "") or ""
            # Не трогаем кнопки брони (билет/отмена) — только отвечаем поверх.
            await self._send_text(
                peer_id,
                vk_booking.raffle_not_alone_text(
                    manager_link=self.settings.manager_link,
                    paid_booking_link=paid,
                ),
                keyboard=vk_booking.raffle_not_alone_keyboard(paid_booking_link=paid),
                replace_nav=False,
            )
            return True

        if cmd == "rz_sub_check":
            attempts = int(payload.get("attempts") or 0) + 1
            # Даты шлём через VK long-poll клиент — надёжнее, чем отдельный send_vk_text.
            if await vk_raffle.is_community_member(vk_id):
                self._track(
                    vk_id,
                    EVENT_RAFFLE_SUBSCRIBED,
                    props={"manual_attempts": attempts},
                )
                await self._send_raffle_dates(peer_id, vk_id, edit=False)
            else:
                self._track(
                    vk_id,
                    EVENT_RAFFLE_SUB_FAILED,
                    props={"manual_attempts": attempts},
                )
                await self._send_text(
                    peer_id,
                    vk_raffle.SUB_MISSING_TEXT,
                    keyboard=vk_raffle.subscribe_keyboard(
                        self.settings.community_link,
                        manual_attempts=attempts,
                    ),
                )
            return True

        if cmd == "rz_rules":
            # Как booking_rules: карточку шоу не удаляем.
            kb = VKKeyboardBuilder(inline=True)
            event_id = payload.get("event_id")
            if event_id is not None:
                kb.button("◀️ Назад к карточке", _payload("rz_event", event_id=event_id))
            else:
                kb.button("◀️ Назад к датам", _payload("rz_dates"))
            kb.adjust(1)
            await self._send_text(
                peer_id,
                vk_raffle.RAFFLE_RULES_TEXT,
                keyboard=kb.as_json(),
                replace_nav=False,
            )
            return True

        if cmd in {"rz_dates", "rz_dates_page"}:
            if not vk_raffle.guard_raffle_screen_entitlement(vk_id):
                await self._send_text(
                    peer_id,
                    vk_raffle.NEED_NEW_SCREEN_TEXT
                    if vk_raffle.guard_raffle_action(vk_id)
                    else vk_raffle.USED_RAFFLE_TEXT,
                )
                return True
            # На листании не дёргаем groups.isMember каждый раз.
            if cmd == "rz_dates" and not await vk_raffle.is_community_member(vk_id):
                await vk_raffle.continue_after_subscribe_check(vk_id)
                return True
            page = int(payload.get("page") or 0)
            await self._send_raffle_dates(peer_id, vk_id, page=page, edit=cmd == "rz_dates_page")
            return True

        if cmd == "rz_date":
            if not vk_raffle.guard_raffle_screen_entitlement(vk_id):
                await self._send_text(
                    peer_id,
                    vk_raffle.NEED_NEW_SCREEN_TEXT
                    if vk_raffle.guard_raffle_action(vk_id)
                    else vk_raffle.USED_RAFFLE_TEXT,
                )
                return True
            if vk_raffle.get_active_raffle_booking_safe(vk_id):
                await self._send_text(
                    peer_id,
                    vk_raffle.ACTIVE_BOOKING_TEXT,
                    keyboard=vk_raffle.blocked_keyboard(
                        (vk_raffle.get_active_raffle_booking_safe(vk_id) or [None])[0]
                    ),
                )
                return True
            await self._send_raffle_date(peer_id, vk_id, payload.get("date") or "")
            return True

        if cmd == "rz_event":
            if not vk_raffle.guard_raffle_screen_entitlement(vk_id):
                await self._send_text(
                    peer_id,
                    vk_raffle.NEED_NEW_SCREEN_TEXT
                    if vk_raffle.guard_raffle_action(vk_id)
                    else vk_raffle.USED_RAFFLE_TEXT,
                )
                return True
            await self._send_raffle_event(peer_id, vk_id, payload.get("event_id"))
            return True

        if cmd == "rz_book":
            if not vk_raffle.guard_raffle_screen_entitlement(vk_id):
                await self._send_text(
                    peer_id,
                    vk_raffle.NEED_NEW_SCREEN_TEXT
                    if vk_raffle.guard_raffle_action(vk_id)
                    else vk_raffle.USED_RAFFLE_TEXT,
                )
                return True
            await self._start_raffle_booking(peer_id, vk_id, payload.get("event_id"))
            return True

        if not vk_raffle.guard_raffle_action(vk_id):
            await self._send_text(
                peer_id,
                vk_raffle.USED_RAFFLE_TEXT,
                keyboard=vk_raffle.blocked_keyboard(),
            )
            return True

        ok, reason, booking_id = vk_raffle.can_enter_raffle(vk_id)
        if not ok and cmd in {"rz_post", "rz_review"}:
            await self._send_text(
                peer_id,
                reason,
                keyboard=vk_raffle.blocked_keyboard(booking_id),
            )
            return True

        if cmd == "rz_post":
            self._track(vk_id, EVENT_RAFFLE_BRANCH, props={"kind": "post"})
            await self._disable_callback_buttons(
                peer_id,
                vk_raffle.start_text(self.settings.community_link),
            )
            post_att = await self._ensure_cover_attachment(peer_id)
            self._remember_raffle_attachment(peer_id, post_att)
            await self._send_text(
                peer_id,
                vk_raffle.POST_TEXT,
                keyboard=vk_raffle.post_keyboard(),
                attachment=post_att,
                replace_nav=False,
            )
            return True

        if cmd == "rz_review":
            self._track(vk_id, EVENT_RAFFLE_BRANCH, props={"kind": "review"})
            await self._disable_callback_buttons(
                peer_id,
                vk_raffle.start_text(self.settings.community_link),
            )
            await self._send_raffle_review(peer_id)
            return True

        if cmd == "rz_post_cross":
            self._arm_raffle_screenshot(vk_id, "post")
            await self._disable_callback_buttons(peer_id, vk_raffle.POST_TEXT)
            await self._send_text(
                peer_id,
                "Спасибо, но ждём скрин поста (одним фото) 😉 Кидай ниже 👇",
                replace_nav=False,
            )
            return True

        if cmd == "rz_post_screen":
            self._arm_raffle_screenshot(vk_id, "post")
            await self._disable_callback_buttons(peer_id, vk_raffle.POST_TEXT)
            await self._send_text(
                peer_id,
                "Супер, кидай сюда скрин (одним фото) 👇",
                replace_nav=False,
            )
            return True

        if cmd == "rz_review_send":
            self._arm_raffle_screenshot(vk_id, "review")
            # Примеры отзыва — отдельным сообщением выше; тут только текст с кнопкой.
            await self._disable_callback_buttons(peer_id, vk_raffle.REVIEW_TEXT)
            await self._send_text(
                peer_id,
                "Супер, кидай сюда скрин отзыва (одним фото) 👇",
                replace_nav=False,
            )
            return True

        return False

    def _arm_raffle_screenshot(self, vk_id: int, kind: str) -> None:
        from bot.db.crud import ensure_raffle_tables, set_raffle_vk_awaiting_screenshot

        ensure_raffle_tables()
        set_raffle_vk_awaiting_screenshot(int(vk_id), kind)
        self.raffle_sessions[int(vk_id)] = {
            "kind": kind,
            "screen_requested": True,
        }

    def _clear_raffle_screenshot_wait(self, vk_id: int) -> None:
        from bot.db.crud import clear_raffle_vk_awaiting_screenshot

        self.raffle_sessions.pop(int(vk_id), None)
        clear_raffle_vk_awaiting_screenshot(int(vk_id))

    async def _reset_raffle_for_test(self, peer_id: int, vk_id: int) -> None:
        """Сброс своей ветки розыгрыша для повторного теста (как TG /reset_rozygrysh)."""
        from bot.config import ROZYGRYSH_SKIP_SUB_CHECK
        from bot.db.crud import reset_raffle_for_user

        if not ROZYGRYSH_SKIP_SUB_CHECK:
            await self._send_text(peer_id, "Команда недоступна.", replace_nav=False)
            return

        stats = reset_raffle_for_user(vk_id=int(vk_id))
        vk_booking.clear_session(self.booking_sessions, vk_id)
        vk_mb.clear_manage_session(self.manage_sessions, vk_id)
        self._clear_raffle_screenshot_wait(int(vk_id))
        self._raffle_photo_burst.pop(int(vk_id), None)
        self.raffle_msg_attachment.pop(int(peer_id), None)

        entry = raffle_entry_link(self.settings)
        await self._send_text(
            peer_id,
            (
                "Розыгрыш сброшен для тебя ✅\n\n"
                "• флаг использован: сброшен\n"
                f"• отменено броней: {stats.get('bookings_cancelled', 0)}\n"
                f"• снято заявок на модерации: {stats.get('submissions_cancelled', 0)}\n\n"
                "Можно снова открыть по ссылке:\n"
                f"{entry}\n\n"
                "После перехода напиши любое сообщение или нажми «Начать» — "
                "иначе VK не передаст параметр ссылки."
            ),
            replace_nav=False,
        )

    def _resolve_raffle_screenshot_kind(self, vk_id: int) -> str | None:
        """kind из памяти или БД (после отказа модератором / рестарта VK-бота)."""
        from bot.db.crud import get_raffle_vk_awaiting_screenshot

        session = self.raffle_sessions.get(int(vk_id)) or {}
        kind = session.get("kind") if session.get("screen_requested") else None
        if kind in {"post", "review"}:
            return kind
        kind = get_raffle_vk_awaiting_screenshot(int(vk_id))
        if kind in {"post", "review"}:
            self.raffle_sessions[int(vk_id)] = {
                "kind": kind,
                "screen_requested": True,
            }
            return kind
        return None

    async def _send_raffle_dates(
        self,
        peer_id: int,
        vk_id: int,
        *,
        page: int = 0,
        edit: bool = False,
    ) -> None:
        events = await vk_raffle.future_best_events()
        dates = sorted(
            {e["date"] for e in events},
            key=lambda d: datetime.strptime(d, "%d.%m.%Y"),
        )
        if not dates:
            await self._send_text(
                peer_id,
                "<b>Отлично</b>, подписка на сообщество есть 🙌\n\n"
                "Пока нет доступных дат для <b>бесплатного билета</b> 😔 Загляни позже!",
                keyboard=self._main_menu_kb(vk_id),
            )
            return
        text = vk_raffle.SUB_OK_DATES_TEXT
        try:
            keyboard = vk_raffle.dates_keyboard(dates, page=page)
        except Exception:
            logger.exception("raffle dates_keyboard failed vk_id=%s", vk_id)
            await self._send_text(
                peer_id,
                text + "\n\nНе удалось показать кнопки дат. Напиши менеджеру.",
            )
            return
        # Без картинки: вложение + inline keyboard у VK иногда уходит без кнопок.
        peer = int(peer_id)
        existing = self.peer_dates_message_ids.get(peer)
        if edit:
            # Важно: даты мог прислать TG-бот — message_id у VK-бота нет,
            # тогда листаем по cmid кнопки (иначе уйдёт второе сообщение).
            ok = await self._edit_card(
                peer_id,
                text,
                stored_message_id=existing,
                keyboard=keyboard,
                attachment=None,
            )
            if ok:
                if existing:
                    self.peer_dates_message_ids[peer] = int(existing)
                return
            logger.warning(
                "Raffle dates edit failed peer_id=%s msg_id=%s cmid=%s — send once",
                peer_id,
                existing,
                self._callback_cmid(peer_id),
            )
        mid = await self._send_text(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=None,
        )
        if mid:
            self.peer_dates_message_ids[peer] = int(mid)

    async def _send_raffle_date(self, peer_id: int, vk_id: int, date: str) -> None:
        await self._disable_callback_buttons(peer_id, vk_raffle.SUB_OK_DATES_TEXT)
        self._clear_dates_card(peer_id)

        events = [e for e in await vk_raffle.future_best_events() if e.get("date") == date]
        if not events:
            await self._send_text(peer_id, "Эта дата уже недоступна. Выбери другую 👇")
            await self._send_raffle_dates(peer_id, vk_id, edit=False)
            return
        if len(events) == 1:
            await self._send_raffle_event(peer_id, vk_id, events[0]["id"])
            return
        await self._send_text(
            peer_id,
            f"Шоу на {format_date(date)} 👇",
            keyboard=vk_raffle.events_keyboard(events, date),
            replace_nav=False,
        )

    async def _send_raffle_event(self, peer_id: int, vk_id: int, event_id: Any) -> None:
        try:
            eid = int(event_id)
        except (TypeError, ValueError):
            await self._send_text(peer_id, "Мероприятие недоступно.")
            return
        event = next(
            (e for e in await vk_raffle.future_best_events() if int(e.get("id") or 0) == eid),
            None,
        )
        if not event:
            await self._send_text(peer_id, "Мероприятие недоступно.")
            return
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            vk_raffle.event_card_text(event),
            keyboard=vk_raffle.event_card_keyboard(eid),
            attachment=attachment,
        )

    async def _start_raffle_booking(self, peer_id: int, vk_id: int, event_id: Any) -> None:
        ok, reason, booking_id = vk_raffle.can_enter_raffle(vk_id)
        if not ok:
            await self._send_text(
                peer_id,
                reason,
                keyboard=vk_raffle.blocked_keyboard(booking_id),
            )
            return
        try:
            eid = int(event_id)
        except (TypeError, ValueError):
            await self._send_text(peer_id, "Мероприятие недоступно.")
            return
        event = next(
            (e for e in await vk_raffle.future_best_events() if int(e.get("id") or 0) == eid),
            None,
        )
        if not event:
            await self._send_text(peer_id, "Мероприятие недоступно.")
            return

        warn = same_day_booking_warning(
            event_date=event.get("date") or "",
            vk_id=vk_id,
        )
        if warn:
            await self._send_text(peer_id, warn)

        session = vk_booking.start_session(self.booking_sessions, vk_id, event)
        session["booking_format"] = "rozygrysh"
        session["event_format"] = "best"
        session["guests_fixed"] = 1
        self._track(vk_id, EVENT_BOOKING_START, props={"format": "rozygrysh"})
        if not await self._maybe_ask_pdn_consent(peer_id, vk_id, session):
            return
        await self._ask_name_or_phone_raffle(peer_id, vk_id, session)

    async def _ask_name_or_phone_raffle(self, peer_id: int, vk_id: int, session: dict) -> None:
        await self._ask_name(peer_id, vk_id, session)

    async def _send_raffle_start(self, peer_id: int, vk_id: int) -> None:
        from bot.vk.entry_dedupe import claim_flow_send, clear_flow_send

        if not claim_flow_send(int(vk_id), "raffle"):
            logger.info("Skip duplicate VK raffle start vk_id=%s", vk_id)
            return
        self._track(vk_id, EVENT_RAFFLE_ENTER)
        ok, reason, booking_id = vk_raffle.can_enter_raffle(vk_id)
        if not ok:
            clear_flow_send(int(vk_id), "raffle")
            await self._send_text(
                peer_id,
                reason,
                keyboard=vk_raffle.blocked_keyboard(booking_id),
            )
            return
        self._clear_raffle_screenshot_wait(vk_id)
        start_att = await self._ensure_cover_attachment(peer_id)
        self._remember_raffle_attachment(peer_id, start_att)
        try:
            await self._send_text(
                peer_id,
                vk_raffle.start_text(self.settings.community_link),
                keyboard=vk_raffle.start_keyboard(),
                attachment=start_att,
                replace_nav=False,
            )
        except Exception:
            clear_flow_send(int(vk_id), "raffle")
            raise

    async def _send_raffle_review(self, peer_id: int) -> None:
        attachments: list[str] = []
        for key in ("rozygrysh_otzyv_1", "rozygrysh_otzyv_2"):
            att = await self._ensure_cover_attachment(peer_id, key)
            if att:
                attachments.append(att)
        # Картинки-примеры отдельным сообщением — не пропадают при снятии кнопок с текста.
        if attachments:
            await self._send_text(
                peer_id,
                "Пример, какие кнопочки нажать на отзыве 👆",
                attachment=",".join(attachments),
                replace_nav=False,
            )
        else:
            logger.warning("VK raffle review photos missing peer_id=%s", peer_id)
        self._remember_raffle_attachment(peer_id, None)
        await self._send_text(
            peer_id,
            vk_raffle.REVIEW_TEXT,
            keyboard=vk_raffle.review_keyboard(),
            replace_nav=False,
            dont_parse_links=True,
        )

    async def _send_raffle_screen_wait(self, peer_id: int) -> int | None:
        try:
            return await self._send_text(
                peer_id,
                vk_raffle.SCREEN_WAIT_TEXT,
                replace_nav=False,
            )
        except Exception:
            logger.exception("Failed to send VK raffle screen wait peer_id=%s", peer_id)
            return None

    async def _finish_raffle_screen_wait(
        self,
        peer_id: int,
        wait_id: int | None,
        text: str,
    ) -> None:
        if wait_id:
            try:
                await self._safe_delete_messages(peer_id, [int(wait_id)])
            except Exception:
                logger.exception(
                    "Failed to delete VK raffle screen wait peer_id=%s", peer_id
                )
        await self._send_text(peer_id, text, replace_nav=False)

    async def _handle_raffle_screenshot(
        self,
        peer_id: int,
        vk_id: int,
        message: dict[str, Any],
    ) -> None:
        kind = self._resolve_raffle_screenshot_kind(vk_id)
        if kind not in {"post", "review"}:
            self._clear_raffle_screenshot_wait(vk_id)
            return
        try:
            await self._deliver_raffle_screenshot(peer_id, vk_id, message, kind)
        except Exception:
            logger.exception("VK raffle screenshot failed vk_id=%s", vk_id)
            self._arm_raffle_screenshot(vk_id, kind)
            await self._send_text(
                peer_id,
                "Не удалось отправить скрин. Пришли фото ещё раз одним фото 👇",
            )

    async def _deliver_raffle_screenshot(
        self,
        peer_id: int,
        vk_id: int,
        message: dict[str, Any],
        kind: str,
    ) -> None:
        from aiogram.types import BufferedInputFile

        from bot.db.crud import (
            cancel_raffle_submission,
            create_raffle_submission,
            ensure_raffle_tables,
            get_pending_raffle_submission,
        )
        from bot.services.raffle_moderation import send_to_moderation

        url, ref = vk_raffle.extract_photo_from_message(message)
        if ref == "album":
            text = (
                vk_raffle.ALBUM_TEXT_REVIEW
                if kind == "review"
                else vk_raffle.ALBUM_TEXT_POST
            )
            await self._send_text(peer_id, text)
            return
        if not url:
            # Нет фото — если есть осмысленный текст, пусть уйдёт в help; иначе подсказка.
            text = (message.get("text") or "").strip()
            if text and is_meaningful_free_text(text):
                await self._handle_unknown_free_text(peer_id, vk_id, text)
            else:
                await self._send_text(peer_id, vk_raffle.NOT_IMAGE_TEXT)
            return

        # Несколько сообщений с фото подряд (VK часто шлёт альбом отдельными message_new).
        now = time.monotonic()
        last_burst = self._raffle_photo_burst.get(int(vk_id)) or 0.0
        if now - last_burst < 8.0:
            text = (
                vk_raffle.ALBUM_TEXT_REVIEW
                if kind == "review"
                else vk_raffle.ALBUM_TEXT_POST
            )
            await self._send_text(peer_id, text)
            return
        self._raffle_photo_burst[int(vk_id)] = now

        ensure_raffle_tables()
        pending = get_pending_raffle_submission(vk_id=vk_id)
        if pending:
            if not pending[4]:
                cancel_raffle_submission(pending[0], reason="stale_undelivered")
            else:
                self._clear_raffle_screenshot_wait(vk_id)
                await self._send_text(peer_id, vk_raffle.PENDING_SCREEN_TEXT)
                return

        # Сразу снимаем ожидание — повтор/гонка не отправят второй скрин.
        self._clear_raffle_screenshot_wait(vk_id)

        wait_id = await self._send_raffle_screen_wait(peer_id)
        try:
            try:
                image_bytes = await vk_raffle.download_screenshot_bytes(url)
            except Exception:
                logger.exception("Failed to download VK raffle screenshot vk_id=%s", vk_id)
                self._arm_raffle_screenshot(vk_id, kind)
                await self._finish_raffle_screen_wait(
                    peer_id,
                    wait_id,
                    "Не удалось скачать скрин. Пришли фото ещё раз 👇",
                )
                wait_id = None
                return

            try:
                full_name = await self.client.get_user_display_name(vk_id) or "Гость"
            except Exception:
                logger.exception("Failed to load VK name for raffle vk_id=%s", vk_id)
                full_name = "Гость"

            photo_ref = ref or f"vk_bytes:{vk_id}"
            try:
                submission_id = create_raffle_submission(
                    None,
                    None,
                    full_name,
                    kind,
                    photo_ref,
                    vk_id=vk_id,
                    source_chat_id=peer_id,
                    source_message_id=message.get("id"),
                )
            except Exception:
                logger.exception("Failed to create VK raffle submission vk_id=%s", vk_id)
                self._arm_raffle_screenshot(vk_id, kind)
                await self._finish_raffle_screen_wait(
                    peer_id,
                    wait_id,
                    "Не удалось отправить скрин на проверку. Попробуй позже или напиши менеджеру.",
                )
                wait_id = None
                return

            self._track(
                vk_id,
                EVENT_RAFFLE_SCREENSHOT,
                props={"kind": kind, "submission_id": submission_id},
            )

            photo = BufferedInputFile(image_bytes, filename=f"raffle_{submission_id}.jpg")
            sent_ok = await send_to_moderation(
                submission_id,
                None,
                None,
                full_name,
                kind,
                photo,
                vk_id=vk_id,
            )
            if sent_ok:
                await self._finish_raffle_screen_wait(
                    peer_id, wait_id, vk_raffle.SCREEN_OK_TEXT
                )
                wait_id = None
                return

            cancel_raffle_submission(submission_id, reason="moderation_send_failed")
            self._arm_raffle_screenshot(vk_id, kind)
            await self._finish_raffle_screen_wait(
                peer_id,
                wait_id,
                "Не удалось отправить скрин менеджеру 😔\nПришли скрин ещё раз одним фото.",
            )
            wait_id = None
        finally:
            if wait_id:
                try:
                    await self._safe_delete_messages(peer_id, [int(wait_id)])
                except Exception:
                    logger.exception(
                        "Failed to delete VK raffle screen wait peer_id=%s", peer_id
                    )

    async def _handle_unknown_free_text(self, peer_id: int, vk_id: int, text: str) -> None:
        # Как в TG: ≥10 символов → в HELP_CHAT без отбивки клиенту.
        if not is_meaningful_free_text(text):
            return
        self._track(vk_id, EVENT_HELP_QUESTION, props={"chars": len(text.strip())})
        await self._forward_vk_help_question(vk_id, text)

    async def _forward_vk_help_question(self, vk_id: int, text: str) -> bool:
        """Карточка в Telegram HELP_CHAT + запись help_requests (как TG /help)."""
        try:
            help_chat_id = int(HELP_CHAT_ID) if HELP_CHAT_ID else 0
        except (TypeError, ValueError):
            help_chat_id = 0
        if not BOT_TOKEN or not help_chat_id:
            return False

        ensure_help_tables()
        phone = ""
        try:
            phone = get_last_phone(vk_id=vk_id) or ""
        except Exception:
            logger.exception("Failed to load phone for VK help vk_id=%s", vk_id)

        from bot.handlers.start import _help_card_text

        try:
            await self._ensure_user(int(vk_id))
        except Exception:
            pass
        full_name = self._vk_name_cache.get(int(vk_id)) or ""

        body = _help_card_text(
            telegram_id=None,
            full_name=full_name or None,
            username=None,
            question=text.strip(),
            phone=phone or None,
            vk_id=int(vk_id),
        )
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        try:
            from bot.utils.telegram_relay import telegram_aiohttp_post_json

            data = await telegram_aiohttp_post_json(
                url,
                json_body={
                    "chat_id": help_chat_id,
                    "text": body,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=aiohttp.ClientTimeout(total=15),
                source="vk_help",
            )
            if not data.get("ok"):
                logger.warning("TG help forward failed for VK vk_id=%s: %s", vk_id, data)
                return False
            message_id = ((data.get("result") or {}) or {}).get("message_id")
            if not message_id:
                logger.warning("TG help forward without message_id vk_id=%s: %s", vk_id, data)
                return False
            create_help_request(
                None,
                None,
                full_name or None,
                text.strip(),
                help_chat_id,
                int(message_id),
                vk_id=int(vk_id),
            )
            return True
        except Exception:
            logger.exception("TG help forward error for VK vk_id=%s", vk_id)
            return False

    async def _send_venues(self, peer_id: int) -> None:
        self.peer_venues_message_ids.pop(int(peer_id), None)
        await self._send_text(
            peer_id,
            VENUES_INTRO_TEXT,
            keyboard=_venues_intro_keyboard(),
        )

    async def _send_venue_card(self, peer_id: int, index: int = 0, *, edit: bool = False) -> None:
        """Карусель из 3 карточек площадок — как в TG («Смотреть ещё»)."""
        if not VENUE_CARDS:
            await self._send_text(peer_id, "Пока нет карточек площадок.", keyboard=self._main_menu_kb(peer_id))
            return
        index = int(index or 0) % len(VENUE_CARDS)
        card = VENUE_CARDS[index]
        text = card.get("fallback_html") or ""
        keyboard = _venues_card_keyboard(index)
        key = _venue_card_attachment_key(card)
        from bot.vk.media import resolve_local_image_attachment

        attachment = await resolve_local_image_attachment(
            self.client,
            peer_id,
            key=key,
            file_name=str(card.get("file") or ""),
            cache=self.images,
        )
        peer = int(peer_id)
        existing_id = self.peer_venues_message_ids.get(peer)

        if edit and await self._edit_card(
            peer_id,
            text,
            stored_message_id=existing_id,
            keyboard=keyboard,
            attachment=attachment or None,
        ):
            if existing_id:
                self.peer_venues_message_ids[peer] = int(existing_id)
            return
        if edit and (existing_id or self._callback_cmid(peer_id)):
            logger.warning(
                "Venue card edit failed peer_id=%s msg_id=%s cmid=%s, falling back to send",
                peer_id,
                existing_id,
                self._callback_cmid(peer_id),
            )

        mid = await self._send_text(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=attachment,
        )
        if mid:
            self.peer_venues_message_ids[peer] = int(mid)

    async def _send_check_dates(self, peer_id: int, page: int = 0, *, edit: bool = False) -> None:
        self.peer_context[peer_id] = "check"
        logger.info("Loading check dates for peer_id=%s page=%s", peer_id, page)
        try:
            events = await self._load_public_check_events()
        except Exception:
            logger.exception("Failed to load check events")
            self._clear_dates_card(peer_id)
            await self.client.send_message(
                peer_id,
                "Не удалось загрузить даты. Попробуй ещё раз через минуту.",
                keyboard=event_search_keyboard(
                    "check_date_page",
                    "check_venues",
                    dates_label="📅 Выбрать по дате",
                    venues_label="📍 Выбор по площадке",
                ),
            )
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        if not dates:
            self._clear_dates_card(peer_id)
            await self.client.send_message(peer_id, "Пока нет актуальных дат.", keyboard=self._main_menu_kb(peer_id))
            return
        max_page = max(0, (len(dates) - 1) // DATES_PAGE_SIZE)
        page = max(0, min(int(page or 0), max_page))
        keyboard = _dates_keyboard(dates, "check_date", page, "main_menu", venues_cmd="check_venues")
        self._track(peer_id, EVENT_BROWSE_DATES, props={"format": "proverka", "page": page})
        await self._send_or_edit_dates_card(
            peer_id,
            "Проверка материала. Выбирай дату:",
            keyboard=keyboard,
            edit=edit,
        )
        logger.info("Sent check dates: %s items page=%s", len(dates), page)

    async def _send_check_venues(self, peer_id: int) -> None:
        self.peer_context[peer_id] = "check"
        events = await self._load_public_check_events()
        venues = sorted({e["location"] for e in events if e.get("location")})
        if not venues:
            await self.client.send_message(peer_id, "Пока нет актуальных площадок.", keyboard=self._main_menu_kb(peer_id))
            return
        await self._send_text(
            peer_id,
            "Выбирай площадку:",
            keyboard=_venues_keyboard(venues, "check_venue", "check_date_page"),
            attachment=await self._ensure_cover_attachment(peer_id),
        )
        self._track(peer_id, EVENT_BROWSE_VENUES, props={"format": "proverka"})

    async def _send_check_venue(self, peer_id: int, venue: str, *, vk_id: int | None = None) -> None:
        events = sorted(
            [e for e in await self._load_public_check_events() if e.get("location") == venue],
            key=lambda e: datetime.strptime(e["date"], "%d.%m.%Y"),
        )
        if not events:
            await self.client.send_message(peer_id, "На этой площадке пока нет актуальных дат.", keyboard=self._main_menu_kb(peer_id))
            return
        if len(events) == 1:
            await self._send_check_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        await self._send_text(
            peer_id,
            f"Мероприятия в {venue}",
            keyboard=_venue_dates_keyboard(dates, "check_venue_date", venue, "check_venues"),
            attachment=await self._ensure_cover_attachment(peer_id),
        )

    async def _send_check_venue_date(
        self,
        peer_id: int,
        venue: str,
        date: str,
        *,
        vk_id: int | None = None,
    ) -> None:
        events = sorted(
            [
                e
                for e in await self._load_public_check_events()
                if e.get("location") == venue and e.get("date") == date
            ],
            key=lambda e: e.get("time") or "",
        )
        if not events:
            await self.client.send_message(peer_id, "Эта дата уже недоступна.")
            await self._send_check_venues(peer_id)
            return
        if len(events) == 1:
            await self._send_check_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"Шоу на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "check_event", "check_venue", venue=venue),
            attachment=await self._ensure_cover_attachment(peer_id),
        )

    async def _send_check_date(self, peer_id: int, date: str, *, vk_id: int | None = None) -> None:
        events = [e for e in await self._load_public_check_events() if e["date"] == date]
        if not events:
            await self.client.send_message(peer_id, "Эта дата уже недоступна.", keyboard=self._main_menu_kb(peer_id))
            return
        if len(events) == 1:
            await self._send_check_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"Шоу на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "check_event", "check"),
            attachment=await self._ensure_cover_attachment(peer_id),
        )

    async def _send_check_event(self, peer_id: int, event_id: Any, *, vk_id: int | None = None) -> None:
        event = next((e for e in await self._load_public_check_events() if str(e["id"]) == str(event_id)), None)
        if not event:
            await self.client.send_message(peer_id, "Мероприятие уже недоступно.", keyboard=self._main_menu_kb(peer_id))
            return
        user_id = vk_id or peer_id
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "proverka",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
            },
        )
        kb = VKKeyboardBuilder(inline=True)
        kb.button("Забронировать", _payload("check_booking_start", event_id=event["id"]), color="primary")
        kb.button("Правила бронирования", _payload("booking_rules", event_id=event["id"]))
        browse = self.peer_browse.get(peer_id, "date")
        venue = (event.get("location") or "").strip()
        if browse == "venue" and venue:
            # Путь «по площадкам» → список дат этой площадки, не общий календарь.
            kb.button("Назад", _payload("check_venue", venue=venue))
        else:
            kb.button("Назад к датам", _payload("check_date_page"))
        kb.adjust(1)
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            _event_text(event),
            keyboard=kb.as_json(),
            attachment=attachment,
        )

    async def _send_best_dates(self, peer_id: int, page: int = 0, *, edit: bool = False) -> None:
        self.peer_context[peer_id] = "best"
        logger.info("Loading BEST dates for peer_id=%s page=%s", peer_id, page)
        try:
            events = await self._load_events("best")
        except Exception:
            logger.exception("Failed to load BEST events")
            self._clear_dates_card(peer_id)
            hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
            extra = {"bdl": 1} if hide_menu else {}
            await self.client.send_message(
                peer_id,
                "Не удалось загрузить даты. Попробуй ещё раз через минуту.",
                keyboard=event_search_keyboard(
                    "best_date_page",
                    "best_venues",
                    dates_label="📅 Выбрать по дате",
                    venues_label="📍 Выбор по площадке",
                    include_menu=not hide_menu,
                    payload_extra=extra or None,
                ),
            )
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
        extra = {"bdl": 1} if hide_menu else {}
        if not dates:
            self._clear_dates_card(peer_id)
            if hide_menu:
                await self.client.send_message(peer_id, "Пока нет актуальных мероприятий BEST.")
            else:
                await self.client.send_message(
                    peer_id,
                    "Пока нет актуальных мероприятий BEST.",
                    keyboard=self._main_menu_kb(peer_id),
                )
            return
        max_page = max(0, (len(dates) - 1) // DATES_PAGE_SIZE)
        page = max(0, min(int(page or 0), max_page))
        keyboard = _dates_keyboard(
            dates,
            "best_date",
            page,
            "main_menu",
            venues_cmd="best_venues",
            payload_extra=extra or None,
            include_back=not hide_menu,
        )
        self._track(peer_id, EVENT_BROWSE_DATES, props={"format": "best", "page": page})
        await self._send_or_edit_dates_card(
            peer_id,
            "StandUp BEST. Выбирай дату:",
            keyboard=keyboard,
            edit=edit,
        )
        logger.info("Sent BEST dates: %s items page=%s", len(dates), page)

    async def _send_best_venues(self, peer_id: int) -> None:
        self.peer_context[peer_id] = "best"
        self.peer_carousel_message_ids.pop(int(peer_id), None)
        events = await self._load_events("best")
        venues = sorted({e["location"] for e in events if e.get("location")})
        hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
        extra = {"bdl": 1} if hide_menu else {}
        if not venues:
            if hide_menu:
                await self.client.send_message(peer_id, "Пока нет актуальных площадок BEST.")
            else:
                await self.client.send_message(
                    peer_id, "Пока нет актуальных площадок BEST.", keyboard=self._main_menu_kb(peer_id)
                )
            return
        await self._send_text(
            peer_id,
            "BEST: выбирай площадку:",
            keyboard=_venues_keyboard(
                venues,
                "best_venue",
                "best_date_page",
                include_menu=not hide_menu,
                payload_extra=extra or None,
            ),
            attachment=await self._ensure_cover_attachment(peer_id),
        )
        self._track(peer_id, EVENT_BROWSE_VENUES, props={"format": "best"})

    async def _best_venue_events(self, venue: str) -> list[dict[str, Any]]:
        return sorted(
            [e for e in await self._load_events("best") if e.get("location") == venue],
            key=lambda e: datetime.strptime(f"{e['date']} {e.get('time') or '00:00'}", "%d.%m.%Y %H:%M"),
        )

    async def _send_best_venue(self, peer_id: int, venue: str, *, vk_id: int | None = None) -> None:
        events = await self._best_venue_events(venue)
        if not events:
            await self.client.send_message(
                peer_id,
                "На этой площадке пока нет актуальных BEST.",
                keyboard=self._main_menu_kb(peer_id),
            )
            return
        await self._send_best_venue_carousel(peer_id, venue, 0, vk_id=vk_id, edit=False)

    async def _send_best_venue_carousel(
        self,
        peer_id: int,
        venue: str,
        index: int = 0,
        *,
        vk_id: int | None = None,
        edit: bool = False,
    ) -> None:
        # Не путаем с каруселью «Мои брони».
        self.peer_my_bookings_message_ids.pop(int(peer_id), None)
        events = await self._best_venue_events(venue)
        if not events:
            self.peer_carousel_message_ids.pop(int(peer_id), None)
            await self.client.send_message(
                peer_id,
                "На этой площадке пока нет актуальных BEST.",
                keyboard=self._main_menu_kb(peer_id),
            )
            return
        index = max(0, min(int(index or 0), len(events) - 1))
        event = events[index]
        user_id = vk_id or peer_id
        payment_url = event.get("payment_url") or ""
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "best",
                "browse": "venue",
                "carousel": True,
                "index": index,
                "total": len(events),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
                "has_payment": bool(payment_url),
            },
        )
        text = _best_event_text_vk(event)
        hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
        extra = {"bdl": 1} if hide_menu else {}
        keyboard = _best_carousel_keyboard(
            venue,
            index,
            len(events),
            payment_url=payment_url,
            manager_link=self.settings.manager_link,
            include_menu=not hide_menu,
            payload_extra=extra or None,
        )
        attachment = await self._event_poster_attachment(peer_id, event)
        if not attachment and not (event.get("image") or "").strip():
            logger.warning(
                "BEST event has empty image_url event_id=%s date=%s location=%s",
                event.get("id"),
                event.get("date"),
                event.get("location"),
            )
        elif not attachment:
            logger.warning(
                "BEST poster attach failed event_id=%s image=%s",
                event.get("id"),
                (event.get("image") or "")[:120],
            )
        peer = int(peer_id)
        existing_id = self.peer_carousel_message_ids.pop(peer, None)
        if existing_id:
            try:
                await self._safe_delete_messages(peer_id, [int(existing_id)])
            except Exception:
                logger.exception(
                    "Failed to delete old BEST carousel card peer_id=%s id=%s",
                    peer_id,
                    existing_id,
                )
        mid = await self._send_text(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=attachment,
            replace_nav=True,
        )
        if mid:
            self.peer_carousel_message_ids[peer] = int(mid)
        elif attachment:
            # send_text при replace_nav+edit может вернуть None — запомним cmid нельзя;
            # главное что карточка с фото ушла.
            logger.warning(
                "BEST carousel send returned no message_id peer_id=%s has_att=%s edit=%s",
                peer_id,
                bool(attachment),
                edit,
            )

    async def _send_best_date(self, peer_id: int, date: str, *, vk_id: int | None = None) -> None:
        events = [e for e in await self._load_events("best") if e["date"] == date]
        hide_menu = bool(self.peer_best_from_deeplink.get(int(peer_id)))
        extra = {"bdl": 1} if hide_menu else {}
        if not events:
            if hide_menu:
                await self.client.send_message(peer_id, "Эта дата уже недоступна.")
            else:
                await self.client.send_message(
                    peer_id, "Эта дата уже недоступна.", keyboard=self._main_menu_kb(peer_id)
                )
            return
        if len(events) == 1:
            await self._send_best_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"BEST на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "best_event", "best", **extra),
            attachment=await self._ensure_cover_attachment(peer_id),
        )

    async def _send_best_event(self, peer_id: int, event_id: Any, *, vk_id: int | None = None) -> None:
        event = next((e for e in await self._load_events("best") if str(e["id"]) == str(event_id)), None)
        if not event:
            await self.client.send_message(peer_id, "Мероприятие уже недоступно.", keyboard=self._main_menu_kb(peer_id))
            return
        user_id = vk_id or peer_id
        payment_url = event.get("payment_url") or ""
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "best",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
                "has_payment": bool(payment_url),
            },
        )
        kb = VKKeyboardBuilder(inline=True)
        if payment_url:
            kb.button("Купить билет", link=payment_url)
        else:
            kb.button("Задать вопрос менеджеру", link=self.settings.manager_link)
        kb.button("Назад к датам", _payload("best_date_page"))
        kb.adjust(1)
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            _best_event_text_vk(event),
            keyboard=kb.as_json(),
            attachment=attachment,
        )

    async def _send_hitloto_dates(
        self,
        peer_id: int,
        page: int = 0,
        *,
        entry: bool = False,
        edit: bool = False,
    ) -> None:
        self.peer_context[peer_id] = "hitloto"
        try:
            events = await self._load_events("hitloto")
        except Exception:
            logger.exception("Failed to load Hitloto events")
            self._clear_dates_card(peer_id)
            await self.client.send_message(
                peer_id,
                "Не удалось загрузить даты. Попробуй ещё раз через минуту.",
                keyboard=paid_formats_keyboard(),
            )
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        if not dates:
            self._clear_dates_card(peer_id)
            kb = VKKeyboardBuilder(inline=True)
            kb.button("Задать вопрос менеджеру", link=self.settings.manager_link)
            kb.button("В главное меню", _payload("main_menu"))
            kb.adjust(1)
            await self.client.send_message(
                peer_id,
                "Пока нет актуальных мероприятий Хитлото. Можно уточнить расписание у менеджера.",
                keyboard=kb.as_json(),
            )
            return
        max_page = max(0, (len(dates) - 1) // DATES_PAGE_SIZE)
        page = max(0, min(int(page or 0), max_page))
        text = HITLOTO_ENTRY_TEXT if entry else "Выбирай дату 👇"
        keyboard = _dates_keyboard(dates, "hitloto_date", page, "main_menu")
        await self._send_or_edit_dates_card(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=await self._ensure_cover_attachment(peer_id, "hitloto_start"),
            edit=edit,
        )

    async def _send_hitloto_date(self, peer_id: int, date: str, *, vk_id: int | None = None) -> None:
        events = [e for e in await self._load_events("hitloto") if e["date"] == date]
        if not events:
            await self.client.send_message(peer_id, "Эта дата уже недоступна.", keyboard=self._main_menu_kb(peer_id))
            return
        if len(events) == 1:
            await self._send_hitloto_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"Хитлото на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "hitloto_event", "hitloto"),
            attachment=await self._ensure_cover_attachment(peer_id, "hitloto_start"),
        )

    async def _send_hitloto_event(self, peer_id: int, event_id: Any, *, vk_id: int | None = None) -> None:
        event = next((e for e in await self._load_events("hitloto") if str(e["id"]) == str(event_id)), None)
        if not event:
            await self.client.send_message(peer_id, "Мероприятие уже недоступно.", keyboard=self._main_menu_kb(peer_id))
            return
        user_id = vk_id or peer_id
        payment_url = event.get("payment_url") or ""
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "hitloto",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
                "has_payment": bool(payment_url),
            },
        )
        kb = VKKeyboardBuilder(inline=True)
        if payment_url:
            kb.button("Купить билет", link=payment_url)
        else:
            kb.button("Задать вопрос менеджеру", link=self.settings.manager_link)
        kb.button("Назад к датам", _payload("hitloto_date_page"))
        kb.adjust(1)
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            _hitloto_event_text_vk(event),
            keyboard=kb.as_json(),
            attachment=attachment,
        )

    async def _send_elka_dates(
        self,
        peer_id: int,
        page: int = 0,
        *,
        entry: bool = False,
        edit: bool = False,
    ) -> None:
        self.peer_context[peer_id] = "elka"
        try:
            events = await self._load_events("elka")
        except Exception:
            logger.exception("Failed to load Elka events")
            self._clear_dates_card(peer_id)
            await self.client.send_message(
                peer_id,
                "Не удалось загрузить даты. Попробуй ещё раз через минуту.",
                keyboard=paid_formats_keyboard(),
            )
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        if not dates:
            self._clear_dates_card(peer_id)
            kb = VKKeyboardBuilder(inline=True)
            kb.button("Задать вопрос менеджеру", link=self.settings.manager_link)
            kb.button("В главное меню", _payload("main_menu"))
            kb.adjust(1)
            await self.client.send_message(
                peer_id,
                "Пока нет актуальных мероприятий Елка для взрослых. Можно уточнить расписание у менеджера.",
                keyboard=kb.as_json(),
            )
            return
        max_page = max(0, (len(dates) - 1) // DATES_PAGE_SIZE)
        page = max(0, min(int(page or 0), max_page))
        text = ELKA_ENTRY_TEXT if entry else "Выбирай дату 👇"
        keyboard = _dates_keyboard(dates, "elka_date", page, "main_menu")
        await self._send_or_edit_dates_card(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=await self._ensure_cover_attachment(peer_id, "elka_start"),
            edit=edit,
        )

    async def _send_elka_date(self, peer_id: int, date: str, *, vk_id: int | None = None) -> None:
        events = [e for e in await self._load_events("elka") if e["date"] == date]
        if not events:
            await self.client.send_message(peer_id, "Эта дата уже недоступна.", keyboard=self._main_menu_kb(peer_id))
            return
        if len(events) == 1:
            await self._send_elka_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"Елка для взрослых на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "elka_event", "elka"),
            attachment=await self._ensure_cover_attachment(peer_id, "elka_start"),
        )

    async def _send_elka_event(self, peer_id: int, event_id: Any, *, vk_id: int | None = None) -> None:
        event = next((e for e in await self._load_events("elka") if str(e["id"]) == str(event_id)), None)
        if not event:
            await self.client.send_message(peer_id, "Мероприятие уже недоступно.", keyboard=self._main_menu_kb(peer_id))
            return
        user_id = vk_id or peer_id
        payment_url = event.get("payment_url") or ""
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "elka",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
                "has_payment": bool(payment_url),
            },
        )
        kb = VKKeyboardBuilder(inline=True)
        if payment_url:
            kb.button("Купить билет", link=payment_url)
        else:
            kb.button("Задать вопрос менеджеру", link=self.settings.manager_link)
        kb.button("Назад к датам", _payload("elka_date_page"))
        kb.adjust(1)
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            _hitloto_event_text_vk(event),
            keyboard=kb.as_json(),
            attachment=attachment,
        )

    async def _send_residents_dates(
        self,
        peer_id: int,
        page: int = 0,
        *,
        entry: bool = False,
        edit: bool = False,
        vk_id: int | None = None,
        from_deep_link: bool | None = None,
        from_mailing: bool | None = None,
    ) -> None:
        self.peer_context[peer_id] = "residents"
        self.peer_browse[peer_id] = "date"
        if from_deep_link is not None:
            self.peer_residents_from_deeplink[peer_id] = bool(from_deep_link)
        if from_mailing is not None:
            self.peer_residents_from_mailing[peer_id] = bool(from_mailing)
        from_deeplink = self.peer_residents_from_deeplink.get(peer_id, False)
        from_mail = self.peer_residents_from_mailing.get(peer_id, False)
        if from_mail or from_deeplink:
            back_cmd, back_label = "residents_home", "В главное меню"
        else:
            back_cmd, back_label = "book", "◀️ Назад"
        if vk_id and entry:
            self._track(vk_id, EVENT_BRANCH_RESIDENTS)
        try:
            events = await self._load_events("residents")
        except Exception:
            logger.exception("Failed to load residents events")
            self._clear_dates_card(peer_id)
            await self.client.send_message(
                peer_id,
                "Не удалось загрузить даты. Попробуй ещё раз через минуту.",
                keyboard=free_formats_keyboard(),
            )
            return
        dates = sorted({e["date"] for e in events}, key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
        if not dates:
            self._clear_dates_card(peer_id)
            kb = VKKeyboardBuilder(inline=True)
            kb.button("В главное меню", _payload("main_menu"))
            kb.adjust(1)
            if from_mail:
                await self._send_text(
                    peer_id,
                    RESIDENTS_EMPTY_TEXT,
                    keyboard=kb.as_json(),
                    replace_nav=False,
                    force_new=True,
                )
            else:
                await self.client.send_message(
                    peer_id,
                    RESIDENTS_EMPTY_TEXT,
                    keyboard=kb.as_json(),
                )
            return
        max_page = max(0, (len(dates) - 1) // DATES_PAGE_SIZE)
        page = max(0, min(int(page or 0), max_page))
        text = RESIDENTS_ENTRY_TEXT if entry else "Выбирай дату 👇"
        payload_extra: dict[str, Any] | None = None
        if from_deeplink or from_mail:
            payload_extra = {}
            if from_deeplink:
                payload_extra["rdl"] = 1
            if from_mail:
                payload_extra["rml"] = 1
        keyboard = _dates_keyboard(
            dates,
            "residents_date",
            page,
            back_cmd,
            back_label=back_label,
            payload_extra=payload_extra,
        )
        if from_mail:
            peer = int(peer_id)
            existing_id = self.peer_dates_message_ids.pop(peer, None)
            if existing_id:
                try:
                    await self._safe_delete_messages(peer, [int(existing_id)])
                except Exception:
                    logger.exception(
                        "Failed to delete previous mailing dates card peer_id=%s",
                        peer_id,
                    )
            mid = await self._send_text(
                peer_id,
                text,
                keyboard=keyboard,
                replace_nav=False,
                force_new=True,
            )
            if mid:
                self.peer_dates_message_ids[peer] = int(mid)
            return
        await self._send_or_edit_dates_card(
            peer_id,
            text,
            keyboard=keyboard,
            attachment=await self._ensure_cover_attachment(peer_id, "residents_start"),
            edit=edit,
        )

    async def _send_residents_date(self, peer_id: int, date: str, *, vk_id: int | None = None) -> None:
        events = [e for e in await self._load_events("residents") if e["date"] == date]
        if not events:
            await self.client.send_message(
                peer_id,
                "Эта дата уже недоступна.",
                keyboard=free_formats_keyboard(),
            )
            return
        if len(events) == 1:
            await self._send_residents_event(peer_id, events[0]["id"], vk_id=vk_id or peer_id)
            return
        await self._send_text(
            peer_id,
            f"Резиденты на {_date_label(date)}:",
            keyboard=_events_keyboard(events, "residents_event", "residents"),
        )

    async def _send_residents_event(self, peer_id: int, event_id: Any, *, vk_id: int | None = None) -> None:
        event = next(
            (e for e in await self._load_events("residents") if str(e["id"]) == str(event_id)),
            None,
        )
        if not event:
            await self.client.send_message(
                peer_id,
                "Мероприятие уже недоступно.",
                keyboard=self._main_menu_kb(peer_id),
            )
            return
        user_id = vk_id or peer_id
        self._track(
            user_id,
            EVENT_SHOW_CARD,
            event_id=event.get("id"),
            props={
                "format": "residents",
                "browse": self.peer_browse.get(peer_id, "date"),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
            },
        )
        kb = VKKeyboardBuilder(inline=True)
        kb.button("Забронировать", _payload("check_booking_start", event_id=event["id"]), color="primary")
        kb.button("Правила бронирования", _payload("booking_rules", event_id=event["id"]))
        back_dates: dict[str, Any] = {"cmd": "residents_date_page"}
        if self.peer_residents_from_deeplink.get(peer_id):
            back_dates["rdl"] = 1
        if self.peer_residents_from_mailing.get(peer_id):
            back_dates["rml"] = 1
        kb.button("Назад к датам", back_dates)
        kb.adjust(1)
        attachment = await self._event_poster_attachment(peer_id, event)
        await self._send_text(
            peer_id,
            _event_text(event),
            keyboard=kb.as_json(),
            attachment=attachment,
        )

    async def _offline_gift_timer_loop(self) -> None:
        """Опрос due-таймеров офлайн-розыгрыша (напоминание / авто-join)."""
        while True:
            try:
                await self.process_due_offline_gift_timers()
            except Exception:
                logger.exception("Offline gift timer loop iteration failed")
            await asyncio.sleep(15)

    async def run(self) -> None:
        if EVENTS_SOURCE != "postgres" or not DATABASE_URL:
            raise RuntimeError(
                "VK bot requires EVENTS_SOURCE=postgres and DATABASE_URL. "
                "Google Sheets is not used for VK."
            )
        from bot.db.crud import ensure_offline_gift_tables

        ensure_offline_gift_tables()
        await self.client.ensure_long_poll_events()
        logger.info(
            "VK bot long polling started for group_id=%s events_source=%s",
            self.settings.group_id,
            EVENTS_SOURCE,
        )
        asyncio.create_task(self._offline_gift_timer_loop())
        async for update in self.client.long_poll():
            try:
                await self.handle_update(update)
            except Exception as exc:
                logger.exception("Failed to handle VK update")
                try:
                    from bot.utils.tech_alerts import (
                        MEANING_VK_UPDATE,
                        format_alert,
                        notify_tech_sync,
                    )

                    notify_tech_sync(
                        format_alert(
                            "VK bot: ошибка обработки обновления",
                            f"{type(exc).__name__}: {exc}",
                            source="standup-vk-bot",
                            meaning=MEANING_VK_UPDATE,
                        ),
                        key="vk_update_error",
                        throttle_sec=300,
                    )
                except Exception:
                    pass
