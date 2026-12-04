"""Resend / issue ticket images from admin (Telegram + VK)."""

from __future__ import annotations

import asyncio
import logging
import os
from html import escape

import psycopg
from psycopg.rows import dict_row

from bot.config import BOOKINGS_SOURCE, CHANNEL_LINK, DATABASE_URL, MANAGER_LINK, MANAGER_PHONE
from bot.utils.ticket import format_ticket_place, generate_ticket, guests_word

logger = logging.getLogger(__name__)


def _use_postgres() -> bool:
    return BOOKINGS_SOURCE == "postgres" and bool(DATABASE_URL)


def _is_certificate_booking(row: dict | None) -> bool:
    return (row or {}).get("booking_format", "").strip().lower() == "certificate"


def _certificate_no_ticket_error(meta: dict) -> dict:
    return {
        "ok": False,
        "error": "по сертификату билет картинкой не выдаём",
        **meta,
    }


def _bot_token() -> str:
    return (os.getenv("BOT_TOKEN") or "").strip()


def list_event_ticket_holders(event_id: int) -> list[dict]:
    """Confirmed bookings for an event (people who got / should have a ticket)."""
    if not _use_postgres() or not event_id:
        return []
    try:
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        b.id AS booking_id,
                        b.guests,
                        b.status,
                        b.ticket_message_id,
                        b.confirmed_at,
                        b.format AS booking_format,
                        b.source AS booking_source,
                        u.id AS user_id,
                        u.telegram_id,
                        u.vk_id,
                        u.name,
                        u.username,
                        u.phone,
                        e.id AS event_id,
                        e.event_date,
                        e.event_time,
                        e.location,
                        e.address
                    FROM bookings b
                    JOIN users u ON u.id = b.user_id
                    JOIN events e ON e.id = b.event_id
                    WHERE b.event_id = %(event_id)s
                      AND b.status = 'confirmed'
                      AND b.format IS DISTINCT FROM 'certificate'
                    ORDER BY b.confirmed_at NULLS LAST, b.id
                    """,
                    {"event_id": int(event_id)},
                )
                return [_serialize(row) for row in cur.fetchall()]
    except Exception:
        logger.exception("list_event_ticket_holders failed for %s", event_id)
        return []


def get_booking_for_ticket_resend(booking_id: int) -> dict | None:
    if not _use_postgres() or not booking_id:
        return None
    try:
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        b.id AS booking_id,
                        b.guests,
                        b.status,
                        b.ticket_message_id,
                        b.confirmed_at,
                        b.format AS booking_format,
                        b.source AS booking_source,
                        u.id AS user_id,
                        u.telegram_id,
                        u.vk_id,
                        u.name,
                        u.username,
                        u.phone,
                        e.id AS event_id,
                        e.event_date,
                        e.event_time,
                        e.location,
                        e.address
                    FROM bookings b
                    JOIN users u ON u.id = b.user_id
                    JOIN events e ON e.id = b.event_id
                    WHERE b.id = %(booking_id)s
                    """,
                    {"booking_id": int(booking_id)},
                )
                row = cur.fetchone()
                return _serialize(row) if row else None
    except Exception:
        logger.exception("get_booking_for_ticket_resend failed for %s", booking_id)
        return None


def _serialize(row: dict) -> dict:
    d = row.get("event_date")
    t = row.get("event_time")
    return {
        "booking_id": row.get("booking_id"),
        "guests": int(row.get("guests") or 0),
        "status": row.get("status") or "",
        "ticket_message_id": row.get("ticket_message_id"),
        "confirmed_at": row.get("confirmed_at"),
        "booking_format": row.get("booking_format") or "",
        "booking_source": row.get("booking_source") or "",
        "user_id": row.get("user_id"),
        "telegram_id": row.get("telegram_id"),
        "vk_id": row.get("vk_id"),
        "name": row.get("name") or "",
        "username": row.get("username") or "",
        "phone": row.get("phone") or "",
        "event_id": row.get("event_id"),
        "event_date": d.strftime("%d.%m.%Y") if hasattr(d, "strftime") else str(d or ""),
        "event_time": t.strftime("%H:%M") if hasattr(t, "strftime") else str(t or "")[:5],
        "location": row.get("location") or "",
        "address": row.get("address") or "",
        "has_ticket_msg": bool(row.get("ticket_message_id")),
    }


