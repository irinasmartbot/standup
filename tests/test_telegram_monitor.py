import json
import os
import tempfile
from pathlib import Path

from bot.utils import telegram_monitor as monitor
from bot.utils.telegram_monitor import ALERT_HOLD_SECONDS


def save_state(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def observe(state, direct, relay, now=100):
    return monitor.update_state(state, {"direct": direct, "relay": relay}, now)


def confirm(state, direct, relay, start):
    """Two one-minute checks so the change becomes known."""
    state = observe(state, direct, relay, now=start)
    return observe(state, direct, relay, now=start + 60)


def test_debounce_and_unchanged_state_do_not_spam():
    state = confirm({}, True, True, 0)
    state = observe(state, True, True, now=120)
    assert state["pending"] == []
    state = observe(state, False, True, now=180)
    state = observe(state, True, True, now=240)
    assert state["pending"] == []
    state = confirm(state, False, True, 300)
    assert state["pending"] == []
    for offset in range(0, ALERT_HOLD_SECONDS, 60):
        state = observe(state, False, True, now=360 + offset)
    assert state["pending"] == []
    state = observe(state, False, True, now=360 + ALERT_HOLD_SECONDS)
    assert len(state["pending"]) == 1
    assert "резервный туннель" in state["pending"][0]["text"]


def test_outage_shorter_than_10_minutes_is_silent():
    state = confirm({}, True, True, 0)
    state = confirm(state, False, True, 120)
    assert state["pending"] == []
    state = confirm(state, True, True, 120 + ALERT_HOLD_SECONDS - 60)
    assert state["pending"] == []
    assert state.get("hold") is None


def test_long_outage_then_recovery_sends_both():
    state = confirm({}, True, True, 0)
    state = confirm(state, False, True, 120)
    state = observe(state, False, True, now=120 + 60 + ALERT_HOLD_SECONDS)
    assert len(state["pending"]) == 1
    assert "резервный туннель" in state["pending"][0]["text"]
    state = confirm(state, True, True, 120 + 120 + ALERT_HOLD_SECONDS)
    assert len(state["pending"]) == 2
    assert "восстановлено" in state["pending"][1]["text"]


def test_initial_missing_backup_waits_10_minutes():
    state = observe({}, True, False, now=0)
    assert state["pending"] == []
    state = observe(state, True, False, now=60)
    assert state["pending"] == []
    state = observe(state, True, False, now=60 + ALERT_HOLD_SECONDS - 1)
    assert state["pending"] == []
    state = observe(state, True, False, now=60 + ALERT_HOLD_SECONDS)
    assert len(state["pending"]) == 1
    assert "запасного пути сейчас нет" in state["pending"][0]["text"]


def test_partial_initialization_does_not_lose_first_incident():
    state = observe({}, False, False, now=0)
    state = observe(state, False, True, now=60)
    assert state["pending"] == []
    state = observe(state, False, True, now=120)
    assert state["pending"] == []
    state = observe(state, False, True, now=120 + ALERT_HOLD_SECONDS)
    assert len(state["pending"]) == 1


def test_outage_and_recovery_survive_restart_and_deliver_in_order():
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "state.json"
        _outage_and_recovery_survive_restart(path)


def _outage_and_recovery_survive_restart(path: Path):
    state = confirm({}, False, False, 100)
    state = observe(state, False, False, now=100 + 60 + ALERT_HOLD_SECONDS)
    save_state(path, state)
    assert monitor.deliver_pending(state, lambda text: False, lambda value: save_state(path, value)) == 0
    state = json.loads(path.read_text(encoding="utf-8"))  # new process after restart
    state = confirm(state, True, True, 100 + 120 + ALERT_HOLD_SECONDS)
    save_state(path, state)
    messages = []

    def send(text):
        messages.append(text)
        return True

    assert monitor.deliver_pending(state, send, lambda value: save_state(path, value)) == 2
    assert "Оба соединения с Telegram недоступны" in messages[0]
    assert "восстановлено" in messages[1]
    assert json.loads(path.read_text(encoding="utf-8"))["pending"] == []
    assert monitor.deliver_pending(state, send, lambda value: None) == 0


def test_unsuccessful_telegram_response_is_not_delivery():
    original = monitor.telegram_api_post_form
    try:
        for response in ((200, b'{"ok":false}'), (403, b'{"ok":false}'), (200, b'not json')):
            monitor.telegram_api_post_form = lambda *args, response=response, **kwargs: response
            assert not monitor.send_alert("test", 1, "test")
    finally:
        monitor.telegram_api_post_form = original


def test_probe_each_route_independently():
    calls = []

    def post(*args, relay, **kwargs):
        calls.append(relay)
        if relay is not None:
            raise OSError()
        return 200, b'{"ok":true}'

    import os

    original_host = os.environ.get("TELEGRAM_RELAY_HOST")
    original_post = monitor._https_post_form
    os.environ["TELEGRAM_RELAY_HOST"] = "127.0.0.1"
    monitor._https_post_form = post
    try:
        assert monitor.probe_routes("test") == {"direct": True, "relay": False}
        assert len(calls) == 2 and calls[0] is None
    finally:
        monitor._https_post_form = original_post
        if original_host is None:
            os.environ.pop("TELEGRAM_RELAY_HOST", None)
        else:
            os.environ["TELEGRAM_RELAY_HOST"] = original_host
