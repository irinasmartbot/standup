"""Сертификат с бумажной карточки: ?start=get_gift.

Подписка на канал, затем одно фото карточки в этот чат. Фото уходит в чат
модерации без кнопки «принять». Сертификат клиенту уходит ответом на этот пост.
?start=gift остаётся зальным розыгрышем.
"""

from __future__ import annotations

import logging
from html import escape

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatMemberStatus
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import CHANNEL_LINK, CHANNEL_USERNAME, MODERATION_CHAT_ID, bot
from bot.db.crud import (
    arm_card_gift_awaiting,
    claim_card_gift_photo,
    finish_card_gift_submission,
    get_card_gift_awaiting,
    get_card_gift_by_moderation_message,
    get_card_gift_pending,
    get_card_gift_submission,
    release_card_gift_photo,
    save_card_gift_certificate,
    save_card_gift_moderation_message,
    save_card_gift_photo_file_id,
)
from bot.utils.ticket import now_msk

router = Router()
logger = logging.getLogger(__name__)

CARD_GIFT_START = "get_gift"
CARD_SUB_CHECK = "card_sub_check"
CARD_PHOTO_BUTTON = "cg_photo"

_SUBSCRIBED = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
    ChatMemberStatus.RESTRICTED,
}
_ALBUM_WARNED: set[str] = set()
_PENDING_REJECT: dict[int, dict] = {}


class CardGiftState(StatesGroup):
    waiting_photo = State()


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
    "Нажмите кнопку ниже и пришлите фото карточки "
    "с названием выигранного подарка.\n\n"
    "После проверки вам будет отправлен электронный сертификат."
)

ASK_PHOTO_TEXT = (
    "Пришлите одно фото карточки с названием выигранного подарка 👇"
)

ALBUM_TEXT = "Принимаем только 1 фото карточки — пришлите одно фото 📷"

NOT_IMAGE_TEXT = (
    "Нужно фото карточки, не другой файл. Пришлите одно изображение 📷"
)

SCREEN_OK_TEXT = (
    "Фото получили. Проверим карточку и пришлём электронный сертификат в этот чат."
)

PENDING_TEXT = "Фото карточки уже на проверке. Дождитесь ответа в этом чате."

REJECT_TEXT = (
    "К сожалению, фото карточки не подошло.\n\n"
    "Пришлите одно фото карточки с названием подарка ещё раз 👇"
)

CERT_SENT_TEXT = "Ваш электронный сертификат"


def counts_as_subscribed(status: ChatMemberStatus | str) -> bool:
    return status in _SUBSCRIBED


def classify_guest_photo(*, is_album: bool, has_photo: bool, mime: str | None) -> str:
    if is_album:
        return "album"
    if has_photo or (mime or "").startswith("image/"):
        return "photo"
    return "not_image"


def moderation_caption(row: dict) -> str:
    name = escape(row.get("full_name") or "Гость")
    username = (row.get("username") or "").strip()
    telegram_id = row.get("telegram_id")
    vk_id = row.get("vk_id")
    if telegram_id is not None:
        uname = f"@{escape(username)}" if username else "без username"
        who = f"{name} {uname} (id {telegram_id})"
    elif vk_id is not None:
        uname = f" @{escape(username)}" if username else ""
        who = f"{name}{uname} (VK id {vk_id})"
    else:
        who = f"{name} (id —)"
    return (
        f"{who} прислал КАРТОЧКУ ПОДАРКА\n"
        "Акция: электронный сертификат с карточки\n"
        f"Заявка #{int(row['id'])}"
    )


def subscribe_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Подписаться на канал", url=CHANNEL_LINK)
    kb.button(text="Проверить подписку", callback_data=CARD_SUB_CHECK)
    kb.adjust(1)
    return kb.as_markup()


def ready_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Забрать подарок", callback_data=CARD_PHOTO_BUTTON)
    kb.adjust(1)
    return kb.as_markup()


