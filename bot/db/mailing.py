"""Mailing campaigns: schema, audience filters, queue CRUD."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, time, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from bot.config import BOOKINGS_SOURCE, DATABASE_URL
from bot.utils.elka_rehearsal import (
    ELKA_REHEARSAL_BOOKING_FORMAT,
    ELKA_REHEARSAL_DATE_ISO,
    ELKA_REHEARSAL_LOCATION_NEEDLE,
    ELKA_REHEARSAL_TIME,
)
from bot.utils.ticket import MSK, now_msk

logger = logging.getLogger(__name__)

BOOKING_STATUSES = ("booked", "confirmed", "cancelled", "annulled")
CHANNELS = ("telegram", "vkontakte", "both")
CAMPAIGN_STATUSES = ("draft", "queued", "running", "paused", "done", "cancelled")
# Не слать служебные аккаунты в массовых рассылках.
# @Nastya_Stand_Up сняли со skip 2026-12-21 — снова в аудитории.
MAIL_SKIP_USERNAMES = (
    "ccoverr",
    "jannajazz",
    "povarrrehka",
    "becccka",
    "aleskoz",
    "satanumrev",
)
# Постоянный skip, в том числе VK без username.
MAIL_SKIP_USER_IDS = (
    15119,
    17400,
    20471,
    61977,
    68329,
    39818,
    66925,
    68491,
)
# VK id на случай пустого username в users.
MAIL_SKIP_VK_IDS = (634138999, 153096962, 4239038)
# Тестовые получатели в админке (Ирина TG / VK).
MAILING_TEST_USER_IDS = {"telegram": 243, "vkontakte": 20622}
MAILING_PHOTO_MAX = 3


def campaign_photo_paths(campaign: dict | None) -> list[str]:
    """Up to three image paths: photo_paths JSON, else legacy photo_path."""
    campaign = campaign or {}
    raw = campaign.get("photo_paths")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    paths: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            path = str(item or "").strip()
            if path:
                paths.append(path)
    if not paths:
        one = str(campaign.get("photo_path") or "").strip()
        if one:
            paths.append(one)
    seen: set[str] = set()
    out: list[str] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        out.append(path)
        if len(out) >= MAILING_PHOTO_MAX:
            break
    return out


def mailing_error_is_vk_denied(error: str | None) -> bool:
    """VK refused the message: user has not allowed community DMs."""
    text = (error or "").strip().casefold()
    if not text or "contact not found" in text:
        return False
    return (
        "without permission" in text
        or "can't send" in text
        or "cant send" in text
        or " 901" in text
        or text.startswith("901")
    )


MAILING_TEMPLATE_SPECS = (
    {
        "key": "best_tg",
        "title": "BEST · Telegram",
        "channel": "telegram",
        "button_text": "",
        "followup_html": "",
        "uses_show": True,
        "body_html": (
            "Привет! 😊 Дарим 15 бесплатных билетов на {концерт} первым пятнадцати, "
            "написавшим в личку "
            '<a href="https://t.me/ccoverr?text=%D0%A5%D0%BE%D1%87%D1%83%20%D0%B1%D0%B8%D0%BB%D0%B5%D1%82">'
            "<b>@ccoverr</b></a> \"хочу билет\" !!!\n"
            "\n"
            "<b>Шоу {когда} в {время} в {площадка} ☝️</b>\n"
            "\n"
            "Пиши прямо сейчас, не откладывай 😊\n"
            "Посмотреть, кто сегодня выступает, можно в нашем канале 😊\n"
            "https://t.me/MoscowStandupShow"
        ),
    },
    {
        "key": "best_vk",
        "title": "BEST · VK",
        "channel": "vkontakte",
        "button_text": "Хочу билет",
        "uses_show": True,
        "body_html": (
            "Привет! 😊 Дарим 15 бесплатных билетов на {концерт_дата} первым пятнадцати, "
            "кто нажмет кнопку \"хочу билет\"!!!\n"
            "\n"
            "<b>Шоу в {время} в {площадка} ☝️</b>\n"
            "\n"
            "Нажимай кнопку прямо сейчас, не откладывай 😊\n"
            "Посмотреть, кто сегодня выступает, можно в нашем сообществе 😊\n"
            "<b>https://vk.ru/moscowstandupshow</b>"
        ),
        "followup_html": (
            "Здравствуйте, {начало_vk} 😊 \n"
            "\n"
            "{напишите_vk} Ваш номер телефона, имя и один билет нужен или два 😊\n"
            "Я внесу в списки, администратору на входе назовёте имя, он посадит 😊\n"
            "\n"
            "📍 Адрес {адрес}\n"
            "<b>Посещение мероприятия предполагает обязательный заказ минимум одной позиции по меню 🍽 ☝️😊</b>"
        ),
    },
    {
        "key": "hitloto_tg",
        "title": "Музлото · Telegram",
        "channel": "telegram",
        "button_text": "",
        "followup_html": "",
        "body_html": (
            "<b>Бесплатные билеты на музыкальное лото с комиком от Moscow StandUp Show!!</b>\n"
            "\n"
            "Привет!! СЕГОДНЯ, <b>01 августа в 20:30</b> пройдёт 🔥Хитлото by Moscow StandUp Show 🔥\n"
            "\n"
            "📍Адрес - TEMPLE (м.Курская) Нижний Сусальный переулок, дом 5, стр. 4а\n"
            "\n"
            "В программе розыгрыш билетов на стендап, сертификаты на массаж и квизы, "
            "подарки от заведения, и лучшие хиты всех времен!!! 🎼\n"
            "\n"
            "Вход бесплатный, но как и всегда, обязательное условие- заказ минимум одной "
            "позиции по меню заведения ☝️\n"
            "\n"
            "Чтобы попасть на мероприятие пиши в личку нашему менеджеру "
            '<a href="https://t.me/ccoverr?text=%D0%A5%D0%BE%D1%87%D1%83%20%D0%B1%D0%B8%D0%BB%D0%B5%D1%82">'
            "<b>@ccoverr</b></a> \"хочу билет\" !!!"
        ),
    },
    {
        "key": "hitloto_vk",
        "title": "Музлото · VK",
        "channel": "vkontakte",
        "button_text": "Хочу билет",
        "body_html": (
            "<b>Бесплатные билеты на музыкальное лото с комиком от Moscow StandUp Show!!</b>\n"
            "\n"
            "Привет!! СЕГОДНЯ, <b>01 августа в 20:30</b> пройдёт 🔥Хитлото by Moscow StandUp Show 🔥\n"
            "\n"
            "📍Адрес - TEMPLE (м.Курская) Нижний Сусальный переулок, дом 5, стр. 4а\n"
            "\n"
            "В программе розыгрыш билетов на стендап, сертификаты на массаж и квизы, "
            "подарки от заведения, и лучшие хиты всех времен!!! 🎼\n"
            "\n"
            "Вход бесплатный, но как и всегда, обязательное условие- заказ минимум одной "
            "позиции по меню заведения ☝️\n"
            "\n"
            "Чтобы попасть на мероприятие <b>нажми кнопку \"хочу билет\":</b>"
        ),
        "followup_html": (
            "Здравствуйте, начало сегодня в 20:30, успеваете? 😊 \n"
            "\n"
            "Если да, напишите Ваш номер телефона, имя и один билет нужен или два 😊\n"
            "Я внесу в списки, администратору на входе назовёте имя, он посадит 😊\n"
            "\n"
            "📍 Адрес TEMPLE (м.Курская) Нижний Сусальный переулок, дом 5, стр. 4а\n"
            "<b>Посещение мероприятия предполагает обязательный заказ минимум одной позиции по меню 🍽 ☝️😊</b>"
        ),
    },
)
MAILING_TEMPLATE_KEYS = tuple(item["key"] for item in MAILING_TEMPLATE_SPECS)
MAILING_SHOW_PLACEHOLDERS = (
    "{концерт_дата}",
    "{концерт}",
    "{начало_vk}",
    "{напишите_vk}",
    "{когда}",
    "{время}",
    "{площадка}",
    "{адрес}",
)
_WEEKDAY_SHORT = {
    "понедельник": "пн",
    "вторник": "вт",
    "среда": "ср",
    "четверг": "чт",
    "пятница": "пт",
    "суббота": "сб",
    "воскресенье": "вс",
    "monday": "пн",
    "tuesday": "вт",
    "wednesday": "ср",
    "thursday": "чт",
    "friday": "пт",
    "saturday": "сб",
    "sunday": "вс",
}
_MONTHS_GENITIVE = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}


def mailing_date_phrase(event_date: date | None, date_display: str = "") -> str:
    d = event_date
    if d is None:
        raw = (date_display or "").strip()
        try:
            d = datetime.strptime(raw, "%d.%m.%Y").date()
        except ValueError:
            return raw
    month = _MONTHS_GENITIVE.get(d.month)
    if not month:
        return date_display or d.isoformat()
    return f"{d.day} {month}"


def mailing_place_phrase(location: str = "", address: str = "") -> str:
    blob = f"{location or ''} {address or ''}".casefold()
    if "escobar" in blob:
        return "Эскобаре на м.Площадь Ильича"
    if "temple" in blob:
        return "Temple Bar на м.Курская"
    loc = (location or "").strip()
    if loc:
        return loc
    addr = (address or "").strip()
    return addr.split(",")[0].strip() if addr else "площадке"


def mailing_show_fields(event: dict, *, today: date | None = None) -> dict[str, str]:
    """Подстановки для шаблона BEST по записи афиши."""
    today = today or now_msk().date()
    date_iso = str(event.get("date_iso") or "").strip()
    event_date = None
    if date_iso:
        try:
            event_date = date.fromisoformat(date_iso)
        except ValueError:
            event_date = None
    is_today = event_date == today
    when = "сегодня" if is_today else mailing_date_phrase(event_date, event.get("date_display") or "")
    concert = "СЕГОДНЯШНИЙ концерт" if is_today else "концерт"
    concert_dated = "СЕГОДНЯШНИЙ концерт" if is_today else f"концерт {when}"
    time = str(event.get("time") or "").strip() or "20:00"
    place = mailing_place_phrase(event.get("location") or "", event.get("address") or "")
    address = str(event.get("address") or "").strip() or place
    if is_today:
        vk_start = f"начало в {time}, успеваете?"
        vk_ask = "Если да, напишите"
    else:
        vk_start = f"начало в {time}, {when}"
        vk_ask = "Напишите"
    return {
        "{концерт_дата}": concert_dated,
        "{концерт}": concert,
        "{начало_vk}": vk_start,
        "{напишите_vk}": vk_ask,
        "{когда}": when,
        "{время}": time,
        "{площадка}": place,
        "{адрес}": address,
    }


def apply_mailing_show_fields(text: str | None, fields: dict[str, str] | None) -> str:
    out = text or ""
    if not fields:
        return out
    for key in sorted(fields, key=len, reverse=True):
        out = out.replace(key, str(fields.get(key) or ""))
    return out


def ensure_best_placeholders(text: str | None) -> str:
    """Старые BEST-тексты с Эскобаром/20:00 переводим на плейсхолдеры."""
    out = text or ""
    if "{концерт}" not in out:
        out = out.replace("на СЕГОДНЯШНИЙ концерт", "на {концерт}")
    if "{площадка}" not in out:
        out = re.sub(
            r"Шоу сегодня в \d{1,2}:\d{2} в [^<\n]+",
            "Шоу {когда} в {время} в {площадка}",
            out,
            count=1,
        )
    if "начало {когда}" not in out:
        out = re.sub(
            r"начало сегодня в \d{1,2}:\d{2}",
            "начало {когда} в {время}",
            out,
            count=1,
        )
    if "{адрес}" not in out:
        out = re.sub(r"📍 Адрес [^\n<]+", "📍 Адрес {адрес}", out, count=1)
    return out


def ensure_best_vk_once(text: str | None) -> str:
    """В VK дата только в первой строке; followup зависит от «сегодня / не сегодня»."""
    out = ensure_best_placeholders(text)
    if "{концерт_дата}" not in out:
        out = out.replace("на {концерт}", "на {концерт_дата}")
    out = out.replace("Шоу {когда} в {время} в {площадка}", "Шоу в {время} в {площадка}")
    out = out.replace("начало {когда} в {время}", "начало в {время}")
    if "{начало_vk}" not in out:
        out = out.replace(
            "Здравствуйте, начало в {время}, успеваете?",
            "Здравствуйте, {начало_vk}",
        )
        out = out.replace("Здравствуйте, начало в {время}", "Здравствуйте, {начало_vk}")
    if "{напишите_vk}" not in out:
        if "Если да, напишите" in out:
            out = out.replace("Если да, напишите", "{напишите_vk}")
        elif "Напишите Ваш номер" in out:
            out = out.replace("Напишите Ваш номер", "{напишите_vk} Ваш номер")
    return out


def _weekday_short(value: str) -> str:
    return _WEEKDAY_SHORT.get((value or "").strip().casefold(), "")


def list_mailing_best_shows() -> list[dict]:
    """Ближайшие активные BEST из афиши — для выбора шоу в письме."""
    try:
        from bot.db.events_admin import list_events_for_admin

        events = list_events_for_admin("best").get("active") or []
    except Exception:
        logger.exception("list_mailing_best_shows failed")
        return []
    today = now_msk().date()
    out: list[dict] = []
    for ev in events:
        event_id = str(ev.get("id") or "").strip()
        if not event_id:
            continue
        fields = mailing_show_fields(ev, today=today)
        date_iso = str(ev.get("date_iso") or "")
        is_today = date_iso == today.isoformat()
        loc = str(ev.get("location") or "").strip()
        time = str(ev.get("time") or "").strip()
        date_display = str(ev.get("date_display") or "").strip()
        label_date = date_display[:5] if len(date_display) >= 5 else date_display
        wd_short = _weekday_short(str(ev.get("weekday") or ""))
        date_bit = f"{label_date} ({wd_short})" if wd_short else label_date
        label = " · ".join(part for part in (date_bit, loc, time) if part)
        out.append(
            {
                "id": event_id,
                "label": label,
                "is_today": is_today,
                "date_iso": date_iso,
                "title": f"BEST · {fields['{когда}']}",
                "subs": fields,
            }
        )
    return out


def list_mailing_residents_shows() -> list[dict]:
    """Ближайшие активные сольники — для кнопки брони в рассылке."""
    try:
        from bot.db.events_admin import list_events_for_admin

        events = list_events_for_admin("residents").get("active") or []
    except Exception:
        logger.exception("list_mailing_residents_shows failed")
        return []
    today = now_msk().date()
    out: list[dict] = []
    for ev in events:
        event_id = str(ev.get("id") or "").strip()
        if not event_id:
            continue
        date_iso = str(ev.get("date_iso") or "")
        date_display = str(ev.get("date_display") or "").strip()
        time = str(ev.get("time") or "").strip()
        loc = str(ev.get("location") or "").strip()
        label = " · ".join(part for part in (date_display, time, loc) if part) or event_id
        out.append(
            {
                "id": event_id,
                "label": label,
                "date_iso": date_iso,
                "is_today": date_iso == today.isoformat(),
            }
        )
    out.sort(key=lambda item: (item.get("date_iso") or "", item.get("label") or ""))
    return out


_MAILING_FILTER_FORMAT_LABELS = {
    "proverka": "проверка",
    "residents": "резиденты",
    "elka": "ёлка",
    "best": "BEST",
    "hitloto": "хитлото",
}


def _parse_event_ids(raw) -> list[int]:
    if raw in (None, "", [], ()):
        return []
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = [raw]
    elif isinstance(raw, str):
        raw = [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]
    ids: list[int] = []
    for item in raw or []:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value > 0:
            ids.append(value)
    return list(dict.fromkeys(ids))[:200]


def list_mailing_filter_events() -> list[dict]:
    """Шоу афиши (будущие и прошедшие) — слать тем, у кого бронь на выбранные слоты."""
    try:
        from bot.db.events_admin import AFISHA_FORMATS, list_events_for_admin
    except Exception:
        logger.exception("list_mailing_filter_events imports failed")
        return []
    upcoming: list[dict] = []
    past: list[dict] = []
    for fmt in AFISHA_FORMATS:
        try:
            grouped = list_events_for_admin(fmt) or {}
        except Exception:
            logger.exception("list_mailing_filter_events failed for %s", fmt)
            continue
        fmt_label = _MAILING_FILTER_FORMAT_LABELS.get(fmt, fmt)
        for bucket, dest in (("active", upcoming), ("past", past)):
            for ev in grouped.get(bucket) or []:
                event_id = str(ev.get("id") or "").strip()
                if not event_id:
                    continue
                date_display = str(ev.get("date_display") or "").strip()
                time = str(ev.get("time") or "").strip()
                loc = str(ev.get("location") or "").strip()
                status = "past" if bucket == "past" else "active"
                extra = "прошло" if status == "past" else ""
                label = " · ".join(
                    part
                    for part in (date_display, time, loc, fmt_label, extra)
                    if part
                ) or event_id
                dest.append(
                    {
                        "id": event_id,
                        "label": label,
                        "date_iso": str(ev.get("date_iso") or ""),
                        "time": time,
                        "format": fmt,
                        "status": status,
                    }
                )
    upcoming.sort(
        key=lambda item: (
            item.get("date_iso") or "",
            item.get("time") or "",
            item.get("label") or "",
        )
    )
    past.sort(
        key=lambda item: (
            item.get("date_iso") or "",
            item.get("time") or "",
            item.get("label") or "",
        ),
        reverse=True,
    )
    return upcoming + past


def mailing_residents_event_date_iso(event_id: str | int | None) -> str | None:
    wanted = str(event_id or "").strip()
    if not wanted:
        return None
    for item in list_mailing_residents_shows():
        if str(item.get("id")) == wanted:
            return str(item.get("date_iso") or "") or None
    return None


def mailing_residents_last_date_iso() -> str | None:
    dates = [
        str(item.get("date_iso") or "")
        for item in list_mailing_residents_shows()
        if item.get("date_iso")
    ]
    return max(dates) if dates else None


# Отбивка, если нажали кнопку после даты актуальности рассылки.
FOLLOWUP_EXPIRED_TEXT = (
    "Здравствуйте! Это предложение уже неактуально — мероприятие прошло 😊\n"
    "Следите за новостями в нашем сообществе: там появляются свежие анонсы и розыгрыши ☝️"
)
# Старый маркер кнопки сольника 15.09. Новые кампании его не ставят;
# клик по старым кнопкам отдаёт FOLLOWUP_EXPIRED_TEXT.
MAIL_FLOW_BOOKING_RESIDENT = "__flow:booking_resident__"
MAIL_FLOW_RESIDENTS_PREFIX = "__flow:residents:"
MAIL_FLOW_RESIDENTS_SUFFIX = "__"
MAIL_FLOW_RESIDENTS_DATES = "__flow:residents_dates__"
MAIL_FLOW_RAFFLE = "__flow:raffle__"
MAIL_FLOW_ELKA_REHEARSAL = "__flow:elka_rehearsal__"


def mailing_residents_flow_marker(event_id: str | int) -> str:
    return f"{MAIL_FLOW_RESIDENTS_PREFIX}{event_id}{MAIL_FLOW_RESIDENTS_SUFFIX}"


def parse_mailing_residents_event_id(text: str | None) -> str | None:
    raw = (text or "").strip()
    if not raw.startswith(MAIL_FLOW_RESIDENTS_PREFIX) or not raw.endswith(
        MAIL_FLOW_RESIDENTS_SUFFIX
    ):
        return None
    inner = raw[len(MAIL_FLOW_RESIDENTS_PREFIX) : -len(MAIL_FLOW_RESIDENTS_SUFFIX)].strip()
    return inner or None


def followup_is_residents_booking_flow(text: str | None) -> bool:
    return parse_mailing_residents_event_id(text) is not None


def followup_is_residents_dates_flow(text: str | None) -> bool:
    return (text or "").strip() == MAIL_FLOW_RESIDENTS_DATES


def followup_is_booking_flow(text: str | None) -> bool:
    return (text or "").strip() == MAIL_FLOW_BOOKING_RESIDENT


def followup_is_raffle_flow(text: str | None) -> bool:
    return (text or "").strip() == MAIL_FLOW_RAFFLE


def followup_is_elka_rehearsal_flow(text: str | None) -> bool:
    return (text or "").strip() == MAIL_FLOW_ELKA_REHEARSAL


def followup_preview_label(text: str | None) -> str:
    raw = (text or "").strip()
    if followup_is_booking_flow(raw):
        return "Сценарий брони (шоу уже прошло)"
    if followup_is_raffle_flow(raw):
        return "Розыгрыш за отзыв"
    if followup_is_elka_rehearsal_flow(raw):
        return "Регистрация на репетицию ёлки 7 декабря"
    if followup_is_residents_dates_flow(raw):
        return "Выбор даты сольника"
    event_id = parse_mailing_residents_event_id(raw)
    if event_id:
        for item in list_mailing_residents_shows():
            if str(item.get("id")) == str(event_id):
                return f"Бронь сольника · {item.get('label') or event_id}"
        return f"Бронь сольника · id {event_id}"
    return raw


def form_starts_booking(value: str | None) -> bool:
    return (value or "").strip().casefold() in {
        "1",
        "on",
        "true",
        "yes",
        "booking_resident",
    }


def form_starts_residents_booking(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"1", "on", "true", "yes"}


def form_opens_residents_dates(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"1", "on", "true", "yes"}


def form_starts_raffle(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"1", "on", "true", "yes"}


def form_starts_elka_rehearsal(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"1", "on", "true", "yes"}


def resolve_mailing_button_fields(
    *,
    starts_booking: bool,
    button_url: str | None,
    followup_html: str | None,
    followup_until: str | None = None,
    residents_event_id: str | None = None,
    residents_dates: bool = False,
    starts_raffle: bool = False,
    starts_elka_rehearsal: bool = False,
) -> tuple[str, str, str | None]:
    """URL / follow-up / дата кнопки. Для брони URL очищаем, follow-up — служебный маркер."""
    until = (followup_until or "").strip() or None
    if residents_dates:
        return "", MAIL_FLOW_RESIDENTS_DATES, None
    event_id = str(residents_event_id or "").strip()
    if event_id:
        if not until:
            until = mailing_residents_event_date_iso(event_id)
        return "", mailing_residents_flow_marker(event_id), until
    if starts_raffle:
        return "", MAIL_FLOW_RAFFLE, None
    if starts_elka_rehearsal:
        from bot.utils.elka_rehearsal import ELKA_REHEARSAL_DATE_ISO

        return "", MAIL_FLOW_ELKA_REHEARSAL, until or ELKA_REHEARSAL_DATE_ISO
    if not starts_booking:
        return (button_url or "").strip(), (followup_html or "").strip(), until
    if not until:
        until = "2026-09-15"
    return "", MAIL_FLOW_BOOKING_RESIDENT, until


def apply_elka_rehearsal_mailing_button(
    button_text: str | None,
    button_url: str | None,
    followup_html: str | None,
    followup_until: str | None,
) -> tuple[str, str, str, str | None]:
    """Validate the rehearsal show exists and fill mailing button fields."""
    from bot.utils.elka_rehearsal import (
        ELKA_REHEARSAL_ADMIN_MISSING,
        ELKA_REHEARSAL_BUTTON_TEXT,
        find_elka_rehearsal_admin_event,
    )

    if not find_elka_rehearsal_admin_event():
        raise ValueError(ELKA_REHEARSAL_ADMIN_MISSING)
    text = (button_text or "").strip() or ELKA_REHEARSAL_BUTTON_TEXT
    url, follow, until = resolve_mailing_button_fields(
        starts_booking=False,
        starts_elka_rehearsal=True,
        button_url=button_url,
        followup_html=followup_html,
        followup_until=followup_until,
    )
    return text, url, follow, until


# Повтор того же текста после кнопки рассылки — не чаще чем раз в 15 мин.
MAIL_FOLLOWUP_DEDUPE_SEC = 900.0


def claim_mail_followup_send(*, user_id: int, text: str) -> bool:
    """True — можно отправить; False — такой же текст уже уходил этому user_id < 15 мин."""
    if not user_id or not (text or "").strip():
        return True
    import hashlib

    from bot.vk.entry_dedupe import claim_flow_send

    digest = hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:20]
    return claim_flow_send(
        int(user_id),
        f"mail_fu:{digest}",
        ttl_sec=MAIL_FOLLOWUP_DEDUPE_SEC,
    )


def _use_postgres() -> bool:
    return BOOKINGS_SOURCE == "postgres" and bool(DATABASE_URL)


_ENSURE_LOCK = threading.Lock()
_ENSURED = False


def ensure_mailing_tables() -> None:
    if not _use_postgres():
        return
    if _ENSURED:
        return
    with _ENSURE_LOCK:
        if _ENSURED:
            return
        _ensure_mailing_tables_locked()


def _ensure_mailing_tables_locked() -> None:
    global _ENSURED
    try:
        with psycopg.connect(DATABASE_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mailing_campaigns (
                        id BIGSERIAL PRIMARY KEY,
                        title TEXT NOT NULL DEFAULT '',
                        channel TEXT NOT NULL
                            CHECK (channel IN ('telegram', 'vkontakte', 'both')),
                        status TEXT NOT NULL DEFAULT 'draft'
                            CHECK (status IN (
                                'draft', 'queued', 'running', 'paused', 'done', 'cancelled'
                            )),
                        body_html TEXT NOT NULL DEFAULT '',
                        photo_path TEXT,
                        photo_paths JSONB NOT NULL DEFAULT '[]'::jsonb,
                        button_text TEXT,
                        button_url TEXT,
                        followup_html TEXT,
                        interval_sec NUMERIC(8, 3) NOT NULL DEFAULT 0.100,
                        batch_limit INTEGER,
                        filters JSONB NOT NULL DEFAULT '{}'::jsonb,
                        total_count INTEGER NOT NULL DEFAULT 0,
                        sent_count INTEGER NOT NULL DEFAULT 0,
                        failed_count INTEGER NOT NULL DEFAULT 0,
                        skipped_count INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        started_at TIMESTAMPTZ,
                        finished_at TIMESTAMPTZ,
                        created_by TEXT NOT NULL DEFAULT 'owner'
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mailing_recipients (
                        id BIGSERIAL PRIMARY KEY,
                        campaign_id BIGINT NOT NULL
                            REFERENCES mailing_campaigns(id) ON DELETE CASCADE,
                        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        channel TEXT NOT NULL CHECK (channel IN ('telegram', 'vkontakte')),
                        peer_id BIGINT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
                        error TEXT,
                        sent_at TIMESTAMPTZ,
                        UNIQUE (campaign_id, channel, peer_id)
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_mailing_recipients_pending
                    ON mailing_recipients (campaign_id, id)
                    WHERE status = 'pending'
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_mailing_recipients_user_sent
                    ON mailing_recipients (user_id, channel, sent_at)
                    WHERE status = 'sent'
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_mailing_campaigns_status
                    ON mailing_campaigns (status, id)
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE users
                    ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN NOT NULL DEFAULT false
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE users
                    ADD COLUMN IF NOT EXISTS vk_is_blocked BOOLEAN NOT NULL DEFAULT false
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE users
                    ADD COLUMN IF NOT EXISTS vk_blocked_at TIMESTAMPTZ
                    """
                )
                cur.execute(
                    """
                    UPDATE users u
                    SET vk_is_blocked = true,
                        vk_blocked_at = COALESCE(u.vk_blocked_at, NOW())
                    FROM (
                        SELECT DISTINCT ON (r.user_id) r.user_id, r.status, r.error
                        FROM mailing_recipients r
                        WHERE r.channel = 'vkontakte'
                          AND r.status IN ('sent', 'failed')
                        ORDER BY r.user_id, r.id DESC
                    ) last_vk
                    WHERE last_vk.user_id = u.id
                      AND COALESCE(u.vk_is_blocked, false) = false
                      AND last_vk.status = 'failed'
                      AND (
                          last_vk.error ILIKE '%%without permission%%'
                          OR last_vk.error ILIKE '%%can''t send%%'
                          OR last_vk.error ILIKE '%%cant send%%'
                      )
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE mailing_campaigns
                    ADD COLUMN IF NOT EXISTS disable_link_preview BOOLEAN NOT NULL DEFAULT false
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE mailing_campaigns
                    ADD COLUMN IF NOT EXISTS followup_until DATE
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE mailing_campaigns
                    ADD COLUMN IF NOT EXISTS scheduled_at TIMESTAMPTZ
                    """
                )
                cur.execute(
                    """
                    ALTER TABLE mailing_campaigns
                    ADD COLUMN IF NOT EXISTS photo_paths JSONB NOT NULL DEFAULT '[]'::jsonb
                    """
                )
                cur.execute(
                    """
                    UPDATE mailing_campaigns
                    SET photo_paths = jsonb_build_array(photo_path)
                    WHERE COALESCE(photo_path, '') <> ''
                      AND (photo_paths IS NULL OR photo_paths = '[]'::jsonb)
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_mailing_campaigns_queued_at
                    ON mailing_campaigns (scheduled_at, id)
                    WHERE status = 'queued'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mailing_templates (
                        key TEXT PRIMARY KEY,
                        title TEXT NOT NULL DEFAULT '',
                        channel TEXT NOT NULL
                            CHECK (channel IN ('telegram', 'vkontakte', 'both')),
                        body_html TEXT NOT NULL DEFAULT '',
                        button_text TEXT NOT NULL DEFAULT '',
                        followup_html TEXT NOT NULL DEFAULT '',
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                for spec in MAILING_TEMPLATE_SPECS:
                    cur.execute(
                        """
                        INSERT INTO mailing_templates (
                            key, title, channel, body_html, button_text, followup_html
                        )
                        VALUES (
                            %(key)s, %(title)s, %(channel)s,
                            %(body_html)s, %(button_text)s, %(followup_html)s
                        )
                        ON CONFLICT (key) DO UPDATE
                        SET title = EXCLUDED.title,
                            channel = EXCLUDED.channel,
                            body_html = CASE
                                WHEN BTRIM(mailing_templates.body_html) = ''
                                THEN EXCLUDED.body_html
                                ELSE mailing_templates.body_html
                            END,
                            button_text = CASE
                                WHEN BTRIM(mailing_templates.button_text) = ''
                                THEN EXCLUDED.button_text
                                ELSE mailing_templates.button_text
                            END,
                            followup_html = CASE
                                WHEN BTRIM(mailing_templates.followup_html) = ''
                                THEN EXCLUDED.followup_html
                                ELSE mailing_templates.followup_html
                            END
                        """,
                        {
                            "key": spec["key"],
                            "title": spec["title"],
                            "channel": spec["channel"],
                            "body_html": spec.get("body_html") or "",
                            "button_text": spec.get("button_text") or "",
                            "followup_html": spec.get("followup_html") or "",
                        },
                    )
            conn.commit()
        _ENSURED = True
    except Exception:
        logger.exception("ensure_mailing_tables failed")


def _parse_iso_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_admin_datetime(value: Any) -> datetime | None:
    """Дата-время из админки (datetime-local) как московское время."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=MSK)
        return dt.astimezone(MSK)
    text = str(value).strip().replace(" ", "T")
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=MSK)
        except ValueError:
            continue
    return None