def _ticket_bytes(row: dict) -> bytes:
    address = row.get("address") or ""
    location = row.get("location") or ""
    place = format_ticket_place(location, address)
    buf = generate_ticket(
        row.get("name") or "",
        row.get("event_date") or "",
        row.get("event_time") or "",
        place,
        int(row.get("guests") or 1),
    )
    return buf.getvalue()


def ticket_image_bytes(booking_id: int) -> bytes | None:
    """Rebuild ticket JPEG for admin preview (same image as sent / resend)."""
    row = get_booking_for_ticket_resend(booking_id)
    if not row:
        return None
    # Показываем только тем, кому билет реально уходил (или был подтверждён).
    if row.get("status") != "confirmed" and not row.get("confirmed_at"):
        return None
    try:
        return _ticket_bytes(row)
    except Exception:
        logger.exception("ticket_image_bytes failed for booking %s", booking_id)
        return None


def _row_time_line(row: dict) -> str:
    from bot.utils.elka_rehearsal import rehearsal_time_line

    return rehearsal_time_line(
        row.get("event_date"),
        row.get("event_time"),
        row.get("location"),
    )


def _caption(row: dict, *, updated: bool) -> str:
    place = f"{row.get('location') or ''}, {row.get('address') or ''}".strip(", ")
    head = (
        "Обновлённый билет\n\nДанные мероприятия изменились — актуальный билет ниже.\n\n"
        if updated
        else "Билет\n\n"
    )
    return (
        f"{head}"
        f"<b>Данные по билету:</b>\n\n"
        f"<b>Ваше имя:</b> {escape(row.get('name') or '')}\n"
        f"<b>Дата:</b> {escape(row.get('event_date') or '')}\n"
        f"<b>Время:</b> {escape(_row_time_line(row))}\n"
        f"<b>Место:</b> {escape(place)}\n"
        f"<b>Количество гостей:</b> {guests_word(int(row.get('guests') or 1))}"
    )


def _is_vk_booking(row: dict) -> bool:
    source = (row.get("booking_source") or "").strip().lower()
    if source in {"vk", "vkontakte"}:
        return True
    return bool(row.get("vk_id")) and not row.get("telegram_id")


async def _resend_ticket_telegram(row: dict, *, updated: bool, extra_note: str = "") -> dict:
    booking_id = int(row["booking_id"])
    token = _bot_token()
    if not token:
        return {"ok": False, "error": "BOT_TOKEN не задан", "booking_id": booking_id}
    telegram_id = row.get("telegram_id")
    if not telegram_id:
        return {"ok": False, "error": "нет telegram_id", "booking_id": booking_id}

    from aiogram.types import BufferedInputFile
    from bot.db.crud import save_ticket_message_id
    from bot.utils.telegram_relay import create_telegram_bot

    bot = create_telegram_bot(token)
    try:
        note = (extra_note or "").strip()
        if note:
            await bot.send_message(chat_id=int(telegram_id), text=note)
        photo = BufferedInputFile(
            _ticket_bytes(row),
            filename=f"ticket_{booking_id}.jpg",
        )
        msg = await bot.send_photo(
            chat_id=int(telegram_id),
            photo=photo,
            caption=_caption(row, updated=updated),
            parse_mode="HTML",
        )
        save_ticket_message_id(booking_id, msg.message_id)
        return {"ok": True, "error": "", "booking_id": booking_id}
    finally:
        await bot.session.close()