def moderation_kb(submission_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(
        text="ОТКЛОНИТЬ без комментария",
        callback_data=f"cg_mod_no_{int(submission_id)}",
        style="danger",
    )
    kb.button(
        text="ОТКЛОНИТЬ с комментарием",
        callback_data=f"cg_mod_why_{int(submission_id)}",
    )
    kb.adjust(1)
    return kb.as_markup()


def is_card_gift_certificate_reply(message: Message) -> bool:
    """Ответ файлом на ещё открытую карточку акции в чате модерации."""
    replied = message.reply_to_message
    if not replied or not (message.photo or message.document):
        return False
    ids = [replied.message_id]
    if replied.reply_to_message:
        ids.append(replied.reply_to_message.message_id)
    for message_id in ids:
        try:
            row = get_card_gift_by_moderation_message(int(message_id))
        except Exception:
            logger.exception("Card gift moderation lookup failed")
            return False
        if row and row.get("status") == "pending":
            return True
    return False


def is_pending_card_gift_reject_reply(reply_to_message_id: int) -> bool:
    if reply_to_message_id in _PENDING_REJECT:
        return True
    return any(
        item.get("prompt_message_id") == reply_to_message_id
        for item in _PENDING_REJECT.values()
    )


def _pending_reject_lookup(message_id: int):
    data = _PENDING_REJECT.get(message_id)
    if data:
        return message_id, data
    for card_id, item in _PENDING_REJECT.items():
        if item.get("prompt_message_id") == message_id:
            return card_id, item
    return None, None


def _is_moderation(chat_id: int) -> bool:
    return bool(MODERATION_CHAT_ID) and str(chat_id) == str(MODERATION_CHAT_ID)


def _full_name(user) -> str:
    parts = [getattr(user, "first_name", None) or "", getattr(user, "last_name", None) or ""]
    name = " ".join(part for part in parts if part).strip()
    return name or (f"@{user.username}" if getattr(user, "username", None) else "Гость")


async def is_channel_subscribed(bot_instance, telegram_id: int) -> bool:
    """Живая проверка канала. Флаг пропуска подписки розыгрыша сюда не входит."""
    try:
        member = await bot_instance.get_chat_member(f"@{CHANNEL_USERNAME}", telegram_id)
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


async def _set_waiting(state: FSMContext) -> None:
    await state.set_state(CardGiftState.waiting_photo)


async def _mark_card(row: dict, status_block: str) -> None:
    chat_id = row.get("moderation_chat_id")
    message_id = row.get("moderation_message_id")
    if not chat_id or not message_id:
        return
    caption = moderation_caption(row) + status_block
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            reply_markup=None,
            parse_mode="HTML",
        )
    except Exception:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id, reply_markup=None
            )
        except Exception:
            logger.exception("Card gift moderation caption update failed id=%s", row.get("id"))


async def _delete_mod_messages(chat_id: int, *message_ids) -> None:
    for mid in message_ids:
        if not mid:
            continue
        try:
            await bot.delete_message(chat_id, mid)
        except Exception:
            pass


async def _guest_photo_file(message: Message) -> str | None:
    if message.photo:
        return message.photo[-1].file_id
    document = message.document
    if document and (document.mime_type or "").startswith("image/"):
        return document.file_id
    return None


@router.callback_query(F.data == CARD_SUB_CHECK)
async def card_sub_check(call: CallbackQuery) -> None:
    subscribed = await is_channel_subscribed(call.bot, call.from_user.id)
    if subscribed:
        await call.answer()
        await _show(call.message, READY_TEXT, ready_kb(), edit=True)
        return
    await call.answer("Подписка не найдена", show_alert=True)
    await _show(call.message, NOT_SUBSCRIBED_TEXT, subscribe_kb(), edit=True)


@router.callback_query(F.data == CARD_PHOTO_BUTTON)
async def card_photo_button(call: CallbackQuery, state: FSMContext) -> None:
    user = call.from_user
    result = arm_card_gift_awaiting(
        telegram_id=user.id,
        username=user.username or "",
        full_name=_full_name(user),
    )
    if result == "pending":
        await call.answer(PENDING_TEXT, show_alert=True)
        return
    if result == "unavailable":
        await call.answer("Сейчас не получается принять фото. Напишите чуть позже.", show_alert=True)
        return
    await _set_waiting(state)
    await call.message.answer(ASK_PHOTO_TEXT)
    await call.answer()


