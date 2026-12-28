"""Фото сертификата в тот же чат модерации, что и скрины розыгрыша."""

from __future__ import annotations

import logging
from html import escape

from aiogram.types import BufferedInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import MODERATION_CHAT_ID, bot

logger = logging.getLogger(__name__)


def moderation_chat_id() -> int | None:
    if not MODERATION_CHAT_ID:
        return None
    try:
        return int(MODERATION_CHAT_ID)
    except (TypeError, ValueError):
        return None


def moderation_caption(
    *,
    session_id: int,
    code: str,
    channel: str,
    telegram_id: int | None,
    vk_id: int | None,
    username: str,
    full_name: str,
) -> str:
    name = escape((full_name or "").strip() or "Гость")
    if channel == "vk" and vk_id is not None:
        who = f'<a href="https://vk.ru/id{int(vk_id)}">{name}</a> (id {int(vk_id)})'
    else:
        uname = f"@{username}" if username else "без username"
        who = f"{name} {escape(uname)} (id {int(telegram_id or 0)})"
    return (
        f"{who} прислал СЕРТИФИКАТ\n"
        f"Номер: <code>{escape(code)}</code>\n"
        f"Заявка #{int(session_id)}"
    )


async def send_certificate_photo(
    *,
    session_id: int,
    code: str,
    channel: str,
    telegram_id: int | None,
    vk_id: int | None,
    username: str,
    full_name: str,
    photo,
) -> bool:
    chat_id = moderation_chat_id()
    if not chat_id:
        logger.error("MODERATION_CHAT_ID is not set")
        return False
    caption = moderation_caption(
        session_id=session_id,
        code=code,
        channel=channel,
        telegram_id=telegram_id,
        vk_id=vk_id,
        username=username,
        full_name=full_name,
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="ПРИНЯТЬ", callback_data=f"cert_mod_ok_{int(session_id)}", style="success")
    kb.button(
        text="ОТКЛОНИТЬ без комментария",
        callback_data=f"cert_mod_no_silent_{int(session_id)}",
        style="danger",
    )
    kb.button(
        text="ОТКЛОНИТЬ с комментарием",
        callback_data=f"cert_mod_no_reason_{int(session_id)}",
    )
    kb.adjust(1)
    try:
        kwargs = {
            "chat_id": chat_id,
            "caption": caption,
            "reply_markup": kb.as_markup(),
            "parse_mode": "HTML",
        }
        if isinstance(photo, (bytes, bytearray)):
            kwargs["photo"] = BufferedInputFile(bytes(photo), filename=f"certificate_{session_id}.jpg")
        else:
            kwargs["photo"] = photo
        await bot.send_photo(**kwargs)
        return True
    except Exception:
        logger.exception("Failed to send certificate photo to moderation")
        return False
