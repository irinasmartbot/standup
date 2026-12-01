import asyncio
import logging

from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import CHANNEL_LINK, SITE_URL, bot
from bot.db.crud import (
    annul_booking,
    clear_raffle_after_user_cancel,
    clear_raffle_nav,
    get_booked_for_reminders,
    get_booking_by_id,
    get_confirmed_raffle_past_for_cleanup,
    get_raffle_nav,
    save_confirm_message_id,
    update_reminder_flag,
)
from bot.utils.booking_texts import reminder_details_cut
from bot.utils.bot_commands import refresh_user_commands
from bot.utils.nav_messages import delete_my_bookings_messages
from bot.utils.telegram_unreachable import telegram_user_unreachable
from bot.utils.ticket import format_date, now_msk, parse_created_at, parse_event_datetime

logger = logging.getLogger(__name__)


def _manager_username():
    from bot.config import MANAGER_LINK
    return "@" + MANAGER_LINK.rstrip("/").split("/")[-1]


def _raffle_reminder_kb(booking_id, include_ticket=True):
    kb = InlineKeyboardBuilder()
    if include_ticket:
        kb.button(
            text="🎟 Получить билет 🎟",
            callback_data=f"rz_ticket_{booking_id}",
            style="success",
        )
    kb.button(text="Отменить бронь", callback_data=f"rz_cancel_{booking_id}")
    kb.adjust(1)
    return kb.as_markup()


async def _clear_prev_buttons(booking_id: int, telegram_id: int):
    booking = get_booking_by_id(booking_id)
    if not booking:
        return
    confirm_message_id = booking[-1]
    if confirm_message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=telegram_id,
                message_id=confirm_message_id,
                reply_markup=None,
            )
        except Exception:
            pass


async def _delete_raffle_nav_messages(telegram_id: int):
    nav = get_raffle_nav(telegram_id)
    if not nav:
        return
    for mid in nav:
        if mid:
            try:
                await bot.delete_message(telegram_id, mid)
            except Exception:
                pass
    clear_raffle_nav(telegram_id)


async def send_raffle_reminder(row, reminder_type: str):
    booking_id, telegram_id, name, event_date, event_time, event_address, event_location, guests, *_ = row
    date_str = format_date(event_date)
    location_line = f"📍 Локация {event_location}, {event_address}".strip(", ")

    if reminder_type == "day":
        text = (
            f"{name}, мне необходимо подтвердить, либо отменить Вашу бронь на {date_str} в {event_time} 😊\n\n"
            f"<u>Чтобы подтвердить бронь, нажми на «Получить билет»</u> 👇"
        )
    else:
        text = (
            f"Привет! 😊 Пишу подтвердить бронь на завтрашнее ШОУ! 🎤\n\n"
            f"<b>Чтобы подтвердить бронь, нажми на кнопку «Получить билет»</b>\n"
            f"❗️ <b>Внимание, если Вы не успеете подтвердить бронь, она будет аннулирована.</b>\n\n"
            f"{reminder_details_cut(event_time=event_time, location_line=location_line, guests=guests or 1)}"
        )

    await _clear_prev_buttons(booking_id, telegram_id)
    sent = await bot.send_message(
        telegram_id,
        text,
        reply_markup=_raffle_reminder_kb(booking_id, include_ticket=True),
        parse_mode="HTML",
    )
    save_confirm_message_id(booking_id, sent.message_id)
    await refresh_user_commands(bot, telegram_id)


async def send_raffle_annulled(row):
    booking_id, telegram_id, *_ = row
    await _clear_prev_buttons(booking_id, telegram_id)
    await _delete_raffle_nav_messages(telegram_id)
    await delete_my_bookings_messages(bot, telegram_id)

    kb = InlineKeyboardBuilder()
    kb.button(text="Перейти в главное меню", callback_data="main_menu")
    kb.adjust(1)
    site = SITE_URL.replace("https://", "").replace("http://", "")
    try:
        await bot.send_message(
            telegram_id,
            f"Ваша бронь аннулирована, ждём Вас на других мероприятиях, "
            f"актуальная афиша всегда на нашем сайте: {site}\n\n"
            f"При возникновении вопросов - можно писать менеджеру {_manager_username()}\n\n"
            f"И не забудь заглянуть на наш <a href='{CHANNEL_LINK}'>канал анонсов</a> "
            f"(там часто дарят бесплатные билеты на платные шоу 😉)",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
    except Exception as exc:
        if not telegram_user_unreachable(exc):
            raise
        logger.info(
            "Raffle booking %s: cannot notify Telegram (%s); still annulling",
            booking_id,
            exc,
        )
    annul_booking(booking_id)
    clear_raffle_after_user_cancel(telegram_id, reason="booking_annulled")
    try:
        await refresh_user_commands(bot, telegram_id)
    except Exception as exc:
        if not telegram_user_unreachable(exc):
            logger.exception("refresh commands after raffle annul %s", booking_id)


async def process_raffle_reminders():
    from bot.handlers.rozygrysh import process_due_raffle_after_accept
    from bot.utils.reminder_schedule import plan_booking_reminders

    try:
        await process_due_raffle_after_accept()
    except Exception:
        logger.exception("Failed to process raffle after-accept queue")

    now = now_msk().replace(tzinfo=None)
    for telegram_id in get_confirmed_raffle_past_for_cleanup():
        try:
            await _delete_raffle_nav_messages(telegram_id)
        except Exception:
            logger.exception("Failed to cleanup raffle nav for %s", telegram_id)

    for row in get_booked_for_reminders("rozygrysh"):
        booking_id = row[0]
        event_date = row[3]
        event_time = row[4]
        created_at = parse_created_at(row[8])
        reminder_24h_sent = bool(row[9])
        reminder_day_sent = bool(row[10])
        event_dt = parse_event_datetime(event_date, event_time)
        if not event_dt:
            logger.warning("Cannot parse raffle event datetime for booking %s", booking_id)
            continue

        plan = plan_booking_reminders(created_at, event_dt)
        day_fire_at = plan["reminder_day_at"]
        annul_at = plan["annul_at"]
        one_day_reminder_at = plan["reminder_24h_at"]

        try:
            if (
                not reminder_24h_sent
                and one_day_reminder_at is not None
                and now >= one_day_reminder_at
                and now < event_dt
            ):
                await send_raffle_reminder(row, "24h")
                update_reminder_flag(booking_id, "reminder_24h_sent")

            if (
                not reminder_day_sent
                and day_fire_at is not None
                and now >= day_fire_at
                and now < event_dt
            ):
                await send_raffle_reminder(row, "day")
                update_reminder_flag(booking_id, "reminder_day_sent")

            if now >= annul_at:
                await send_raffle_annulled(row)

        except Exception:
            logger.exception("Failed to process raffle reminder for booking %s", booking_id)


async def raffle_reminder_loop():
    while True:
        await process_raffle_reminders()
        await asyncio.sleep(60)