@router.message(F.chat.type == "private", F.photo | F.document)
async def card_receive_photo(message: Message, state: FSMContext) -> None:
    state_name = await state.get_state() or ""
    if state_name.startswith("RaffleState") or state_name.startswith("CertState"):
        raise SkipHandler
    waiting = state_name == CardGiftState.waiting_photo.state
    try:
        awaiting = bool(get_card_gift_awaiting(message.from_user.id))
        pending = bool(get_card_gift_pending(message.from_user.id))
    except Exception:
        logger.exception("Card gift photo lookup failed")
        if not waiting:
            raise SkipHandler
        await message.answer("Не удалось отправить фото. Пришлите одно фото карточки ещё раз 👇")
        return
    if pending:
        await message.answer(PENDING_TEXT)
        await state.clear()
        return
    if not waiting and not awaiting:
        raise SkipHandler

    kind = classify_guest_photo(
        is_album=bool(message.media_group_id),
        has_photo=bool(message.photo),
        mime=(message.document.mime_type if message.document else None),
    )
    if kind == "album":
        group_id = str(message.media_group_id)
        if group_id not in _ALBUM_WARNED:
            _ALBUM_WARNED.add(group_id)
            if len(_ALBUM_WARNED) > 200:
                _ALBUM_WARNED.clear()
            await message.answer(ALBUM_TEXT)
        return
    if kind != "photo":
        await message.answer(NOT_IMAGE_TEXT)
        return

    file_id = await _guest_photo_file(message)
    if not file_id:
        await message.answer(NOT_IMAGE_TEXT)
        return

    user = message.from_user
    if not waiting:
        arm_card_gift_awaiting(
            telegram_id=user.id,
            username=user.username or "",
            full_name=_full_name(user),
        )
    row = claim_card_gift_photo(
        telegram_id=user.id,
        username=user.username or "",
        full_name=_full_name(user),
        photo_file_id=file_id,
    )
    await state.clear()
    if not row:
        if get_card_gift_pending(user.id):
            await message.answer(PENDING_TEXT)
            return
        await message.answer("Не удалось отправить фото. Нажмите «Забрать подарок» и пришлите его ещё раз.")
        return

    sent, _ = await send_card_gift_photo_to_moderation(row, file_id)
    if sent:
        await message.answer(SCREEN_OK_TEXT)
        return
    release_card_gift_photo(int(row["id"]))
    await _set_waiting(state)
    await message.answer(
        "Не удалось отправить фото на проверку. Пришлите одно фото карточки ещё раз 👇"
    )


@router.message(CardGiftState.waiting_photo, F.chat.type == "private")
async def card_waiting_other(message: Message) -> None:
    if message.text and message.text.startswith("/"):
        raise SkipHandler
    await message.answer(NOT_IMAGE_TEXT)


async def send_card_gift_photo_to_moderation(row: dict, photo) -> tuple[bool, str | None]:
    if not MODERATION_CHAT_ID:
        logger.error("MODERATION_CHAT_ID is not set — card gift photo was not sent")
        return False, None
    try:
        chat_id = int(MODERATION_CHAT_ID)
    except (TypeError, ValueError):
        logger.error("MODERATION_CHAT_ID is invalid")
        return False, None
    try:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=moderation_caption(row),
            reply_markup=moderation_kb(int(row["id"])),
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Failed to send card gift photo to moderation")
        return False, None
    save_card_gift_moderation_message(int(row["id"]), chat_id, sent.message_id)
    row["moderation_chat_id"] = chat_id
    row["moderation_message_id"] = sent.message_id
    tg_file_id = None
    if getattr(sent, "photo", None):
        tg_file_id = sent.photo[-1].file_id
        save_card_gift_photo_file_id(int(row["id"]), tg_file_id)
        row["photo_file_id"] = tg_file_id
    return True, tg_file_id


