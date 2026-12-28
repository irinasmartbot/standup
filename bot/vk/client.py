import asyncio
import json
import logging
import random
import ssl
from io import BytesIO
from typing import Any, AsyncIterator

import aiohttp

from bot.vk.config import VKSettings

logger = logging.getLogger(__name__)

# VK upload часто отвечает photo="" / "[]" на «кривой» файл или слишком большой JPEG.
_VK_PHOTO_MAX_SIDE = 2560
_VK_PHOTO_MAX_BYTES = 4 * 1024 * 1024


def _prepare_vk_message_jpeg(
    image_bytes: bytes,
    *,
    quality: int = 85,
    max_side: int = _VK_PHOTO_MAX_SIDE,
) -> bytes:
    """Baseline JPEG, RGB — стабильнее для photos.saveMessagesPhoto."""
    from PIL import Image

    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    w, h = img.size
    side = max(320, int(max_side or _VK_PHOTO_MAX_SIDE))
    if max(w, h) > side:
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
    out = BytesIO()
    img.save(out, format="JPEG", quality=int(quality), optimize=True, progressive=False)
    data = out.getvalue()
    # Если всё ещё тяжело — ещё сильнее жмём.
    if len(data) > _VK_PHOTO_MAX_BYTES and quality > 40:
        return _prepare_vk_message_jpeg(
            image_bytes, quality=max(30, quality - 20), max_side=side
        )
    return data


def _upload_photo_ok(uploaded: Any) -> bool:
    if not isinstance(uploaded, dict):
        return False
    photo = uploaded.get("photo")
    if photo is None or photo in {"", "[]", "null", "undefined"}:
        return False
    if uploaded.get("server") is None or not uploaded.get("hash"):
        return False
    return True


class VKAPIError(RuntimeError):
    pass


def _message_id_from_send_response(response: Any) -> int:
    """messages.send: int (старые v) или dict/list (новые v)."""
    if response is None:
        return 0
    if isinstance(response, bool):
        return 0
    if isinstance(response, int):
        return int(response)
    if isinstance(response, str) and response.strip().isdigit():
        return int(response.strip())
    if isinstance(response, list) and response:
        return _message_id_from_send_response(response[0])
    if isinstance(response, dict):
        for key in ("message_id", "conversation_message_id", "id"):
            value = response.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    try:
        return int(response)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning("Unexpected messages.send response type: %r", response)
        return 0


def _connector() -> aiohttp.TCPConnector:
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
        return aiohttp.TCPConnector(ssl=context)
    except Exception:
        return aiohttp.TCPConnector()