async def _resend_ticket_vk(row: dict, *, updated: bool, extra_note: str = "") -> dict:
    booking_id = int(row["booking_id"])
    vk_id = row.get("vk_id")
    if not vk_id:
        return {"ok": False, "error": "нет vk_id", "booking_id": booking_id}

    from bot.db.crud import save_ticket_message_id
    from bot.vk.client import VKClient
    from bot.vk.config import load_vk_settings
    from bot.vk.formatting import format_vk_text

    settings = load_vk_settings()
    if not settings.is_configured:
        return {
            "ok": False,
            "error": "VK_GROUP_TOKEN/VK_GROUP_ID не заданы в .env админки",
            "booking_id": booking_id,
        }

    place = f"{row.get('location') or ''}, {row.get('address') or ''}".strip(", ")
    head = (
        "Обновлённый билет\n\nДанные мероприятия изменились — актуальный билет ниже.\n\n"
        if updated
        else "Билет\n\n"
    )
    caption = format_vk_text(
        f"{head}"
        f"<b>Данные по билету:</b>\n\n"
        f"<b>Ваше имя:</b> {row.get('name') or ''}\n"
        f"<b>Дата:</b> {row.get('event_date') or ''}\n"
        f"<b>Время:</b> {_row_time_line(row)}\n"
        f"<b>Место:</b> {place}\n"
        f"<b>Количество гостей:</b> {guests_word(int(row.get('guests') or 1))}"
    )
    client = VKClient(settings)
    peer_id = int(vk_id)
    note = (extra_note or "").strip()
    if note:
        await client.send_message(peer_id, note)
    attachment = await client.upload_message_photo(
        peer_id,
        _ticket_bytes(row),
        filename=f"ticket_{booking_id}.jpg",
    )
    msg_id = await client.send_message(peer_id, caption, attachment=attachment)
    await client.require_sent_photo(msg_id, peer_id=peer_id)
    save_ticket_message_id(booking_id, msg_id)
    return {"ok": True, "error": "", "booking_id": booking_id}


def _booking_audit_item(row: dict | None, booking_id: int | None = None) -> dict:
    row = row or {}
    return {
        "booking_id": row.get("booking_id") or booking_id,
        "name": (row.get("name") or "").strip(),
        "date": row.get("event_date") or "",
        "time": row.get("event_time") or "",
        "location": (row.get("location") or "").strip(),
        "event_id": row.get("event_id"),
    }


async def resend_ticket_async(
    booking_id: int, *, updated: bool = True, extra_note: str = ""
) -> dict:
    """Send ticket photo to the guest (Telegram or VK). Returns {ok, error, booking_id, ...}."""
    row = get_booking_for_ticket_resend(booking_id)
    meta = _booking_audit_item(row, booking_id)
    if not row:
        return {"ok": False, "error": "бронь не найдена", **meta}
    if _is_certificate_booking(row):
        return _certificate_no_ticket_error(meta)
    if row.get("status") != "confirmed":
        return {
            "ok": False,
            "error": f"статус «{row.get('status')}», нужен confirmed",
            **meta,
        }
    try:
        if _is_vk_booking(row):
            result = await _resend_ticket_vk(row, updated=updated, extra_note=extra_note)
        else:
            result = await _resend_ticket_telegram(row, updated=updated, extra_note=extra_note)
        result.update(meta)
        return result
    except Exception as exc:
        logger.exception("resend_ticket failed for booking %s", booking_id)
        try:
            from bot.utils.tech_alerts import alert_ticket_failure

            alert_ticket_failure(
                channel="admin_resend",
                booking_id=int(booking_id),
                user_id=row.get("vk_id") or row.get("telegram_id"),
                error=f"{type(exc).__name__}: {exc}",
            )
        except Exception:
            pass
        return {"ok": False, "error": str(exc), **meta}


def resend_ticket(booking_id: int, *, updated: bool = True, extra_note: str = "") -> dict:
    return asyncio.run(resend_ticket_async(booking_id, updated=updated, extra_note=extra_note))


def _is_raffle_booking(row: dict) -> bool:
    return (row.get("booking_format") or "").strip().lower() == "rozygrysh"


def _confirm_and_stop_reminders(booking_id: int, *, was_confirmed: bool) -> None:
    """Confirmed + reminder flags: no day/24h reminders, no auto-annul (only booked)."""
    from bot.db.crud import update_booking_status, update_reminder_flag

    if not was_confirmed:
        update_booking_status(booking_id, "confirmed")
    update_reminder_flag(booking_id, "reminder_24h_sent")
    update_reminder_flag(booking_id, "reminder_day_sent")