def format_admin_datetime(value: Any) -> str:
    dt = parse_admin_datetime(value)
    if not dt:
        return ""
    return dt.strftime("%d.%m.%Y %H:%M")


def to_datetime_local_value(value: Any) -> str:
    dt = parse_admin_datetime(value)
    if not dt:
        return ""
    return dt.strftime("%Y-%m-%dT%H:%M")


def is_campaign_scheduled(row: dict | None) -> bool:
    if not row or (row.get("status") or "") != "queued":
        return False
    at = parse_admin_datetime(row.get("scheduled_at"))
    return bool(at and at > now_msk())


def campaign_content_editable(row: dict | None) -> bool:
    """Текст/картинку можно править у плана на будущее или на паузе."""
    if not row:
        return False
    status = str(row.get("status") or "")
    if status == "paused":
        return True
    return is_campaign_scheduled(row)


def campaign_followup_until(campaign: dict | None) -> date | None:
    """Дата, до которой (включительно) кнопка follow-up актуальна."""
    if not campaign:
        return None
    until = _parse_iso_date(campaign.get("followup_until"))
    if until:
        return until
    filters = campaign.get("filters") or {}
    if isinstance(filters, str):
        try:
            filters = json.loads(filters)
        except Exception:
            filters = {}
    if not isinstance(filters, dict):
        return None
    return _parse_iso_date(filters.get("date_to")) or _parse_iso_date(filters.get("date_from"))


