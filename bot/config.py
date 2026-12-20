import os
import logging

def _load_env_file(path=".env"):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    _load_env_file()

BOT_TOKEN = os.getenv("BOT_TOKEN")
CSV_URL = os.getenv(
    "CSV_URL",
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vQTZS9GmN4Gkffl6xrUt7W_dDIksHB7z4xAjFDVeR-x4rgWeGJLJPGVfMfY5eQESZcXfBH-ZbrUeMXh/pub?gid=907191184&single=true&output=csv",
)
BEST_CSV_URL = os.getenv(
    "BEST_CSV_URL",
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vQTZS9GmN4Gkffl6xrUt7W_dDIksHB7z4xAjFDVeR-x4rgWeGJLJPGVfMfY5eQESZcXfBH-ZbrUeMXh/pub?gid=0&single=true&output=csv",
)
HITLOTO_CSV_URL = os.getenv(
    "HITLOTO_CSV_URL",
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vQTZS9GmN4Gkffl6xrUt7W_dDIksHB7z4xAjFDVeR-x4rgWeGJLJPGVfMfY5eQESZcXfBH-ZbrUeMXh/pub?gid=1362946936&single=true&output=csv",
)
MANAGER_LINK = os.getenv("MANAGER_LINK", "https://t.me/ccoverr")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://t.me/MoscowStandupShow")
# Личка, куда гость с карточки пишет за электронным сертификатом.
CARD_GIFT_DM_LINK = os.getenv("CARD_GIFT_DM_LINK", "https://t.me/Nastya_Stand_Up")
MANAGER_PHONE = os.getenv("MANAGER_PHONE", "89648772410")
DB_PATH = os.getenv("DB_PATH", "bookings.db")
DATABASE_URL = os.getenv("DATABASE_URL")
EVENTS_SOURCE = os.getenv("EVENTS_SOURCE", "postgres" if DATABASE_URL else "sheets")
BOOKINGS_SOURCE = os.getenv("BOOKINGS_SOURCE", "postgres" if DATABASE_URL else "sqlite")
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_TICKET = os.path.join(_PROJECT_ROOT, "фото", "ticket_template.jpg")
TICKET_TEMPLATES_DIR = os.path.join(_PROJECT_ROOT, "фото", "tickets")
_LEGACY_TICKET = os.path.join(_PROJECT_ROOT, "photo_2023-06-26_15-06-46.jpg")


def _resolve_ticket_template() -> str:
    raw = (os.getenv("TICKET_TEMPLATE") or "").strip()
    candidates = []
    if raw:
        candidates.append(raw if os.path.isabs(raw) else os.path.join(_PROJECT_ROOT, raw))
    candidates.extend([_DEFAULT_TICKET, _LEGACY_TICKET])
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return candidates[0] if candidates else _DEFAULT_TICKET


TICKET_TEMPLATE = _resolve_ticket_template()
MODERATION_CHAT_ID = os.getenv("MODERATION_CHAT_ID")
# Реестр сертификатов на сайте. Пустые ключи — ветка молчит, гостю пишем написать менеджеру.
CERT_API_BASE = os.getenv(
    "CERT_API_BASE",
    "https://moscowstandupshow.ru/wp-json/mss-cert/v1",
).rstrip("/")
CERT_BOT_TOKEN = os.getenv("CERT_BOT_TOKEN", "").strip()
CERT_STAFF_TOKEN = os.getenv("CERT_STAFF_TOKEN", "").strip()
HELP_CHAT_ID = os.getenv("HELP_CHAT_ID", "-1002342467016")
# Отдельный чат для алертов (падение сервисов, необработанные ошибки).
TECH_CHAT_ID = os.getenv("TECH_CHAT_ID", "").strip()
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "MoscowStandupShow")
AFISHA_REVIEW_URL_BEST = os.getenv(
    "AFISHA_REVIEW_URL",
    "https://afisha.yandex.ru/moscow/standup/stand-up-ot-komikov-iz-tv-i-youtube-proektov?source=rubric",
).strip()
AFISHA_REVIEW_URL_HITLOTO = os.getenv(
    "AFISHA_REVIEW_URL_HITLOTO",
    "https://afisha.yandex.ru/moscow/standup/muzykalnoe-loto-v-moskve-so-stendap-komikom",
).strip()
AFISHA_REVIEW_URL_ELKA = os.getenv(
    "AFISHA_REVIEW_URL_ELKA",
    "https://afisha.yandex.ru/moscow/party/iolka-dlia-vzroslykh-escobar",
).strip()
AFISHA_REVIEW_URL = AFISHA_REVIEW_URL_BEST
RAFFLE_REVIEW_TEXT = (
    "<b>Оставляем отзыв по ссылке, в зависимости от того, на каком шоу были 😊:</b>\n\n"
    f'<a href="{AFISHA_REVIEW_URL_BEST}"><b>Стендап BEST</b></a>\n'
    f'<a href="{AFISHA_REVIEW_URL_HITLOTO}"><b>ХитЛото</b></a>\n'
    f'<a href="{AFISHA_REVIEW_URL_ELKA}"><b>Ёлка для взрослых</b></a>\n\n'
    "И обязательно нажать на вот эти кнопочки как на фото 😻\n\n"
    "Затем нажимайте кнопку ниже, отправляйте скрин отзыва <b>одним фото</b> и выбирайте любую дату 😻\n\n"
    "🎟 После выбора даты билеты переносу не подлежат\n"
    "🎫 За 1 отзыв полагается 1 билет"
)
ROZYGRYSH_STICKER_FILE_ID = os.getenv("ROZYGRYSH_STICKER_FILE_ID", "")
SITE_URL = os.getenv("SITE_URL", "https://MoscowStandUpshow.ru")
PAID_BEST_START = "afisha_plat"
BOOKING_BEST_START = "booking_best"
PAID_PLATKA_START = "platka"
# Временно: 1 = не проверять подписку на канал (пока тестовый бот не админ канала)
ROZYGRYSH_SKIP_SUB_CHECK = os.getenv("ROZYGRYSH_SKIP_SUB_CHECK", "1").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
# Telegram id через запятую — кто может /reset_rozygrysh даже без тестового режима.
# В тестовом режиме (ROZYGRYSH_SKIP_SUB_CHECK=1) сброс доступен всем в личке.
_TEST_ADMIN_RAW = os.getenv("TEST_ADMIN_IDS", "")
TEST_ADMIN_IDS = {
    int(part.strip())
    for part in _TEST_ADMIN_RAW.split(",")
    if part.strip().isdigit()
}
# Юзернеймы (без @), для которых пропускаем проверку подписки на канал.
# Временно: theastarta — тест выдачи билета по розыгрышу.
_SKIP_SUB_USERS_RAW = os.getenv("ROZYGRYSH_SKIP_SUB_USERNAMES", "theastarta")
ROZYGRYSH_SKIP_SUB_USERNAMES = {
    part.strip().lstrip("@").lower()
    for part in _SKIP_SUB_USERS_RAW.split(",")
    if part.strip()
}

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set. Create .env from .env.example and fill in the token.")

from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from bot.utils.telegram_relay import create_telegram_bot

bot = create_telegram_bot(BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