async def _reject(row: dict, reason: str | None, *, cleanup_ids=()) -> None:
    updated = finish_card_gift_submission(
        int(row["id"]), "rejected", reject_reason=reason or None
    )
    if not updated:
        return
    now = now_msk().strftime("%d.%m.%Y в %H:%M")
    status = f"\n\n❌ Карточка отклонена {now}"
    if reason:
        status += f"\nПричина: {escape(reason)}"
    await _mark_card(updated, status)
    if updated.get("moderation_chat_id"):
        await _delete_mod_messages(int(updated["moderation_chat_id"]), *cleanup_ids)
    _PENDING_REJECT.pop(updated.get("moderation_message_id") or 0, None)
    text = REJECT_TEXT
    if reason:
        text += f"\n\nКомментарий: {escape(reason)}"
    telegram_id = updated.get("telegram_id")
    vk_id = updated.get("vk_id")
    if telegram_id:
        arm_card_gift_awaiting(
            telegram_id=int(telegram_id),
            username=updated.get("username") or "",
            full_name=updated.get("full_name") or "",
        )
        try:
            await bot.send_message(int(telegram_id), text, parse_mode="HTML")
        except Exception:
            logger.exception("Card gift reject notice failed telegram_id=%s", telegram_id)
    elif vk_id:
        from bot.vk.card_gift import notify_rejected

        try:
            await notify_rejected(
                int(vk_id),
                text,
                username=updated.get("username") or "",
                full_name=updated.get("full_name") or "",
            )
        except Exception:
            logger.exception("Card gift reject notice failed vk_id=%s", vk_id)


@router.callback_query(F.data.startswith("cg_mod_why_"))
async def card_mod_why(call: CallbackQuery) -> None:
    if not call.message or not _is_moderation(call.message.chat.id):
        await call.answer("Недоступно", show_alert=True)
        return
    submission_id = int(call.data.removeprefix("cg_mod_why_"))
    row = get_card_gift_submission(submission_id)
    if not row or row.get("status") != "pending":
        await call.answer("Заявка уже закрыта", show_alert=True)
        return
    card_id = call.message.message_id
    old = _PENDING_REJECT.pop(card_id, None)
    if old:
        await _delete_mod_messages(call.message.chat.id, old.get("prompt_message_id"))
    prompt = await call.message.reply(
        "Напишите причину отказа, нажав «ответить» на сообщение с карточкой\n\n"
        f"Заявка #{submission_id}"
    )
    _PENDING_REJECT[card_id] = {
        "submission_id": submission_id,
        "prompt_message_id": prompt.message_id,
    }
    await call.answer()


@router.callback_query(F.data.startswith("cg_mod_no_"))
async def card_mod_no(call: CallbackQuery) -> None:
    if not call.message or not _is_moderation(call.message.chat.id):
        await call.answer("Недоступно", show_alert=True)
        return
    submission_id = int(call.data.removeprefix("cg_mod_no_"))
    row = get_card_gift_submission(submission_id)
    if not row or row.get("status") != "pending":
        await call.answer("Заявка уже закрыта", show_alert=True)
        return
    pending = _PENDING_REJECT.pop(call.message.message_id, None)
    cleanup = ()
    if pending:
        cleanup = (pending.get("prompt_message_id"),)
    await _reject(row, None, cleanup_ids=cleanup)
    await call.answer("Отклонено")


