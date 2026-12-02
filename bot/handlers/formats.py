import logging
import os
import random
from datetime import datetime
from html import escape

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, InputMediaPhoto, InputRichMessage
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.config import MANAGER_LINK, CHANNEL_LINK, TICKET_TEMPLATE
from bot.db.analytics import (
    EVENT_BRANCH_BEST,
    EVENT_BRANCH_ELKA,
    EVENT_BRANCH_HITLOTO,
    EVENT_CMD_BUY_TICKET,
    EVENT_SHOW_CARD,
    browse_mode_from_callback,
    track_event,
)
from bot.services.sheets import load_events
from bot.utils.show_formats import RESIDENTS_BUTTON, RESIDENTS_MENU_BUTTON
from bot.utils.ticket import MONTHS, format_date
from bot.utils.nav_messages import (
    remember_booking_nav,
    forget_booking_nav,
    delete_booking_nav,
    is_protected_ticket_message,
)

router = Router()
logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PHOTOS_DIR = os.path.join(_PROJECT_ROOT, "фото")
WELCOME_MARKER = "Мы делаем шоу в различных заведениях в центре Москвы каждый день"
VENUE_PHOTO_FILES = {"temple_bar.jpg", "escobar.jpg", "nebar.jpg"}
SYSTEM_PHOTO_FILES = {
    "ticket_template.jpg",
    "hitloto_start.png",
    "elka_start.png",
    "photo_2026-07-21_01-59-43.jpg",
    "residents_start.jpg",
    "photo_2026-10-02_19-50-45.jpg",
    "pushkin-2026-09-15.jpg",
    "cert_number_hint.jpg",
    "cert_electronic_blank.jpg",
}
_VENUE_ALBUM_MESSAGE_IDS = {}
BEST_DATES_PAGE_SIZE = 10
# Deep link ?start=booking_best: без «Назад в меню» на выборе BEST.
_BEST_HIDE_MENU: dict[int, bool] = {}


def set_best_hide_menu(chat_id: int | None, hide: bool) -> None:
    if not chat_id:
        return
    key = int(chat_id)
    if hide:
        _BEST_HIDE_MENU[key] = True
    else:
        _BEST_HIDE_MENU.pop(key, None)


def best_hide_menu(chat_id: int | None) -> bool:
    if not chat_id:
        return False
    return bool(_BEST_HIDE_MENU.get(int(chat_id)))


def _best_kb_hide(message) -> bool:
    chat = getattr(message, "chat", None)
    return best_hide_menu(getattr(chat, "id", None))

# Обычный HTML (fallback, если Rich Messages недоступны)
FORMATS_TEXT = """🎭 <b>Наши форматы шоу:</b>

⭐ <b>StandUp BEST</b>
Только лучший, уже проверенный стэндап материал от троих комиков, именитых участников многочисленных телевизионных проектов. Вы не услышите ни одной несмешной шутки, только BEST!!
🎟 Билеты — от <b>500 ₽</b>

🎵 <b>Хитлото</b>
Музыкальное лото в компании стендап-комика! Веселись, пой, пей, зачеркивай прозвучавшие песни в своём бланке, и выигрывай призы 🔥
🎟 Билеты — от <b>990 ₽</b>

🎄 <b>Елка для взрослых</b>
Дедлайны, ипотека и взрослые заботы подождут. На один вечер возвращаемся на новогодний утренник — с двумя стендап-комиками, импровизацией, командными играми, музыкой и подарками.
🎟 Билеты — от <b>1 580 ₽</b>

🎤 <b>StandUp Проверка материала</b>
5–7 опытных комиков, участников известных проектов ТНТ и YouTube, рассказывают по 10–15 минут свежих, но не проверенных шуток. Вы услышите настоящий эксклюзив и поможете комикам понять, что смешно, а что стоит убрать из материала 🙈
🆓 Вход <b>бесплатный</b>

🎤 <b>StandUp Сольники от резидентов</b>
Каждую среду бесплатные сольные стендап-концерты от резидентов проекта.
Целый вечер уникального юмора с индивидуальным стилем и подачей от комиков, проверенных эфирами на ТВ, десятками площадок и годами опыта.
🆓 Вход <b>бесплатный</b>."""

BUY_TICKET_TEXT = (
    "<b>Выбирай формат шоу</b>\n\n"
    "⭐ <b>StandUp BEST</b>\n"
    "<i>Только лучший, уже проверенный стэндап материал от троих комиков, "
    "именитых участников многочисленных телевизионных проектов. "
    "Вы не услышите ни одной несмешной шутки, только BEST!!</i>\n"
    "🎟 Билеты — от <b>500 ₽</b>\n\n"
    "🎵 <b>Хитлото</b>\n"
    "<i>Музыкальное лото в компании стендап-комика! Веселись, пой, пей, "
    "зачеркивай прозвучавшие песни в своём бланке, и выигрывай призы.</i>\n"
    "🎟 Билеты — от <b>990 ₽</b>\n\n"
    "🎄 <b>Елка для взрослых</b>\n"
    "<i>Дедлайны, ипотека и взрослые заботы подождут. На один вечер "
    "возвращаемся на новогодний утренник — с двумя стендап-комиками, "
    "импровизацией, командными играми, музыкой и подарками.</i>\n"
    "🎟 Билеты — от <b>1 580 ₽</b>."
)

FREE_FORMATS_TEXT = (
    "<b>Выбирай формат шоу</b>\n\n"
    "🎤 <b>StandUp Проверка материала</b>\n"
    "<i>5–7 опытных комиков, участников известных проектов ТНТ и YouTube, "
    "рассказывают по 10–15 минут свежих, но не проверенных шуток. "
    "Вы услышите настоящий эксклюзив и поможете комикам понять, что смешно, "
    "а что стоит убрать из материала 🙈</i>\n"
    "🆓 Вход <b>бесплатный</b>\n\n"
    "🎤 <b>StandUp Сольники от резидентов</b>\n"
    "<i>Каждую среду бесплатные сольные стендап-концерты от резидентов проекта. "
    "Целый вечер уникального юмора с индивидуальным стилем и подачей от комиков, "
    "проверенных эфирами на ТВ, десятками площадок и годами опыта.</i>\n"
    "🆓 Вход <b>бесплатный</b>."
)
FREE_FORMATS_RICH_HTML = """
<h2>Выбирай формат шоу</h2>
<h3>🎤 StandUp Проверка материала</h3>
<p><i>5–7 опытных комиков, участников известных проектов ТНТ и YouTube, рассказывают по 10–15 минут свежих, но не проверенных шуток. Вы услышите настоящий эксклюзив и поможете комикам понять, что смешно, а что стоит убрать из материала 🙈</i></p>
<p>🆓 Вход <b>бесплатный</b></p>
<h3>🎤 StandUp Сольники от резидентов</h3>
<p><i>Каждую среду бесплатные сольные стендап-концерты от резидентов проекта. Целый вечер уникального юмора с индивидуальным стилем и подачей от комиков, проверенных эфирами на ТВ, десятками площадок и годами опыта.</i></p>
<p>🆓 Вход <b>бесплатный</b></p>
"""

