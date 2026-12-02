"""Разбор стартовой ссылки и номера бумажного сертификата."""

from __future__ import annotations

import re

_CODE_RE = re.compile(r"[A-ZА-ЯЁ0-9]+(?:[/\-][A-ZА-ЯЁ0-9]+)*")
_MANUAL_HOST_RE = re.compile(r"[0-9]{1,6}/[A-ZА-ЯЁ]{2,20}")
_REF_SAFE = re.compile(r"[^A-Za-z0-9:._-]+")


def normalize_certificate_code(raw: str | None) -> str | None:
    """Верхний регистр, без пробелов. Буквы, цифры, дефис и слэш."""
    text = re.sub(r"\s+", "", (raw or "").strip().upper())
    text = text.replace("\\", "/").replace("／", "/")
    text = text.lstrip("№#")
    if not text or len(text) > 40:
        return None
    if not _CODE_RE.fullmatch(text):
        return None
    return text


def is_manual_host_code(code: str | None) -> bool:
    """Номер, который ведущий сам написал на бланке: 201/ЛОТО."""
    return bool(_MANUAL_HOST_RE.fullmatch((code or "").strip().upper()))


def is_preview_code(code: str | None) -> bool:
    return (code or "").upper().startswith("TEST")


def is_electronic_demo_code(code: str | None) -> bool:
    """Демо электронного сертификата: один номер, можно вводить много раз."""
    return (code or "").strip().upper() == "E-001"


def parse_certificate_start(raw: str | None) -> tuple[str, str]:
    """Вернуть (handoff_token, code).

    `msscert_TOKEN` — токен страницы.
    `msscert_num_MSS-000001` — номер уже вписан.
    Пустая пара — ссылка без параметра, нужен ручной ввод.
    """
    value = (raw or "").strip()
    low = value.casefold()
    num_prefix = "msscert_num_"
    token_prefix = "msscert_"
    if low.startswith(num_prefix):
        return "", value[len(num_prefix) :]
    if low.startswith(token_prefix):
        return value[len(token_prefix) :], ""
    if low in {"msscert", "mss_certificate", "certificate"}:
        return "", ""
    return "", ""


def looks_like_certificate_start(raw: str | None) -> bool:
    low = (raw or "").strip().casefold()
    return low.startswith("msscert") or low in {"mss_certificate", "certificate"}


def looks_like_electronic_start(raw: str | None) -> bool:
    """Вход с демо-страницы go…/sertifikat-e, не бумажный сертификат."""
    return (raw or "").strip().casefold() in {"certificate_e", "electronic"}


def telegram_file_id_from_photo_ref(photo_ref: str | None) -> str:
    """Достать Telegram file_id из photo_ref сессии. Иначе пустая строка."""
    raw = (photo_ref or "").strip()
    if raw.startswith("tg_file:"):
        raw = raw.split(":", 1)[1].strip()
    if not raw or len(raw) < 16:
        return ""
    if raw.startswith(("vk_", "http://", "https://", "photo")):
        return ""
    return raw


def safe_ref(value: str, *, limit: int = 160) -> str:
    cleaned = _REF_SAFE.sub("", value or "")
    return cleaned[:limit]