_SHOW_CLOCK_PATTERNS = (
    re.compile(r"начало[^.\n]{0,48}?\bв\s+(\d{1,2}:\d{2})", re.IGNORECASE),
    re.compile(r"шоу[^.\n]{0,48}?\bв\s+(\d{1,2}:\d{2})", re.IGNORECASE),
    re.compile(r"\bв\s+(\d{1,2}:\d{2})", re.IGNORECASE),
)


def _parse_show_clock(raw: str | None) -> time | None:
    text = (raw or "").strip()
    if not text or ":" not in text:
        return None
    hour_s, _, minute_s = text.partition(":")
    try:
        hour, minute = int(hour_s), int(minute_s)
    except ValueError:
        return None
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def parse_mailing_show_clock(text: str | None) -> time | None:
    """Время начала шоу из текста письма / follow-up («начало в 20:00», «Шоу в 20:00»)."""
    blob = text or ""
    if not blob:
        return None
    for pattern in _SHOW_CLOCK_PATTERNS:
        match = pattern.search(blob)
        if match:
            parsed = _parse_show_clock(match.group(1))
            if parsed:
                return parsed
    return None


def campaign_show_clock(campaign: dict | None) -> time | None:
    if not campaign:
        return None
    return parse_mailing_show_clock(campaign.get("followup_html")) or parse_mailing_show_clock(
        campaign.get("body_html")
    )


