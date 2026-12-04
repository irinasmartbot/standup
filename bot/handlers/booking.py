import logging
import os
import random
from datetime import datetime
from html import escape

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, FSInputFile, BufferedInputFile
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
from bot.utils.reply_keyboard import clear_reply_keyboard
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import bot, MANAGER_LINK, CHANNEL_LINK, MANAGER_PHONE, TICKET_TEMPLATE
from bot.db.analytics import (
    EVENT_BRANCH_PROVERKA,
    EVENT_BRANCH_RESIDENTS,
    EVENT_SHOW_CARD,
    browse_mode_from_callback,
    track_event,
)
from bot.db.crud import (
    get_booking, get_active_booking_by_id, get_booking_by_id, create_booking,
    update_booking_status, update_booking_guests, get_total_guests,
    save_ticket_message_id, save_confirm_message_id, get_last_phone,
    get_active_bookings_by_user, get_booking_format,
    has_pdn_consent, set_pdn_consent,
)
from bot.pdn_consent import (
    BTN_CONSENT_ACCEPTED,
    BTN_GIVE_CONSENT,
    CB_CONSENT_BOOKING,
    CONSENT_TEXT,
)
from bot.services.sheets import load_events, get_event, get_event_by_id
from bot.utils.elka_rehearsal import without_elka_rehearsal
from bot.utils.show_formats import RESIDENTS
from bot.utils.bot_commands import refresh_user_commands
from bot.utils.booking_texts import reminder_details_cut, same_day_booking_warning
from bot.utils.phone import PHONE_INVALID_TEXT, normalize_phone
from bot.utils.tg_callback import message_text, reply_target

logger = logging.getLogger(__name__)

from bot.utils.ticket import (
    MONTHS,
    event_already_passed,
    format_date,
    format_ticket_place,
    generate_ticket,
    guests_word,
    now_msk,
)
from bot.utils.nav_messages import (
    remember_booking_nav,
    forget_booking_nav,
    delete_booking_nav,
    delete_my_bookings_messages,
    is_protected_ticket_message,
    remember_issued_ticket_message,
    pop_extra_ticket_messages,
)

router = Router()

# защита от двойного нажатия «Получить билет» в проверке материала
_TICKET_IN_PROGRESS: set[int] = set()

# Корень проекта — два уровня выше bot/handlers/booking.py
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PHOTOS_DIR = os.path.join(_PROJECT_ROOT, "фото")
WELCOME_MARKER = "Мы делаем шоу в различных заведениях в центре Москвы каждый день"
VENUE_PHOTO_FILES = {"temple_bar.jpg", "escobar.jpg", "nebar.jpg"}
SYSTEM_PHOTO_FILES = {
    "ticket_template.jpg",
    "hitloto_start.png",
    "photo_2026-07-21_01-59-43.jpg",
    "residents_start.jpg",
    "photo_2026-10-02_19-50-45.jpg",
    "pushkin-2026-09-15.jpg",
    "cert_number_hint.jpg",
    "cert_electronic_blank.jpg",
}
MAX_RANDOM_PHOTO_SIZE = 10 * 1024 * 1024


def _random_check_photo():
    """Возвращает случайное фото из папки 'фото', исключая шаблон билета и инструкцию отзыва."""
    ticket_name = os.path.basename(TICKET_TEMPLATE)
    try:
        files = [
            f for f in os.listdir(PHOTOS_DIR)
            if f.lower().endswith((".jpg", ".jpeg", ".png"))
            and f != ticket_name
            and f.lower() not in VENUE_PHOTO_FILES
            and f.lower() not in SYSTEM_PHOTO_FILES
            and not f.lower().startswith("rozygrysh_otzyv")
            and not f.lower().startswith("hitloto")
            and not f.lower().startswith("pushkin")
            and os.path.getsize(os.path.join(PHOTOS_DIR, f)) <= MAX_RANDOM_PHOTO_SIZE
        ]
    except FileNotFoundError:
        files = []
    if files:
        return FSInputFile(os.path.join(PHOTOS_DIR, random.choice(files)))
    fallback = os.path.join(_PROJECT_ROOT, "check_photo.jpg")
    if os.path.exists(fallback):
        return FSInputFile(fallback)
    return None


async def _answer_with_check_photo(message, text: str, reply_markup=None, parse_mode=None, track_nav=False):
    """Отправляет сообщение с рандомным фото проверки, если фото доступны."""
    sent = None
    photo = _random_check_photo()
    if photo:
        try:
            sent = await message.answer_photo(
                photo=photo,
                caption=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        except Exception:
            sent = None
    if sent is None:
        sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    if track_nav and sent:
        remember_booking_nav(message.chat.id, sent.message_id)
    return sent


async def _delete_previous_menu_message(call: CallbackQuery):
    msg = call.message
    if msg is None:
        return
    # Старое сообщение могли удалить / оно InaccessibleMessage — без .text/.caption.
    text = message_text(msg)
    if WELCOME_MARKER in text:
        return
    telegram_id = call.from_user.id if call.from_user else None
    if is_protected_ticket_message(telegram_id, msg.message_id):
        return
    forget_booking_nav(msg.chat.id, msg.message_id)
    try:
        await reply_target(call).delete()
    except Exception:
        pass


def _manage_kb(booking_id, *, include_change_date: bool | None = None):
    """Клавиатура управления бронью без кнопки 'Получить билет'."""
    from bot.utils.elka_rehearsal import allow_change_date

    if include_change_date is None:
        include_change_date = allow_change_date(booking_id=booking_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{booking_id}")
    if include_change_date:
        kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
    kb.button(text="Изменить количество гостей", callback_data=f"change_guests_confirm_{booking_id}")
    kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.adjust(1)
    return kb.as_markup()


async def _remove_ticket_button(booking_id: int, chat_id: int):
    """Убирает кнопку 'Получить билет' из сохранённого сообщения подтверждения."""
    booking = get_booking_by_id(booking_id)
    if not booking:
        return
    confirm_message_id = booking[-1] if len(booking) > 15 else None
    if confirm_message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=confirm_message_id,
                reply_markup=None,
            )
        except Exception:
            pass


async def _delete_ticket(booking_id: int, chat_id: int):
    """Стирает билет только при отмене брони или переносе даты, если он уже выдан."""
    booking = get_booking_by_id(booking_id)
    ids: set[int] = set()
    ticket_message_id = None
    if booking:
        ticket_message_id = booking[-2]
        if ticket_message_id:
            try:
                ids.add(int(ticket_message_id))
            except (TypeError, ValueError):
                pass
    ids.update(pop_extra_ticket_messages(booking_id, chat_id=chat_id))
    if not ids:
        return
    deleted_primary = False
    for mid in ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
            if ticket_message_id and mid == int(ticket_message_id):
                deleted_primary = True
        except Exception:
            pass
    if ticket_message_id and not deleted_primary:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text="❌ Ваш электронный билет аннулирован в связи с изменением или отменой брони.",
            )
        except Exception:
            pass

BOOKING_RULES_TEXT = """📋 <b>Порядок посещения шоу:</b>

1. Сбор гостей начинается за полчаса до начала шоу

2. Рассадка осуществляется по мере прихода, чтобы занять лучшие места, приходите вовремя 👊 Возможна подсадка за один стол других гостей для небольших компаний.

3. Обратите внимание, что при посещении шоу заказ минимум одной позиции по меню является обязательным.

4. Если поменяются планы, пожалуйста, ОБЯЗАТЕЛЬНО ПРЕДУПРЕДИТЕ 😊 - у вас будет возможность отменить бронь или изменить дату при необходимости 👌"""


class BookingState(StatesGroup):
    waiting_name = State()
    waiting_phone = State()
    waiting_guests = State()
    waiting_new_guests = State()
    waiting_new_name = State()
    waiting_new_phone = State()


async def _public_check_events():
    return without_elka_rehearsal(await load_events())