# Rich Messages HTML: крупные заголовки как в редакторе Telegram
FORMATS_RICH_HTML = """
<h2>🎭 Наши форматы шоу</h2>
<h3>⭐ StandUp BEST</h3>
<p>Только лучший, уже проверенный стэндап материал от троих комиков, именитых участников многочисленных телевизионных проектов. Вы не услышите ни одной несмешной шутки, только BEST!!</p>
<p>🎟 Билеты — от <b>500 ₽</b></p>
<h3>🎵 Хитлото</h3>
<p>Музыкальное лото в компании стендап-комика! Веселись, пой, пей, зачеркивай прозвучавшие песни в своём бланке, и выигрывай призы 🔥</p>
<p>🎟 Билеты — от <b>990 ₽</b></p>
<h3>🎄 Елка для взрослых</h3>
<p>Дедлайны, ипотека и взрослые заботы подождут. На один вечер возвращаемся на новогодний утренник — с двумя стендап-комиками, импровизацией, командными играми, музыкой и подарками.</p>
<p>🎟 Билеты — от <b>1 580 ₽</b></p>
<h3>🎤 StandUp Проверка материала</h3>
<p>5–7 опытных комиков, участников известных проектов ТНТ и YouTube, рассказывают по 10–15 минут свежих, но не проверенных шуток. Вы услышите настоящий эксклюзив и поможете комикам понять, что смешно, а что стоит убрать из материала 🙈</p>
<p>🆓 Вход <b>бесплатный</b></p>
<h3>🎤 StandUp Сольники от резидентов</h3>
<p>Каждую среду бесплатные сольные стендап-концерты от резидентов проекта. Целый вечер уникального юмора с индивидуальным стилем и подачей от комиков, проверенных эфирами на ТВ, десятками площадок и годами опыта.</p>
<p>🆓 Вход <b>бесплатный</b></p>
"""

BUY_TICKET_RICH_HTML = """
<h2>Выбирай формат шоу</h2>
<h3>⭐ StandUp BEST</h3>
<p><i>Только лучший, уже проверенный стэндап материал от троих комиков, именитых участников многочисленных телевизионных проектов. Вы не услышите ни одной несмешной шутки, только BEST!!</i></p>
<p>🎟 Билеты — от <b>500 ₽</b></p>
<h3>🎵 Хитлото</h3>
<p><i>Музыкальное лото в компании стендап-комика! Веселись, пой, пей, зачеркивай прозвучавшие песни в своём бланке, и выигрывай призы.</i></p>
<p>🎟 Билеты — от <b>990 ₽</b></p>
<h3>🎄 Елка для взрослых</h3>
<p><i>Дедлайны, ипотека и взрослые заботы подождут. На один вечер возвращаемся на новогодний утренник — с двумя стендап-комиками, импровизацией, командными играми, музыкой и подарками.</i></p>
<p>🎟 Билеты — от <b>1 580 ₽</b></p>
"""

QUICK_BOOKING_GREETING_RICH = (
    "<p>Привет! Я — бот <b>Moscow StandUp Show</b> для бронирования мест на мероприятия.</p>"
)
QUICK_BOOKING_GREETING_TEXT = (
    "Привет! Я — бот <b>Moscow StandUp Show</b> для бронирования мест на мероприятия.\n\n"
)


async def _send_rich_or_html(message, *, rich_html: str, fallback_html: str, reply_markup=None):
    """Сначала Rich Messages (крупные заголовки), при ошибке — обычный HTML."""
    try:
        return await message.bot.send_rich_message(
            chat_id=message.chat.id,
            rich_message=InputRichMessage(html=rich_html),
            reply_markup=reply_markup,
        )
    except Exception:
        logger.exception("send_rich_message failed; falling back to HTML")
        return await message.answer(
            fallback_html,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )

VENUES_INTRO_RICH_HTML = """
<h2>📍 Наши площадки</h2>
<p>Мероприятия — каждый день в центре Москвы. Выбирай атмосферу:</p>
<p>🍽 <b>Рестораны</b> — кухня разных народов мира</p>
<p>🍸 <b>Бары</b> — для шумных вечеринок</p>
<p>🎤 <b>Караоке</b> — если хочется попеть</p>
<p><i>Везде можно остаться после шоу.</i></p>
"""

VENUES_INTRO_TEXT = (
    "<b>📍 Наши площадки</b>\n\n"
    "Мероприятия — каждый день в центре Москвы. Выбирай атмосферу:\n\n"
    "🍽 <b>Рестораны</b> — кухня разных народов мира\n"
    "🍸 <b>Бары</b> — для шумных вечеринок\n"
    "🎤 <b>Караоке</b> — если хочется попеть\n\n"
    "<i>Везде можно остаться после шоу.</i>"
)

VENUE_CARDS = (
    {
        "file": "temple_bar.jpg",
        "rich_html": """
<h2>🍽 Temple Bar</h2>
<p><i>Английская респектабельность · ирландское жизнелюбие · русское гостеприимство</i></p>
<blockquote>Ресторан, где каждый гость чувствует демократичную атмосферу: великолепные стейки, большой ассортимент коктейлей и отменные блюда из мяса и овощей на мангале.</blockquote>
<p>🥩 Стейки · 🍹 Коктейли · 🔥 Мангал</p>
""",
        "fallback_html": (
            "🍽 <b>Temple Bar</b>\n"
            "<i>Английская респектабельность · ирландское жизнелюбие · русское гостеприимство</i>\n\n"
            "<blockquote>Ресторан, где каждый гость чувствует демократичную атмосферу: "
            "великолепные стейки, большой ассортимент коктейлей и отменные блюда "
            "из мяса и овощей на мангале.</blockquote>\n\n"
            "🥩 Стейки · 🍹 Коктейли · 🔥 Мангал"
        ),
    },
    {
        "file": "escobar.jpg",
        "rich_html": """
<h2>🍸 Escobar</h2>
<p><i>Брутальный бар в эстетике Тарантино</i></p>
<blockquote>Бар с неординарной кухней в комплексе исторических зданий 18–19 веков. Брутальный дизайн с лёгким оттенком латиноамериканской расслабленности.</blockquote>
<p>🎬 Киноаскетика · 🏛 Исторический центр · 🌶 Необычная кухня</p>
""",
        "fallback_html": (
            "🍸 <b>Escobar</b>\n"
            "<i>Брутальный бар в эстетике Тарантино</i>\n\n"
            "<blockquote>Бар с неординарной кухней в комплексе исторических зданий "
            "18–19 веков. Брутальный дизайн с лёгким оттенком латиноамериканской "
            "расслабленности.</blockquote>\n\n"
            "🎬 Киноаскетика · 🏛 Исторический центр · 🌶 Необычная кухня"
        ),
    },
    {
        "file": "nebar.jpg",
        "rich_html": """
<h2>🔊 Небар</h2>
<p><i>Один из самых популярных и громких баров столицы</i></p>
<blockquote>Уникальный стиль и авторская коктейльная карта для тех, кто любит эксперименты: 13 сезонных коктейлей на любой вкус, названных в честь известных городов мира.</blockquote>
<p>🍸 Авторские коктейли · 🌃 Атмосфера · 🎉 Громко и ярко</p>
""",
        "fallback_html": (
            "🔊 <b>Небар</b>\n"
            "<i>Один из самых популярных и громких баров столицы</i>\n\n"
            "<blockquote>Уникальный стиль и авторская коктейльная карта для тех, "
            "кто любит эксперименты: 13 сезонных коктейлей на любой вкус, "
            "названных в честь известных городов мира.</blockquote>\n\n"
            "🍸 Авторские коктейли · 🌃 Атмосфера · 🎉 Громко и ярко"
        ),
    },
)