def campaign_followup_expired(
    campaign: dict | None,
    *,
    now: datetime | None = None,
    residents_shows: list[dict] | None = None,
) -> bool:
    """Кнопка уже неактуальна: день после даты шоу или в этот день после времени начала.

    Список дат сольника из рассылки живой: не смотрим followup_until, а афишу.
    """
    follow_text = (campaign or {}).get("followup_html") or ""
    if followup_is_raffle_flow(follow_text):
        return False
    if followup_is_elka_rehearsal_flow(follow_text):
        from bot.utils.elka_rehearsal import ELKA_REHEARSAL_START_DT

        now = now or now_msk()
        if now.tzinfo is None:
            now = now.replace(tzinfo=MSK)
        else:
            now = now.astimezone(MSK)
        return now > ELKA_REHEARSAL_START_DT
    if followup_is_residents_dates_flow(follow_text):
        shows = (
            list_mailing_residents_shows()
            if residents_shows is None
            else residents_shows
        )
        return not shows
    until = campaign_followup_until(campaign)
    if not until:
        return False
    now = now or now_msk()
    if now.tzinfo is None:
        now = now.replace(tzinfo=MSK)
    else:
        now = now.astimezone(MSK)
    if now.date() > until:
        return True
    if now.date() < until:
        return False
    clock = campaign_show_clock(campaign)
    if clock is None:
        return False
    start = datetime.combine(until, clock, tzinfo=MSK)
    return now > start


def normalize_filters(raw: dict | None) -> dict[str, Any]:
    data = dict(raw or {})
    statuses = data.get("booking_statuses") or []
    if isinstance(statuses, str):
        statuses = [s.strip() for s in statuses.split(",") if s.strip()]
    # «active» = бронь или билет (частый смысл «активная бронь» у оператора).
    expanded: list[str] = []
    for status in statuses:
        if status == "active":
            expanded.extend(["booked", "confirmed"])
        elif status in BOOKING_STATUSES:
            expanded.append(status)
    statuses = list(dict.fromkeys(expanded))
    try:
        exclude_days = int(data.get("exclude_sent_days") or 0)
    except (TypeError, ValueError):
        exclude_days = 0
    exclude_days = max(0, min(exclude_days, 3650))
    try:
        batch_limit = data.get("batch_limit")
        batch_limit = int(batch_limit) if batch_limit not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        batch_limit = None
    if batch_limit is not None:
        batch_limit = max(1, min(batch_limit, 100_000))
    # Только дата шоу (event_date). Одна заполненная дата = конкретный день.
    date_from = (data.get("date_from") or data.get("booking_date_from") or "").strip() or None
    date_to = (data.get("date_to") or data.get("booking_date_to") or "").strip() or None
    if date_from and not date_to:
        date_to = date_from
    elif date_to and not date_from:
        date_from = date_to
    event_ids = _parse_event_ids(data.get("event_ids") or data.get("event_id"))
    # Дата, шоу и статус пересекаются (AND). Несколько статусов — любой из них (OR).
    # Шоу без статуса: бронь и билет, чтобы случайно не задеть отмены.
    if event_ids and not statuses:
        statuses = ["booked", "confirmed"]
    return {
        "booking_statuses": statuses,
        "date_mode": "event",
        "date_from": date_from,
        "date_to": date_to,
        "event_ids": event_ids,
        "has_phone": bool(data.get("has_phone")),
        "exclude_blocked": bool(data.get("exclude_blocked", True)),
        "exclude_today_bookings": bool(data.get("exclude_today_bookings")),
        "exclude_elka_rehearsal": bool(data.get("exclude_elka_rehearsal")),
        "exclude_queued": bool(data.get("exclude_queued")),
        "exclude_sent_days": exclude_days,
        "batch_limit": batch_limit,
    }


def _status_ts_sql() -> str:
    """Timestamp of the booking status change (fallback: created_at)."""
    return """
        CASE b.status
            WHEN 'confirmed' THEN COALESCE(b.confirmed_at, b.created_at)
            WHEN 'cancelled' THEN COALESCE(b.cancelled_at, b.updated_at, b.created_at)
            WHEN 'annulled' THEN COALESCE(b.annulled_at, b.updated_at, b.created_at)
            ELSE b.created_at
        END
    """


