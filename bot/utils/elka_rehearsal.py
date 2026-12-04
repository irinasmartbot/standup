"""One-time free rehearsal of «Ёлка для взрослых»: 7 Dec 2026 19:00 Temple Bar.

The afisha row can stay as Проверка (already added). Guest check lists hide it.
Bookings use format=elka so they land with ёлки in admin, not as проверка.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from bot.utils.ticket import MSK

ELKA_REHEARSAL_DATE = "07.12.2026"
ELKA_REHEARSAL_DATE_ISO = "2026-12-07"
ELKA_REHEARSAL_TIME = "19:00"
ELKA_REHEARSAL_LOCATION_NEEDLE = "temple"
ELKA_REHEARSAL_START_DT = datetime(2026, 12, 7, 19, 0, tzinfo=MSK)
ELKA_REHEARSAL_BUTTON_TEXT = "Зарегистрироваться"
ELKA_REHEARSAL_SHOW_PHRASE = "завтрашнюю репетицию «Ёлки для взрослых»"
ELKA_REHEARSAL_MISSING_TEXT = (
    "Регистрация пока недоступна. Попробуйте позже или напишите менеджеру @ccoverr"
)
ELKA_REHEARSAL_ADMIN_MISSING = (
    "В афише нет активного шоу 07.12.2026 19:00 Temple Bar. "
    "Нужна строка во вкладке Проверка или Ёлка."
)
ELKA_REHEARSAL_BOOKING_FORMAT = "elka"
ELKA_REHEARSAL_TIME_LINE = "Сбор гостей с 18:30, начало в 19:00"
ELKA_REHEARSAL_TICKET_TIME_LINE = "начало в 19.00"
ELKA_REHEARSAL_NO_CHANGE_DATE = "Для этой регистрации дату менять нельзя 😊"

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
ELKA_REHEARSAL_TICKET = _PROJECT_ROOT / "фото" / "elka_rehearsal_ticket.jpg"


def _norm_time(value: str | None) -> str:
    raw = (value or "").strip().replace(".", ":")
    return raw[:5]


def is_elka_rehearsal_slot(
    event_date: str | None = None,
    event_time: str | None = None,
    event_location: str | None = None,
) -> bool:
    if (event_date or "").strip() != ELKA_REHEARSAL_DATE:
        return False
    if _norm_time(event_time) != ELKA_REHEARSAL_TIME:
        return False
    loc = (event_location or "").casefold()
    if loc and ELKA_REHEARSAL_LOCATION_NEEDLE not in loc:
        return False
    return True


def is_elka_rehearsal_event(event: dict | None) -> bool:
    if not event:
        return False
    return is_elka_rehearsal_slot(
        event.get("date") or event.get("date_display"),
        event.get("time"),
        event.get("location") or "",
    )


def without_elka_rehearsal(events: list[dict] | None) -> list[dict]:
    return [event for event in (events or []) if not is_elka_rehearsal_event(event)]


def rehearsal_booking_format(
    event_date: str | None = None,
    event_time: str | None = None,
    event_location: str | None = None,
    *,
    default: str = "proverka",
) -> str:
    if is_elka_rehearsal_slot(event_date, event_time, event_location):
        return ELKA_REHEARSAL_BOOKING_FORMAT
    return default or "proverka"


def rehearsal_time_line(
    event_date: str | None = None,
    event_time: str | None = None,
    event_location: str | None = None,
    *,
    default: str | None = None,
) -> str:
    if is_elka_rehearsal_slot(event_date, event_time, event_location):
        return ELKA_REHEARSAL_TIME_LINE
    if default is not None:
        return default
    return event_time or ""


def allow_change_date(
    *,
    event_date: str | None = None,
    event_time: str | None = None,
    event_location: str | None = None,
    booking_id: int | None = None,
) -> bool:
    if is_elka_rehearsal_slot(event_date, event_time, event_location):
        return False
    if booking_id is not None and not (event_date and event_time):
        from bot.db.crud import get_booking_by_id

        row = get_booking_by_id(int(booking_id))
        if row and len(row) > 8:
            return not is_elka_rehearsal_slot(row[5], row[6], row[8])
    return True


def elka_rehearsal_ticket_path(
    event_date: str | None = None,
    event_time: str | None = None,
    event_location: str | None = None,
) -> str | None:
    if not is_elka_rehearsal_slot(event_date, event_time, event_location):
        return None
    path = str(ELKA_REHEARSAL_TICKET)
    return path if os.path.isfile(path) else None


async def find_elka_rehearsal_event() -> dict | None:
    from bot.services.sheets import load_events

    for fmt in ("proverka", "elka"):
        for event in await load_events(fmt):
            if is_elka_rehearsal_event(event):
                if not event.get("format"):
                    event["format"] = fmt
                return event
    return None


def find_elka_rehearsal_admin_event() -> dict | None:
    from bot.db.events_admin import list_events_for_admin

    for fmt in ("proverka", "elka"):
        grouped = list_events_for_admin(fmt)
        for item in grouped.get("active") or []:
            if is_elka_rehearsal_slot(
                item.get("date_display"),
                item.get("time"),
                item.get("location") or "",
            ):
                return item
    return None