async def check_dates_kb():
    events = await _public_check_events()
    dates = sorted(set(e["date"] for e in events), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    kb = InlineKeyboardBuilder()
    for date in dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"date_{date}")
    kb.button(text="📍 Выбор по площадке", callback_data="by_venue")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    # Даты по 2 в ряд, служебные кнопки — отдельными строками
    n = len(dates)
    widths = [2] * (n // 2)
    if n % 2:
        widths.append(1)
    widths.extend([1, 1])
    kb.adjust(*widths)
    return kb.as_markup()


async def send_event_card(message, event, back_callback="check_dates", *, telegram_id=None):
    if telegram_id:
        track_event(
            EVENT_SHOW_CARD,
            telegram_id=telegram_id,
            event_id=event.get("id"),
            props={
                "format": "proverka",
                "browse": browse_mode_from_callback(back_callback),
                "date": event.get("date"),
                "time": event.get("time"),
                "location": event.get("location"),
            },
        )
    date_str = format_date(event["date"])
    text = f"{date_str}\n{event['weekday']}\n\n{event['time']}\n{event['address']}\n{event['description']}"
    kb = InlineKeyboardBuilder()
    kb.button(text="🎟 Забронировать билеты", callback_data=f"book_event_{event['date']}_{event['time']}")
    kb.button(text="📋 Правила бронирования", callback_data="booking_rules")
    kb.button(text="◀️ Назад", callback_data=back_callback)
    kb.adjust(1)
    from bot.utils.event_poster import tg_send_event_card

    await tg_send_event_card(
        message,
        event.get("image"),
        caption=text,
        reply_markup=kb.as_markup(),
    )


async def check_format_entry(message):
    """Экран бесплатной брони: Проверка материала (дата / площадка)."""
    track_event(EVENT_BRANCH_PROVERKA, telegram_id=message.from_user.id)
    # Если клиент прервал ввод телефона и вернулся к формату — убрать reply-клавиатуру.
    await clear_reply_keyboard(message)
    kb = InlineKeyboardBuilder()
    kb.button(text="📅 Выбрать по дате", callback_data="check_dates")
    kb.button(text="📍 Выбор по площадке", callback_data="by_venue")
    kb.button(text="◀️ Назад", callback_data="book")
    kb.adjust(1)
    await _answer_with_check_photo(
        message,
        "Привет! 😊 Я помогу тебе забронировать места на <b>Проверку материала</b> "
        "от Moscow StandUp Show 🎤\n\nВыбирай формат поиска мероприятий 👇",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
        track_nav=True,
    )


async def start_elka_rehearsal_booking_from_call(
    call: CallbackQuery, state: FSMContext
) -> None:
    """Mailing button: register for the 7 Dec rehearsal using the проверка flow."""
    from bot.db.mailing import FOLLOWUP_EXPIRED_TEXT
    from bot.utils.elka_rehearsal import (
        ELKA_REHEARSAL_MISSING_TEXT,
        find_elka_rehearsal_event,
    )

    event = await find_elka_rehearsal_event()
    if not event:
        await reply_target(call).answer(ELKA_REHEARSAL_MISSING_TEXT)
        await call.answer()
        return
    event_date = event["date"]
    event_time = event["time"]
    if event_already_passed(event_date, event_time):
        await reply_target(call).answer(FOLLOWUP_EXPIRED_TEXT)
        await call.answer()
        return

    existing = get_booking(call.from_user.id, event_date, event_time)
    if existing:
        date_str = format_date(event_date)
        kb = InlineKeyboardBuilder()
        kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{existing[0]}")
        kb.adjust(1)
        from bot.utils.elka_rehearsal import rehearsal_time_line

        await reply_target(call).answer(
            f"⚠️ ВНИМАНИЕ, мы уже внесли Вас в списки гостей:\n\n"
            f"Дата: {date_str}\n"
            f"Время: {rehearsal_time_line(event_date, event_time, event.get('location'))}\n"
            f"Локация: {existing[8]}\n"
            f"Количество гостей: {existing[9]} чел.\n\n"
            f"Вы не можете забронировать повторный билет на данное мероприятие",
            reply_markup=kb.as_markup(),
        )
        await call.answer()
        return

    name = " ".join(
        p for p in (call.from_user.first_name or "", call.from_user.last_name or "") if p
    ).strip()
    await state.update_data(
        event_date=event_date,
        event_time=event_time,
        event_id=event.get("id"),
        event_format=event.get("format") or "proverka",
        booking_format="elka",
        name=name,
    )

    same_day_alert = same_day_booking_warning(
        call.from_user.id, event_date, exclude_time=event_time, for_alert=True
    )
    if not has_pdn_consent(telegram_id=call.from_user.id):
        await _send_pdn_consent_tg(call.message, CB_CONSENT_BOOKING)
        if same_day_alert:
            await call.answer(same_day_alert, show_alert=True)
        else:
            await call.answer()
        return

    await _ask_booking_name(call, state)
    if same_day_alert:
        await call.answer(same_day_alert, show_alert=True)
    else:
        await call.answer()


@router.callback_query(lambda c: c.data == "check")
async def check_format(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await check_format_entry(reply_target(call))
    await call.answer()


@router.callback_query(lambda c: c.data == "check_dates")
async def check_dates(call: CallbackQuery):
    # Сразу гасим «часики» у кнопки — иначе при медленной загрузке фото кажется, что зависло.
    await call.answer()
    kb = await check_dates_kb()
    text = "Выбирай дату 👇"
    message = reply_target(call)
    telegram_id = call.from_user.id if call.from_user else None
    clicked_mid = call.message.message_id if call.message else None
    # Билет не переписываем датами.
    # Сообщение с фото не правим in-place: edit_media оставляет в истории
    # старый постер шоу, и при выборе даты Telegram на секунду его вспыхивает.
    if getattr(call.message, "photo", None):
        await _delete_previous_menu_message(call)
        await _answer_with_check_photo(reply_target(call), text, reply_markup=kb, track_nav=True)
        return
    if not is_protected_ticket_message(telegram_id, clicked_mid):
        try:
            await call.message.edit_text(text, reply_markup=kb)
            forget_booking_nav(message.chat.id, call.message.message_id)
            remember_booking_nav(message.chat.id, call.message.message_id)
            return
        except Exception:
            pass
    await _delete_previous_menu_message(call)
    await _answer_with_check_photo(reply_target(call), text, reply_markup=kb, track_nav=True)


@router.callback_query(lambda c: c.data == "by_venue")
async def by_venue(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    events = await _public_check_events()
    venues = sorted(set(e["location"] for e in events))
    kb = InlineKeyboardBuilder()
    for venue in venues:
        kb.button(text=venue, callback_data=f"venue_{venue}")
    kb.button(text="📅 Выбор по дате", callback_data="check_dates")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    # Площадки по 1 в ряд, служебные кнопки — отдельными строками
    kb.adjust(*([1] * len(venues)), 1, 1)
    await _answer_with_check_photo(message, "Выбирай локацию 👇", reply_markup=kb.as_markup(), track_nav=True)
    await call.answer()


@router.callback_query(
    F.data.startswith("venue_")
    & ~F.data.startswith("venue_event_")
    & ~F.data.startswith("venue_date_")
)
async def venue_events(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    venue = call.data.replace("venue_", "")
    events = await _public_check_events()
    filtered = sorted(
        [e for e in events if e["location"] == venue],
        key=lambda x: datetime.strptime(x["date"], "%d.%m.%Y"),
    )
    if len(filtered) == 1:
        await send_event_card(
            message, filtered[0], back_callback="by_venue", telegram_id=call.from_user.id
        )
        await call.answer()
        return

    dates = sorted(set(e["date"] for e in filtered), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    kb = InlineKeyboardBuilder()
    for date in dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"venue_date_{date}_{venue}")
    kb.button(text="📍 Назад к выбору локации", callback_data="by_venue")
    widths = [2] * (len(dates) // 2)
    if len(dates) % 2:
        widths.append(1)
    widths.append(1)
    kb.adjust(*widths)
    sent = await message.answer(f"Мероприятия в {venue} 👇", reply_markup=kb.as_markup())
    remember_booking_nav(message.chat.id, sent.message_id)
    await call.answer()


@router.callback_query(F.data.startswith("venue_date_"))
async def venue_date_events(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    payload = call.data.replace("venue_date_", "", 1)
    date, venue = payload.split("_", 1)
    events = await _public_check_events()
    day_events = sorted(
        [e for e in events if e["location"] == venue and e["date"] == date],
        key=lambda x: x["time"],
    )
    if not day_events:
        await message.answer("Это мероприятие уже прошло 😊", reply_markup=await check_dates_kb())
        await call.answer()
        return
    if len(day_events) == 1:
        await send_event_card(
            message,
            day_events[0],
            back_callback=f"venue_{venue}",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    kb = InlineKeyboardBuilder()
    for e in day_events:
        kb.button(
            text=f"{e['time']} — {e['location']}",
            callback_data=f"venue_event_{venue}_{e['date']}_{e['time']}",
        )
    kb.button(text="◀️ Назад", callback_data=f"venue_{venue}")
    kb.adjust(1)
    await message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(F.data.startswith("date_"))
async def show_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    date = call.data.replace("date_", "")
    events = await _public_check_events()
    day_events = [e for e in events if e["date"] == date]
    if not day_events:
        await message.answer("Это мероприятие уже прошло 😊 Выбери новую дату!", reply_markup=await check_dates_kb())
        await call.answer()
        return
    if len(day_events) == 1:
        await send_event_card(message, day_events[0], telegram_id=call.from_user.id)
    else:
        kb = InlineKeyboardBuilder()
        for e in day_events:
            kb.button(text=f"🕐 {e['time']} — {e['location']}", callback_data=f"event_{e['date']}_{e['time']}")
        kb.adjust(1)
        await message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(F.data.startswith("event_"))
async def show_specific_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    event_date, event_time = call.data.replace("event_", "", 1).split("_", 1)
    events = await _public_check_events()
    event = next((e for e in events if e["date"] == event_date and e["time"] == event_time), None)
    if event:
        await send_event_card(message, event, telegram_id=call.from_user.id)
    await call.answer()


@router.callback_query(F.data.startswith("venue_event_"))
async def show_specific_venue_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    message = reply_target(call)
    venue, event_date, event_time = call.data.replace("venue_event_", "", 1).rsplit("_", 2)
    events = await _public_check_events()
    event = next(
        (
            e for e in events
            if e["location"] == venue and e["date"] == event_date and e["time"] == event_time
        ),
        None,
    )
    if event:
        await send_event_card(
            message, event, back_callback=f"venue_{venue}", telegram_id=call.from_user.id
        )
    await call.answer()


@router.callback_query(lambda c: c.data == "booking_rules")
async def show_booking_rules(call: CallbackQuery):
    await reply_target(call).answer(BOOKING_RULES_TEXT, parse_mode="HTML")
    await call.answer()


async def _ask_booking_name(call: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    name = (data.get("name") or "").strip()
    if not name:
        name = " ".join(
            p for p in (call.from_user.first_name or "", call.from_user.last_name or "") if p
        ).strip()
        await state.update_data(name=name)
    kb = InlineKeyboardBuilder()
    kb.button(text="Все верно 👌", callback_data="name_confirm")
    kb.button(text="Изменить", callback_data="name_change")
    kb.adjust(2)
    await reply_target(call).answer(
        f"Для бронирования вам нужно заполнить некоторые данные\n\nВаше имя <b>{escape(name)}</b>, верно?",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


async def _send_pdn_consent_tg(message, callback_data: str) -> None:
    kb = InlineKeyboardBuilder()
    kb.button(text=BTN_GIVE_CONSENT, callback_data=callback_data)
    kb.adjust(1)
    await message.answer(CONSENT_TEXT, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("book_event_"))
async def start_booking(call: CallbackQuery, state: FSMContext):
    event_date, event_time = call.data.replace("book_event_", "", 1).split("_", 1)
    try:
        if datetime.strptime(event_date, "%d.%m.%Y").date() < now_msk().date():
            await call.message.answer("Это мероприятие уже прошло 😊 Выбери новую дату!", reply_markup=await check_dates_kb())
            await call.answer()
            return
    except Exception:
        pass

    existing = get_booking(call.from_user.id, event_date, event_time)
    if existing:
        date_str = format_date(event_date)
        kb = InlineKeyboardBuilder()
        kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{existing[0]}")
        kb.button(
            text="Выбрать другую дату",
            callback_data="check_dates",
            style="success",
        )
        kb.adjust(1)
        await call.message.answer(
            f"⚠️ ВНИМАНИЕ, мы уже внесли Вас в списки гостей:\n\n"
            f"Дата: {date_str}\n"
            f"Время: {existing[6]}\n"
            f"Локация: {existing[8]}\n"
            f"Количество гостей: {existing[9]} чел.\n\n"
            f"Вы не можете забронировать повторный билет на данное мероприятие",
            reply_markup=kb.as_markup(),
        )
        await call.answer()
        return

    await state.update_data(event_date=event_date, event_time=event_time, event_format="proverka", booking_format="proverka")
    name = " ".join(
        p for p in (call.from_user.first_name or "", call.from_user.last_name or "") if p
    ).strip()
    await state.update_data(name=name)

    same_day_alert = same_day_booking_warning(
        call.from_user.id, event_date, exclude_time=event_time, for_alert=True
    )

    if not has_pdn_consent(telegram_id=call.from_user.id):
        await _send_pdn_consent_tg(call.message, CB_CONSENT_BOOKING)
        if same_day_alert:
            await call.answer(same_day_alert, show_alert=True)
        else:
            await call.answer()
        return

    await _ask_booking_name(call, state)
    if same_day_alert:
        await call.answer(same_day_alert, show_alert=True)
    else:
        await call.answer()


@router.callback_query(F.data == CB_CONSENT_BOOKING)
async def pdn_consent_booking(call: CallbackQuery, state: FSMContext):
    set_pdn_consent(
        telegram_id=call.from_user.id,
        username=getattr(call.from_user, "username", None),
        source="telegram",
    )
    kb = InlineKeyboardBuilder()
    kb.button(text=BTN_CONSENT_ACCEPTED, callback_data="pdn_consent_done")
    kb.adjust(1)
    try:
        await call.message.edit_reply_markup(reply_markup=kb.as_markup())
    except Exception:
        pass
    await call.answer()
    await _ask_booking_name(call, state)


@router.callback_query(F.data == "pdn_consent_done")
async def pdn_consent_done(call: CallbackQuery):
    await call.answer()


def _phone_kb(chat_id: int | None = None):
    if chat_id is not None:
        from bot.utils.reply_keyboard import mark_reply_keyboard

        mark_reply_keyboard(chat_id)
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Поделиться номером", request_contact=True)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


@router.callback_query(lambda c: c.data == "name_confirm")
async def name_confirmed(call: CallbackQuery, state: FSMContext):
    saved_phone = normalize_phone(get_last_phone(call.from_user.id))
    if saved_phone:
        await state.update_data(phone=saved_phone)
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Да, использовать", callback_data="phone_use_saved")
        kb.button(text="✏️ Ввести другой номер", callback_data="phone_change")
        kb.adjust(1)
        await call.message.answer(
            f"Ваш номер телефона: <b>{saved_phone}</b>\nИспользовать его?",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
    else:
        await call.message.answer(
            "Поделитесь номером телефона или введите вручную:",
            reply_markup=_phone_kb(call.message.chat.id),
        )
        await state.set_state(BookingState.waiting_phone)
    await call.answer()


@router.callback_query(lambda c: c.data == "name_change")
async def name_change(call: CallbackQuery, state: FSMContext):
    await call.message.answer("Напишите, пожалуйста, ваше имя.")
    await state.set_state(BookingState.waiting_name)
    await call.answer()


@router.message(BookingState.waiting_name)
async def process_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text)
    await message.answer(
        "Поделитесь номером телефона или введите вручную:",
        reply_markup=_phone_kb(message.chat.id),
    )
    await state.set_state(BookingState.waiting_phone)


def _guests_pick_kb(*, prefix: str) -> object:
    """Зелёные кнопки 1–4; prefix: book_guests | new_guests."""
    kb = InlineKeyboardBuilder()
    for n in (1, 2, 3, 4):
        kb.button(text=str(n), callback_data=f"{prefix}_{n}", style="success")
    kb.adjust(4)
    return kb.as_markup()


async def _ask_guests_after_phone(
    message: Message,
    state: FSMContext,
    *,
    clear_reply: bool = False,
):
    data = await state.get_data()
    if clear_reply:
        await clear_reply_keyboard(message)
    ask = await message.answer(
        f"{data.get('name', '')}, напишите цифрой или выберите кнопкой, "
        f"на какое количество человек бронируете?\n\n"
        f"<b>Внимание, бронь на один билет максимум 4 человека</b>",
        reply_markup=_guests_pick_kb(prefix="book_guests"),
        parse_mode="HTML",
    )
    await state.update_data(guests_ask_message_id=ask.message_id)
    await state.set_state(BookingState.waiting_guests)


@router.message(BookingState.waiting_phone, F.contact)
async def process_phone_contact(message: Message, state: FSMContext):
    phone = normalize_phone(message.contact.phone_number) or (message.contact.phone_number or "").strip()
    await state.update_data(phone=phone)
    await _ask_guests_after_phone(message, state, clear_reply=True)


@router.message(BookingState.waiting_phone)
async def process_phone_text(message: Message, state: FSMContext):
    phone = normalize_phone(message.text)
    if not phone:
        await message.answer(
            PHONE_INVALID_TEXT,
            reply_markup=_phone_kb(message.chat.id),
            parse_mode="HTML",
        )
        return
    await state.update_data(phone=phone)
    await _ask_guests_after_phone(message, state, clear_reply=True)


@router.callback_query(lambda c: c.data == "phone_use_saved")
async def phone_use_saved(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    phone = normalize_phone(data.get("phone"))
    if not phone:
        await call.message.answer(
            PHONE_INVALID_TEXT,
            reply_markup=_phone_kb(call.message.chat.id),
            parse_mode="HTML",
        )
        await state.set_state(BookingState.waiting_phone)
        await call.answer()
        return
    await state.update_data(phone=phone)
    # Номер из inline-кнопки — reply-клавиатуры нет, чистить не нужно.
    await _ask_guests_after_phone(call.message, state, clear_reply=False)
    await call.answer()


@router.callback_query(lambda c: c.data == "phone_change")
async def phone_change(call: CallbackQuery, state: FSMContext):
    await call.message.answer(
        "Поделитесь номером телефона или введите вручную:",
        reply_markup=_phone_kb(call.message.chat.id),
    )
    await state.set_state(BookingState.waiting_phone)
    await call.answer()


async def _strip_guests_ask_keyboard(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    ask_id = data.get("guests_ask_message_id")
    chat_id = message.chat.id
    targets = []
    if ask_id:
        targets.append(int(ask_id))
    if message.message_id not in targets:
        targets.append(message.message_id)
    for mid in targets:
        try:
            await message.bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=mid,
                reply_markup=None,
            )
        except Exception:
            pass


async def _create_booking_after_guests(
    message: Message,
    state: FSMContext,
    guests: int,
    *,
    telegram_id: int,
    username: str,
) -> None:
    data = await state.get_data()
    event_date = data.get("event_date")
    event_time = data.get("event_time")
    name = data.get("name", "")
    phone = data.get("phone", "")

    event_id = data.get("event_id")
    event_format = data.get("event_format") or "proverka"
    booking_format = data.get("booking_format") or "proverka"
    from bot.utils.elka_rehearsal import rehearsal_booking_format

    booking_format = rehearsal_booking_format(
        event_date,
        event_time,
        data.get("event_location"),
        default=booking_format,
    )
    event = None
    if event_id:
        event = await get_event_by_id(event_id, event_format)
    if not event:
        event = await get_event(event_date, event_time, event_format)
    if event:
        total = get_total_guests(
            event_date,
            event_time,
            event_id=event.get("id"),
            event_format=event_format,
        )
        if total + guests > event["max_seats"]:
            available = event["max_seats"] - total
            if available <= 0:
                dates_kb = await check_dates_kb()
                if event_format == RESIDENTS:
                    from bot.handlers.residents import residents_dates_kb

                    dates_kb, _ = await residents_dates_kb()
                await message.answer(
                    "К сожалению, на это мероприятие места закончились 😔 Выбери другую дату!",
                    reply_markup=dates_kb,
                )
                await state.clear()
                return
            await message.answer(
                f"К сожалению, доступно только {available} мест. Укажите меньшее количество гостей.",
                reply_markup=_guests_pick_kb(prefix="book_guests"),
            )
            return

    event_address = event["address"] if event else ""
    event_location = event["location"] if event else ""
    booking_id = create_booking(
        telegram_id,
        username,
        name,
        phone,
        event_date,
        event_time,
        event_address,
        event_location,
        guests,
        booking_format=booking_format,
        event_format=event_format,
        event_id=event.get("id") if event else event_id,
    )

    date_str = format_date(event_date)
    await state.update_data(booking_id=booking_id, guests_ask_message_id=None)
    await state.set_state(None)

    try:
        days_until = (datetime.strptime(event_date, "%d.%m.%Y").date() - now_msk().date()).days
    except Exception:
        days_until = 99

    kb = InlineKeyboardBuilder()
    if days_until <= 1:
        kb.button(
            text="🎟 Получить билет 🎟",
            callback_data=f"get_ticket_{booking_id}",
            style="success",
        )
    kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{booking_id}")
    from bot.utils.elka_rehearsal import allow_change_date, rehearsal_time_line

    if allow_change_date(
        event_date=event_date, event_time=event_time, event_location=event_location
    ):
        kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
    kb.button(text="Изменить количество гостей", callback_data=f"change_guests_confirm_{booking_id}")
    kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.button(text="📢 Заглянуть на наш канал анонсов", url=CHANNEL_LINK)
    kb.adjust(1)

    location_line = f"📍 Локация {event_location}, {event_address}".strip(", ")
    weekday = (event or {}).get("weekday") or ""
    weekday_part = f" ({weekday})" if weekday else ""
    time_line = rehearsal_time_line(event_date, event_time, event_location)
    if days_until <= 1:
        text = (
            f"Отлично!\n\n"
            f"❗ <b>Важная информация</b> — для того чтобы мы окончательно закрепили за Вами место "
            f"на дату и время:\n"
            f"<b>Дата:</b> {date_str}{weekday_part}\n"
            f"<b>Время:</b> {time_line}\n\n"
            f"<b>ОБЯЗАТЕЛЬНО подтвердите бронь, нажав на кнопку «Получить билет»</b>\n\n"
            f"❗ Внимание, если Вы не успеете подтвердить бронь, она будет аннулирована.\n\n"
            f"{reminder_details_cut(event_time=event_time, location_line=location_line, guests=guests)}"
        )
    else:
        text = (
            f"Отлично! Мы внесли Вас в списки гостей:\n\n"
            f"<b>Дата:</b> {date_str} ({event['weekday'] if event else ''})\n"
            f"<b>Время:</b> {time_line}\n"
            f"<b>Локация:</b> {event_address}\n"
            f"<b>Количество гостей:</b> {guests} чел.\n\n"
            f"<b>❗ Внимание, за сутки до мероприятия Вам придёт сообщение-напоминание с подробностями и кнопкой «Получить билет». Обязательно нажмите кнопку, чтобы подтвердить бронь. Если Вы не успеете подтвердить бронь, она будет аннулирована.</b>\n\n"
            f"Если поменяются планы, обязательно предупредите 😊"
        )
    confirm_msg = await message.answer(text, reply_markup=kb.as_markup(), parse_mode="HTML")
    save_confirm_message_id(booking_id, confirm_msg.message_id)
    await refresh_user_commands(message.bot, telegram_id)


@router.callback_query(BookingState.waiting_guests, F.data.startswith("book_guests_"))
async def pick_guests_booking(call: CallbackQuery, state: FSMContext):
    try:
        guests = int(call.data.rsplit("_", 1)[-1])
    except (TypeError, ValueError):
        await call.answer()
        return
    if guests < 1 or guests > 4:
        await call.answer("Выберите от 1 до 4", show_alert=True)
        return
    await _strip_guests_ask_keyboard(call.message, state)
    await _create_booking_after_guests(
        call.message,
        state,
        guests,
        telegram_id=call.from_user.id,
        username=call.from_user.username or "",
    )
    await call.answer()


@router.message(BookingState.waiting_guests)
async def process_guests(message: Message, state: FSMContext):
    if not message.text or not message.text.isdigit():
        await message.answer(
            "Пожалуйста, напишите цифрой количество гостей (от 1 до 4) или нажмите кнопку.",
            reply_markup=_guests_pick_kb(prefix="book_guests"),
        )
        return
    guests = int(message.text)
    if guests < 1 or guests > 4:
        await message.answer(
            "Максимум 4 человека на одну бронь. Напишите цифру от 1 до 4 или нажмите кнопку.",
            reply_markup=_guests_pick_kb(prefix="book_guests"),
        )
        return
    await _strip_guests_ask_keyboard(message, state)
    await _create_booking_after_guests(
        message,
        state,
        guests,
        telegram_id=message.from_user.id,
        username=message.from_user.username or "",
    )


@router.callback_query(F.data.startswith("get_ticket_"))
async def get_ticket(call: CallbackQuery):
    booking_id = int(call.data.replace("get_ticket_", ""))
    if booking_id in _TICKET_IN_PROGRESS:
        await call.answer("Билет уже формируется", show_alert=True)
        return
    _TICKET_IN_PROGRESS.add(booking_id)
    try:
        booking = get_active_booking_by_id(booking_id)
        if not booking:
            await call.message.answer("Бронь не найдена или уже отменена.")
            await call.answer()
            return
        already_confirmed = booking[10] == "confirmed"

        name = booking[3]
        event_date = booking[5]
        event_time = booking[6]
        event_address = booking[7]
        event_location = booking[8]
        guests = booking[9]

        # Повтор «Получить билет» ок; по прошедшему шоу билет больше не шлём.
        if event_already_passed(event_date, event_time):
            kb = InlineKeyboardBuilder()
            kb.button(text="📅 Посмотреть актуальные даты", callback_data="check_dates")
            kb.adjust(1)
            await call.message.answer(
                "К сожалению, это мероприятие уже прошло. "
                "Посмотри актуальное расписание 👇",
                reply_markup=kb.as_markup(),
            )
            await call.answer()
            return

        if not already_confirmed:
            event = await get_event(event_date, event_time)
            if event:
                confirmed_guests = get_total_guests(event_date, event_time, exclude_id=booking_id)
                if confirmed_guests + guests > event["max_seats"]:
                    available = max(0, event["max_seats"] - confirmed_guests)
                    kb = InlineKeyboardBuilder()
                    from bot.utils.elka_rehearsal import allow_change_date

                    can_change = allow_change_date(
                        event_date=event_date,
                        event_time=event_time,
                        event_location=event_location,
                    )
                    if can_change:
                        kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
                    kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
                    kb.adjust(1)
                    extra = (
                        " Вы можете выбрать другую дату или написать менеджеру."
                        if can_change
                        else " Напишите менеджеру."
                    )
                    await call.message.answer(
                        "К сожалению, на это мероприятие уже не осталось мест для подтверждения билета.\n\n"
                        f"Сейчас свободно: {available}.{extra}",
                        reply_markup=kb.as_markup(),
                    )
                    await call.answer()
                    return

        place = format_ticket_place(event_location, event_address)
        ticket_buf = generate_ticket(name, event_date, event_time, place, guests)
        head = "Ваш билет ещё раз 👇\n\n" if already_confirmed else "Отлично!\n\n"

        from bot.utils.booking_texts import escobar_proverka_ticket_ps
        from bot.utils.elka_rehearsal import rehearsal_time_line

        caption = (
            f"{head}"
            "<b>Данные по билету:</b>\n\n"
            f"<b>Ваше имя:</b> {escape(name or '')}\n"
            f"<b>Дата:</b> {escape(event_date or '')}\n"
            f"<b>Время:</b> {escape(rehearsal_time_line(event_date, event_time, event_location))}\n"
            f"<b>Место:</b> {escape(place)}\n"
            f"<b>Количество гостей:</b> {guests_word(guests)}\n\n"
            "Ждем вас на мероприятии ❤️\n\n"
            "Если поменяются планы, пожалуйста, ОБЯЗАТЕЛЬНО НАЖМИТЕ КНОПКУ «Отменить бронь» 😊\n\n"
            f"При возникновении вопросов - можно писать менеджеру @ccoverr "
            f"(если срочно - звоните {MANAGER_PHONE})\n\n"
            f"И не забудь заглянуть на наш <a href=\"{CHANNEL_LINK}\">канал анонсов</a> "
            "(там часто дарят бесплатные билеты на платные шоу😉)"
            f"{escobar_proverka_ticket_ps(location=event_location or '', address=event_address or '')}"
        )
        try:
            ticket_msg = await call.message.answer_photo(
                photo=BufferedInputFile(ticket_buf.getvalue(), filename=f"ticket_{booking_id}.jpg"),
                caption=caption,
                reply_markup=_manage_kb(booking_id),
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.exception("TG ticket send failed booking_id=%s", booking_id)
            try:
                from bot.utils.tech_alerts import alert_ticket_failure

                alert_ticket_failure(
                    channel="telegram",
                    booking_id=booking_id,
                    user_id=call.from_user.id if call.from_user else None,
                    error=f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                pass
            await call.message.answer(
                "Не удалось отправить билет картинкой. Напишите менеджеру — поможем вручную."
            )
            await call.answer()
            return
        try:
            save_ticket_message_id(booking_id, ticket_msg.message_id)
            remember_issued_ticket_message(call.from_user.id, booking_id, ticket_msg.message_id)
            if not already_confirmed:
                update_booking_status(booking_id, "confirmed")
        except Exception as exc:
            logger.exception(
                "TG ticket in chat but DB incomplete booking_id=%s msg_id=%s",
                booking_id,
                getattr(ticket_msg, "message_id", None),
            )
            try:
                from bot.utils.tech_alerts import alert_ticket_unrecorded

                alert_ticket_unrecorded(
                    channel="telegram",
                    booking_id=int(booking_id),
                    user_id=call.from_user.id if call.from_user else None,
                    message_id=getattr(ticket_msg, "message_id", None),
                    error=f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                pass
            try:
                save_ticket_message_id(booking_id, ticket_msg.message_id)
            except Exception:
                logger.exception("TG ticket id save retry failed booking_id=%s", booking_id)
            try:
                if not already_confirmed:
                    update_booking_status(booking_id, "confirmed")
            except Exception:
                logger.exception("TG ticket confirm retry failed booking_id=%s", booking_id)
            raise
        try:
            await _remove_ticket_button(booking_id, call.from_user.id)
            await refresh_user_commands(call.message.bot, call.from_user.id)
        except Exception:
            logger.exception("TG ticket post-send UI cleanup failed booking_id=%s", booking_id)
        try:
            await call.answer()
        except Exception as exc:
            from bot.utils.tech_alerts import is_stale_callback_error

            if is_stale_callback_error(exc):
                logger.warning(
                    "TG ticket callback stale after send booking_id=%s: %s",
                    booking_id,
                    exc,
                )
            else:
                logger.warning(
                    "TG ticket call.answer failed booking_id=%s: %s",
                    booking_id,
                    exc,
                )
    finally:
        _TICKET_IN_PROGRESS.discard(booking_id)


async def _check_booking_actionable(booking_id: int, call: CallbackQuery):
    """
    Проверяет, что бронь активна и мероприятие ещё не прошло.
    Возвращает объект брони если всё ок, иначе None (и сам отправляет сообщение).
    """
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await call.answer("Эта бронь уже отменена или не найдена.", show_alert=True)
        return None

    if event_already_passed(booking[5], booking[6]):
        await call.answer()
        kb = InlineKeyboardBuilder()
        kb.button(text="📅 Посмотреть актуальные даты", callback_data="check_dates")
        kb.adjust(1)
        await call.message.answer(
            "К сожалению, это мероприятие уже прошло. "
            "Посмотри актуальное расписание 👇",
            reply_markup=kb.as_markup(),
        )
        return None

    return booking


def _multi_booking_text(bookings: list, question: str) -> str:
    """Текст с перечислением дат активных броней и уточняющим вопросом."""
    lines = []
    for b in bookings:
        lines.append(f"• {format_date(b[5])} {b[6]}")
    dates_str = "\n".join(lines)
    word = "брони" if len(bookings) in (2, 3, 4) else "броней"
    return f"У вас {len(bookings)} {word}:\n{dates_str}\n\n{question}"


# ─── ОТМЕНА БРОНИ ──────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("cancel_confirm_"))
async def cancel_confirm(call: CallbackQuery):
    booking_id = call.data.replace("cancel_confirm_", "")
    this_booking = await _check_booking_actionable(int(booking_id), call)
    if not this_booking:
        return
    # Снимаем кнопки с карточки / напоминания сразу — иначе остаются «Отменить» и т.п.
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    date_label = f"{format_date(this_booking[5])} {this_booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"cancel_do_{booking_id}")
    kb.adjust(1)
    await call.message.answer(
        f"Для подтверждения отмены брони на <b>{date_label}</b> нажмите кнопку ниже",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(
    F.data.startswith("cancel_select_") & ~F.data.startswith("cancel_select_back")
)
async def cancel_select(call: CallbackQuery):
    booking_id = int(call.data.replace("cancel_select_", ""))
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await call.message.answer("Бронь не найдена.")
        await call.answer()
        return
    await _delete_previous_menu_message(call)
    date_label = f"{format_date(booking[5])} {booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"cancel_do_{booking_id}")
    kb.button(text="◀️ Назад", callback_data="cancel_select_back")
    kb.adjust(1)
    await call.message.answer(
        f"Подтвердите отмену брони на <b>{date_label}</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "cancel_select_back")
async def cancel_select_back(call: CallbackQuery):
    bookings = get_active_bookings_by_user(call.from_user.id)
    if not bookings:
        await call.message.answer("Активных броней не найдено.")
        await call.answer()
        return
    kb = InlineKeyboardBuilder()
    for b in bookings:
        label = f"❌ {format_date(b[5])} {b[6]}"
        kb.button(text=label, callback_data=f"cancel_select_{b[0]}")
    kb.adjust(1)
    await call.message.answer(
        _multi_booking_text(bookings, "Уточните, какую бронь вы бы хотели отменить?"),
        reply_markup=kb.as_markup(),
    )
    await call.answer()


@router.callback_query(F.data.startswith("cancel_do_"))
async def cancel_do(call: CallbackQuery):
    booking_id = int(call.data.replace("cancel_do_", ""))
    if (get_booking_format(booking_id) or "") == "certificate":
        from bot.handlers.certificate import cancel_for_telegram

        await cancel_for_telegram(call, booking_id)
        return
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _remove_ticket_button(booking_id, call.from_user.id)
    await _delete_ticket(booking_id, call.from_user.id)
    update_booking_status(booking_id, "cancelled")
    if _is_raffle_booking(booking_id):
        from bot.db.crud import clear_raffle_after_user_cancel

        clear_raffle_after_user_cancel(call.from_user.id)
    await refresh_user_commands(call.message.bot, call.from_user.id)
    await delete_my_bookings_messages(call.message.bot, call.message.chat.id)
    await _delete_previous_menu_message(call)
    kb = InlineKeyboardBuilder()
    kb.button(text="Перейти в главное меню", callback_data="main_menu")
    kb.adjust(1)
    extra = ""
    if _is_raffle_booking(booking_id):
        extra = "\n\nЧтобы снова участвовать в розыгрыше — отправьте скрин заново."
    await call.message.answer(
        f"Хорошо, спасибо, что предупредили 😊 Ждём Вас на других мероприятиях, "
        f"актуальная афиша всегда на нашем сайте: MoscowStandUpshow.ru"
        f"{extra}\n\n"
        f"При возникновении вопросов - можно писать менеджеру @ccoverr\n\n"
        f"И не забудь заглянуть на наш <a href='{CHANNEL_LINK}'>канал анонсов</a> "
        f"(там часто дарят бесплатные билеты на платные шоу 😉)",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


# ─── ИЗМЕНИТЬ ДАТУ ─────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("change_date_do_"))
async def change_date_do(call: CallbackQuery):
    booking_id = int(call.data.replace("change_date_do_", ""))
    from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

    if not allow_change_date(booking_id=booking_id):
        await call.answer(ELKA_REHEARSAL_NO_CHANGE_DATE, show_alert=True)
        return
    fmt = (get_booking_format(booking_id) or "").strip().lower()
    if fmt == "certificate":
        await call.answer("Дату сертификата меняем кнопкой «Перенести дату»", show_alert=True)
        return
    await _delete_ticket(booking_id, call.from_user.id)
    update_booking_status(booking_id, "cancelled")
    await refresh_user_commands(call.message.bot, call.from_user.id)
    await delete_my_bookings_messages(call.message.bot, call.message.chat.id)
    await _delete_previous_menu_message(call)
    if fmt == RESIDENTS:
        from bot.handlers.residents import residents_dates_kb, residents_format_entry

        track_event(
            EVENT_BRANCH_RESIDENTS,
            telegram_id=call.from_user.id,
            props={"via": "change_date"},
        )
        kb, dates = await residents_dates_kb()
        if not dates:
            await residents_format_entry(call.message, telegram_id=call.from_user.id)
        else:
            await call.message.answer("Бронь отменена. Выбери новую дату 👇", reply_markup=kb)
    else:
        track_event(
            EVENT_BRANCH_PROVERKA,
            telegram_id=call.from_user.id,
            props={"via": "change_date"},
        )
        await call.message.answer("Бронь отменена. Выбери новую дату 👇", reply_markup=await check_dates_kb())
    await call.answer()


@router.callback_query(
    F.data.startswith("change_date_")
    & ~F.data.startswith("change_date_do_")
    & ~F.data.startswith("change_date_select_")
)
async def change_date_confirm(call: CallbackQuery):
    booking_id = call.data.replace("change_date_", "")
    this_booking = await _check_booking_actionable(int(booking_id), call)
    if not this_booking:
        return
    from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

    if not allow_change_date(booking_id=int(booking_id)):
        await call.answer(ELKA_REHEARSAL_NO_CHANGE_DATE, show_alert=True)
        return
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    date_label = f"{format_date(this_booking[5])} {this_booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"change_date_do_{booking_id}")
    kb.adjust(1)
    await call.message.answer(
        f"Для подтверждения изменения даты брони на <b>{date_label}</b> нажмите кнопку ниже",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(
    F.data.startswith("change_date_select_") & ~F.data.startswith("change_date_select_back")
)
async def change_date_select(call: CallbackQuery):
    booking_id = int(call.data.replace("change_date_select_", ""))
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await call.message.answer("Бронь не найдена.")
        await call.answer()
        return
    from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

    if not allow_change_date(booking_id=booking_id):
        await call.answer(ELKA_REHEARSAL_NO_CHANGE_DATE, show_alert=True)
        return
    await _delete_previous_menu_message(call)
    date_label = f"{format_date(booking[5])} {booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"change_date_do_{booking_id}")
    kb.button(text="◀️ Назад", callback_data="change_date_select_back")
    kb.adjust(1)
    await call.message.answer(
        f"Подтвердите изменение даты брони на <b>{date_label}</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "change_date_select_back")
async def change_date_select_back(call: CallbackQuery):
    from bot.utils.elka_rehearsal import allow_change_date

    bookings = [
        b
        for b in (get_active_bookings_by_user(call.from_user.id) or [])
        if allow_change_date(booking_id=b[0])
    ]
    if not bookings:
        await call.message.answer("Активных броней не найдено.")
        await call.answer()
        return
    kb = InlineKeyboardBuilder()
    for b in bookings:
        label = f"📅 {format_date(b[5])} {b[6]}"
        kb.button(text=label, callback_data=f"change_date_select_{b[0]}")
    kb.adjust(1)
    await call.message.answer(
        _multi_booking_text(bookings, "Уточните, на какую бронь хотели бы изменить дату?"),
        reply_markup=kb.as_markup(),
    )
    await call.answer()


# ─── ИЗМЕНИТЬ КОЛИЧЕСТВО ГОСТЕЙ ────────────────────────────────────────────────

def _is_raffle_booking(booking_id: int) -> bool:
    return (get_booking_format(booking_id) or "").strip().lower() == "rozygrysh"


async def _reject_raffle_guest_change(call_or_message, booking_id: int) -> bool:
    """Розыгрыш — 1 гость, сертификат — всегда двое. Смену числа блокируем."""
    fmt = (get_booking_format(int(booking_id)) or "").strip().lower()
    if fmt == "rozygrysh":
        text = "В розыгрыше бронь только на 1 гостя — изменить количество нельзя."
    elif fmt == "certificate":
        text = "По сертификату всегда двое гостей — изменить количество нельзя."
    else:
        return False
    if isinstance(call_or_message, CallbackQuery):
        await call_or_message.answer(text, show_alert=True)
    else:
        await call_or_message.answer(text)
    return True


@router.callback_query(F.data.startswith("change_guests_confirm_"))
async def change_guests_confirm(call: CallbackQuery):
    booking_id = call.data.replace("change_guests_confirm_", "")
    if await _reject_raffle_guest_change(call, int(booking_id)):
        return
    this_booking = await _check_booking_actionable(int(booking_id), call)
    if not this_booking:
        return
    # Карточку /my_bookings не удаляем — подтверждение отдельным сообщением
    date_label = f"{format_date(this_booking[5])} {this_booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"change_guests_do_{booking_id}")
    kb.adjust(1)
    await call.message.answer(
        f"Для подтверждения изменения количества гостей на бронь <b>{date_label}</b> нажмите кнопку ниже 👇",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(
    F.data.startswith("change_guests_select_") & ~F.data.startswith("change_guests_select_back")
)
async def change_guests_select(call: CallbackQuery):
    booking_id = int(call.data.replace("change_guests_select_", ""))
    if await _reject_raffle_guest_change(call, booking_id):
        return
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await call.message.answer("Бронь не найдена.")
        await call.answer()
        return
    date_label = f"{format_date(booking[5])} {booking[6]}"
    kb = InlineKeyboardBuilder()
    kb.button(text="Подтверждаю", callback_data=f"change_guests_do_{booking_id}")
    kb.button(text="◀️ Назад", callback_data="change_guests_select_back")
    kb.adjust(1)
    await call.message.answer(
        f"Подтвердите изменение гостей для брони на <b>{date_label}</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "change_guests_select_back")
async def change_guests_select_back(call: CallbackQuery):
    bookings = [
        b
        for b in get_active_bookings_by_user(call.from_user.id)
        if not _is_raffle_booking(int(b[0]))
    ]
    if not bookings:
        await call.message.answer("Нет броней, где можно менять число гостей.")
        await call.answer()
        return
    kb = InlineKeyboardBuilder()
    for b in bookings:
        label = f"👥 {format_date(b[5])} {b[6]}"
        kb.button(text=label, callback_data=f"change_guests_select_{b[0]}")
    kb.adjust(1)
    await call.message.answer(
        _multi_booking_text(bookings, "Уточните, на какой брони меняем количество гостей?"),
        reply_markup=kb.as_markup(),
    )
    await call.answer()


@router.callback_query(F.data.startswith("change_guests_do_"))
async def change_guests_do(call: CallbackQuery, state: FSMContext):
    booking_id = int(call.data.replace("change_guests_do_", ""))
    if await _reject_raffle_guest_change(call, booking_id):
        return
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await call.message.answer("Бронь не найдена.")
        await call.answer()
        return
    ask = await call.message.answer(
        f"{booking[3]}, напишите цифрой или выберите кнопкой, "
        f"на какое количество человек бронируете?\n\n"
        f"<b>Внимание, бронь на один билет максимум 4 человека</b>",
        reply_markup=_guests_pick_kb(prefix="new_guests"),
        parse_mode="HTML",
    )
    await state.update_data(booking_id=booking_id, guests_ask_message_id=ask.message_id)
    await state.set_state(BookingState.waiting_new_guests)
    await call.answer()


async def _apply_new_guests(message: Message, state: FSMContext, guests: int) -> None:
    data = await state.get_data()
    booking_id = data.get("booking_id")
    if booking_id and _is_raffle_booking(int(booking_id)):
        await message.answer("В розыгрыше бронь только на 1 гостя — изменить количество нельзя.")
        await state.clear()
        return
    booking = get_active_booking_by_id(booking_id)
    if not booking:
        await message.answer("Бронь не найдена.")
        await state.clear()
        return

    fmt = (get_booking_format(booking_id) or "").strip().lower()
    event_format = "best" if fmt == "rozygrysh" else (fmt or "proverka")
    event = await get_event(booking[5], booking[6], event_format)
    if event:
        total = get_total_guests(
            booking[5],
            booking[6],
            exclude_id=booking_id,
            event_id=event.get("id"),
            event_format=event_format,
        )
        if total + guests > event["max_seats"]:
            await message.answer(
                f"К сожалению, доступно только {event['max_seats'] - total} мест. "
                "Укажите меньшее количество.",
                reply_markup=_guests_pick_kb(prefix="new_guests"),
            )
            return

    update_booking_guests(booking_id, guests)
    date_str = format_date(booking[5])
    from bot.db.analytics import EVENT_BOOKING_GUESTS_CHANGED, track_event
    from bot.utils.booking_texts import ticket_window_open

    track_event(
        EVENT_BOOKING_GUESTS_CHANGED,
        telegram_id=message.chat.id,
        booking_id=int(booking_id),
        props={"guests": guests},
    )
    booking = get_active_booking_by_id(booking_id) or booking
    status = (booking[10] if len(booking) > 10 else "") or ""
    has_ticket = status == "confirmed"
    offer_ticket = ticket_window_open(booking[5]) and not has_ticket

    kb = InlineKeyboardBuilder()
    if offer_ticket:
        kb.button(
            text="🎟 Получить билет 🎟",
            callback_data=f"get_ticket_{booking_id}",
            style="success",
        )
    kb.button(text="Отменить бронь", callback_data=f"cancel_confirm_{booking_id}")
    from bot.utils.elka_rehearsal import allow_change_date

    if allow_change_date(booking_id=booking_id):
        kb.button(text="Изменить дату", callback_data=f"change_date_{booking_id}")
    kb.button(text="Изменить количество гостей", callback_data=f"change_guests_confirm_{booking_id}")
    kb.adjust(1)
    await message.answer(
        f"Спасибо, количество гостей изменено на {guests}. Будем ждать Вас {date_str} 👍\n\n"
        f"При возникновении вопросов - можно писать менеджеру @ccoverr (если срочно - звоните {MANAGER_PHONE})",
        reply_markup=kb.as_markup(),
    )
    await state.clear()
    if has_ticket:
        # Уже был билет — сразу перевыпустить с новым числом гостей.
        class _FakeCall:
            def __init__(self):
                self.message = message
                self.data = f"get_ticket_{booking_id}"
                self.from_user = message.from_user

            async def answer(self, *args, **kwargs):
                return None

        await get_ticket(_FakeCall())


@router.callback_query(BookingState.waiting_new_guests, F.data.startswith("new_guests_"))
async def pick_new_guests(call: CallbackQuery, state: FSMContext):
    try:
        guests = int(call.data.rsplit("_", 1)[-1])
    except (TypeError, ValueError):
        await call.answer()
        return
    if guests < 1 or guests > 4:
        await call.answer("Выберите от 1 до 4", show_alert=True)
        return
    await _strip_guests_ask_keyboard(call.message, state)
    await _apply_new_guests(call.message, state, guests)
    await call.answer()


@router.message(BookingState.waiting_new_guests)
async def process_new_guests(message: Message, state: FSMContext):
    if not message.text or not message.text.isdigit():
        await message.answer(
            "Пожалуйста, напишите цифрой количество гостей (от 1 до 4) или нажмите кнопку.",
            reply_markup=_guests_pick_kb(prefix="new_guests"),
        )
        return
    guests = int(message.text)
    if guests < 1 or guests > 4:
        await message.answer(
            "Максимум 4 человека. Напишите цифру от 1 до 4 или нажмите кнопку.",
            reply_markup=_guests_pick_kb(prefix="new_guests"),
        )
        return
    await _strip_guests_ask_keyboard(message, state)
    await _apply_new_guests(message, state, guests)


@router.message(F.chat.type == "private")
async def unknown_message(message: Message, state: FSMContext):
    # Только личка: в группах/чате модерации бот не отвечает на произвольный текст
    # Картинки не обрабатываем (скрин розыгрыша и т.п.)
    if message.photo or (
        message.document and (message.document.mime_type or "").startswith("image/")
    ):
        return

    text = message.text or message.caption or ""

    # Старые/неизвестные /команды (в т.ч. из Salebot) → главное меню.
    # Известные команды перехватываются раньше своими хендлерами.
    if (message.text or "").startswith("/"):
        await state.clear()
        from bot.handlers.start import _send_welcome
        from bot.utils.bot_commands import refresh_user_commands

        await refresh_user_commands(message.bot, message.from_user.id)
        await _send_welcome(message)
        return

    if await state.get_state() is not None:
        return

    # Текстовые подписи кнопок (Salebot / reply-клавиатура / копипаст)
    # не считаем «вопросом в хелп» — ведём в сценарий.
    if await _dispatch_ui_text_command(message, state, text):
        return

    from bot.handlers.start import _is_meaningful_free_text, submit_help_question

    # Короткий спам / абракадабра — молчим и меню не показываем
    if not _is_meaningful_free_text(text):
        return

    # Осмысленный текст (≥10 символов) — в хелп-чат без отбивки клиенту.
    await submit_help_question(message, thank_you=False)


def _normalize_ui_phrase(text: str) -> str:
    import re

    raw = (text or "").casefold().strip()
    # Убираем эмодзи/знаки, оставляем слова (чтобы «📅 Выбор по датам» == «выбор по датам»).
    cleaned = re.sub(r"[^\w\sё+-]+", " ", raw, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


async def _dispatch_ui_text_command(
    message: Message, state: FSMContext, text: str
) -> bool:
    """True если текст распознан как UI-фраза и обработан."""
    key = _normalize_ui_phrase(text)
    if not key:
        return False

    dates_keys = {
        "выбор по датам",
        "выбор по дате",
        "выбрать по дате",
        "выбрать по датам",
        "посмотреть актуальные даты",
        "актуальные даты",
    }
    venues_keys = {
        "выбор по площадке",
        "выбор по локации",
        "выбрать по площадке",
        "выбрать по локации",
    }
    menu_keys = {
        "в главное меню",
        "главное меню",
        "вернуться в меню",
        "назад в меню",
        "меню",
    }
    book_keys = {
        "забронировать места",
        "забронировать",
        "проверка материала",
        "standup проверка материала",
    }
    cancel_keys = {"отменить бронь", "отмена брони"}
    change_date_keys = {"изменить дату", "смена даты"}
    ticket_keys = {"получить билет"}

    if key in dates_keys:
        kb = await check_dates_kb()
        await message.answer("Выбирай дату 👇", reply_markup=kb)
        return True

    if key in venues_keys:
        events = await _public_check_events()
        venues = sorted(set(e["location"] for e in events))
        kb = InlineKeyboardBuilder()
        for venue in venues:
            kb.button(text=venue, callback_data=f"venue_{venue}")
        kb.button(text="📅 Выбор по дате", callback_data="check_dates")
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
        kb.adjust(*([1] * len(venues)), 1, 1)
        await message.answer("Выбирай локацию 👇", reply_markup=kb.as_markup())
        return True

    if key in book_keys:
        await check_format_entry(message)
        return True

    if key in menu_keys:
        await state.clear()
        from bot.handlers.start import _send_welcome
        from bot.utils.bot_commands import refresh_user_commands

        await refresh_user_commands(message.bot, message.from_user.id)
        await _send_welcome(message)
        return True

    if key in cancel_keys:
        bookings = get_active_bookings_by_user(message.from_user.id)
        if not bookings:
            await message.answer("Активных броней не найдено.")
            return True
        if len(bookings) == 1:
            booking_id = bookings[0][0]
            date_label = f"{format_date(bookings[0][5])} {bookings[0][6]}"
            kb = InlineKeyboardBuilder()
            kb.button(text="Подтверждаю", callback_data=f"cancel_do_{booking_id}")
            kb.adjust(1)
            await message.answer(
                f"Для подтверждения отмены брони на <b>{date_label}</b> нажмите кнопку ниже",
                reply_markup=kb.as_markup(),
                parse_mode="HTML",
            )
            return True
        kb = InlineKeyboardBuilder()
        for b in bookings:
            label = f"❌ {format_date(b[5])} {b[6]}"
            kb.button(text=label, callback_data=f"cancel_select_{b[0]}")
        kb.adjust(1)
        await message.answer(
            _multi_booking_text(bookings, "Уточните, какую бронь вы бы хотели отменить?"),
            reply_markup=kb.as_markup(),
        )
        return True

    if key in change_date_keys:
        from bot.utils.elka_rehearsal import ELKA_REHEARSAL_NO_CHANGE_DATE, allow_change_date

        all_bookings = get_active_bookings_by_user(message.from_user.id) or []
        if not all_bookings:
            await message.answer("Активных броней не найдено.")
            return True
        bookings = [b for b in all_bookings if allow_change_date(booking_id=b[0])]
        if not bookings:
            await message.answer(ELKA_REHEARSAL_NO_CHANGE_DATE)
            return True
        if len(bookings) == 1:
            booking_id = bookings[0][0]
            date_label = f"{format_date(bookings[0][5])} {bookings[0][6]}"
            kb = InlineKeyboardBuilder()
            kb.button(text="Подтверждаю", callback_data=f"change_date_do_{booking_id}")
            kb.adjust(1)
            await message.answer(
                f"Для подтверждения изменения даты брони на <b>{date_label}</b> нажмите кнопку ниже",
                reply_markup=kb.as_markup(),
                parse_mode="HTML",
            )
            return True
        kb = InlineKeyboardBuilder()
        for b in bookings:
            label = f"📅 {format_date(b[5])} {b[6]}"
            kb.button(text=label, callback_data=f"change_date_select_{b[0]}")
        kb.adjust(1)
        await message.answer(
            _multi_booking_text(bookings, "Уточните, для какой брони изменить дату?"),
            reply_markup=kb.as_markup(),
        )
        return True

    if key in ticket_keys:
        from bot.handlers.start import my_bookings_command

        await my_bookings_command(message, state)
        return True

    return False
