"""В чате модерации бот не ведёт клиентские диалоги.

Разрешено только:
- callback ПРИНЯТЬ / ОТКЛОНИТЬ (rz_mod_*, cert_mod_*, cg_mod_*);
- reply с причиной отказа на карточку после «ОТКЛОНИТЬ с комментарием»;
- ответ файлом на карточку акции, чтобы сертификат ушёл клиенту.
"""

from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.config import MODERATION_CHAT_ID


def _mod_chat_id():
    if not MODERATION_CHAT_ID:
        return None
    try:
        return int(MODERATION_CHAT_ID)
    except (TypeError, ValueError):
        return None


class ModerationChatSilenceMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        mod_id = _mod_chat_id()
        if mod_id is None:
            return await handler(event, data)

        if isinstance(event, CallbackQuery) and event.message:
            if event.message.chat.id != mod_id:
                return await handler(event, data)
            if event.data and (
                event.data.startswith("rz_mod_")
                or event.data.startswith("cert_mod_")
                or event.data.startswith("cg_mod_")
            ):
                return await handler(event, data)
            try:
                await event.answer()
            except Exception:
                pass
            return None

        if isinstance(event, Message):
            if event.chat.id != mod_id:
                return await handler(event, data)
            # причина отказа — только reply на карточку после ОТКЛОНИТЬ
            if event.reply_to_message:
                from bot.handlers.card_gift import is_pending_card_gift_reject_reply
                from bot.handlers.certificate import is_pending_cert_reject_reply
                from bot.handlers.rozygrysh import is_pending_reject_reply

                replied = event.reply_to_message

                def _pending(message_id: int) -> bool:
                    return (
                        is_pending_reject_reply(message_id)
                        or is_pending_cert_reject_reply(message_id)
                        or is_pending_card_gift_reject_reply(message_id)
                    )

                if _pending(replied.message_id):
                    return await handler(event, data)
                # reply на подсказку бота, которая сама reply на карточку
                if replied.reply_to_message and _pending(replied.reply_to_message.message_id):
                    return await handler(event, data)
                from bot.handlers.card_gift import is_card_gift_certificate_reply

                if is_card_gift_certificate_reply(event):
                    return await handler(event, data)
            return None

        return await handler(event, data)