class VKClient:
    def __init__(self, settings: VKSettings):
        self.settings = settings
        self.api_url = "https://api.vk.com/method"

    async def api(self, method: str, **params) -> dict[str, Any]:
        payload = {
            "access_token": self.settings.group_token,
            "v": self.settings.api_version,
            **params,
        }
        async with aiohttp.ClientSession(connector=_connector()) as session:
            async with session.post(f"{self.api_url}/{method}", data=payload) as resp:
                data = await resp.json(content_type=None)
        if "error" in data:
            error = data["error"]
            raise VKAPIError(f"{method}: {error.get('error_msg') or error}")
        return data.get("response", {})

    async def get_message_by_id(self, message_id: int) -> dict[str, Any] | None:
        """Полный объект сообщения (в Long Poll часто нет поля ref)."""
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return None
        if mid <= 0:
            return None
        try:
            resp = await self.api("messages.getById", message_ids=str(mid))
        except VKAPIError:
            logger.exception("messages.getById failed id=%s", mid)
            return None
        items = resp.get("items") if isinstance(resp, dict) else None
        if not items:
            return None
        item = items[0]
        return item if isinstance(item, dict) else None

    async def get_message_by_cmid(
        self, peer_id: int, conversation_message_id: int
    ) -> dict[str, Any] | None:
        """Сообщение по conversation_message_id в диалоге peer_id."""
        try:
            cmid = int(conversation_message_id)
            peer = int(peer_id)
        except (TypeError, ValueError):
            return None
        if cmid <= 0 or peer <= 0:
            return None
        params: dict[str, Any] = {
            "peer_id": peer,
            "conversation_message_ids": str(cmid),
        }
        if self.settings.group_id:
            params["group_id"] = self.settings.group_id
        try:
            resp = await self.api("messages.getByConversationMessageId", **params)
        except VKAPIError:
            logger.exception(
                "messages.getByConversationMessageId failed peer_id=%s cmid=%s",
                peer,
                cmid,
            )
            return None
        items = None
        if isinstance(resp, dict):
            items = resp.get("items")
        elif isinstance(resp, list):
            items = resp
        if not items:
            return None
        item = items[0]
        return item if isinstance(item, dict) else None

    @staticmethod
    def message_item_has_photo(item: dict[str, Any] | None) -> bool:
        """True, если в объекте сообщения VK есть вложение photo с id."""
        if not item:
            return False
        for att in item.get("attachments") or []:
            if not isinstance(att, dict) or att.get("type") != "photo":
                continue
            obj = att.get("photo")
            if isinstance(obj, dict) and obj.get("id") is not None and obj.get("owner_id") is not None:
                return True
        return False

    async def require_sent_photo(
        self,
        message_id: int,
        *,
        peer_id: int | None = None,
    ) -> None:
        """Проверяет, что отправленное сообщение реально содержит фото.

        Если сообщение не удаётся прочитать (права API) — только warning.
        Если несколько раз прочитали и photo нет — ошибка, чтобы сработал повтор.
        Не рвём выдачу из‑за одного пустого getById: VK так отвечает, когда
        картинка уже видна гостю.
        """
        if not message_id:
            raise VKAPIError("VK send returned no message_id")
        item: dict[str, Any] | None = None
        # VK getById часто отдаёт сообщение без attachments первые секунды,
        # хотя гость уже видит картинку. Ждём дольше, прежде чем считать сбой.
        seen_empty = 0
        for delay in (0.5, 1.2, 2.0, 3.0):
            await asyncio.sleep(delay)
            item = await self.get_message_by_id(int(message_id))
            if item is None and peer_id:
                item = await self.get_message_by_cmid(int(peer_id), int(message_id))
            if self.message_item_has_photo(item):
                return
            if item is not None:
                seen_empty += 1
        if item is None:
            logger.warning(
                "Could not re-fetch VK message %s to verify photo peer_id=%s",
                message_id,
                peer_id,
            )
            return
        if seen_empty < 2:
            logger.warning(
                "VK message %s photo verify inconclusive peer_id=%s, keep message",
                message_id,
                peer_id,
            )
            return
        if peer_id:
            await self.delete_broken_photo_message(int(peer_id), int(message_id))
        raise VKAPIError(f"VK message {message_id} has no photo attachment")

    async def delete_broken_photo_message(self, peer_id: int, message_id: int) -> None:
        """Убрать текст билета без фото, чтобы повтор не оставил дырявое сообщение."""
        try:
            await self.delete_messages(int(peer_id), [int(message_id)], delete_for_all=True)
            logger.info(
                "Deleted VK ticket message without photo peer_id=%s message_id=%s",
                peer_id,
                message_id,
            )
        except Exception:
            logger.exception(
                "Failed to delete VK ticket message without photo peer_id=%s message_id=%s",
                peer_id,
                message_id,
            )

    @staticmethod
    def _attachment_string_from_message(item: dict[str, Any]) -> str | None:
        """Собрать attachment=photo-123_456_key из объекта сообщения VK."""
        parts: list[str] = []
        for att in item.get("attachments") or []:
            if not isinstance(att, dict):
                continue
            kind = att.get("type")
            if not kind:
                continue
            obj = att.get(kind)
            if not isinstance(obj, dict):
                continue
            owner = obj.get("owner_id")
            oid = obj.get("id")
            if owner is None or oid is None:
                continue
            token = f"{kind}{owner}_{oid}"
            access = obj.get("access_key")
            if access:
                token = f"{token}_{access}"
            parts.append(token)
        return ",".join(parts) if parts else None

    async def edit_keyboard_only(
        self,
        peer_id: int,
        keyboard: str,
        *,
        message_id: int | None = None,
        conversation_message_id: int | None = None,
    ) -> bool:
        """Снять/заменить inline-кнопки, сохранив текст (и вложения).

        VK messages.edit без непустого message падает:
        «message is empty or invalid» — поэтому всегда передаём текст
        (из сообщения или zero-width space) вместе с keyboard.
        """
        if not message_id and not conversation_message_id:
            return False
        item: dict[str, Any] | None = None
        if message_id:
            item = await self.get_message_by_id(int(message_id))
        if item is None and conversation_message_id:
            item = await self.get_message_by_cmid(peer_id, int(conversation_message_id))

        mid = message_id
        cmid = conversation_message_id
        # VK не принимает пустой message при edit — минимум невидимый символ.
        body = "\u200b"
        attachment: str | None = None
        if item:
            raw_text = str(item.get("text") or "").strip()
            body = raw_text or "\u200b"
            attachment = self._attachment_string_from_message(item)
            try:
                if item.get("id"):
                    mid = int(item["id"])
            except (TypeError, ValueError):
                pass
            try:
                if item.get("conversation_message_id"):
                    cmid = int(item["conversation_message_id"])
            except (TypeError, ValueError):
                pass

        # Сначала cmid (клик), потом global message_id.
        if cmid and await self.edit_message(
            peer_id,
            body,
            conversation_message_id=int(cmid),
            keyboard=keyboard,
            attachment=attachment,
        ):
            return True
        if mid and await self.edit_message(
            peer_id,
            body,
            message_id=int(mid),
            keyboard=keyboard,
            attachment=attachment,
        ):
            return True
        return False

    async def send_message(
        self,
        peer_id: int,
        text: str,
        *,
        keyboard: str | None = None,
        attachment: str | None = None,
        format_data: str | None = None,
        dont_parse_links: bool = False,
    ) -> int:
        from bot.vk.formatting import prepare_vk_message

        plain, auto_format = prepare_vk_message(text)
        params: dict[str, Any] = {
            "peer_id": peer_id,
            "random_id": random.randint(1, 2_147_483_647),
            "message": plain,
        }
        if keyboard:
            params["keyboard"] = keyboard
        if attachment:
            params["attachment"] = attachment
        if dont_parse_links:
            params["dont_parse_links"] = 1
        fd = format_data if format_data is not None else auto_format
        if fd:
            params["format_data"] = fd
        try:
            response = await self.api("messages.send", **params)
        except VKAPIError as exc:
            # Старые API / клиенты: повторяем без format_data.
            if fd and "format_data" in str(exc).lower():
                params.pop("format_data", None)
                response = await self.api("messages.send", **params)
            else:
                raise
        return _message_id_from_send_response(response)

    async def edit_message(
        self,
        peer_id: int,
        text: str | None = None,
        *,
        message_id: int | None = None,
        conversation_message_id: int | None = None,
        keyboard: str | None = None,
        attachment: str | None = None,
        format_data: str | None = None,
    ) -> bool:
        """Edit an existing message in place (text / keyboard / attachment).

        Prefer message_id when known; conversation_message_id works after bot restart
        (comes from message_event on the button that was clicked).
        Pass text=None to keep body and only update keyboard/attachment when API allows.
        """
        if not message_id and not conversation_message_id:
            return False
        from bot.vk.formatting import prepare_vk_message

        params: dict[str, Any] = {
            "peer_id": int(peer_id),
        }
        auto_format = None
        if text is not None:
            plain, auto_format = prepare_vk_message(text)
            # VK: «message is empty or invalid» — пустую строку не принимаем.
            params["message"] = plain if (plain or "").strip() else "\u200b"
        if message_id:
            params["message_id"] = int(message_id)
        else:
            params["conversation_message_id"] = int(conversation_message_id)
        if self.settings.group_id:
            params["group_id"] = self.settings.group_id
        if keyboard is not None:
            params["keyboard"] = keyboard
            # Иначе VK иногда игнорирует смену только keyboard / рвёт вложения.
            params["keep_forward_messages"] = 1
            params["keep_snippets"] = 1
        if attachment is not None:
            params["attachment"] = attachment
        fd = format_data if format_data is not None else auto_format
        if fd:
            params["format_data"] = fd
        try:
            response = await self.api("messages.edit", **params)
            return bool(response)
        except VKAPIError as exc:
            if fd and "format_data" in str(exc).lower():
                params.pop("format_data", None)
                try:
                    response = await self.api("messages.edit", **params)
                    return bool(response)
                except VKAPIError:
                    pass
            logger.exception(
                "messages.edit failed peer_id=%s message_id=%s cmid=%s",
                peer_id,
                message_id,
                conversation_message_id,
            )
            return False

    async def send_message_event_answer(
        self,
        event_id: str,
        user_id: int,
        peer_id: int,
        *,
        event_data: dict[str, Any] | None = None,
    ) -> None:
        params: dict[str, Any] = {
            "event_id": event_id,
            "user_id": int(user_id),
            "peer_id": int(peer_id),
        }
        if event_data is not None:
            params["event_data"] = json.dumps(event_data, ensure_ascii=False, separators=(",", ":"))
        await self.api("messages.sendMessageEventAnswer", **params)

    async def ensure_long_poll_events(self) -> None:
        """Включает message_new + message_event + group_join/leave для Bots Long Poll."""
        if not self.settings.group_id:
            return
        try:
            await self.api(
                "groups.setLongPollSettings",
                group_id=self.settings.group_id,
                enabled=1,
                api_version=self.settings.api_version,
                message_new=1,
                message_event=1,
                message_reply=0,
                group_join=1,
                group_leave=1,
            )
        except VKAPIError:
            logger.exception("Failed to set VK long poll event types")

    async def delete_by_cmids(
        self,
        peer_id: int,
        cmids: list[int],
        *,
        delete_for_all: bool = True,
    ) -> None:
        """Delete messages by conversation_message_id (reliable after button click)."""
        ids = [int(cid) for cid in cmids if cid]
        if not ids:
            return
        params: dict[str, Any] = {
            "peer_id": int(peer_id),
            "cmids": ",".join(str(cid) for cid in ids),
            "delete_for_all": 1 if delete_for_all else 0,
        }
        if self.settings.group_id:
            params["group_id"] = self.settings.group_id
        try:
            await self.api("messages.delete", **params)
        except VKAPIError:
            logger.exception("Failed to delete VK cmids %s for peer_id=%s", ids, peer_id)

    async def delete_messages(self, peer_id: int, message_ids: list[int], *, delete_for_all: bool = True) -> None:
        ids = [int(mid) for mid in message_ids if mid]
        if not ids:
            return
        params: dict[str, Any] = {
            "message_ids": ",".join(str(mid) for mid in ids),
            "delete_for_all": 1 if delete_for_all else 0,
        }
        if self.settings.group_id:
            params["group_id"] = self.settings.group_id
        try:
            await self.api("messages.delete", **params)
            return
        except VKAPIError:
            logger.warning(
                "messages.delete by message_ids failed for peer_id=%s ids=%s, trying cmids",
                peer_id,
                ids,
                exc_info=True,
            )
        # Fallback: conversation message ids are more reliable in community dialogs.
        try:
            history = await self.api("messages.getHistory", peer_id=peer_id, count=30)
        except VKAPIError:
            logger.exception("Failed to load VK history for delete peer_id=%s", peer_id)
            return
        wanted = set(ids)
        cmids: list[int] = []
        for item in history.get("items") or []:
            if int(item.get("id") or 0) in wanted:
                cmid = item.get("conversation_message_id")
                if cmid:
                    cmids.append(int(cmid))
        if not cmids:
            return
        await self.delete_by_cmids(peer_id, cmids, delete_for_all=delete_for_all)

    async def collect_recent_nav_message_ids(
        self,
        peer_id: int,
        *,
        also_ids: list[int] | None = None,
        limit: int = 8,
    ) -> list[int]:
        """Find recent bot/nav messages (and optional button-click ids) to clean the chat."""
        try:
            history = await self.api("messages.getHistory", peer_id=peer_id, count=20)
        except VKAPIError:
            logger.exception("Failed to load VK history for peer_id=%s", peer_id)
            return list(also_ids or [])
        also = {int(mid) for mid in (also_ids or []) if mid}
        found: list[int] = []
        for item in history.get("items") or []:
            mid = int(item.get("id") or 0)
            if not mid:
                continue
            is_out = int(item.get("out") or 0) == 1
            has_keyboard = bool(item.get("keyboard"))
            if mid in also or (is_out and has_keyboard):
                if mid not in found:
                    found.append(mid)
            if len(found) >= limit:
                break
        for mid in also:
            if mid not in found:
                found.append(mid)
        return found

    async def upload_message_photo(self, peer_id: int, image_bytes: bytes, *, filename: str = "photo.jpg") -> str:
        """Upload image bytes and return VK attachment id for messages.send."""
        if not image_bytes:
            raise VKAPIError("empty image bytes for VK upload")

        # Всегда прогоняем через Pillow→JPEG: сырой PNG/webp/битый буфер
        # часто даёт photo=undefined на saveMessagesPhoto.
        # Пустой photo="" у VK бывает intermittent — жмём сильнее + паузы + без peer_id.
        last_err = "VK photo upload failed"
        attempts: list[tuple[int, int, bool]] = [
            # quality, max_side, use_peer_id
            (85, 2560, True),
            (70, 1920, True),
            (55, 1600, True),
            (45, 1280, True),
            (35, 1024, True),
            (55, 1280, False),
            (35, 1024, False),
        ]
        for idx, (quality, max_side, use_peer) in enumerate(attempts):
            if idx:
                await asyncio.sleep(0.45 + 0.15 * idx)
            try:
                payload = _prepare_vk_message_jpeg(
                    image_bytes, quality=quality, max_side=max_side
                )
            except Exception as exc:
                # Сырой webp/png под именем .jpg ломает saveMessagesPhoto —
                # не шлём «как есть», пробуем следующий quality/side или падаем.
                last_err = f"VK image normalize failed: {exc}"
                logger.warning("%s peer_id=%s", last_err, peer_id)
                if idx + 1 < len(attempts):
                    continue
                raise VKAPIError(last_err) from exc

            upload_name = f"photo_{idx}_{quality}.jpg"
            if filename and "." in filename:
                stem = filename.rsplit(".", 1)[0]
                upload_name = f"{stem}_{idx}.jpg"

            try:
                if use_peer and peer_id:
                    server = await self.api(
                        "photos.getMessagesUploadServer", peer_id=int(peer_id)
                    )
                else:
                    server = await self.api("photos.getMessagesUploadServer")
                upload_url = server["upload_url"]
                form = aiohttp.FormData()
                form.add_field(
                    "photo",
                    BytesIO(payload),
                    filename=upload_name,
                    content_type="image/jpeg",
                )
                async with aiohttp.ClientSession(connector=_connector()) as session:
                    async with session.post(upload_url, data=form) as resp:
                        uploaded = await resp.json(content_type=None)
            except Exception as exc:
                last_err = f"VK upload HTTP failed: {exc}"
                logger.warning(
                    "%s peer_id=%s q=%s side=%s peer=%s",
                    last_err,
                    peer_id,
                    quality,
                    max_side,
                    use_peer,
                )
                continue

            if not _upload_photo_ok(uploaded):
                last_err = f"VK upload empty photo (size={len(payload)} resp={uploaded!r})"
                logger.warning(
                    "%s peer_id=%s q=%s side=%s peer=%s",
                    last_err,
                    peer_id,
                    quality,
                    max_side,
                    use_peer,
                )
                continue

            saved = await self.api(
                "photos.saveMessagesPhoto",
                photo=uploaded["photo"],
                server=uploaded["server"],
                hash=uploaded["hash"],
            )
            if not saved:
                last_err = "VK did not return saved photo"
                continue
            photo = saved[0]
            attachment = f"photo{photo['owner_id']}_{photo['id']}"
            if photo.get("access_key"):
                attachment = f"{attachment}_{photo['access_key']}"
            return attachment

        raise VKAPIError(last_err)

    async def upload_message_doc(
        self, peer_id: int, file_bytes: bytes, *, filename: str = "file.pdf"
    ) -> str:
        """Upload a document and return VK attachment id for messages.send."""
        if not file_bytes:
            raise VKAPIError("empty document bytes for VK upload")
        name = str(filename or "").strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        name = name.strip() or "certificate.pdf"
        if "." not in name:
            name = f"{name}.pdf"
        server = await self.api(
            "docs.getMessagesUploadServer",
            peer_id=int(peer_id),
            type="doc",
        )
        upload_url = str((server or {}).get("upload_url") or "").strip()
        if not upload_url:
            raise VKAPIError("docs.getMessagesUploadServer returned no upload_url")
        form = aiohttp.FormData()
        form.add_field(
            "file",
            BytesIO(file_bytes),
            filename=name,
            content_type="application/octet-stream",
        )
        timeout = aiohttp.ClientTimeout(total=180)
        async with aiohttp.ClientSession(connector=_connector(), timeout=timeout) as session:
            async with session.post(upload_url, data=form) as resp:
                uploaded = await resp.json(content_type=None)
        file_token = uploaded.get("file") if isinstance(uploaded, dict) else None
        if not file_token:
            raise VKAPIError(f"VK doc upload empty file resp={uploaded!r}")
        saved = await self.api("docs.save", file=file_token, title=name[:255])
        doc = saved
        if isinstance(saved, dict) and isinstance(saved.get("doc"), dict):
            doc = saved["doc"]
        elif isinstance(saved, list) and saved:
            first = saved[0]
            if isinstance(first, dict) and isinstance(first.get("doc"), dict):
                doc = first["doc"]
            else:
                doc = first
        if not isinstance(doc, dict) or doc.get("id") is None or doc.get("owner_id") is None:
            raise VKAPIError(f"VK did not return saved document resp={saved!r}")
        attachment = f"doc{doc['owner_id']}_{doc['id']}"
        if doc.get("access_key"):
            attachment = f"{attachment}_{doc['access_key']}"
        return attachment

    async def get_user_display_name(self, user_id: int) -> str:
        names = await self.get_user_display_names([int(user_id)])
        return names.get(int(user_id), "")

    async def get_user_display_names(self, user_ids: list[int]) -> dict[int, str]:
        """users.get пачкой: {vk_id: «Имя Фамилия»}."""
        ids: list[int] = []
        seen: set[int] = set()
        for raw in user_ids:
            try:
                vid = int(raw)
            except (TypeError, ValueError):
                continue
            if vid <= 0 or vid in seen:
                continue
            seen.add(vid)
            ids.append(vid)
        if not ids:
            return {}
        out: dict[int, str] = {}
        for offset in range(0, len(ids), 200):
            chunk = ids[offset : offset + 200]
            response = await self.api(
                "users.get",
                user_ids=",".join(str(i) for i in chunk),
            )
            rows = response if isinstance(response, list) else [response]
            for user in rows:
                if not isinstance(user, dict):
                    continue
                try:
                    vid = int(user.get("id"))
                except (TypeError, ValueError):
                    continue
                parts = [user.get("first_name") or "", user.get("last_name") or ""]
                name = " ".join(p for p in parts if p).strip()
                if name:
                    out[vid] = name
        return out

    async def is_group_member(self, user_id: int) -> bool:
        """True if user is a member of VK_GROUP_ID (groups.isMember)."""
        if not self.settings.group_id:
            raise VKAPIError("VK_GROUP_ID is not set")
        response = await self.api(
            "groups.isMember",
            group_id=self.settings.group_id,
            user_id=int(user_id),
        )
        if isinstance(response, dict):
            return bool(int(response.get("member") or 0))
        try:
            return bool(int(response))
        except (TypeError, ValueError):
            return bool(response)

    async def get_long_poll_server(self) -> dict[str, Any]:
        if not self.settings.group_id:
            raise VKAPIError("VK_GROUP_ID is not set")
        return await self.api("groups.getLongPollServer", group_id=self.settings.group_id)

    async def long_poll(self) -> AsyncIterator[dict[str, Any]]:
        server = await self.get_long_poll_server()
        ts = server["ts"]
        async with aiohttp.ClientSession(connector=_connector()) as session:
            while True:
                try:
                    async with session.get(
                        server["server"],
                        params={
                            "act": "a_check",
                            "key": server["key"],
                            "ts": ts,
                            "wait": 25,
                        },
                        timeout=35,
                    ) as resp:
                        data = await resp.json(content_type=None)
                    if "failed" in data:
                        logger.warning("VK long poll failed: %s", data)
                        server = await self.get_long_poll_server()
                        ts = server["ts"]
                        continue
                    ts = data.get("ts", ts)
                    for update in data.get("updates", []):
                        yield update
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    logger.debug("VK long poll timeout, reconnecting")
                    continue
                except Exception:
                    logger.exception("VK long poll iteration failed")
                    await asyncio.sleep(3)