def _audience_sql(channel: str, filters: dict) -> tuple[str, dict]:
    """Build SELECT user_id, channel, peer_id for one messenger channel."""
    if channel not in ("telegram", "vkontakte"):
        raise ValueError("bad channel")
    params: dict[str, Any] = {
        "msg_channel": channel,
        "skip_usernames": list(MAIL_SKIP_USERNAMES),
        "skip_user_ids": list(MAIL_SKIP_USER_IDS),
        "skip_vk_ids": list(MAIL_SKIP_VK_IDS),
    }
    where = [
        "TRUE",
        "NOT (LOWER(BTRIM(COALESCE(u.username, ''))) = ANY(%(skip_usernames)s))",
        "NOT (u.id = ANY(%(skip_user_ids)s))",
        "NOT (u.vk_id IS NOT NULL AND u.vk_id = ANY(%(skip_vk_ids)s))",
    ]
    if channel == "telegram":
        where.append("u.telegram_id IS NOT NULL")
        peer_expr = "u.telegram_id"
        if filters.get("exclude_blocked"):
            where.append("COALESCE(u.is_blocked, false) = false")
    else:
        where.append("u.vk_id IS NOT NULL")
        peer_expr = "u.vk_id"
        if filters.get("exclude_blocked"):
            where.append("COALESCE(u.vk_is_blocked, false) = false")

    if filters.get("has_phone"):
        where.append("NULLIF(TRIM(COALESCE(u.phone, '')), '') IS NOT NULL")

    statuses = list(filters.get("booking_statuses") or [])
    date_from = filters.get("date_from") or filters.get("booking_date_from")
    date_to = filters.get("date_to") or filters.get("booking_date_to")
    event_ids = list(filters.get("event_ids") or [])
    if statuses or date_from or date_to or event_ids:
        booking_where = [
            "b.user_id = u.id",
            # Розыгрыш никогда не входит в аудиторию по статусу/дате брони.
            "LOWER(TRIM(COALESCE(b.format, ''))) <> 'rozygrysh'",
        ]
        if statuses:
            params["booking_statuses"] = list(statuses)
            booking_where.append("b.status = ANY(%(booking_statuses)s)")
        if event_ids:
            params["event_ids"] = [int(x) for x in event_ids]
            booking_where.append("b.event_id = ANY(%(event_ids)s)")
        use_event_dates = bool(date_from or date_to)
        if date_from:
            params["date_from"] = str(date_from)
            booking_where.append("e.event_date >= %(date_from)s::date")
        if date_to:
            params["date_to"] = str(date_to)
            booking_where.append("e.event_date <= %(date_to)s::date")
        from_sql = (
            "bookings b JOIN events e ON e.id = b.event_id"
            if use_event_dates
            else "bookings b"
        )
        where.append(
            "EXISTS (SELECT 1 FROM " + from_sql + " WHERE " + " AND ".join(booking_where) + ")"
        )

    exclude_days = int(filters.get("exclude_sent_days") or 0)
    if exclude_days > 0:
        params["exclude_days"] = exclude_days
        where.append(
            """
            NOT EXISTS (
                SELECT 1
                FROM mailing_recipients mr
                WHERE mr.user_id = u.id
                  AND mr.channel = %(msg_channel)s
                  AND mr.status = 'sent'
                  AND mr.sent_at >= NOW() - (%(exclude_days)s || ' days')::interval
            )
            """
        )

    if filters.get("exclude_queued"):
        where.append(
            """
            NOT EXISTS (
                SELECT 1
                FROM mailing_recipients mr
                JOIN mailing_campaigns mc ON mc.id = mr.campaign_id
                WHERE mr.user_id = u.id
                  AND mr.channel = %(msg_channel)s
                  AND mc.status IN ('queued', 'running', 'paused')
            )
            """
        )

    if filters.get("exclude_today_bookings"):
        params["today_msk"] = now_msk().date()
        where.append(
            """
            NOT EXISTS (
                SELECT 1
                FROM bookings b
                JOIN events e ON e.id = b.event_id
                WHERE b.user_id = u.id
                  AND b.status IN ('booked', 'confirmed')
                  AND e.event_date = %(today_msk)s::date
            )
            """
        )

    if filters.get("exclude_elka_rehearsal"):
        params["elka_date"] = ELKA_REHEARSAL_DATE_ISO
        params["elka_time"] = ELKA_REHEARSAL_TIME
        params["elka_format"] = ELKA_REHEARSAL_BOOKING_FORMAT
        params["elka_location"] = f"%{ELKA_REHEARSAL_LOCATION_NEEDLE}%"
        where.append(
            """
            NOT EXISTS (
                SELECT 1
                FROM bookings b
                JOIN events e ON e.id = b.event_id
                WHERE b.user_id = u.id
                  AND b.status IN ('booked', 'confirmed')
                  AND e.event_date = %(elka_date)s::date
                  AND (
                    LOWER(TRIM(COALESCE(b.format, ''))) = %(elka_format)s
                    OR (
                      to_char(e.event_time, 'HH24:MI') = %(elka_time)s
                      AND (
                        e.location IS NULL
                        OR BTRIM(e.location) = ''
                        OR LOWER(e.location) LIKE %(elka_location)s
                      )
                    )
                  )
            )
            """
        )

    where_sql = " AND ".join(where)
    # channel — только whitelist-значение, в SELECT безопасно как литерал.
    sql = f"""
        SELECT u.id AS user_id, '{channel}'::text AS channel, {peer_expr} AS peer_id
        FROM users u
        WHERE {where_sql}
    """
    return sql, params


def preview_audience(channel: str, filters: dict | None) -> dict[str, Any]:
    """Count recipients per channel without inserting."""
    ensure_mailing_tables()
    filters = normalize_filters(filters)
    if channel not in CHANNELS:
        raise ValueError("bad channel")
    if not _use_postgres():
        raise RuntimeError(
            "Рассылка недоступна: нужен PostgreSQL "
            "(BOOKINGS_SOURCE=postgres и DATABASE_URL)."
        )

    counts = {"telegram": 0, "vkontakte": 0}
    db_totals = {"telegram": 0, "vkontakte": 0}
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE telegram_id IS NOT NULL)::int AS telegram,
                    COUNT(*) FILTER (WHERE vk_id IS NOT NULL)::int AS vkontakte
                FROM users
                """
            )
            row = cur.fetchone() or {}
            db_totals["telegram"] = int(row.get("telegram") or 0)
            db_totals["vkontakte"] = int(row.get("vkontakte") or 0)

            # Всегда оба канала в ответе — чтобы в UI не казалось, что VK «пустой»,
            # когда выбран только Telegram.
            for ch in ("telegram", "vkontakte"):
                sql, params = _audience_sql(ch, filters)
                cur.execute(f"SELECT COUNT(*) AS n FROM ({sql}) AS aud", params)
                counts[ch] = int(cur.fetchone()["n"] or 0)

    if channel == "both":
        total = counts["telegram"] + counts["vkontakte"]
    else:
        total = counts[channel]
    limit = filters.get("batch_limit")
    capped = min(total, limit) if limit else total
    return {
        "telegram": counts["telegram"],
        "vkontakte": counts["vkontakte"],
        "total": total,
        "capped_total": capped,
        "batch_limit": limit,
        "filters": filters,
        "db_totals": db_totals,
        "selected_channel": channel,
    }


def estimate_duration_sec(count: int, interval_sec: float) -> float:
    n = max(0, int(count))
    delay = max(0.0, float(interval_sec))
    if n <= 0:
        return 0.0
    return max(0.0, (n - 1) * delay)


def campaign_processed_count(campaign: dict | None) -> int:
    campaign = campaign or {}
    return (
        int(campaign.get("sent_count") or 0)
        + int(campaign.get("failed_count") or 0)
        + int(campaign.get("skipped_count") or 0)
    )


def campaign_pending_count(campaign: dict | None) -> int:
    campaign = campaign or {}
    total = int(campaign.get("total_count") or 0)
    return max(0, total - campaign_processed_count(campaign))


def campaign_run_sec(campaign: dict | None, *, now: datetime | None = None) -> float | None:
    """How long the campaign actually sent, not the planned interval."""
    campaign = campaign or {}
    started = parse_admin_datetime(campaign.get("started_at"))
    if not started:
        return None
    status = str(campaign.get("status") or "")
    now = now or now_msk()
    if status in ("done", "cancelled"):
        ended = parse_admin_datetime(campaign.get("finished_at")) or now
    elif status == "running":
        ended = now
    else:
        return None
    return max(0.0, (ended - started).total_seconds())


def estimate_remaining_sec(campaign: dict | None, *, now: datetime | None = None) -> float:
    """Remaining time from observed send speed. Interval is only a fallback."""
    campaign = campaign or {}
    if str(campaign.get("status") or "") != "running":
        return 0.0
    left = campaign_pending_count(campaign)
    if left <= 0:
        return 0.0
    processed = campaign_processed_count(campaign)
    elapsed = campaign_run_sec(campaign, now=now) or 0.0
    if processed >= 8 and elapsed >= 15:
        return left * (elapsed / processed)
    return estimate_duration_sec(left, float(campaign.get("interval_sec") or 0))


def format_duration(seconds: float) -> str:
    sec = int(round(seconds))
    if sec < 60:
        return f"{sec} сек"
    minutes, rem = divmod(sec, 60)
    if minutes < 60:
        return f"{minutes} мин {rem} сек" if rem else f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    if minutes:
        return f"{hours} ч {minutes} мин"
    return f"{hours} ч"


def create_campaign(
    *,
    title: str,
    channel: str,
    body_html: str,
    interval_sec: float,
    filters: dict | None,
    photo_path: str | None = None,
    button_text: str | None = None,
    button_url: str | None = None,
    followup_html: str | None = None,
    followup_until: date | str | None = None,
    disable_link_preview: bool = False,
    created_by: str = "owner",
    start: bool = True,
    scheduled_at: datetime | str | None = None,
    photo_paths: list[str] | None = None,
) -> dict:
    ensure_mailing_tables()
    if not _use_postgres():
        raise RuntimeError("PostgreSQL required for mailing")
    if channel not in CHANNELS:
        raise ValueError("bad channel")
    body_html = (body_html or "").strip()
    paths = campaign_photo_paths({"photo_paths": photo_paths or [], "photo_path": photo_path})
    photo_path = paths[0] if paths else None
    if not body_html and not paths:
        raise ValueError("Нужен текст или картинка")
    interval_sec = max(0.0, min(float(interval_sec), 60.0))
    filters_n = normalize_filters(filters)
    button_text = (button_text or "").strip() or None
    button_url = (button_url or "").strip() or None
    followup_html = (followup_html or "").strip() or None
    if button_text and not button_url and not followup_html:
        raise ValueError("Для кнопки укажите ссылку или текст follow-up")
    until = _parse_iso_date(followup_until)
    if until is None and followup_html:
        # Если явно не указали — берём дату шоу из фильтров аудитории.
        until = _parse_iso_date(filters_n.get("date_to")) or _parse_iso_date(
            filters_n.get("date_from")
        )
    when = parse_admin_datetime(scheduled_at)
    if when and when <= now_msk():
        raise ValueError("Время рассылки уже прошло — выберите другое или отправьте сразу")

    preview = preview_audience(channel, filters_n)
    capped = int(preview["capped_total"])
    if capped <= 0:
        raise ValueError("По фильтрам никого нет")

    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO mailing_campaigns (
                    title, channel, status, body_html, photo_path, photo_paths,
                    button_text, button_url, followup_html, followup_until,
                    disable_link_preview, interval_sec, batch_limit, filters,
                    total_count, created_by, scheduled_at
                )
                VALUES (
                    %(title)s, %(channel)s, %(status)s, %(body_html)s, %(photo_path)s, %(photo_paths)s,
                    %(button_text)s, %(button_url)s, %(followup_html)s, %(followup_until)s,
                    %(disable_link_preview)s, %(interval_sec)s, %(batch_limit)s, %(filters)s,
                    0, %(created_by)s, %(scheduled_at)s
                )
                RETURNING *
                """,
                {
                    "title": (title or "").strip() or "Рассылка",
                    "channel": channel,
                    "status": "queued" if start else "draft",
                    "body_html": body_html,
                    "photo_path": photo_path,
                    "photo_paths": Json(paths),
                    "button_text": button_text,
                    "button_url": button_url,
                    "followup_html": followup_html,
                    "followup_until": until,
                    "disable_link_preview": bool(disable_link_preview),
                    "interval_sec": interval_sec,
                    "batch_limit": filters_n.get("batch_limit"),
                    "filters": Json(filters_n),
                    "created_by": created_by or "owner",
                    "scheduled_at": when,
                },
            )
            campaign = dict(cur.fetchone())
            campaign_id = int(campaign["id"])

            channels = ["telegram", "vkontakte"] if channel == "both" else [channel]
            inserted = 0
            for ch in channels:
                sql, params = _audience_sql(ch, filters_n)
                params = dict(params)
                params["campaign_id"] = campaign_id
                limit_sql = ""
                remaining = None
                if filters_n.get("batch_limit"):
                    remaining = max(0, int(filters_n["batch_limit"]) - inserted)
                    if remaining <= 0:
                        break
                    limit_sql = f" LIMIT {int(remaining)}"
                cur.execute(
                    f"""
                    INSERT INTO mailing_recipients (campaign_id, user_id, channel, peer_id)
                    SELECT %(campaign_id)s, aud.user_id, aud.channel, aud.peer_id
                    FROM ({sql}) AS aud
                    ORDER BY aud.user_id
                    {limit_sql}
                    ON CONFLICT (campaign_id, channel, peer_id) DO NOTHING
                    """,
                    params,
                )
                inserted += cur.rowcount or 0

            cur.execute(
                """
                UPDATE mailing_campaigns
                SET total_count = (
                    SELECT COUNT(*) FROM mailing_recipients WHERE campaign_id = %(id)s
                )
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": campaign_id},
            )
            campaign = dict(cur.fetchone())
        conn.commit()
    return campaign


def _previous_full_queue(limited: dict) -> dict | None:
    """Ближняя более крупная очередь того же канала — обычно отменённая 21k перед лимитом 11k."""
    channel = (limited.get("channel") or "").strip()
    if channel not in CHANNELS:
        return None
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM mailing_campaigns
                WHERE id < %(id)s
                  AND channel = %(channel)s
                  AND title IS DISTINCT FROM 'test-followup'
                  AND total_count > %(total)s
                ORDER BY id DESC
                LIMIT 1
                """,
                {
                    "id": int(limited["id"]),
                    "channel": channel,
                    "total": int(limited.get("total_count") or 0),
                },
            )
            row = cur.fetchone()
    return dict(row) if row else None


