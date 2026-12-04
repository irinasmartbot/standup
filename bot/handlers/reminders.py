import asyncio
import logging
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import bot, CHANNEL_LINK
from bot.db.crud import get_booked_for_reminders, update_reminder_flag, annul_booking, save_confirm_message_id, get_booking_by_id
from bot.utils.bot_commands import refresh_user_commands
from bot.utils.nav_messages import delete_my_bookings_messages
from bot.utils.telegram_unreachable import telegram_user_unreachable
from bot.utils.ticket import format_date, now_msk, parse_event_datetime, parse_created_at

logger = logging.getLogger(__name__)


async def _clear_prev_buttons(booking_id: int, telegram_id: int):
    """Убирает кнопки из предыдущего сообщения цепочки (confirm_message_id)."""
    booking = get_booking_by_id(booking_id)
    if not booking:
        return
    # confirm_message_id — последняя колонка в BOOKING_SELECT_SQL.
    try:
        confirm_message_id = booking[-1]
    except (IndexError, TypeError):
        return
    if confirm_message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=telegram_id,
                message_id=confirm_message_id,
                reply_markup=None,
            )
        except Exception:
            pass


def booking_manage_kb(booking_id, include_ticket=True, *, include_change_date: bool | None = None):
    from bot.utils.elka_rehearsal import allow_change_date

    if include_change_date is None:
        include_change_date = allow_change_date(booking_id=booking_id)
    kb = InlineKeyboardBuilder()
    if include_ticket:
        kb.button(
            text="🎟 Получить билет 🎟",
            callback_data=f"get_ticket_{booking_id}",
            style="success",
        )
    kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{booking_id}")
    if include_change_date:
        kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
    kb.button(text="Изменить количество гостей", callback_data=f"change_guests_confirm_{booking_id}")
    kb.adjust(1)
    return kb.as_markup()


async def send_booking_reminder(row, reminder_type, *, booking_format: str = "proverka"):
    booking_id, telegram_id, name, event_date, event_time, event_address, event_location, guests, *_ = row
    if not telegram_id:
        logger.warning("Skip TG reminder for booking %s: no telegram_id", booking_id)
        return
    date_str = format_date(event_date)

    if reminder_type == "day":
        text = (
            f"{name}, мне необходимо подтвердить, либо отменить Вашу бронь на {date_str} в {event_time} 😊\n\n"
            f"Чтобы подтвердить бронь, нажми на «Получить билет» 👇"
        )
    else:
        from bot.utils.booking_texts import proverka_reminder_24h_text

        address_line = (event_address or "").strip()
        if event_location:
            address_line = f"{event_location}, {address_line}".strip(", ")
        text = proverka_reminder_24h_text(
            date_str=date_str,
            event_time=event_time,
            address_line=address_line,
            guests=guests or 1,
            expandable=False,
            booking_format=booking_format,
            event_date=event_date,
            event_location=event_location,
        )

    from bot.utils.elka_rehearsal import allow_change_date

    await _clear_prev_buttons(booking_id, telegram_id)
    sent = await bot.send_message(
        telegram_id,
        text,
        reply_markup=booking_manage_kb(
            booking_id,
            include_change_date=allow_change_date(
                event_date=event_date,
                event_time=event_time,
                event_location=event_location,
            ),
        ),
        parse_mode="HTML",
    )
    save_confirm_message_id(booking_id, sent.message_id)
    await refresh_user_commands(bot, telegram_id)


async def send_annulled_message(row):
    booking_id, telegram_id, *_ = row
    if not telegram_id:
        logger.warning("Annul booking %s without telegram notify (no telegram_id)", booking_id)
        annul_booking(booking_id)
        return
    await _clear_prev_buttons(booking_id, telegram_id)
    await delete_my_bookings_messages(bot, telegram_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="Перейти в главное меню", callback_data="main_menu")
    kb.adjust(1)
    try:
        await bot.send_message(
            telegram_id,
            f"Ваша бронь аннулирована, ждём Вас на других мероприятиях 😊\n\n"
            f"При возникновении вопросов - можно писать менеджеру @ccoverr\n\n"
            f"И не забудь заглянуть на наш <a href='{CHANNEL_LINK}'>канал анонсов</a>",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
    except Exception as exc:
        if not telegram_user_unreachable(exc):
            raise
        logger.info(
            "Booking %s: cannot notify Telegram (%s); still annulling",
            booking_id,
            exc,
        )
    annul_booking(booking_id)
    try:
        await refresh_user_commands(bot, telegram_id)
    except Exception as exc:
        if not telegram_user_unreachable(exc):
            logger.exception("refresh commands after annul %s", booking_id)


def _is_telegram_reminder_row(row) -> bool:
    telegram_id = row[1]
    source = (row[12] if len(row) > 12 else "") or ""
    if source == "vkontakte":
        return False
    if source == "telegram":
        return bool(telegram_id)
    return bool(telegram_id)


async def process_due_reminders():
    from bot.utils.reminder_schedule import plan_booking_reminders

    now = now_msk().replace(tzinfo=None)
    for booking_format in ("proverka", "residents", "elka"):
        for row in get_booked_for_reminders(booking_format):
            if not _is_telegram_reminder_row(row):
                continue
            booking_id = row[0]
            event_date = row[3]
            event_time = row[4]
            created_at = parse_created_at(row[8])
            reminder_24h_sent = bool(row[9])
            reminder_day_sent = bool(row[10])
            event_dt = parse_event_datetime(event_date, event_time)
            if not event_dt:
                logger.warning(
                    "Cannot parse event datetime for booking %s: %s %s",
                    booking_id,
                    event_date,
                    event_time,
                )
                continue

            plan = plan_booking_reminders(created_at, event_dt)
            day_fire_at = plan["reminder_day_at"]
            annul_at = plan["annul_at"]
            one_day_reminder_at = plan["reminder_24h_at"]

            try:
                # Напоминание накануне в 14:00 — только если бронь сделана за 2+ дня до шоу
                if (
                    not reminder_24h_sent
                    and one_day_reminder_at is not None
                    and now >= one_day_reminder_at
                    and now < event_dt
                ):
                    await send_booking_reminder(
                        row, "24h", booking_format=booking_format
                    )
                    update_reminder_flag(booking_id, "reminder_24h_sent")
                    try:
                        from bot.db.analytics import EVENT_BOOKING_REMINDER_24H, track_event

                        track_event(
                            EVENT_BOOKING_REMINDER_24H,
                            telegram_id=int(row[1]) if row[1] else None,
                            booking_id=int(booking_id),
                            props={"format": booking_format},
                        )
                    except Exception:
                        pass

                # Напоминание в день шоу
                if (
                    not reminder_day_sent
                    and day_fire_at is not None
                    and now >= day_fire_at
                    and now < event_dt
                ):
                    await send_booking_reminder(
                        row, "day", booking_format=booking_format
                    )
                    update_reminder_flag(booking_id, "reminder_day_sent")
                    try:
                        from bot.db.analytics import EVENT_BOOKING_REMINDER_DAY, track_event

                        track_event(
                            EVENT_BOOKING_REMINDER_DAY,
                            telegram_id=int(row[1]) if row[1] else None,
                            booking_id=int(booking_id),
                            props={"format": booking_format},
                        )
                    except Exception:
                        pass

                # Аннулирование (всегда после точки дневного напоминания + запас)
                if now >= annul_at:
                    await send_annulled_message(row)

            except Exception:
                logger.exception("Failed to process reminder for booking %s", booking_id)


async def reminder_loop():
    while True:
        await process_due_reminders()
        await asyncio.sleep(60)