RULES_TEXT = """📋 <b>Правила посещения шоу:</b>

1️⃣ <b>Возраст</b>
На наших мероприятиях действует возрастное ограничение 18+

2️⃣ <b>Время</b>
Сбор гостей начинается за полчаса до времени начала мероприятия.

3️⃣ <b>Обязательный заказ</b>
Все шоу проходят в заведениях в центре Москвы, посещение шоу предполагает обязательный заказ минимум одной позиции по меню заведения.

4️⃣ <b>Рассадка</b>
Рассадка осуществляется администратором на площадке.
Для формата Проверка материала: рассадка осуществляется по мере прихода, начиная от сцены.
Для формата StandUp Best: рассадка осуществляется в соответствии с местом в билете, при опоздании более чем на 10 минут посетитель теряет право на место.

5️⃣ <b>Тишина</b>
Во время шоу запрещено громко разговаривать, выкрикивать с места, говорить по телефону. При многократном нарушении администратор может попросить Вас удалиться из зала без возможности возврата средств."""

RULES_RICH_HTML = """
<h2>📋 Правила посещения шоу:</h2>
<p><b>1️⃣ Возраст</b></p>
<p>На наших мероприятиях действует возрастное ограничение 18+</p>
<p><b>2️⃣ Время</b></p>
<p>Сбор гостей начинается за полчаса до времени начала мероприятия.</p>
<p><b>3️⃣ Обязательный заказ</b></p>
<p>Все шоу проходят в заведениях в центре Москвы, посещение шоу предполагает обязательный заказ минимум одной позиции по меню заведения.</p>
<p><b>4️⃣ Рассадка</b></p>
<p>Рассадка осуществляется администратором на площадке. Для формата Проверка материала: рассадка осуществляется по мере прихода, начиная от сцены. Для формата StandUp Best: рассадка осуществляется в соответствии с местом в билете, при опоздании более чем на 10 минут посетитель теряет право на место.</p>
<p><b>5️⃣ Тишина</b></p>
<p>Во время шоу запрещено громко разговаривать, выкрикивать с места, говорить по телефону. При многократном нарушении администратор может попросить Вас удалиться из зала без возможности возврата средств.</p>
"""


def _manager_username():
    return "@" + MANAGER_LINK.rstrip("/").split("/")[-1]


def _random_format_photo():
    ticket_name = os.path.basename(TICKET_TEMPLATE)
    try:
        files = [
            f for f in os.listdir(PHOTOS_DIR)
            if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
            and f != ticket_name
            and f.lower() not in VENUE_PHOTO_FILES
            and f.lower() not in SYSTEM_PHOTO_FILES
            and not f.lower().startswith("rozygrysh_otzyv")
            and not f.lower().startswith("hitloto")
            and not f.lower().startswith("elka")
            and not f.lower().startswith("pushkin")
        ]
    except FileNotFoundError:
        files = []
    if files:
        return FSInputFile(os.path.join(PHOTOS_DIR, random.choice(files)))
    return None


def _hitloto_photo():
    preferred = (
        "hitloto_start.png",
        "hitloto_start.jpg",
        "photo_2026-07-21_01-59-43.jpg",
    )
    for name in preferred:
        path = os.path.join(PHOTOS_DIR, name)
        if os.path.exists(path):
            return FSInputFile(path)
    try:
        files = [
            f for f in os.listdir(PHOTOS_DIR)
            if f.lower().startswith("hitloto")
            and f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        ]
    except FileNotFoundError:
        files = []
    if files:
        return FSInputFile(os.path.join(PHOTOS_DIR, sorted(files)[0]))
    return _random_format_photo()


def _residents_photo():
    preferred = (
        "residents_start.jpg",
        "photo_2026-10-02_19-50-45.jpg",
    )
    for name in preferred:
        path = os.path.join(PHOTOS_DIR, name)
        if os.path.exists(path):
            return FSInputFile(path)
    return _random_format_photo()


async def _answer_with_residents_photo(message, text: str, reply_markup=None, parse_mode=None, track_nav=False):
    sent = None
    photo = _residents_photo()
    if photo:
        try:
            sent = await message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            sent = None
    if sent is None:
        sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    if track_nav and sent:
        remember_booking_nav(message.chat.id, sent.message_id)
    return sent


async def _answer_with_format_photo(message, text: str, reply_markup=None, parse_mode=None, track_nav=False):
    sent = None
    photo = _random_format_photo()
    if photo:
        try:
            sent = await message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            sent = None
    if sent is None:
        sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    if track_nav and sent:
        remember_booking_nav(message.chat.id, sent.message_id)
    return sent


def _elka_photo():
    path = os.path.join(PHOTOS_DIR, "elka_start.png")
    if os.path.exists(path):
        return FSInputFile(path)
    return _random_format_photo()


async def _answer_with_elka_photo(message, text: str, reply_markup=None, parse_mode=None, track_nav=False):
    sent = None
    photo = _elka_photo()
    if photo:
        try:
            sent = await message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            sent = None
    if sent is None:
        sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    if track_nav and sent:
        remember_booking_nav(message.chat.id, sent.message_id)
    return sent


async def _answer_with_hitloto_photo(message, text: str, reply_markup=None, parse_mode=None, track_nav=False):
    sent = None
    photo = _hitloto_photo()
    if photo:
        try:
            sent = await message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            sent = None
    if sent is None:
        sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    if track_nav and sent:
        remember_booking_nav(message.chat.id, sent.message_id)
    return sent