def remainder_after_limit(limited_id: int) -> dict:
    """Сколько человек из полной очереди не попали в ограниченную рассылку."""
    ensure_mailing_tables()
    limited = get_campaign(limited_id)
    if not limited:
        raise ValueError("Кампания не найдена")
    full = _previous_full_queue(limited)
    if not full:
        return {"count": 0, "full_id": None, "limited_id": int(limited_id)}
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS n
                FROM mailing_recipients r
                WHERE r.campaign_id = %(full_id)s
                  AND r.status IN ('pending', 'skipped')
                  AND NOT EXISTS (
                      SELECT 1
                      FROM mailing_recipients s
                      WHERE s.campaign_id = %(limited_id)s
                        AND s.user_id = r.user_id
                        AND s.channel = r.channel
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM users xu
                      WHERE xu.id = r.user_id
                        AND (
                          LOWER(BTRIM(COALESCE(xu.username, ''))) = ANY(%(skip_usernames)s)
                          OR xu.id = ANY(%(skip_user_ids)s)
                          OR xu.vk_id = ANY(%(skip_vk_ids)s)
                        )
                  )
                """,
                {
                    "full_id": int(full["id"]),
                    "limited_id": int(limited_id),
                    "skip_usernames": list(MAIL_SKIP_USERNAMES),
                    "skip_user_ids": list(MAIL_SKIP_USER_IDS),
                    "skip_vk_ids": list(MAIL_SKIP_VK_IDS),
                },
            )
            count = int(cur.fetchone()["n"] or 0)
    return {
        "count": count,
        "full_id": int(full["id"]),
        "limited_id": int(limited_id),
        "full_title": full.get("title") or "",
        "full_total": int(full.get("total_count") or 0),
    }


def create_remainder_campaign(limited_id: int, *, created_by: str = "owner") -> dict:
    """Новая рассылка: текст/кнопка/фото из ограниченной, люди — из полной очереди минус уже взятые."""
    ensure_mailing_tables()
    if not _use_postgres():
        raise RuntimeError("PostgreSQL required for mailing")
    limited = get_campaign(limited_id)
    if not limited:
        raise ValueError("Кампания не найдена")
    info = remainder_after_limit(limited_id)
    full_id = info.get("full_id")
    if not full_id or int(info.get("count") or 0) <= 0:
        raise ValueError(
            "Не кого досылать: нет предыдущей более крупной очереди или все из неё уже были в этой рассылке"
        )
    remainder_photos = campaign_photo_paths(limited)
    if not (limited.get("body_html") or "").strip() and not remainder_photos:
        raise ValueError("У этой рассылки нет текста и картинки")
    title = (limited.get("title") or "Рассылка").strip()
    if "остаток" not in title.casefold():
        title = f"{title} · остаток"
    title = title[:120]
    channel = limited.get("channel") or "telegram"
    if channel not in CHANNELS:
        channel = "telegram"
    filters_payload = {
        "remainder_of": int(limited_id),
        "remainder_from": int(full_id),
    }
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO mailing_campaigns (
                    title, channel, status, body_html, photo_path, photo_paths,
                    button_text, button_url, followup_html, followup_until,
                    disable_link_preview, interval_sec, batch_limit, filters,
                    total_count, created_by
                )
                VALUES (
                    %(title)s, %(channel)s, 'queued', %(body_html)s, %(photo_path)s, %(photo_paths)s,
                    %(button_text)s, %(button_url)s, %(followup_html)s, %(followup_until)s,
                    %(disable_link_preview)s, %(interval_sec)s, NULL, %(filters)s,
                    0, %(created_by)s
                )
                RETURNING *
                """,
                {
                    "title": title,
                    "channel": channel,
                    "body_html": limited.get("body_html") or "",
                    "photo_path": remainder_photos[0] if remainder_photos else limited.get("photo_path"),
                    "photo_paths": Json(remainder_photos),
                    "button_text": limited.get("button_text"),
                    "button_url": limited.get("button_url"),
                    "followup_html": limited.get("followup_html"),
                    "followup_until": limited.get("followup_until"),
                    "disable_link_preview": bool(limited.get("disable_link_preview")),
                    "interval_sec": limited.get("interval_sec") or 0.1,
                    "filters": Json(filters_payload),
                    "created_by": created_by or "owner",
                },
            )
            campaign = dict(cur.fetchone())
            new_id = int(campaign["id"])
            cur.execute(
                """
                INSERT INTO mailing_recipients (campaign_id, user_id, channel, peer_id)
                SELECT %(new_id)s, r.user_id, r.channel, r.peer_id
                FROM mailing_recipients r
                WHERE r.campaign_id = %(full_id)s
                  AND r.status IN ('pending', 'skipped')
                  AND NOT EXISTS (
                      SELECT 1
                      FROM mailing_recipients s
                      WHERE s.campaign_id = %(limited_id)s
                        AND s.user_id = r.user_id
                        AND s.channel = r.channel
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM users xu
                      WHERE xu.id = r.user_id
                        AND (
                          LOWER(BTRIM(COALESCE(xu.username, ''))) = ANY(%(skip_usernames)s)
                          OR xu.id = ANY(%(skip_user_ids)s)
                          OR xu.vk_id = ANY(%(skip_vk_ids)s)
                        )
                  )
                ON CONFLICT (campaign_id, channel, peer_id) DO NOTHING
                """,
                {
                    "new_id": new_id,
                    "full_id": int(full_id),
                    "limited_id": int(limited_id),
                    "skip_usernames": list(MAIL_SKIP_USERNAMES),
                    "skip_user_ids": list(MAIL_SKIP_USER_IDS),
                    "skip_vk_ids": list(MAIL_SKIP_VK_IDS),
                },
            )
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET total_count = (
                    SELECT COUNT(*) FROM mailing_recipients WHERE campaign_id = %(id)s
                )
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": new_id},
            )
            campaign = dict(cur.fetchone())
        conn.commit()
    if int(campaign.get("total_count") or 0) <= 0:
        raise ValueError("Не удалось собрать остаток очереди")
    return campaign


