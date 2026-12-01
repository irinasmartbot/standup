"""Telegram errors that mean the guest will never get a bot message."""
from __future__ import annotations


def telegram_user_unreachable(exc: BaseException) -> bool:
    """True if the user blocked the bot, deleted the chat, or deactivated the account."""
    name = type(exc).__name__
    if name in {"TelegramForbiddenError", "TelegramNotFound"}:
        return True
    text = str(exc).lower()
    return (
        "bot was blocked" in text
        or "user is deactivated" in text
        or "chat not found" in text
        or "forbidden: bot was blocked" in text
    )