def _usual_place(row: dict) -> str:
    location = (row.get("location") or "").strip()
    address = (row.get("address") or "").strip()
    if location and address:
        return f"{location}, {address}"
    return location or address


def _usual_caption_html(row: dict, *, already_confirmed: bool, channel: str) -> str:
    """Same guest-facing ticket text as the bot (TG HTML or VK HTML before format_vk_text)."""
    from bot.utils.booking_texts import escobar_proverka_ticket_ps

    place = _usual_place(row)
    guests = int(row.get("guests") or 1)
    head = "Ваш билет ещё раз 👇\n\n" if already_confirmed else "Отлично!\n\n"
    if channel == "vk":
        head = (
            "<b>Ваш билет ещё раз</b> 👇\n\n"
            if already_confirmed
            else "<b>Отлично!</b>\n\n"
        )
    is_raffle = _is_raffle_booking(row)
    body = (
        f"{head}"
        "<b>Данные по билету:</b>\n\n"
        f"<b>Ваше имя:</b> {escape(row.get('name') or '')}\n"
        f"<b>Дата:</b> {escape(row.get('event_date') or '')}\n"
        f"<b>Время:</b> {escape(_row_time_line(row))}\n"
        f"<b>Место:</b> {escape(place)}\n"
        f"<b>Количество гостей:</b> {guests_word(guests)}\n\n"
        "Ждем вас на мероприятии ❤️\n\n"
    )
    if is_raffle:
        body += (
            "❗ <b>ВНИМАНИЕ, ваш билет на одного человека</b>, если вы хотите пойти с друзьями, "
            "чтобы вас посадили вместе — нажмите кнопку «Что, если я хочу прийти не один?» "
            "и узнайте информацию.\n\n"
        )
    if channel == "vk":
        body += (
            f"При вопросах — менеджеру ({escape(MANAGER_LINK)}). "
            f"Если срочно — звоните {escape(MANAGER_PHONE)}.\n\n"
            f"Канал анонсов: {escape(CHANNEL_LINK)}"
        )
    else:
        body += (
            "Если поменяются планы, пожалуйста, ОБЯЗАТЕЛЬНО НАЖМИТЕ КНОПКУ «Отменить бронь» 😊\n\n"
            f"При возникновении вопросов - можно писать менеджеру @ccoverr "
            f"(если срочно - звоните {escape(MANAGER_PHONE)})\n\n"
            f"И не забудь заглянуть на наш <a href=\"{escape(CHANNEL_LINK)}\">канал анонсов</a> "
            "(там часто дарят бесплатные билеты на платные шоу😉)"
        )
    body += escobar_proverka_ticket_ps(
        location=str(row.get("location") or ""),
        address=str(row.get("address") or ""),
        is_raffle=is_raffle,
    )
    return body


def _tg_manage_markup(booking_id: int, *, raffle: bool = False, include_change_date: bool | None = None):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.utils.elka_rehearsal import allow_change_date

    if include_change_date is None:
        include_change_date = allow_change_date(booking_id=booking_id)
    kb = InlineKeyboardBuilder()
    if raffle:
        kb.button(text="Отменить бронь", callback_data=f"rz_cancel_{booking_id}")
        kb.button(
            text="Что, если я хочу прийти не один?",
            callback_data="rz_not_alone",
        )
    else:
        kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{booking_id}")
        if include_change_date:
            kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
        kb.button(
            text="Изменить количество гостей",
            callback_data=f"change_guests_confirm_{booking_id}",
        )
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.adjust(1)
    return kb.as_markup()