def list_campaigns(limit: int = 40) -> list[dict]:
    ensure_mailing_tables()
    if not _use_postgres():
        return []
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM mailing_campaigns
                WHERE title IS DISTINCT FROM 'test-followup'
                ORDER BY id DESC
                LIMIT %(limit)s
                """,
                {"limit": max(1, min(int(limit), 200))},
            )
            return [dict(r) for r in cur.fetchall()]


def get_campaign(campaign_id: int) -> dict | None:
    ensure_mailing_tables()
    if not _use_postgres():
        return None
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM mailing_campaigns WHERE id = %s",
                (int(campaign_id),),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def get_campaign_followup(campaign_id: int) -> str | None:
    """Текст после кнопки: обычный follow-up или «уже неактуально», если шоу прошло."""
    row = get_campaign(campaign_id)
    if not row:
        return None
    text = (row.get("followup_html") or "").strip()
    if not text:
        return None
    if campaign_followup_expired(row):
        return FOLLOWUP_EXPIRED_TEXT
    return text


def set_campaign_content(
    campaign_id: int,
    *,
    body_html: str,
    button_text: str = "",
    button_url: str = "",
    followup_html: str = "",
    followup_until: date | str | None = None,
    disable_link_preview: bool = False,
    photo_paths: list[str] | None = None,
    replace_photos: bool = False,
) -> dict:
    """Обновить письмо запланированной или стоящей на паузе кампании. Очередь не трогаем."""
    ensure_mailing_tables()
    row = get_campaign(campaign_id)
    if not row:
        raise ValueError("Кампания не найдена")
    if not campaign_content_editable(row):
        raise ValueError(
            "Письмо можно править только у запланированной рассылки или на паузе"
        )
    body = (body_html or "").strip()
    paths = campaign_photo_paths(row)
    if replace_photos:
        paths = campaign_photo_paths({"photo_paths": photo_paths or []})
    if not body and not paths:
        raise ValueError("Нужен текст или картинка")
    until = _parse_iso_date(followup_until) if followup_until not in (None, "") else None
    first = paths[0] if paths else None
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET body_html = %(body)s,
                    button_text = %(button_text)s,
                    button_url = %(button_url)s,
                    followup_html = %(followup_html)s,
                    followup_until = %(until)s,
                    disable_link_preview = %(preview_off)s,
                    photo_path = %(photo_path)s,
                    photo_paths = %(photo_paths)s
                WHERE id = %(id)s
                  AND (
                    status = 'paused'
                    OR (
                      status = 'queued'
                      AND scheduled_at IS NOT NULL
                      AND scheduled_at > NOW()
                    )
                  )
                RETURNING *
                """,
                {
                    "id": int(campaign_id),
                    "body": body,
                    "button_text": (button_text or "").strip()[:40],
                    "button_url": (button_url or "").strip(),
                    "followup_html": (followup_html or "").strip(),
                    "until": until,
                    "preview_off": bool(disable_link_preview),
                    "photo_path": first,
                    "photo_paths": Json(paths),
                },
            )
            updated = cur.fetchone()
        conn.commit()
    if not updated:
        raise ValueError(
            "Письмо можно править только у запланированной рассылки или на паузе"
        )
    return dict(updated)


def set_campaign_title(campaign_id: int, title: str) -> dict | None:
    """Переименовать кампанию. Имя только для админки, в письмо не уходит."""
    ensure_mailing_tables()
    title = (title or "").strip()[:120] or "Рассылка"
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET title = %(title)s
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": int(campaign_id), "title": title},
            )
            row = cur.fetchone()
            conn.commit()
            return dict(row) if row else None


def set_campaign_followup_until(campaign_id: int, until: date | str | None) -> dict | None:
    """Проставить/сбросить дату актуальности кнопки для уже созданной кампании."""
    ensure_mailing_tables()
    parsed = _parse_iso_date(until) if until not in (None, "") else None
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET followup_until = %(until)s
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": int(campaign_id), "until": parsed},
            )
            row = cur.fetchone()
            conn.commit()
            return dict(row) if row else None


def set_campaign_status(campaign_id: int, status: str) -> dict | None:
    if status not in CAMPAIGN_STATUSES:
        raise ValueError("bad status")
    ensure_mailing_tables()
    extras = ""
    if status == "running":
        extras = ", started_at = COALESCE(started_at, NOW())"
    if status in ("done", "cancelled"):
        extras = ", finished_at = NOW()"
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE mailing_campaigns
                SET status = %(status)s {extras}
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": int(campaign_id), "status": status},
            )
            row = cur.fetchone()
        conn.commit()
    return dict(row) if row else None


def set_campaign_schedule(
    campaign_id: int,
    *,
    scheduled_at: datetime | str | None = None,
    send_now: bool = False,
) -> dict | None:
    """Перенести запланированную рассылку или отправить сразу."""
    ensure_mailing_tables()
    row = get_campaign(campaign_id)
    if not row:
        raise ValueError("Кампания не найдена")
    if (row.get("status") or "") not in ("queued", "paused"):
        raise ValueError("Перенести можно только очередь или паузу")
    if send_now:
        when = None
        status = "queued"
    else:
        when = parse_admin_datetime(scheduled_at)
        if not when:
            raise ValueError("Укажите дату и время")
        if when <= now_msk():
            raise ValueError("Время уже прошло")
        status = row.get("status") or "queued"
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET scheduled_at = %(when)s,
                    status = %(status)s,
                    finished_at = NULL
                WHERE id = %(id)s
                RETURNING *
                """,
                {"id": int(campaign_id), "when": when, "status": status},
            )
            updated = cur.fetchone()
        conn.commit()
    return dict(updated) if updated else None


def list_mailing_templates() -> list[dict]:
    ensure_mailing_tables()
    rows: dict[str, dict] = {}
    if _use_postgres():
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM mailing_templates")
                for raw in cur.fetchall() or []:
                    row = dict(raw)
                    rows[str(row.get("key") or "")] = row
    out = []
    for spec in MAILING_TEMPLATE_SPECS:
        stored = rows.get(spec["key"]) or {}
        body = (stored.get("body_html") or "").strip() or spec.get("body_html") or ""
        followup = (stored.get("followup_html") or "").strip() or spec.get("followup_html") or ""
        if spec.get("uses_show"):
            if spec["key"] == "best_vk":
                body = ensure_best_vk_once(body)
                followup = ensure_best_vk_once(followup)
            else:
                body = ensure_best_placeholders(body)
                followup = ensure_best_placeholders(followup)
        button = (stored.get("button_text") or "").strip() or spec.get("button_text") or ""
        spec_btn = (spec.get("button_text") or "").strip()
        if spec_btn and button.casefold() == spec_btn.casefold():
            button = spec_btn
        out.append(
            {
                "key": spec["key"],
                "title": spec["title"],
                "channel": spec["channel"],
                "uses_show": bool(spec.get("uses_show")),
                "body_html": body,
                "button_text": button,
                "followup_html": followup,
            }
        )
    return out


def save_mailing_templates(items: list[dict]) -> list[dict]:
    ensure_mailing_tables()
    if not _use_postgres():
        raise RuntimeError("PostgreSQL required for mailing")
    by_key = {str(item.get("key") or ""): item for item in items if item}
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            for spec in MAILING_TEMPLATE_SPECS:
                payload = by_key.get(spec["key"]) or {}
                cur.execute(
                    """
                    INSERT INTO mailing_templates (
                        key, title, channel, body_html, button_text, followup_html, updated_at
                    )
                    VALUES (
                        %(key)s, %(title)s, %(channel)s, %(body_html)s,
                        %(button_text)s, %(followup_html)s, NOW()
                    )
                    ON CONFLICT (key) DO UPDATE
                    SET title = EXCLUDED.title,
                        channel = EXCLUDED.channel,
                        body_html = EXCLUDED.body_html,
                        button_text = EXCLUDED.button_text,
                        followup_html = EXCLUDED.followup_html,
                        updated_at = NOW()
                    """,
                    {
                        "key": spec["key"],
                        "title": spec["title"],
                        "channel": spec["channel"],
                        "body_html": (payload.get("body_html") or "").strip(),
                        "button_text": (payload.get("button_text") or "").strip(),
                        "followup_html": (payload.get("followup_html") or "").strip(),
                    },
                )
        conn.commit()
    return list_mailing_templates()


def mailing_worker_channels(worker_channel: str) -> tuple[str, ...]:
    """Какие campaign.channel берёт воркер Telegram или VK."""
    ch = (worker_channel or "").strip()
    if ch == "telegram":
        return ("telegram", "both")
    if ch == "vkontakte":
        return ("vkontakte", "both")
    return ("telegram", "vkontakte", "both")


def claim_next_campaign(worker_channel: str = "telegram") -> dict | None:
    """Очередная кампания для воркера канала. TG и VK могут идти параллельно."""
    ensure_mailing_tables()
    if not _use_postgres():
        return None
    worker = (worker_channel or "").strip()
    if worker not in ("telegram", "vkontakte"):
        worker = "telegram"
    channels = list(mailing_worker_channels(worker))
    params = {"channels": channels, "worker_channel": worker}
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.id
                FROM mailing_campaigns c
                WHERE c.status = 'running'
                  AND c.channel = ANY(%(channels)s)
                  AND EXISTS (
                      SELECT 1
                      FROM mailing_recipients r
                      WHERE r.campaign_id = c.id
                        AND r.status = 'pending'
                        AND r.channel = %(worker_channel)s
                  )
                ORDER BY c.id
                LIMIT 1
                """,
                params,
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    """
                    SELECT id FROM mailing_campaigns
                    WHERE status = 'queued'
                      AND channel = ANY(%(channels)s)
                      AND (scheduled_at IS NULL OR scheduled_at <= NOW())
                    ORDER BY COALESCE(scheduled_at, created_at), id
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                    """,
                    params,
                )
                row = cur.fetchone()
                if not row:
                    conn.commit()
                    return None
                cur.execute(
                    """
                    UPDATE mailing_campaigns
                    SET status = 'running',
                        started_at = COALESCE(started_at, NOW())
                    WHERE id = %s
                    RETURNING *
                    """,
                    (int(row["id"]),),
                )
            else:
                cur.execute(
                    "SELECT * FROM mailing_campaigns WHERE id = %s",
                    (int(row["id"]),),
                )
            campaign = dict(cur.fetchone())
        conn.commit()
    return campaign