@router.message(F.reply_to_message)
async def card_mod_reply(message: Message) -> None:
    if not _is_moderation(message.chat.id):
        raise SkipHandler
    replied = message.reply_to_message
    card_id, pending = _pending_reject_lookup(replied.message_id)
    if not pending and replied.reply_to_message:
        card_id, pending = _pending_reject_lookup(replied.reply_to_message.message_id)

    file_id = None
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.document:
        file_id = message.document.file_id
    if file_id:
        target_id = card_id or replied.message_id
        row = get_card_gift_by_moderation_message(int(target_id))
        if not row and replied.reply_to_message:
            row = get_card_gift_by_moderation_message(replied.reply_to_message.message_id)
        if not row:
            raise SkipHandler
        if row.get("status") == "sent":
            await _deliver_certificate(message, row, close_submission=False)
            return
        if row.get("status") != "pending":
            if pending and not (message.text or "").strip():
                await message.reply("Нужен текст причины. Ответьте реплаем на карточку.")
            else:
                await message.reply("Эта заявка уже закрыта.")
            return
        await _deliver_certificate(message, row)
        return

    if not pending:
        raise SkipHandler
    reason = (message.text or message.caption or "").strip()
    if not reason:
        await message.reply("Нужен текст причины. Ответьте реплаем на карточку.")
        return
    row = get_card_gift_submission(int(pending["submission_id"]))
    _PENDING_REJECT.pop(card_id, None)
    if not row or row.get("status") != "pending":
        await message.reply("Заявка уже закрыта.")
        return
    await _reject(
        row,
        reason,
        cleanup_ids=(pending.get("prompt_message_id"), message.message_id),
    )


def _certificate_file(message: Message) -> tuple[str, str] | None:
    if message.photo:
        return message.photo[-1].file_id, "photo"
    document = message.document
    if not document:
        return None
    mime = document.mime_type or ""
    kind = "photo" if mime.startswith("image/") else "file"
    return document.file_id, kind


def _certificate_filename(message: Message, kind: str) -> str:
    document = message.document
    if document and document.file_name:
        return str(document.file_name)
    return "certificate.pdf" if kind == "file" else "certificate.jpg"


async def _deliver_certificate(
    message: Message, row: dict, *, close_submission: bool = True
) -> None:
    telegram_id = row.get("telegram_id")
    vk_id = row.get("vk_id")
    if not telegram_id and not vk_id:
        await message.reply("У заявки нет чата клиента, сертификат не отправлен.")
        return
    cert = _certificate_file(message)
    try:
        if telegram_id:
            await bot.send_message(int(telegram_id), CERT_SENT_TEXT)
            await bot.copy_message(
                chat_id=int(telegram_id),
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
        else:
            from bot.vk.card_gift import deliver_certificate

            file_bytes = await _moderation_file_bytes(message)
            kind = cert[1] if cert else "file"
            ok = await deliver_certificate(
                int(vk_id),
                file_bytes,
                caption=CERT_SENT_TEXT,
                kind=kind,
                filename=_certificate_filename(message, kind),
            )
            if not ok:
                raise RuntimeError("vk certificate send failed")
    except Exception:
        logger.exception("Card gift certificate delivery failed id=%s", row.get("id"))
        await message.reply(
            "Не удалось отправить сертификат клиенту. Пришлите его ответом на карточку ещё раз."
        )
        return
    if cert:
        save_card_gift_certificate(int(row["id"]), cert[0], cert[1])
    if not close_submission:
        await message.reply("Отправили сертификат в VK ещё раз.")
        return
    updated = finish_card_gift_submission(int(row["id"]), "sent")
    if not updated:
        await message.reply("Сертификат ушёл клиенту, но заявку не удалось закрыть.")
        return
    prompt = _PENDING_REJECT.pop(updated.get("moderation_message_id") or 0, None)
    now = now_msk().strftime("%d.%m.%Y в %H:%M")
    await _mark_card(updated, f"\n\n✅ Сертификат отправлен {now}")
    if prompt and updated.get("moderation_chat_id"):
        await _delete_mod_messages(
            int(updated["moderation_chat_id"]), prompt.get("prompt_message_id")
        )


async def _moderation_file_bytes(message: Message) -> bytes | None:
    cert = _certificate_file(message)
    if not cert:
        return None
    file_id, _kind = cert
    try:
        tg_file = await bot.get_file(file_id)
        buf = await bot.download_file(tg_file.file_path)
    except Exception:
        logger.exception("Card gift certificate download failed")
        return None
    if hasattr(buf, "getvalue"):
        return buf.getvalue()
    if hasattr(buf, "read"):
        data = buf.read()
        return data if isinstance(data, (bytes, bytearray)) else None
    if isinstance(buf, (bytes, bytearray)):
        return bytes(buf)
    return None