async def _issue_ticket_telegram(row: dict, *, already_confirmed: bool) -> dict:
    booking_id = int(row["booking_id"])
    token = _bot_token()
    if not token:
        return {"ok": False, "error": "BOT_TOKEN не задан", "booking_id": booking_id}
    telegram_id = row.get("telegram_id")
    if not telegram_id:
        return {"ok": False, "error": "нет telegram_id", "booking_id": booking_id}

    from aiogram.types import BufferedInputFile
    from bot.db.crud import save_ticket_message_id
    from bot.utils.telegram_relay import create_telegram_bot

    bot = create_telegram_bot(token)
    try:
        photo = BufferedInputFile(
            _ticket_bytes(row),
            filename=f"ticket_{booking_id}.jpg",
        )
        msg = await bot.send_photo(
            chat_id=int(telegram_id),
            photo=photo,
            caption=_usual_caption_html(row, already_confirmed=already_confirmed, channel="tg"),
            reply_markup=_tg_manage_markup(booking_id, raffle=_is_raffle_booking(row)),
            parse_mode="HTML",
        )
        save_ticket_message_id(booking_id, msg.message_id)
        return {"ok": True, "error": "", "booking_id": booking_id}
    finally:
        await bot.session.close()


async def _issue_ticket_vk(row: dict, *, already_confirmed: bool) -> dict:
    booking_id = int(row["booking_id"])
    vk_id = row.get("vk_id")
    if not vk_id:
        return {"ok": False, "error": "нет vk_id", "booking_id": booking_id}

    from bot.db.crud import save_ticket_message_id
    from bot.vk.booking import manage_ticket_keyboard, raffle_ticket_manage_keyboard
    from bot.vk.client import VKClient
    from bot.vk.config import load_vk_settings
    from bot.vk.formatting import format_vk_text

    settings = load_vk_settings()
    if not settings.is_configured:
        return {
            "ok": False,
            "error": "VK_GROUP_TOKEN/VK_GROUP_ID не заданы в .env админки",
            "booking_id": booking_id,
        }

    place = _usual_place(row)
    guests = int(row.get("guests") or 1)
    head = (
        "<b>Ваш билет ещё раз</b> 👇\n\n"
        if already_confirmed
        else "<b>Отлично!</b>\n\n"
    )
    caption_src = (
        f"{head}"
        "<b>Данные по билету:</b>\n\n"
        f"<b>Ваше имя:</b> {row.get('name') or ''}\n"
        f"<b>Дата:</b> {row.get('event_date') or ''}\n"
        f"<b>Время:</b> {_row_time_line(row)}\n"
        f"<b>Место:</b> {place}\n"
        f"<b>Количество гостей:</b> {guests_word(guests)}\n\n"
        "Ждем вас на мероприятии ❤️\n\n"
    )
    if _is_raffle_booking(row):
        caption_src += (
            "❗ <b>ВНИМАНИЕ, ваш билет на одного человека</b>, если вы хотите пойти с друзьями, "
            "чтобы вас посадили вместе — нажмите кнопку «Что, если я хочу прийти не один?» "
            "и узнайте информацию.\n\n"
        )
    vk_manager = (settings.manager_link or "").strip() or MANAGER_LINK
    vk_community = (settings.community_link or "").strip() or CHANNEL_LINK
    caption_src += (
        f"При вопросах — менеджеру ({vk_manager}). "
        f"Если срочно — звоните {MANAGER_PHONE}.\n\n"
        f"Канал анонсов: {vk_community}"
    )
    from bot.utils.booking_texts import escobar_proverka_ticket_ps

    caption_src += escobar_proverka_ticket_ps(
        location=str(row.get("location") or ""),
        address=str(row.get("address") or ""),
        is_raffle=_is_raffle_booking(row),
    )
    caption = format_vk_text(caption_src)
    if _is_raffle_booking(row):
        keyboard = raffle_ticket_manage_keyboard(booking_id, manager_link=settings.manager_link)
    else:
        from bot.utils.elka_rehearsal import allow_change_date
        from bot.utils.show_formats import FREE_BOOKING_FORMATS

        keyboard = manage_ticket_keyboard(
            booking_id,
            settings.manager_link,
            can_change_guests=(row.get("booking_format") or "") in FREE_BOOKING_FORMATS,
            include_change_date=allow_change_date(
                event_date=row.get("event_date"),
                event_time=row.get("event_time"),
                event_location=row.get("location"),
            ),
        )

    client = VKClient(settings)
    peer_id = int(vk_id)
    attachment = await client.upload_message_photo(
        peer_id,
        _ticket_bytes(row),
        filename=f"ticket_{booking_id}.jpg",
    )
    msg_id = await client.send_message(
        peer_id, caption, attachment=attachment, keyboard=keyboard
    )
    await client.require_sent_photo(msg_id, peer_id=peer_id)
    save_ticket_message_id(booking_id, msg_id)
    return {"ok": True, "error": "", "booking_id": booking_id}