def apply_owner_mail_skip(campaign_id: int, *, channel: str | None = None) -> int:
    """Pending in this campaign who are on the owner skip list → skipped, not sent."""
    if not _use_postgres():
        return 0
    extra = ""
    params: dict[str, Any] = {
        "cid": int(campaign_id),
        "skip_usernames": list(MAIL_SKIP_USERNAMES),
        "skip_user_ids": list(MAIL_SKIP_USER_IDS),
        "skip_vk_ids": list(MAIL_SKIP_VK_IDS),
    }
    if channel in ("telegram", "vkontakte"):
        extra = " AND r.channel = %(channel)s"
        params["channel"] = channel
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE mailing_recipients r
                SET status = 'skipped', error = 'owner skip'
                FROM users u
                WHERE r.user_id = u.id
                  AND r.campaign_id = %(cid)s
                  AND r.status = 'pending'
                  {extra}
                  AND (
                    LOWER(BTRIM(COALESCE(u.username, ''))) = ANY(%(skip_usernames)s)
                    OR u.id = ANY(%(skip_user_ids)s)
                    OR u.vk_id = ANY(%(skip_vk_ids)s)
                  )
                """,
                params,
            )
            skipped = int(cur.rowcount or 0)
            if skipped:
                cur.execute(
                    """
                    UPDATE mailing_campaigns c
                    SET skipped_count = (
                        SELECT COUNT(*) FROM mailing_recipients r
                        WHERE r.campaign_id = c.id AND r.status = 'skipped'
                    )
                    WHERE c.id = %(cid)s
                    """,
                    {"cid": int(campaign_id)},
                )
        conn.commit()
    return skipped


def fetch_pending_recipients(
    campaign_id: int,
    limit: int = 25,
    *,
    channel: str | None = None,
) -> list[dict]:
    apply_owner_mail_skip(campaign_id, channel=channel)
    extra = ""
    params: dict[str, Any] = {
        "cid": int(campaign_id),
        "limit": max(1, min(int(limit), 100)),
    }
    if channel in ("telegram", "vkontakte"):
        extra = " AND channel = %(channel)s"
        params["channel"] = channel
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT *
                FROM mailing_recipients
                WHERE campaign_id = %(cid)s AND status = 'pending'{extra}
                ORDER BY id
                LIMIT %(limit)s
                FOR UPDATE SKIP LOCKED
                """,
                params,
            )
            rows = [dict(r) for r in cur.fetchall()]
        conn.commit()
    return rows


def mark_recipient(
    recipient_id: int,
    *,
    status: str,
    error: str | None = None,
) -> None:
    if status not in ("sent", "failed", "skipped"):
        raise ValueError("bad recipient status")
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_recipients
                SET status = %(status)s,
                    error = %(error)s,
                    sent_at = CASE WHEN %(status)s = 'sent' THEN NOW() ELSE sent_at END
                WHERE id = %(id)s AND status = 'pending'
                """,
                {
                    "id": int(recipient_id),
                    "status": status,
                    "error": (error or "")[:500] or None,
                },
            )
            cur.execute(
                """
                UPDATE mailing_campaigns c
                SET
                    sent_count = (
                        SELECT COUNT(*) FROM mailing_recipients r
                        WHERE r.campaign_id = c.id AND r.status = 'sent'
                    ),
                    failed_count = (
                        SELECT COUNT(*) FROM mailing_recipients r
                        WHERE r.campaign_id = c.id AND r.status = 'failed'
                    ),
                    skipped_count = (
                        SELECT COUNT(*) FROM mailing_recipients r
                        WHERE r.campaign_id = c.id AND r.status = 'skipped'
                    )
                WHERE c.id = (
                    SELECT campaign_id FROM mailing_recipients WHERE id = %(id)s
                )
                """,
                {"id": int(recipient_id)},
            )
        conn.commit()


def set_user_vk_blocked(user_id: int, *, blocked: bool = True) -> None:
    """VK-only block flag. Telegram is_blocked stays untouched."""
    if not _use_postgres() or not user_id:
        return
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET vk_is_blocked = %(blocked)s,
                    vk_blocked_at = CASE
                        WHEN %(blocked)s THEN COALESCE(vk_blocked_at, NOW())
                        ELSE NULL
                    END
                WHERE id = %(id)s
                  AND COALESCE(vk_is_blocked, false) IS DISTINCT FROM %(blocked)s
                """,
                {"id": int(user_id), "blocked": bool(blocked)},
            )
        conn.commit()


def finalize_if_complete(campaign_id: int) -> dict | None:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS n
                FROM mailing_recipients
                WHERE campaign_id = %s AND status = 'pending'
                """,
                (int(campaign_id),),
            )
            pending = int(cur.fetchone()["n"] or 0)
            if pending > 0:
                cur.execute(
                    "SELECT * FROM mailing_campaigns WHERE id = %s",
                    (int(campaign_id),),
                )
                row = cur.fetchone()
                conn.commit()
                return dict(row) if row else None
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET status = 'done', finished_at = NOW()
                WHERE id = %s AND status = 'running'
                RETURNING *
                """,
                (int(campaign_id),),
            )
            row = cur.fetchone()
        conn.commit()
    return dict(row) if row else get_campaign(campaign_id)


def list_recipients(
    campaign_id: int,
    *,
    status: str = "",
    page: int = 1,
    page_size: int = 50,
) -> dict:
    ensure_mailing_tables()
    if not _use_postgres():
        return {"rows": [], "total": 0, "page": 1, "pages": 1}
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    where = ["r.campaign_id = %(campaign_id)s"]
    params: dict[str, Any] = {"campaign_id": int(campaign_id)}
    if status in ("pending", "sent", "failed", "skipped"):
        where.append("r.status = %(status)s")
        params["status"] = status
    where_sql = " AND ".join(where)
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*) AS n FROM mailing_recipients r WHERE {where_sql}",
                params,
            )
            total = int(cur.fetchone()["n"] or 0)
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            params["limit"] = page_size
            params["offset"] = (page - 1) * page_size
            cur.execute(
                f"""
                SELECT r.*, u.name, u.username, u.phone
                FROM mailing_recipients r
                JOIN users u ON u.id = r.user_id
                WHERE {where_sql}
                ORDER BY r.id
                LIMIT %(limit)s OFFSET %(offset)s
                """,
                params,
            )
            rows = [dict(r) for r in cur.fetchall()]
    return {"rows": rows, "total": total, "page": page, "pages": pages}


def set_campaign_photos(campaign_id: int, photo_paths: list[str] | None) -> None:
    paths = campaign_photo_paths({"photo_paths": photo_paths or []})
    first = paths[0] if paths else None
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE mailing_campaigns
                SET photo_path = %s, photo_paths = %s
                WHERE id = %s
                """,
                (first, Json(paths), int(campaign_id)),
            )
        conn.commit()


def set_campaign_photo(campaign_id: int, photo_path: str | None) -> None:
    set_campaign_photos(campaign_id, [photo_path] if photo_path else [])


def iso(dt: Any) -> str:
    if not dt:
        return ""
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(dt)


def search_users_for_test(q: str, *, channel: str = "", limit: int = 20) -> list[dict]:
    """Find users by name / @username / phone for test mailing."""
    ensure_mailing_tables()
    if not _use_postgres():
        return []
    q = (q or "").strip()
    if len(q) < 1:
        return []
    q_user = q[1:].strip() if q.startswith("@") else q
    phone_digits = "".join(ch for ch in q if ch.isdigit())
    where = [
        "("
        "COALESCE(u.name, '') ILIKE %(q_like)s"
        " OR COALESCE(u.username, '') ILIKE %(q_user_like)s"
        " OR COALESCE(u.phone, '') ILIKE %(q_like)s"
        + (
            " OR regexp_replace(COALESCE(u.phone, ''), '\\D', '', 'g') LIKE %(q_phone_digits)s"
            if len(phone_digits) >= 3
            else ""
        )
        + ")"
    ]
    params: dict[str, Any] = {
        "q_like": f"%{q}%",
        "q_user_like": f"%{q_user}%",
        "limit": max(1, min(int(limit), 50)),
    }
    if len(phone_digits) >= 3:
        params["q_phone_digits"] = f"%{phone_digits}%"
    if channel == "telegram":
        where.append("u.telegram_id IS NOT NULL")
    elif channel == "vkontakte":
        where.append("u.vk_id IS NOT NULL")
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT u.id, u.name, u.username, u.phone, u.telegram_id, u.vk_id, u.source
                FROM users u
                WHERE {" AND ".join(where)}
                ORDER BY u.id DESC
                LIMIT %(limit)s
                """,
                params,
            )
            return [dict(r) for r in cur.fetchall()]


def create_followup_stub(
    *,
    followup_html: str,
    body_html: str = "",
    channel: str = "telegram",
    created_by: str = "owner",
    followup_until: date | str | None = None,
) -> int:
    """Store follow-up text so test/callback buttons can resolve mail_fu:<id>."""
    ensure_mailing_tables()
    if not _use_postgres():
        raise RuntimeError("PostgreSQL required")
    ch = channel if channel in ("telegram", "vkontakte", "both") else "telegram"
    until = _parse_iso_date(followup_until)
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO mailing_campaigns (
                    title, channel, status, body_html, followup_html, followup_until,
                    interval_sec, filters, total_count, created_by,
                    started_at, finished_at
                )
                VALUES (
                    'test-followup', %(channel)s, 'done', %(body)s, %(followup)s, %(until)s,
                    0, '{}'::jsonb, 0, %(created_by)s, NOW(), NOW()
                )
                RETURNING id
                """,
                {
                    "channel": ch,
                    "body": body_html or "",
                    "followup": (followup_html or "").strip(),
                    "until": until,
                    "created_by": created_by or "owner",
                },
            )
            cid = int(cur.fetchone()["id"])
        conn.commit()
    return cid


def get_user_for_mailing(user_id: int) -> dict | None:
    ensure_mailing_tables()
    if not _use_postgres():
        return None
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, username, phone, telegram_id, vk_id, source
                FROM users
                WHERE id = %s
                """,
                (int(user_id),),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def get_mailing_test_defaults() -> dict[str, dict]:
    """TG/VK users preselected in the mailing test box."""
    out: dict[str, dict] = {}
    for channel, user_id in MAILING_TEST_USER_IDS.items():
        row = get_user_for_mailing(int(user_id))
        if not row:
            continue
        out[channel] = {
            "id": int(row["id"]),
            "name": row.get("name") or "",
            "username": row.get("username") or "",
            "phone": row.get("phone") or "",
            "telegram_id": int(row["telegram_id"]) if row.get("telegram_id") else None,
            "vk_id": int(row["vk_id"]) if row.get("vk_id") else None,
        }
    return out
