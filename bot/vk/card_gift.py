"""VK: электронный сертификат с бумажной карточки, #flow=get_gift.

Как Telegram ?start=get_gift: подписка на сообщество, одно фото карточки
в этот диалог, модерация в Telegram, сертификат обратно в VK.
"""

from __future__ import annotations

import logging
from typing import Any

from bot.db.crud import (
    arm_card_gift_awaiting,
    claim_card_gift_photo,
    ensure_card_gift_tables,
    get_card_gift_awaiting,
    get_card_gift_pending,
    release_card_gift_photo,
    save_card_gift_photo_file_id,
)
from bot.handlers.card_gift import (
    ALBUM_TEXT,
    ASK_PHOTO_TEXT,
    CERT_SENT_TEXT,
    NOT_IMAGE_TEXT,
    PENDING_TEXT,
    READY_TEXT,
    SCREEN_OK_TEXT,
    send_card_gift_photo_to_moderation,
)
from bot.vk import raffle as vk_raffle
from bot.vk.keyboards import VKKeyboardBuilder
from bot.vk.raffle import send_vk_text

logger = logging.getLogger(__name__)

CMD_START = "get_gift"
CMD_SUB = "cg_sub"
CMD_PHOTO = "cg_photo"

GREETING_TEXT = (
    "🎁 <b>Здесь можно забрать электронный сертификат.</b>\n\n"
    "Подпишитесь на сообщество Moscow StandUp Show и нажмите «Проверить подписку». "
    "Если вы уже подписаны, просто нажмите кнопку."
)

NOT_SUBSCRIBED_TEXT = (
    "Пока не вижу подписку на сообщество.\n\n"
    "Подпишитесь на Moscow StandUp Show и нажмите «Проверить подписку» ещё раз. "
    "После этого откроется подарок."
)

_DEFAULT_COMMUNITY = "https://vk.ru/moscowstandupshow"


def _payload(value: str, **extra) -> dict[str, Any]:
    data = {"cmd": value}
    data.update(extra)
    return data


def community_url(community_link: str = "") -> str:
    return (community_link or "").strip() or _DEFAULT_COMMUNITY


def subscribe_keyboard(community_link: str = "") -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Подписаться на сообщество", link=community_url(community_link))
    kb.button("Проверить подписку", _payload(CMD_SUB), color="primary")
    kb.adjust(1)
    return kb.as_json()


def ready_keyboard() -> str:
    kb = VKKeyboardBuilder(inline=True)
    kb.button("Забрать подарок", _payload(CMD_PHOTO), color="positive")
    kb.adjust(1)
    return kb.as_json()


async def is_community_member(client, vk_id: int) -> bool:
    try:
        return await client.is_group_member(int(vk_id))
    except Exception:
        logger.exception("Card gift groups.isMember failed for vk_id=%s", vk_id)
        return False


async def send_start(client, vk_id: int, *, community_link: str = "") -> None:
    ensure_card_gift_tables()
    try:
        from bot.db.cert_store import close_drafts

        close_drafts(vk_id=int(vk_id))
    except Exception:
        logger.exception("Card gift could not close leftover certificate draft vk_id=%s", vk_id)
    subscribed = await is_community_member(client, vk_id)
    if subscribed:
        await client.send_message(int(vk_id), READY_TEXT, keyboard=ready_keyboard())
        return
    await client.send_message(
        int(vk_id),
        GREETING_TEXT,
        keyboard=subscribe_keyboard(community_link),
    )


async def handle_command(
    client,
    peer_id: int,
    vk_id: int,
    cmd: str | None,
    *,
    community_link: str = "",
) -> bool:
    if cmd not in {CMD_START, CMD_SUB, CMD_PHOTO}:
        return False
    ensure_card_gift_tables()
    if cmd == CMD_START:
        await send_start(client, vk_id, community_link=community_link)
        return True
    if cmd == CMD_SUB:
        subscribed = await is_community_member(client, vk_id)
        if subscribed:
            await client.send_message(int(peer_id), READY_TEXT, keyboard=ready_keyboard())
            return True
        await client.send_message(
            int(peer_id),
            NOT_SUBSCRIBED_TEXT,
            keyboard=subscribe_keyboard(community_link),
        )
        return True

    try:
        full_name = await client.get_user_display_name(vk_id) or "Гость"
    except Exception:
        logger.exception("Card gift name lookup failed vk_id=%s", vk_id)
        full_name = "Гость"
    result = arm_card_gift_awaiting(
        vk_id=int(vk_id),
        username="",
        full_name=full_name,
    )
    if result == "pending":
        await client.send_message(int(peer_id), PENDING_TEXT)
        return True
    if result == "unavailable":
        await client.send_message(
            int(peer_id),
            "Сейчас не получается принять фото. Напишите чуть позже.",
        )
        return True
    await client.send_message(int(peer_id), ASK_PHOTO_TEXT)
    return True