async def issue_ticket_from_admin_async(booking_id: int) -> dict:
    """Send usual ticket for any booking: confirm, stop reminders/annul, deliver message."""
    row = get_booking_for_ticket_resend(booking_id)
    meta = _booking_audit_item(row, booking_id)
    if not row:
        return {"ok": False, "error": "бронь не найдена", **meta}
    if _is_certificate_booking(row):
        return _certificate_no_ticket_error(meta)

    already_confirmed = (row.get("status") or "") == "confirmed"
    status = (row.get("status") or "").strip()
    if status not in {"booked", "confirmed"}:
        return {
            "ok": False,
            "error": f"статус «{status}», нужна бронь или билет (booked/confirmed)",
            **meta,
        }
    try:
        _confirm_and_stop_reminders(int(booking_id), was_confirmed=already_confirmed)
    except Exception as exc:
        logger.exception("confirm/reminders failed for booking %s", booking_id)
        return {"ok": False, "error": f"не удалось подтвердить: {exc}", **meta}

    # Refresh after status change (format/name unchanged, status now confirmed).
    row = get_booking_for_ticket_resend(booking_id) or row
    meta = _booking_audit_item(row, booking_id)

    try:
        if _is_vk_booking(row):
            result = await _issue_ticket_vk(row, already_confirmed=already_confirmed)
        else:
            result = await _issue_ticket_telegram(row, already_confirmed=already_confirmed)
        result.update(meta)
        result["confirmed"] = True
        result["reminders_stopped"] = True
        if not result.get("ok"):
            result["error"] = (
                (result.get("error") or "отправка не удалась")
                + " (бронь уже confirmed, напоминания сняты)"
            )
        return result
    except Exception as exc:
        logger.exception("issue_ticket_from_admin failed for booking %s", booking_id)
        try:
            from bot.utils.tech_alerts import alert_ticket_failure

            alert_ticket_failure(
                channel="admin_issue",
                booking_id=int(booking_id),
                user_id=row.get("vk_id") or row.get("telegram_id"),
                error=f"{type(exc).__name__}: {exc}",
            )
        except Exception:
            pass
        return {
            "ok": False,
            "error": f"{exc} (бронь уже confirmed, напоминания сняты)",
            "confirmed": True,
            "reminders_stopped": True,
            **meta,
        }


def issue_ticket_from_admin(booking_id: int) -> dict:
    return asyncio.run(issue_ticket_from_admin_async(booking_id))


async def resend_tickets_for_event_async(
    event_id: int, *, updated: bool = True, extra_note: str = ""
) -> dict:
    holders = list_event_ticket_holders(event_id)
    result = {"ok": 0, "fail": 0, "errors": [], "total": len(holders), "items": []}
    for row in holders:
        one = await resend_ticket_async(
            int(row["booking_id"]), updated=updated, extra_note=extra_note
        )
        item = _booking_audit_item(one, one.get("booking_id"))
        item["ok"] = bool(one.get("ok"))
        result["items"].append(item)
        if one.get("ok"):
            result["ok"] += 1
        else:
            result["fail"] += 1
            result["errors"].append(
                f"#{one.get('booking_id')}: {one.get('error') or 'ошибка'}"
            )
        await asyncio.sleep(0.05)
    if holders:
        first = holders[0]
        result["event"] = {
            "id": event_id,
            "date": first.get("event_date") or "",
            "time": first.get("event_time") or "",
            "location": (first.get("location") or "").strip(),
        }
    return result


def resend_tickets_for_event(
    event_id: int, *, updated: bool = True, extra_note: str = ""
) -> dict:
    return asyncio.run(
        resend_tickets_for_event_async(event_id, updated=updated, extra_note=extra_note)
    )
