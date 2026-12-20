import asyncio
import logging
import traceback

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramServerError,
)
from aiogram.types import ErrorEvent

from bot.config import MODERATION_CHAT_ID, TECH_CHAT_ID, bot, dp
from bot.db.models import init_db
from bot.db.analytics import ensure_analytics_tables
from bot.db.crud import ensure_help_tables, ensure_offline_gift_tables, ensure_raffle_tables, ensure_card_gift_tables
from bot.handlers import start, formats, booking, residents, rozygrysh, offline_gift, manager_stata, certificate, tg_offline_gift, card_gift
from bot.handlers import mailing_callbacks, fallback, tech_ops
from bot.db.mailing import ensure_mailing_tables
from bot.handlers.reminders import reminder_loop
from bot.handlers.rozygrysh_reminders import raffle_reminder_loop
from bot.handlers.certificate_reminders import certificate_reminder_loop
from bot.middlewares import ModerationChatSilenceMiddleware, TouchUserProfileMiddleware
from bot.utils.tech_alerts import (
    MEANING_TG_CRASH,
    MEANING_TG_UNHANDLED,
    format_alert,
    notify_tech,
    notify_tech_sync,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Обычные отказы Telegram: не баги, в техчат не шлём.
_IGNORE_TG_MARKERS = (
    "bot was blocked by the user",
    "user is deactivated",
    "chat not found",
    "bot can't initiate conversation",
    "have no rights to send a message",
    "query is too old",
    "query id is invalid",
    "response timeout expired",
)


@dp.errors()
async def on_unhandled_error(event: ErrorEvent):
    exc = event.exception
    # Сетевые сбои / блокировки пользователя — шум, не инцидент.
    if isinstance(exc, (TelegramNetworkError, TelegramServerError, TelegramForbiddenError)):
        logger.warning("Ignored update error: %s", exc)
        return True
    if isinstance(exc, TelegramBadRequest):
        msg = str(exc).lower()
        if any(m in msg for m in _IGNORE_TG_MARKERS):
            logger.warning("Ignored update error: %s", exc)
            return True
    logger.exception("Unhandled update error: %s", exc)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    update = event.update
    update_hint = type(update).__name__ if update else "update"
    # Короткий контекст: callback data / текст, без огромного JSON.
    ctx = ""
    try:
        if update and update.callback_query:
            cq = update.callback_query
            ctx = f"callback data={cq.data!r} from={getattr(cq.from_user, 'id', None)}"
        elif update and update.message:
            msg = update.message
            ctx = f"message text={(msg.text or msg.caption or '')[:120]!r} from={getattr(msg.from_user, 'id', None)}"
    except Exception:
        ctx = ""
    head = f"{type(exc).__name__}: {exc}"
    body = "\n".join(part for part in (head, ctx, f"update={update_hint}", tb) if part)
    text = format_alert(
        "TG bot: необработанная ошибка",
        body,
        source="standup-bot",
        meaning=MEANING_TG_UNHANDLED,
    )
    await notify_tech(text, key="tg_unhandled", throttle_sec=180, bot=bot)
    return True


async def main():
    init_db()
    ensure_raffle_tables()
    ensure_card_gift_tables()
    ensure_help_tables()
    ensure_offline_gift_tables()
    ensure_analytics_tables()
    ensure_mailing_tables()
    from bot.db.events_admin import ensure_residents_format

    ensure_residents_format()
    from bot.db.cert_store import ensure_certificate_tables

    ensure_certificate_tables()
    try:
        await start.setup_bot_commands(bot)
    except (TelegramNetworkError, TelegramServerError) as exc:
        # Telegram Bad Gateway / timeouts must not keep the bot from starting
        logger.warning("Skip set_my_commands on startup: %s", exc)
    if MODERATION_CHAT_ID:
        logger.info("MODERATION_CHAT_ID is set (%s…)", str(MODERATION_CHAT_ID)[:6])
    else:
        logger.error(
            "MODERATION_CHAT_ID is NOT set — raffle screenshots will not reach moderation chat"
        )
    if TECH_CHAT_ID:
        logger.info("TECH_CHAT_ID is set (%s…)", str(TECH_CHAT_ID)[:6])
    else:
        logger.warning("TECH_CHAT_ID is NOT set — tech alerts disabled")
    touch_profile = TouchUserProfileMiddleware()
    silence = ModerationChatSilenceMiddleware()
    # Сначала профиль (имя/@username), потом тишина модерации.
    dp.message.middleware(touch_profile)
    dp.callback_query.middleware(touch_profile)
    dp.message.middleware(silence)
    dp.callback_query.middleware(silence)
    dp.include_router(start.router)
    dp.include_router(tech_ops.router)
    dp.include_router(manager_stata.router)
    dp.include_router(offline_gift.router)
    dp.include_router(tg_offline_gift.router)
    dp.include_router(card_gift.router)
    dp.include_router(rozygrysh.router)
    dp.include_router(certificate.router)
    dp.include_router(formats.router)
    dp.include_router(residents.router)
    dp.include_router(booking.router)
    dp.include_router(mailing_callbacks.router)
    # Последним: неизвестные callback-кнопки → меню (не перехватывать раньше).
    dp.include_router(fallback.router)
    asyncio.create_task(reminder_loop())
    asyncio.create_task(raffle_reminder_loop())
    asyncio.create_task(tg_offline_gift.tg_offline_gift_timer_loop())
    asyncio.create_task(certificate_reminder_loop())
    # Telegram Bad Gateway on initial getMe must not kill the process forever
    while True:
        try:
            await dp.start_polling(
                bot,
                allowed_updates=["message", "callback_query", "chat_member", "my_chat_member"],
            )
            break
        except (TelegramNetworkError, TelegramServerError) as exc:
            logger.warning("Polling failed due to Telegram API: %s; retry in 15s", exc)
            await asyncio.sleep(15)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        logger.exception("TG bot crashed")
        notify_tech_sync(
            format_alert(
                "TG bot: процесс упал",
                f"{type(exc).__name__}: {exc}",
                source="standup-bot",
                meaning=MEANING_TG_CRASH,
            ),
            key="tg_crash",
            throttle_sec=60,
        )
        raise