async def _best_dates_kb(page: int = 0, *, hide_menu: bool = False):
    events = await load_events("best")
    dates = sorted(set(e["date"] for e in events), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    page = max(page, 0)
    start = page * BEST_DATES_PAGE_SIZE
    end = start + BEST_DATES_PAGE_SIZE
    shown_dates = dates[start:end]
    kb = InlineKeyboardBuilder()
    for date in shown_dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"best_date_{date}")
    nav_count = 0
    if page > 0:
        kb.button(text="⬅️ Назад", callback_data=f"best_dates_page_{page - 1}")
        nav_count += 1
    if end < len(dates):
        kb.button(text="Показать ещё ➡️", callback_data=f"best_dates_page_{page + 1}")
        nav_count += 1
    kb.button(text="📍 Выбор по площадкам", callback_data="best_venues")
    if not hide_menu:
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    if shown_dates:
        widths = [2] * (len(shown_dates) // 2)
        if len(shown_dates) % 2:
            widths.append(1)
        if nav_count:
            widths.append(nav_count)
        widths.append(1)
        if not hide_menu:
            widths.append(1)
        kb.adjust(*widths)
    else:
        kb.adjust(1) if hide_menu else kb.adjust(1, 1)
    return kb.as_markup()


async def _best_venues_kb(*, hide_menu: bool = False):
    events = await load_events("best")
    venues = sorted(set(e["location"] for e in events))
    kb = InlineKeyboardBuilder()
    for venue in venues:
        kb.button(text=venue, callback_data=f"best_venue_{venue}")
    kb.button(text="📅 Выбор по дате", callback_data="best_dates")
    if not hide_menu:
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    extra = [1] if hide_menu else [1, 1]
    kb.adjust(*([1] * len(venues)), *extra)
    return kb.as_markup()


def _event_sort_key(event):
    try:
        return datetime.strptime(f"{event['date']} {event['time']}", "%d.%m.%Y %H:%M")
    except Exception:
        return datetime.max


def _best_event_by_id(events, event_id):
    return next((e for e in events if str(e["id"]) == event_id), None)


def _parse_best_event_callback(data):
    payload = data.replace("best_event_", "", 1)
    if "_date_" in payload:
        event_id, date = payload.split("_date_", 1)
        return event_id, f"best_date_{date}"
    if "_venue_" in payload:
        event_id, venue = payload.split("_venue_", 1)
        return event_id, f"best_venue_{venue}"
    return payload, "best_dates"


def _host_lines(host: str) -> list[str]:
    """Разбивает поле host из БД на строки по людям."""
    text = (host or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    lines = [line.strip(" -–—\t") for line in text.split("\n") if line.strip()]
    if len(lines) == 1 and " - " in lines[0]:
        # Иногда несколько человек в одной строке через перевод строки уже есть;
        # если одна длинная строка — оставляем как есть.
        pass
    return [line for line in lines if line]


def _format_host_quote(host: str, *, title: str) -> str:
    """Красивая цитата с составом для карточки события."""
    lines = _host_lines(host)
    if not lines:
        return ""
    body = "\n".join(f"🎤 {escape(line)}" for line in lines)
    # expandable — если состав длинный, цитату можно свернуть
    tag = "blockquote expandable" if len(body) > 280 else "blockquote"
    # Одна пустая строка перед заголовком — не вплотную и не слишком широко
    return f"\n<b>{escape(title)}</b>\n<{tag}>{body}</{tag.split()[0]}>"


def _best_event_text(event, *, host_title: str = "Кто выступает"):
    parts = [
        f"<b>{format_date(event['date'])}</b>",
        escape((event.get("weekday") or "").strip()),
        "",
        f"<b>{escape((event.get('time') or '').strip())}</b>",
        escape((event.get("address") or "").strip()),
        escape((event.get("description") or "").strip()),
    ]
    host_quote = _format_host_quote(event.get("host") or "", title=host_title)
    if host_quote:
        # без пустых строк между описанием и «Кто выступает» / «Ведущий»
        parts = [p for p in parts if p is not None]
        while parts and parts[-1] == "":
            parts.pop()
        parts.append(host_quote)
    text = "\n".join(parts)
    # Лимит подписи к фото в Telegram — 1024 символа
    if len(text) > 1024:
        text = text[:1021].rstrip() + "..."
    return text


def _track_show_card(telegram_id, event, *, fmt: str, browse: str):
    if not telegram_id or not event:
        return
    track_event(
        EVENT_SHOW_CARD,
        telegram_id=telegram_id,
        event_id=event.get("id"),
        props={
            "format": fmt,
            "browse": browse,
            "date": event.get("date"),
            "time": event.get("time"),
            "location": event.get("location"),
            "has_payment": bool(event.get("payment_url")),
        },
    )


async def _send_best_event_card(message, event, back_callback="best_dates", *, telegram_id=None):
    if telegram_id:
        _track_show_card(
            telegram_id,
            event,
            fmt="best",
            browse=browse_mode_from_callback(back_callback),
        )
    kb = InlineKeyboardBuilder()
    payment_url = event.get("payment_url") or ""
    if payment_url:
        kb.button(text="🎟 Купить билет", url=payment_url)
    else:
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.button(text="◀️ Назад", callback_data=back_callback)
    kb.adjust(1)
    text = _best_event_text(event)
    from bot.utils.event_poster import tg_send_event_card

    await tg_send_event_card(
        message,
        event.get("image"),
        caption=text,
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


def _best_location_carousel_kb(events, index: int):
    event = events[index]
    kb = InlineKeyboardBuilder()
    payment_url = event.get("payment_url") or ""
    if payment_url:
        kb.button(text="🎟 Купить билет", url=payment_url)
    else:
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)

    nav_buttons = 0
    if index > 0:
        kb.button(text="⬅️", callback_data=f"best_loc_carousel_{event['id']}_prev")
        nav_buttons += 1
    kb.button(text=f"{index + 1}/{len(events)}", callback_data="best_carousel_position")
    nav_buttons += 1
    if index < len(events) - 1:
        kb.button(text="➡️", callback_data=f"best_loc_carousel_{event['id']}_next")
        nav_buttons += 1

    kb.button(text="◀️ Назад", callback_data="best_venues")
    kb.adjust(1, nav_buttons, 1)
    return kb.as_markup()


async def _send_best_location_carousel(message, events, index: int = 0, *, telegram_id=None):
    event = events[index]
    if telegram_id:
        _track_show_card(telegram_id, event, fmt="best", browse="venue")
    text = _best_event_text(event)
    markup = _best_location_carousel_kb(events, index)
    from bot.utils.event_poster import tg_send_event_card

    await tg_send_event_card(
        message,
        event.get("image"),
        caption=text,
        reply_markup=markup,
        parse_mode="HTML",
    )


async def _edit_best_location_carousel(call: CallbackQuery, events, index: int):
    event = events[index]
    _track_show_card(call.from_user.id, event, fmt="best", browse="venue")
    text = _best_event_text(event)
    markup = _best_location_carousel_kb(events, index)
    from bot.utils.event_poster import tg_event_poster

    photo = await tg_event_poster(event.get("image"))
    telegram_id = call.from_user.id if call.from_user else None
    clicked_mid = call.message.message_id if call.message else None
    if is_protected_ticket_message(telegram_id, clicked_mid):
        await _send_best_location_carousel(call.message, events, index)
        return
    if photo is not None:
        try:
            await call.message.edit_media(
                media=InputMediaPhoto(media=photo, caption=text, parse_mode="HTML"),
                reply_markup=markup,
            )
            return
        except Exception:
            logger.exception("Failed to edit BEST carousel media")

    try:
        if call.message.photo:
            await call.message.delete()
            await _send_best_location_carousel(call.message, events, index)
        else:
            await call.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        await _send_best_location_carousel(call.message, events, index)


def _nav_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="🎟 Забронировать места", callback_data="book")
    kb.button(text="💳 Купить билет", callback_data="buy_ticket")
    kb.button(text="🎭 Наши форматы ШОУ", callback_data="formats")
    kb.button(text="📍 Наши площадки", callback_data="venues")
    kb.button(text="📋 Правила посещения шоу", callback_data="rules")
    kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.button(text="📢 Заглянуть на наш канал анонсов", url=CHANNEL_LINK)
    kb.adjust(1)
    return kb.as_markup()


async def delete_linked_venue_album(call: CallbackQuery):
    for message_id in _VENUE_ALBUM_MESSAGE_IDS.pop(call.message.message_id, []):
        try:
            await call.bot.delete_message(call.message.chat.id, message_id)
        except Exception:
            pass


async def _delete_previous_menu_message(call: CallbackQuery):
    from bot.utils.tg_callback import message_text, reply_target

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
    await delete_linked_venue_album(call)
    try:
        await reply_target(call).delete()
    except Exception:
        pass


@router.callback_query(lambda c: c.data == "formats")
async def show_formats(call: CallbackQuery):
    from bot.utils.tg_callback import reply_target

    chat_id = call.message.chat.id if call.message else call.from_user.id
    await delete_booking_nav(call.bot, chat_id)
    await _delete_previous_menu_message(call)
    await send_all_formats(reply_target(call))
    await call.answer()


def _venues_intro_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Узнать подробнее", callback_data="venues_details")
    kb.button(text="⬅️ В главное меню", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


def _venues_card_kb(index: int):
    kb = InlineKeyboardBuilder()
    next_index = (index + 1) % len(VENUE_CARDS)
    kb.button(text="Смотреть ещё", callback_data=f"venues_card_{next_index}")
    kb.button(text="⬅️ В главное меню", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


def _venue_card_path(index: int) -> str:
    return os.path.join(PHOTOS_DIR, VENUE_CARDS[index]["file"])


async def _send_venue_card(message, index: int = 0):
    """Фото + Rich-текст с h2 (подпись к фото не умеет Rich-заголовки)."""
    index = max(0, min(index, len(VENUE_CARDS) - 1))
    card = VENUE_CARDS[index]
    markup = _venues_card_kb(index)
    path = _venue_card_path(index)
    linked_ids: list[int] = []

    if os.path.exists(path):
        try:
            photo_msg = await message.answer_photo(photo=FSInputFile(path))
            linked_ids.append(photo_msg.message_id)
        except Exception:
            logger.exception("Failed to send venue card photo %s", card["file"])

    text_msg = await _send_rich_or_html(
        message,
        rich_html=card["rich_html"],
        fallback_html=card["fallback_html"],
        reply_markup=markup,
    )
    if text_msg and linked_ids:
        _VENUE_ALBUM_MESSAGE_IDS[text_msg.message_id] = linked_ids


async def _edit_venue_card(call: CallbackQuery, index: int):
    # Rich-сообщение нельзя заменить как caption — пересылаем пару фото+текст
    await _delete_previous_menu_message(call)
    await _send_venue_card(call.message, index)


@router.callback_query(lambda c: c.data == "venues")
async def show_venues(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _send_rich_or_html(
        call.message,
        rich_html=VENUES_INTRO_RICH_HTML,
        fallback_html=VENUES_INTRO_TEXT,
        reply_markup=_venues_intro_kb(),
    )
    await call.answer()


@router.callback_query(lambda c: c.data == "venues_details")
async def venues_details(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _send_venue_card(call.message, 0)
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("venues_card_"))
async def venues_card(call: CallbackQuery):
    try:
        index = int(call.data.replace("venues_card_", "", 1))
    except ValueError:
        await call.answer()
        return
    await _edit_venue_card(call, index)
    await call.answer()


@router.callback_query(lambda c: c.data == "rules")
async def show_rules(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _send_rich_or_html(
        call.message,
        rich_html=RULES_RICH_HTML,
        fallback_html=RULES_TEXT,
        reply_markup=_nav_kb(),
    )
    await call.answer()


def _all_formats_kb(*, from_deep_link: bool = False):
    kb = InlineKeyboardBuilder()
    kb.button(text="STANDUP BEST", callback_data="best")
    kb.button(text="Хитлото", callback_data="hitloto")
    kb.button(text="🎄 Елка для взрослых", callback_data="elka")
    kb.button(text="StandUp Проверка материала", callback_data="check")
    kb.button(text=RESIDENTS_MENU_BUTTON, callback_data="residents")
    back_text = "В главное меню" if from_deep_link else "◀️ Назад в меню"
    kb.button(text=back_text, callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


def _paid_formats_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="STANDUP BEST", callback_data="best")
    kb.button(text="Хитлото", callback_data="hitloto")
    kb.button(text="🎄 Елка для взрослых", callback_data="elka")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


def _free_formats_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Проверка материала", callback_data="check")
    kb.button(text=RESIDENTS_BUTTON, callback_data="residents")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()


async def send_free_formats(message):
    """Бесплатная бронь: проверка или сольники — текст как у «Купить билет»."""
    from bot.handlers.booking import _answer_with_check_photo

    try:
        sent = await message.bot.send_rich_message(
            chat_id=message.chat.id,
            rich_message=InputRichMessage(html=FREE_FORMATS_RICH_HTML),
            reply_markup=_free_formats_kb(),
        )
        remember_booking_nav(message.chat.id, sent.message_id)
        return
    except Exception:
        logger.exception("send_rich_message failed for free formats; falling back to photo/HTML")
    await _answer_with_check_photo(
        message,
        FREE_FORMATS_TEXT,
        reply_markup=_free_formats_kb(),
        parse_mode="HTML",
        track_nav=True,
    )


async def send_all_formats(message, *, from_deep_link: bool = False):
    """Все форматы: кнопка «Наши форматы ШОУ» и deep link ?start=quick_booking."""
    # Приветствие — только по deep link; из меню сразу «Наши форматы»
    if from_deep_link:
        rich_html = QUICK_BOOKING_GREETING_RICH + FORMATS_RICH_HTML
        fallback_html = QUICK_BOOKING_GREETING_TEXT + FORMATS_TEXT
    else:
        rich_html = FORMATS_RICH_HTML
        fallback_html = FORMATS_TEXT
    await _send_rich_or_html(
        message,
        rich_html=rich_html,
        fallback_html=fallback_html,
        reply_markup=_all_formats_kb(from_deep_link=from_deep_link),
    )


async def send_buy_ticket_formats(message):
    """Платные форматы: кнопка «Купить билет» — BEST, Хитлото и Елка для взрослых."""
    await _send_rich_or_html(
        message,
        rich_html=BUY_TICKET_RICH_HTML,
        fallback_html=BUY_TICKET_TEXT,
        reply_markup=_paid_formats_kb(),
    )


@router.callback_query(lambda c: c.data == "book")
async def book(call: CallbackQuery, state: FSMContext):
    """Бесплатная бронь: выбор проверки или резидентов."""
    await call.answer()
    await state.clear()
    await delete_booking_nav(call.bot, call.message.chat.id)
    await _delete_previous_menu_message(call)
    await send_free_formats(call.message)


@router.callback_query(lambda c: c.data == "buy_ticket")
async def buy_ticket(call: CallbackQuery, state: FSMContext):
    from bot.utils.reply_keyboard import clear_reply_keyboard

    track_event(EVENT_CMD_BUY_TICKET, telegram_id=call.from_user.id, props={"via": "callback"})
    await call.answer()
    await state.clear()
    await clear_reply_keyboard(call.message)
    await delete_booking_nav(call.bot, call.message.chat.id)
    await _delete_previous_menu_message(call)
    await send_buy_ticket_formats(call.message)


async def best_format_entry(message, *, hide_menu: bool = False):
    """Точка входа в BEST: меню / afisha_plat (с меню) или ?start=booking_best (без меню)."""
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    set_best_hide_menu(chat_id, hide_menu)
    track_event(EVENT_BRANCH_BEST, telegram_id=message.from_user.id)
    events = await load_events("best")
    if not events:
        kb = InlineKeyboardBuilder()
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
        if not hide_menu:
            kb.button(text="◀️ Назад в меню", callback_data="main_menu")
        kb.adjust(1)
        await message.answer(
            "Пока нет актуальных мероприятий <b>StandUp BEST</b>. "
            "Можно уточнить расписание у менеджера 👇",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
        return

    kb = InlineKeyboardBuilder()
    kb.button(text="📅 Выбрать по дате", callback_data="best_dates")
    kb.button(text="📍 Выбор по локации", callback_data="best_venues")
    if not hide_menu:
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    kb.adjust(1)
    await _answer_with_format_photo(
        message,
        "Привет 😊 Я помогу тебе выбрать билеты на <b>StandUp BEST</b> "
        "от Moscow StandUp Show 🎤\n\nВыбирай формат поиска мероприятий 👇",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
        track_nav=True,
    )


@router.callback_query(lambda c: c.data == "best")
async def best_format(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await best_format_entry(call.message, hide_menu=False)
    await call.answer()


@router.callback_query(lambda c: c.data == "best_dates")
async def best_dates(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _answer_with_format_photo(
        call.message,
        "Выбирай дату 👇",
        reply_markup=await _best_dates_kb(hide_menu=_best_kb_hide(call.message)),
        track_nav=True,
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_dates_page_"))
async def best_dates_page(call: CallbackQuery):
    page = int(call.data.replace("best_dates_page_", "", 1))
    markup = await _best_dates_kb(page, hide_menu=_best_kb_hide(call.message))
    try:
        await call.message.edit_reply_markup(reply_markup=markup)
    except Exception:
        sent = await call.message.answer("Выбирай дату 👇", reply_markup=markup)
        remember_booking_nav(call.message.chat.id, sent.message_id)
    await call.answer()


@router.callback_query(lambda c: c.data == "best_venues")
async def best_venues(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _answer_with_format_photo(
        call.message,
        "Выбирай локацию 👇",
        reply_markup=await _best_venues_kb(hide_menu=_best_kb_hide(call.message)),
        track_nav=True,
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_venue_"))
async def best_venue_events(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    venue = call.data.replace("best_venue_", "", 1)
    events = sorted(
        [e for e in await load_events("best") if e["location"] == venue],
        key=_event_sort_key,
    )
    if not events:
        await call.message.answer(
            "На этой площадке пока нет актуальных мероприятий.",
            reply_markup=await _best_venues_kb(hide_menu=_best_kb_hide(call.message)),
        )
        await call.answer()
        return

    await _send_best_location_carousel(
        call.message, events, 0, telegram_id=call.from_user.id
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_loc_carousel_"))
async def best_location_carousel(call: CallbackQuery):
    payload = call.data.replace("best_loc_carousel_", "", 1)
    event_id, direction = payload.rsplit("_", 1)
    all_events = await load_events("best")
    current = _best_event_by_id(all_events, event_id)
    if not current:
        await call.answer("Мероприятие уже недоступно", show_alert=True)
        return

    events = sorted(
        [e for e in all_events if e["location"] == current.get("location")],
        key=_event_sort_key,
    )
    current_index = next((i for i, e in enumerate(events) if str(e["id"]) == event_id), 0)
    new_index = current_index + (1 if direction == "next" else -1)
    new_index = max(0, min(new_index, len(events) - 1))
    await _edit_best_location_carousel(call, events, new_index)
    await call.answer()


@router.callback_query(lambda c: c.data == "best_carousel_position")
async def best_carousel_position(call: CallbackQuery):
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_vdate_"))
async def best_venue_date(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    payload = call.data.replace("best_vdate_", "", 1)
    date, venue = payload.split("_", 1)
    events = sorted(
        [e for e in await load_events("best") if e["location"] == venue and e["date"] == date],
        key=_event_sort_key,
    )
    if not events:
        await call.message.answer(
            "Это мероприятие уже прошло 😊",
            reply_markup=await _best_venues_kb(hide_menu=_best_kb_hide(call.message)),
        )
        await call.answer()
        return
    if len(events) == 1:
        await _send_best_event_card(
            call.message,
            events[0],
            back_callback=f"best_venue_{venue}",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    kb = InlineKeyboardBuilder()
    for event in events:
        kb.button(
            text=f"{event['time']} — {event['location']}",
            callback_data=f"best_event_{event['id']}_venue_{venue}",
        )
    kb.button(text="◀️ Назад", callback_data=f"best_venue_{venue}")
    kb.adjust(1)
    await call.message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_date_"))
async def best_date(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    date = call.data.replace("best_date_", "", 1)
    events = [e for e in await load_events("best") if e["date"] == date]
    if not events:
        await call.message.answer(
            "Это мероприятие уже прошло 😊 Выбери новую дату!",
            reply_markup=await _best_dates_kb(hide_menu=_best_kb_hide(call.message)),
        )
        await call.answer()
        return
    if len(events) == 1:
        await _send_best_event_card(
            call.message,
            events[0],
            back_callback="best_dates",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    kb = InlineKeyboardBuilder()
    for event in events:
        kb.button(
            text=f"🕐 {event['time']} — {event['location']}",
            callback_data=f"best_event_{event['id']}_date_{date}",
        )
    kb.button(text="◀️ Назад к датам", callback_data="best_dates")
    kb.adjust(1)
    await call.message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("best_event_"))
async def best_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    event_id, back_callback = _parse_best_event_callback(call.data)
    event = _best_event_by_id(await load_events("best"), event_id)
    if event:
        await _send_best_event_card(
            call.message,
            event,
            back_callback=back_callback,
            telegram_id=call.from_user.id,
        )
    else:
        await call.message.answer(
            "Мероприятие уже прошло 😊 Выбери новую дату!",
            reply_markup=await _best_dates_kb(hide_menu=_best_kb_hide(call.message)),
        )
    await call.answer()


async def _hitloto_dates_kb():
    events = await load_events("hitloto")
    dates = sorted(set(e["date"] for e in events), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    kb = InlineKeyboardBuilder()
    for date in dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"hitloto_date_{date}")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    if dates:
        widths = [2] * (len(dates) // 2)
        if len(dates) % 2:
            widths.append(1)
        widths.append(1)
        kb.adjust(*widths)
    else:
        kb.adjust(1)
    return kb.as_markup()


async def _hitloto_venues_kb():
    events = await load_events("hitloto")
    venues = sorted(set(e["location"] for e in events))
    kb = InlineKeyboardBuilder()
    for venue in venues:
        kb.button(text=venue, callback_data=f"hitloto_venue_{venue}")
    kb.button(text="📅 Выбор по дате", callback_data="hitloto_dates")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    kb.adjust(*([1] * len(venues)), 1, 1)
    return kb.as_markup()


def _hitloto_event_by_id(events, event_id):
    return next((e for e in events if str(e["id"]) == event_id), None)


def _parse_hitloto_event_callback(data):
    payload = data.replace("hitloto_event_", "", 1)
    if "_date_" in payload:
        event_id, date = payload.split("_date_", 1)
        return event_id, f"hitloto_date_{date}"
    if "_venue_" in payload:
        event_id, venue = payload.split("_venue_", 1)
        return event_id, f"hitloto_venue_{venue}"
    return payload, "hitloto_dates"


def _hitloto_event_text(event):
    lines = _host_lines(event.get("host") or "")
    title = "Ведущие" if len(lines) > 1 else "Ведущий"
    return _best_event_text(event, host_title=title)


async def _send_hitloto_event_card(message, event, back_callback="hitloto_dates", *, telegram_id=None):
    if telegram_id:
        _track_show_card(
            telegram_id,
            event,
            fmt="hitloto",
            browse=browse_mode_from_callback(back_callback),
        )
    kb = InlineKeyboardBuilder()
    payment_url = event.get("payment_url") or ""
    if payment_url:
        kb.button(text="🎟 Купить билет", url=payment_url)
    else:
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.button(text="◀️ Назад", callback_data=back_callback)
    kb.adjust(1)
    text = _hitloto_event_text(event)
    from bot.utils.event_poster import tg_send_event_card

    await tg_send_event_card(
        message,
        event.get("image"),
        caption=text,
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


async def hitloto_format_entry(message):
    track_event(EVENT_BRANCH_HITLOTO, telegram_id=message.from_user.id)
    events = await load_events("hitloto")
    if not events:
        kb = InlineKeyboardBuilder()
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
        kb.adjust(1)
        await message.answer(
            "Пока нет актуальных мероприятий <b>Хитлото</b>. "
            "Можно уточнить расписание у менеджера 👇",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
        return

    # Сразу выбор даты — для Хитлото выбор по локации не нужен
    await _answer_with_hitloto_photo(
        message,
        "Привет 😊 Я помогу тебе выбрать билеты на <b>Хитлото</b> "
        "от Moscow StandUp Show 🎤\n\nВыбирай дату 👇",
        reply_markup=await _hitloto_dates_kb(),
        parse_mode="HTML",
        track_nav=True,
    )


@router.callback_query(lambda c: c.data == "hitloto")
async def hitloto_format(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await hitloto_format_entry(call.message)
    await call.answer()


@router.callback_query(lambda c: c.data == "hitloto_dates")
async def hitloto_dates(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _answer_with_hitloto_photo(
        call.message, "Выбирай дату 👇", reply_markup=await _hitloto_dates_kb(), track_nav=True
    )
    await call.answer()


@router.callback_query(lambda c: c.data == "hitloto_venues")
async def hitloto_venues(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _answer_with_hitloto_photo(
        call.message, "Выбирай локацию 👇", reply_markup=await _hitloto_venues_kb(), track_nav=True
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("hitloto_venue_"))
async def hitloto_venue_events(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    venue = call.data.replace("hitloto_venue_", "", 1)
    events = sorted(
        [e for e in await load_events("hitloto") if e["location"] == venue],
        key=_event_sort_key,
    )
    if len(events) == 1:
        await _send_hitloto_event_card(
            call.message,
            events[0],
            back_callback="hitloto_venues",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    dates = sorted(set(e["date"] for e in events), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    kb = InlineKeyboardBuilder()
    for date in dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"hitloto_vdate_{date}_{venue}")
    kb.button(text="📍 Назад к выбору локации", callback_data="hitloto_venues")
    widths = [2] * (len(dates) // 2)
    if len(dates) % 2:
        widths.append(1)
    widths.append(1)
    kb.adjust(*widths)
    sent = await call.message.answer(f"Мероприятия в {venue} 👇", reply_markup=kb.as_markup())
    remember_booking_nav(call.message.chat.id, sent.message_id)
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("hitloto_vdate_"))
async def hitloto_venue_date(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    payload = call.data.replace("hitloto_vdate_", "", 1)
    date, venue = payload.split("_", 1)
    events = sorted(
        [e for e in await load_events("hitloto") if e["location"] == venue and e["date"] == date],
        key=_event_sort_key,
    )
    if not events:
        await call.message.answer("Это мероприятие уже прошло 😊", reply_markup=await _hitloto_venues_kb())
        await call.answer()
        return
    if len(events) == 1:
        await _send_hitloto_event_card(
            call.message,
            events[0],
            back_callback=f"hitloto_venue_{venue}",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    kb = InlineKeyboardBuilder()
    for event in events:
        kb.button(
            text=f"{event['time']} — {event['location']}",
            callback_data=f"hitloto_event_{event['id']}_venue_{venue}",
        )
    kb.button(text="◀️ Назад", callback_data=f"hitloto_venue_{venue}")
    kb.adjust(1)
    await call.message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("hitloto_date_"))
async def hitloto_date(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    date = call.data.replace("hitloto_date_", "", 1)
    events = [e for e in await load_events("hitloto") if e["date"] == date]
    if not events:
        await call.message.answer("Это мероприятие уже прошло 😊 Выбери новую дату!", reply_markup=await _hitloto_dates_kb())
        await call.answer()
        return
    if len(events) == 1:
        await _send_hitloto_event_card(
            call.message,
            events[0],
            back_callback="hitloto_dates",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return

    kb = InlineKeyboardBuilder()
    for event in events:
        kb.button(
            text=f"🕐 {event['time']} — {event['location']}",
            callback_data=f"hitloto_event_{event['id']}_date_{date}",
        )
    kb.button(text="◀️ Назад к датам", callback_data="hitloto_dates")
    kb.adjust(1)
    await call.message.answer("На эту дату несколько мероприятий, выбери нужное 👇", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("hitloto_event_"))
async def hitloto_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    event_id, back_callback = _parse_hitloto_event_callback(call.data)
    event = _hitloto_event_by_id(await load_events("hitloto"), event_id)
    if event:
        await _send_hitloto_event_card(
            call.message,
            event,
            back_callback=back_callback,
            telegram_id=call.from_user.id,
        )
    else:
        await call.message.answer("Мероприятие уже прошло 😊 Выбери новую дату!", reply_markup=await _hitloto_dates_kb())
    await call.answer()


ELKA_ENTRY_TEXT = (
    "Привет 😊 Я помогу тебе выбрать билеты на <b>Елку для взрослых</b> "
    "от Moscow StandUp Show 🎤\n\nВыбирай дату 👇"
)


async def _elka_dates_kb():
    events = await load_events("elka")
    dates = sorted(set(e["date"] for e in events), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))
    kb = InlineKeyboardBuilder()
    for date in dates:
        try:
            d = datetime.strptime(date, "%d.%m.%Y")
            label = d.strftime("%d ") + MONTHS[d.strftime("%B")]
        except Exception:
            label = date
        kb.button(text=label, callback_data=f"elka_date_{date}")
    kb.button(text="◀️ Назад в меню", callback_data="main_menu")
    if dates:
        widths = [2] * (len(dates) // 2)
        if len(dates) % 2:
            widths.append(1)
        widths.append(1)
        kb.adjust(*widths)
    else:
        kb.adjust(1)
    return kb.as_markup()


def _elka_event_text(event):
    lines = _host_lines(event.get("host") or "")
    title = "Ведущие" if len(lines) > 1 else "Ведущий"
    return _best_event_text(event, host_title=title)


async def _send_elka_event_card(message, event, back_callback="elka_dates", *, telegram_id=None):
    if telegram_id:
        _track_show_card(
            telegram_id,
            event,
            fmt="elka",
            browse=browse_mode_from_callback(back_callback),
        )
    kb = InlineKeyboardBuilder()
    payment_url = event.get("payment_url") or ""
    if payment_url:
        kb.button(text="🎟 Купить билет", url=payment_url)
    else:
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
    kb.button(text="◀️ Назад", callback_data=back_callback)
    kb.adjust(1)
    from bot.utils.event_poster import tg_send_event_card

    await tg_send_event_card(
        message,
        event.get("image"),
        caption=_elka_event_text(event),
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


async def elka_format_entry(message):
    track_event(EVENT_BRANCH_ELKA, telegram_id=message.from_user.id)
    events = await load_events("elka")
    if not events:
        kb = InlineKeyboardBuilder()
        kb.button(text="💬 Задать вопрос менеджеру", url=MANAGER_LINK)
        kb.button(text="◀️ Назад в меню", callback_data="main_menu")
        kb.adjust(1)
        await message.answer(
            "Пока нет актуальных мероприятий <b>Елка для взрослых</b>. "
            "Можно уточнить расписание у менеджера 👇",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
        return
    await _answer_with_elka_photo(
        message,
        ELKA_ENTRY_TEXT,
        reply_markup=await _elka_dates_kb(),
        parse_mode="HTML",
        track_nav=True,
    )


@router.callback_query(lambda c: c.data == "elka")
async def elka_format(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await elka_format_entry(call.message)
    await call.answer()


@router.callback_query(lambda c: c.data == "elka_dates")
async def elka_dates(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    await _answer_with_elka_photo(
        call.message, "Выбирай дату 👇", reply_markup=await _elka_dates_kb(), track_nav=True
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("elka_date_"))
async def elka_date(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    date = call.data.replace("elka_date_", "", 1)
    events = [e for e in await load_events("elka") if e["date"] == date]
    if not events:
        await call.message.answer(
            "Это мероприятие уже прошло 😊 Выбери новую дату!",
            reply_markup=await _elka_dates_kb(),
        )
        await call.answer()
        return
    if len(events) == 1:
        await _send_elka_event_card(
            call.message,
            events[0],
            back_callback="elka_dates",
            telegram_id=call.from_user.id,
        )
        await call.answer()
        return
    kb = InlineKeyboardBuilder()
    for event in events:
        kb.button(
            text=f"🕐 {event['time']} — {event['location']}",
            callback_data=f"elka_event_{event['id']}_date_{date}",
        )
    kb.button(text="◀️ Назад к датам", callback_data="elka_dates")
    kb.adjust(1)
    await call.message.answer(
        "На эту дату несколько мероприятий, выбери нужное 👇",
        reply_markup=kb.as_markup(),
    )
    await call.answer()


@router.callback_query(lambda c: c.data.startswith("elka_event_"))
async def elka_event(call: CallbackQuery):
    await _delete_previous_menu_message(call)
    payload = call.data.replace("elka_event_", "", 1)
    if "_date_" in payload:
        event_id, date = payload.split("_date_", 1)
        back_callback = f"elka_date_{date}"
    else:
        event_id, back_callback = payload, "elka_dates"
    event = next((e for e in await load_events("elka") if str(e["id"]) == event_id), None)
    if event:
        await _send_elka_event_card(
            call.message,
            event,
            back_callback=back_callback,
            telegram_id=call.from_user.id,
        )
    else:
        await call.message.answer(
            "Мероприятие уже прошло 😊 Выбери новую дату!",
            reply_markup=await _elka_dates_kb(),
        )
    await call.answer()


