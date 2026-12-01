from bot.utils.telegram_unreachable import telegram_user_unreachable


class TelegramForbiddenError(Exception):
    pass


class TelegramNotFound(Exception):
    pass


def test_blocked_user_is_unreachable():
    assert telegram_user_unreachable(
        TelegramForbiddenError("Forbidden: bot was blocked by the user")
    )


def test_missing_chat_is_unreachable():
    assert telegram_user_unreachable(TelegramNotFound("chat not found"))
    assert telegram_user_unreachable(RuntimeError("Telegram server says - chat not found"))


def test_timeout_is_still_retryable():
    assert not telegram_user_unreachable(TimeoutError("HTTP Client says - ConnectionTimeoutError"))