async def handle_photo(client, peer_id: int, vk_id: int, message: dict[str, Any]) -> bool:
    ensure_card_gift_tables()
    try:
        awaiting = bool(get_card_gift_awaiting(vk_id=int(vk_id)))
        pending = bool(get_card_gift_pending(vk_id=int(vk_id)))
    except Exception:
        logger.exception("Card gift VK photo lookup failed vk_id=%s", vk_id)
        return False
    images = vk_raffle.count_image_attachments(message)
    if pending and images > 0:
        await client.send_message(int(peer_id), PENDING_TEXT)
        return True
    if not awaiting:
        return False

    url, ref = vk_raffle.extract_photo_from_message(message)
    if ref == "album":
        await client.send_message(int(peer_id), ALBUM_TEXT)
        return True
    if not url:
        await client.send_message(int(peer_id), NOT_IMAGE_TEXT)
        return True

    try:
        image_bytes = await vk_raffle.download_screenshot_bytes(url)
    except Exception:
        logger.exception("Failed to download VK card gift photo vk_id=%s", vk_id)
        await client.send_message(
            int(peer_id),
            "Не удалось скачать фото. Пришлите одно фото карточки ещё раз 👇",
        )
        return True

    try:
        full_name = await client.get_user_display_name(vk_id) or "Гость"
    except Exception:
        logger.exception("Failed to load VK name for card gift vk_id=%s", vk_id)
        full_name = "Гость"

    photo_ref = ref or f"vk_bytes:{vk_id}"
    row = claim_card_gift_photo(
        vk_id=int(vk_id),
        username="",
        full_name=full_name,
        photo_file_id=photo_ref,
    )
    if not row:
        if get_card_gift_pending(vk_id=int(vk_id)):
            await client.send_message(int(peer_id), PENDING_TEXT)
            return True
        await client.send_message(
            int(peer_id),
            "Не удалось отправить фото. Нажмите «Забрать подарок» и пришлите его ещё раз.",
        )
        return True

    from aiogram.types import BufferedInputFile

    photo = BufferedInputFile(image_bytes, filename=f"card_gift_{row['id']}.jpg")
    sent_ok, tg_file_id = await send_card_gift_photo_to_moderation(row, photo)
    if sent_ok:
        if tg_file_id:
            save_card_gift_photo_file_id(int(row["id"]), tg_file_id)
        await client.send_message(int(peer_id), SCREEN_OK_TEXT)
        return True
    release_card_gift_photo(int(row["id"]))
    await client.send_message(
        int(peer_id),
        "Не удалось отправить фото на проверку. Пришлите одно фото карточки ещё раз 👇",
    )
    return True


async def notify_rejected(vk_id: int, text: str, *, username: str, full_name: str) -> None:
    arm_card_gift_awaiting(
        vk_id=int(vk_id),
        username=username or "",
        full_name=full_name or "",
    )
    await send_vk_text(int(vk_id), text)


def _looks_like_pdf(file_bytes: bytes, filename: str = "") -> bool:
    name = (filename or "").strip().casefold()
    return file_bytes.startswith(b"%PDF") or name.endswith(".pdf")


def render_pdf_pages(file_bytes: bytes, *, max_pages: int = 10) -> list[bytes]:
    """Страницы PDF в JPEG: ключ сообщества не умеет грузить документы."""
    import pymupdf

    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    try:
        pages: list[bytes] = []
        for index, page in enumerate(doc):
            if index >= max_pages:
                break
            pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            pages.append(pix.tobytes("jpeg"))
        return pages
    finally:
        doc.close()


async def deliver_certificate(
    vk_id: int,
    file_bytes: bytes | None,
    *,
    caption: str,
    kind: str = "photo",
    filename: str = "",
) -> bool:
    from bot.vk.client import VKClient
    from bot.vk.config import load_vk_settings

    settings = load_vk_settings()
    if not settings.is_configured:
        logger.error("VK settings not configured — cannot send certificate vk_id=%s", vk_id)
        return False
    if not file_bytes:
        logger.error("Card gift certificate has no file bytes vk_id=%s", vk_id)
        return False
    client = VKClient(settings)
    text = caption or CERT_SENT_TEXT
    name = (filename or "").strip() or (
        "certificate.pdf" if kind == "file" else "certificate.jpg"
    )
    try:
        if kind == "photo":
            attachment = await client.upload_message_photo(
                int(vk_id),
                file_bytes,
                filename=name,
            )
            await client.send_message(int(vk_id), text, attachment=attachment)
            return True
        try:
            attachment = await client.upload_message_doc(
                int(vk_id),
                file_bytes,
                filename=name,
            )
            await client.send_message(int(vk_id), text, attachment=attachment)
            return True
        except Exception:
            logger.exception(
                "VK card gift certificate doc upload failed vk_id=%s", vk_id
            )
            if not _looks_like_pdf(file_bytes, name):
                return False
            pages = render_pdf_pages(file_bytes)
            if not pages:
                return False
            attachments: list[str] = []
            for index, page_bytes in enumerate(pages, start=1):
                attachments.append(
                    await client.upload_message_photo(
                        int(vk_id),
                        page_bytes,
                        filename=f"certificate_{index}.jpg",
                    )
                )
            await client.send_message(
                int(vk_id), text, attachment=",".join(attachments)
            )
            return True
    except Exception:
        logger.exception(
            "VK card gift certificate send failed vk_id=%s kind=%s", vk_id, kind
        )
        return False
