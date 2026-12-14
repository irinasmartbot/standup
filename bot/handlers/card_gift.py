"""Сертификат с бумажной карточки: ?start=get_gift.

QR ведёт сразу сюда. Подписка на канал анонсов, затем кнопка в личку Анастасии.
Выдачей сертификата бот не занимается. Слово «подарок» и ?start=gift остаются
зальным розыгрышем.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import CARD_GIFT_DM_LINK, CHANNEL_LINK, CHANNEL_USERNAME

router = Router()
logger = logging.getLogger(__name__)

CARD_GIFT_START = "get_gift"
CARD_SUB_CHECK = "card_sub_check"

_SUBSCRIBED = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
    ChatMemberStatus.RESTRICTED,
}

GREETING_TEXT = (
    "🎁 <b>Здесь можно забрать электронный сертификат.</b>\n\n"
    "Подпишитесь на канал Moscow StandUp Show и нажмите «Проверить подписку». "
    "Если вы уже подписаны, просто нажмите кнопку."
)

NOT_SUBSCRIBED_TEXT = (
    "Пока не вижу подписку на канал.\n\n"
    "Подпишитесь на Moscow StandUp Show и нажмите «Проверить подписку» ещё раз. "
    "После этого откроется подарок."
)

READY_TEXT = (
    "🎁 <b>Ваш подарок ждёт!</b>\n\n"
    "Нажмите кнопку ниже и пришлите Анастасии фото карточки с названием "
    "выигранного подарка. Она отправит электронный сертификат."
)


def counts_as_subscribed(status: ChatMemberStatus | str) -> bool:
    return status in _SUBSCRIBED


def subscribe_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Подписаться на канал", url=CHANNEL_LINK)
    kb.button(text="Проверить подписку", callback_data=CARD_SUB_CHECK)
    kb.adjust(1)
    return kb.as_markup()


def ready_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Забрать подарок", url=CARD_GIFT_DM_LINK)
    kb.adjust(1)
    return kb.as_markup()


async def is_channel_subscribed(bot, telegram_id: int) -> bool:
    """Живая проверка канала. Флаг пропуска подписки розыгрыша сюда не входит."""
    try:
        member = await bot.get_chat_member(f"@{CHANNEL_USERNAME}", telegram_id)
    except Exception:
        logger.exception("Card gift subscription check failed for %s", telegram_id)
        return False
    return counts_as_subscribed(member.status)


async def _show(message: Message, text: str, markup, *, edit: bool) -> None:
    if edit:
        try:
            await message.edit_text(
                text,
                reply_markup=markup,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return
        except Exception as exc:
            if "message is not modified" in str(exc).lower():
                return
            logger.exception("Card gift edit failed, sending a new message")
    await message.answer(
        text,
        reply_markup=markup,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def send_card_gift_start(message: Message) -> None:
    subscribed = await is_channel_subscribed(message.bot, message.from_user.id)
    if subscribed:
        await _show(message, READY_TEXT, ready_kb(), edit=False)
        return
    await _show(message, GREETING_TEXT, subscribe_kb(), edit=False)


@router.callback_query(F.data == CARD_SUB_CHECK)
async def card_sub_check(call: CallbackQuery) -> None:
    subscribed = await is_channel_subscribed(call.bot, call.from_user.id)
    if subscribed:
        await call.answer()
        await _show(call.message, READY_TEXT, ready_kb(), edit=True)
        return
    await call.answer("Подписка не найдена", show_alert=True)
    await _show(call.message, NOT_SUBSCRIBED_TEXT, subscribe_kb(), edit=True)
