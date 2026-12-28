"""Offline checks for bot logic (no Telegram token required)."""
import asyncio
import csv
import sqlite3
import tempfile
from datetime import datetime
from io import StringIO

import aiohttp

CSV_URL = (
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vQTZS9GmN4Gkffl6xrUt7W_dDIksHB7z4xAjFDVeR-x4rgWeGJLJPGVfMfY5eQESZcXfBH-ZbrUeMXh/"
    "pub?gid=907191184&single=true&output=csv"
)


async def load_events():
    async with aiohttp.ClientSession() as session:
        async with session.get(CSV_URL) as resp:
            text = await resp.text(encoding="utf-8-sig")
    reader = csv.reader(StringIO(text))
    rows = list(reader)
    events = []
    for row in rows[1:]:
        if len(row) < 17:
            continue
        if row[16].strip() != "Актуально":
            continue
        try:
            date = datetime.strptime(row[1].strip(), "%d.%m.%Y")
        except ValueError:
            continue
        if date.date() < datetime.now().date():
            continue
        try:
            extra = int(row[9].strip()) if row[9].strip() else 0
        except ValueError:
            extra = 0
        max_seats = 60 + abs(extra)
        events.append(
            {
                "date": row[1].strip(),
                "weekday": row[2].strip(),
                "time": row[3].strip(),
                "address": row[4].strip(),
                "description": row[5].strip(),
                "image": row[6].strip(),
                "location": row[10].strip(),
                "max_seats": max_seats,
            }
        )
    return events


def test_callback_parsing():
    samples = [
        ("book_event_04.07.2026_19:30", ("04.07.2026", "19:30")),
        ("event_11.07.2026_19:30", ("11.07.2026", "19:30")),
    ]
    for raw, expected in samples:
        prefix = "book_event_" if raw.startswith("book_event_") else "event_"
        date_part, time_part = raw.replace(prefix, "", 1).split("_", 1)
        assert date_part == expected[0], f"{raw}: date {date_part} != {expected[0]}"
        assert time_part == expected[1], f"{raw}: time {time_part} != {expected[1]}"
    print("callback parsing: OK")


def test_mailing_booking_button_fields():
    from bot.db.mailing import (
        MAIL_FLOW_BOOKING_RESIDENT,
        MAIL_FLOW_ELKA_REHEARSAL,
        MAIL_FLOW_RAFFLE,
        MAIL_FLOW_RESIDENTS_DATES,
        followup_is_booking_flow,
        followup_is_elka_rehearsal_flow,
        followup_is_raffle_flow,
        followup_is_residents_booking_flow,
        followup_is_residents_dates_flow,
        mailing_residents_flow_marker,
        parse_mailing_residents_event_id,
        resolve_mailing_button_fields,
    )

    url, follow, until = resolve_mailing_button_fields(
        starts_booking=True,
        button_url="https://example.com",
        followup_html="hello",
        followup_until="",
    )
    assert url == ""
    assert follow == MAIL_FLOW_BOOKING_RESIDENT
    assert followup_is_booking_flow(follow)
    assert until == "2026-09-15"

    url2, follow2, until2 = resolve_mailing_button_fields(
        starts_booking=False,
        button_url="https://example.com",
        followup_html="hello",
        followup_until="2026-10-01",
    )
    assert url2 == "https://example.com"
    assert follow2 == "hello"
    assert until2 == "2026-10-01"

    url3, follow3, until3 = resolve_mailing_button_fields(
        starts_booking=False,
        button_url="https://example.com",
        followup_html="hello",
        followup_until="2026-10-07",
        residents_event_id="42",
    )
    assert url3 == ""
    assert follow3 == mailing_residents_flow_marker("42")
    assert parse_mailing_residents_event_id(follow3) == "42"
    assert followup_is_residents_booking_flow(follow3)
    assert not followup_is_booking_flow(follow3)
    assert until3 == "2026-10-07"
    assert parse_mailing_residents_event_id("__flow:booking_resident__") is None
    assert parse_mailing_residents_event_id("__flow:residents:__") is None
    assert parse_mailing_residents_event_id("hello") is None

    url4, follow4, until4 = resolve_mailing_button_fields(
        starts_booking=False,
        button_url="https://example.com",
        followup_html="hello",
        followup_until="2026-10-28",
        residents_dates=True,
    )
    assert url4 == ""
    assert follow4 == MAIL_FLOW_RESIDENTS_DATES
    assert followup_is_residents_dates_flow(follow4)
    assert not followup_is_residents_booking_flow(follow4)
    assert until4 is None
    assert parse_mailing_residents_event_id(MAIL_FLOW_RESIDENTS_DATES) is None

    url5, follow5, until5 = resolve_mailing_button_fields(
        starts_booking=False,
        button_url="https://vk.ru/app54704296#flow=raffle",
        followup_html="hello",
        followup_until="2026-10-30",
        starts_raffle=True,
    )
    assert url5 == ""
    assert follow5 == MAIL_FLOW_RAFFLE
    assert followup_is_raffle_flow(follow5)
    assert until5 is None

    url6, follow6, until6 = resolve_mailing_button_fields(
        starts_booking=False,
        button_url="https://example.com",
        followup_html="hello",
        followup_until="",
        starts_elka_rehearsal=True,
    )
    assert url6 == ""
    assert follow6 == MAIL_FLOW_ELKA_REHEARSAL
    assert followup_is_elka_rehearsal_flow(follow6)
    assert until6 == "2026-12-07"
    print("mailing booking button fields: OK")


def test_mailing_schedule_and_templates():
    from datetime import timedelta

    from bot.db.mailing import (
        MAILING_TEMPLATE_KEYS,
        format_admin_datetime,
        is_campaign_scheduled,
        parse_admin_datetime,
        to_datetime_local_value,
    )
    from bot.utils.ticket import now_msk

    dt = parse_admin_datetime("2026-09-20T19:30")
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.hour == 19 and dt.minute == 30
    assert format_admin_datetime(dt) == "20.09.2026 19:30"
    assert to_datetime_local_value(dt) == "2026-09-20T19:30"

    future = now_msk() + timedelta(hours=2)
    past = now_msk() - timedelta(hours=2)
    assert is_campaign_scheduled({"status": "queued", "scheduled_at": future})
    assert not is_campaign_scheduled({"status": "queued", "scheduled_at": past})
    assert not is_campaign_scheduled({"status": "running", "scheduled_at": future})
    assert not is_campaign_scheduled({"status": "queued", "scheduled_at": None})
    assert MAILING_TEMPLATE_KEYS == ("best_tg", "best_vk", "hitloto_tg", "hitloto_vk")
    from bot.db.mailing import MAILING_TEMPLATE_SPECS

    by_key = {item["key"]: item for item in MAILING_TEMPLATE_SPECS}
    assert "хочу билет" in by_key["best_vk"]["body_html"]
    assert by_key["best_vk"]["button_text"] == "Хочу билет"
    assert "{адрес}" in by_key["best_vk"]["followup_html"]
    assert "{начало_vk}" in by_key["best_vk"]["followup_html"]
    assert "{напишите_vk}" in by_key["best_vk"]["followup_html"]
    assert "успеваете" not in by_key["best_vk"]["followup_html"]
    assert "{время}" in by_key["best_vk"]["body_html"]
    assert "{когда}" not in by_key["best_vk"]["body_html"]
    assert "{когда}" not in by_key["best_vk"]["followup_html"]
    assert "Шоу в {время}" in by_key["best_vk"]["body_html"]
    assert "{концерт}" in by_key["best_tg"]["body_html"]
    assert "{концерт_дата}" not in by_key["best_tg"]["body_html"]
    assert "{концерт_дата}" in by_key["best_vk"]["body_html"]
    assert by_key["best_tg"]["uses_show"] is True
    assert "@ccoverr" in by_key["best_tg"]["body_html"]
    assert not by_key["best_tg"]["followup_html"]
    assert "01 августа" in by_key["hitloto_vk"]["body_html"]
    assert "20:30" in by_key["hitloto_vk"]["followup_html"]
    assert "@ccoverr" in by_key["hitloto_tg"]["body_html"]
    assert not by_key["hitloto_tg"]["followup_html"]
    from pathlib import Path

    mailing_src = Path("bot/db/mailing.py").read_text(encoding="utf-8")
    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert "def set_campaign_title" in mailing_src
    assert 'action="/admin/mailing/title"' in tab_src
    assert "mailing-rename-edit" in tab_src
    assert "mailing-rename-editbox" in tab_src
    assert ".mailing-rename-editbox { display:none !important; }" in tab_src
    assert "form.mailing-rename.is-editing .mailing-rename-editbox" in tab_src
    assert 'app.router.add_post("/admin/mailing/title"' in app_src
    print("mailing schedule and templates: OK")


def test_mailing_skip_users():
    from bot.db.mailing import (
        MAIL_SKIP_USER_IDS,
        MAIL_SKIP_USERNAMES,
        _audience_sql,
        normalize_filters,
    )

    names = {n.lower() for n in MAIL_SKIP_USERNAMES}
    assert "nastya_stand_up" not in names
    assert "ccoverr" in names
    assert "jannajazz" in names
    assert "povarrrehka" in names
    assert "becccka" in names
    assert "aleskoz" in names
    assert "satanumrev" in names
    for uid in (15119, 17400, 20471, 61977, 68329, 39818, 66925, 68491):
        assert uid in MAIL_SKIP_USER_IDS
    from bot.db.mailing import MAIL_SKIP_VK_IDS

    for vk_id in (634138999, 153096962, 4239038):
        assert vk_id in MAIL_SKIP_VK_IDS
    sql, params = _audience_sql("telegram", normalize_filters({}))
    assert "skip_user_ids" in params
    assert "skip_vk_ids" in params
    assert "NOT (u.id = ANY(%(skip_user_ids)s))" in sql
    assert "u.vk_id = ANY(%(skip_vk_ids)s)" in sql
    assert set(MAIL_SKIP_USER_IDS) <= set(params["skip_user_ids"])
    assert set(MAIL_SKIP_VK_IDS) <= set(params["skip_vk_ids"])
    from bot.db.mailing import apply_owner_mail_skip, fetch_pending_recipients
    from inspect import getsource

    skip_src = getsource(apply_owner_mail_skip)
    fetch_src = getsource(fetch_pending_recipients)
    assert "owner skip" in skip_src
    assert "skip_user_ids" in skip_src
    assert "apply_owner_mail_skip" in fetch_src
    print("mailing skip users: OK")


def test_mailing_exclude_queued():
    from bot.db.mailing import _audience_sql, normalize_filters

    off = normalize_filters({})
    assert off["exclude_queued"] is False
    on = normalize_filters({"exclude_queued": "1"})
    assert on["exclude_queued"] is True
    sql_off, _ = _audience_sql("telegram", off)
    sql_on, _ = _audience_sql("telegram", on)
    assert "mc.status IN ('queued', 'running', 'paused')" not in sql_off
    assert "mc.status IN ('queued', 'running', 'paused')" in sql_on
    from pathlib import Path

    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert 'name="exclude_queued"' in tab_src
    assert '"exclude_queued"' in app_src
    print("mailing exclude queued: OK")


def test_mailing_exclude_elka_rehearsal():
    from bot.db.mailing import _audience_sql, normalize_filters
    from bot.utils.elka_rehearsal import ELKA_REHEARSAL_DATE_ISO

    off = normalize_filters({})
    assert off["exclude_elka_rehearsal"] is False
    on = normalize_filters({"exclude_elka_rehearsal": "1"})
    assert on["exclude_elka_rehearsal"] is True
    sql_off, params_off = _audience_sql("telegram", off)
    sql_on, params_on = _audience_sql("telegram", on)
    assert "elka_date" not in params_off
    assert "%(elka_date)s" not in sql_off
    assert params_on["elka_date"] == ELKA_REHEARSAL_DATE_ISO
    assert params_on["elka_format"] == "elka"
    assert params_on["elka_time"] == "19:00"
    assert "%(elka_date)s" in sql_on
    assert "b.status IN ('booked', 'confirmed')" in sql_on
    from pathlib import Path

    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert 'name="exclude_elka_rehearsal"' in tab_src
    assert '"exclude_elka_rehearsal"' in app_src
    print("mailing exclude elka rehearsal: OK")


def test_mailing_filter_event_ids():
    from bot.db.mailing import _audience_sql, normalize_filters

    empty = normalize_filters({})
    assert empty["event_ids"] == []
    picked = normalize_filters({"event_ids": ["16038", "nope", 16038]})
    assert picked["event_ids"] == [16038]
    assert picked["booking_statuses"] == ["booked", "confirmed"]
    with_status = normalize_filters(
        {"event_ids": [16038], "booking_statuses": ["booked"]}
    )
    assert with_status["booking_statuses"] == ["booked"]
    cancelled = normalize_filters(
        {
            "event_ids": [16038],
            "booking_statuses": ["cancelled"],
            "date_from": "2026-12-07",
        }
    )
    assert cancelled["booking_statuses"] == ["cancelled"]
    assert cancelled["event_ids"] == [16038]
    assert cancelled["date_from"] == "2026-12-07"
    sql_cancel, params_cancel = _audience_sql("telegram", cancelled)
    assert "b.event_id = ANY(%(event_ids)s)" in sql_cancel
    assert "b.status = ANY(%(booking_statuses)s)" in sql_cancel
    assert params_cancel["booking_statuses"] == ["cancelled"]
    assert params_cancel["event_ids"] == [16038]
    assert "e.event_date" in sql_cancel
    mixed = normalize_filters(
        {
            "event_ids": [16038],
            "booking_statuses": ["active", "cancelled"],
        }
    )
    assert mixed["booking_statuses"] == ["booked", "confirmed", "cancelled"]
    sql_off, params_off = _audience_sql("telegram", empty)
    sql_on, params_on = _audience_sql("telegram", picked)
    assert "event_ids" not in params_off
    assert "%(event_ids)s" not in sql_off
    assert params_on["event_ids"] == [16038]
    assert "b.event_id = ANY(%(event_ids)s)" in sql_on
    from pathlib import Path

    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    mailing_src = Path("bot/db/mailing.py").read_text(encoding="utf-8")
    assert 'name="event_ids"' in tab_src
    assert "list_mailing_filter_events" in mailing_src
    assert '"event_ids"' in app_src
    fn_src = mailing_src.split("def list_mailing_filter_events", 1)[1].split(
        "def mailing_residents_event_date_iso", 1
    )[0]
    assert '("active", upcoming)' in fn_src
    assert '("past", past)' in fn_src
    assert "is_elka_rehearsal_slot" not in fn_src
    assert "ELKA_REHEARSAL_DATE_ISO" not in fn_src
    assert 'id="mail-event-search"' in tab_src
    print("mailing filter event ids: OK")


def test_mailing_edit_scheduled_content():
    from datetime import timedelta
    from pathlib import Path

    from bot.db.mailing import campaign_content_editable
    from bot.utils.ticket import now_msk

    future = now_msk() + timedelta(hours=2)
    past = now_msk() - timedelta(hours=2)
    assert campaign_content_editable({"status": "queued", "scheduled_at": future})
    assert campaign_content_editable({"status": "paused"})
    assert campaign_content_editable({"status": "paused", "scheduled_at": past})
    assert not campaign_content_editable({"status": "queued", "scheduled_at": past})
    assert not campaign_content_editable({"status": "queued", "scheduled_at": None})
    assert not campaign_content_editable({"status": "running", "scheduled_at": future})
    assert not campaign_content_editable({"status": "done"})
    assert not campaign_content_editable(None)

    mailing_src = Path("bot/db/mailing.py").read_text(encoding="utf-8")
    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    worker_src = Path("bot/admin/mailing_worker.py").read_text(encoding="utf-8")
    assert "def set_campaign_content" in mailing_src
    assert "def campaign_content_editable" in mailing_src
    assert "scheduled_at > NOW()" in mailing_src
    assert 'action="/admin/mailing/content"' in tab_src
    assert "mailing-content-edit" in tab_src
    assert "Сохранить письмо" in tab_src
    assert 'id="mail-edit-test-send-btn"' in tab_src
    assert "Отправить тест" in tab_src
    assert "mail-edit-test-q" in tab_src
    assert "source_cid" in app_src
    assert "clear_photos" in app_src
    assert 'app.router.add_post("/admin/mailing/content"' in app_src
    assert "async def mailing_content_page" in app_src
    assert "def drop_campaign_media_cache" in worker_src
    assert "drop_campaign_media_cache" in app_src
    print("mailing edit scheduled content: OK")


def test_mailing_real_remaining_time():
    from datetime import timedelta

    from bot.db.mailing import (
        campaign_run_sec,
        estimate_duration_sec,
        estimate_remaining_sec,
        format_duration,
    )
    from bot.utils.ticket import now_msk

    now = now_msk()
    started = now - timedelta(seconds=120)
    running = {
        "status": "running",
        "started_at": started,
        "sent_count": 80,
        "failed_count": 0,
        "skipped_count": 0,
        "total_count": 160,
        "interval_sec": 0.1,
    }
    assert campaign_run_sec(running, now=now) == 120
    remain = estimate_remaining_sec(running, now=now)
    assert 119 <= remain <= 121
    interval_only = estimate_duration_sec(80, 0.1)
    assert interval_only < 10
    assert remain > interval_only * 10

    done = {
        "status": "done",
        "started_at": started,
        "finished_at": now,
        "sent_count": 80,
        "failed_count": 0,
        "total_count": 80,
        "interval_sec": 0.1,
    }
    assert campaign_run_sec(done, now=now) == 120
    assert estimate_remaining_sec(done, now=now) == 0
    assert format_duration(120) == "2 мин"
    paused = dict(running)
    paused["status"] = "paused"
    assert campaign_run_sec(paused, now=now) is None
    assert estimate_remaining_sec(paused, now=now) == 0
    print("mailing real remaining time: OK")


def test_mailing_best_show_fill():
    from datetime import date

    from bot.db.mailing import (
        MAILING_TEMPLATE_SPECS,
        apply_mailing_show_fields,
        ensure_best_placeholders,
        ensure_best_vk_once,
        mailing_place_phrase,
        mailing_show_fields,
    )

    assert mailing_place_phrase("Escobar", "") == "Эскобаре на м.Площадь Ильича"
    assert mailing_place_phrase("Temple Bar", "") == "Temple Bar на м.Курская"

    today = date(2026, 9, 17)
    thursday = mailing_show_fields(
        {
            "date_iso": "2026-09-17",
            "date_display": "17.09.2026",
            "time": "20:00",
            "location": "Escobar",
            "address": "ESCOBAR, м. Площадь Ильича, ул. Сергия Радонежского, 15-17с17",
        },
        today=today,
    )
    assert thursday["{когда}"] == "сегодня"
    assert thursday["{концерт}"] == "СЕГОДНЯШНИЙ концерт"
    assert thursday["{концерт_дата}"] == "СЕГОДНЯШНИЙ концерт"
    assert thursday["{начало_vk}"] == "начало в 20:00, успеваете?"
    assert thursday["{напишите_vk}"] == "Если да, напишите"
    assert "Эскобаре" in thursday["{площадка}"]
    assert "Сергия Радонежского" in thursday["{адрес}"]

    sunday = mailing_show_fields(
        {
            "date_iso": "2026-09-20",
            "date_display": "20.09.2026",
            "time": "19:00",
            "location": "Temple Bar",
            "address": "Temple Bar, м. Курская, Нижний Сусальный переулок, дом 5, стр. 4а",
        },
        today=today,
    )
    assert sunday["{когда}"] == "20 сентября"
    assert sunday["{концерт}"] == "концерт"
    assert sunday["{концерт_дата}"] == "концерт 20 сентября"
    assert sunday["{время}"] == "19:00"
    assert sunday["{начало_vk}"] == "начало в 19:00, 20 сентября"
    assert sunday["{напишите_vk}"] == "Напишите"
    assert "успеваете" not in sunday["{начало_vk}"]
    assert "Temple Bar" in sunday["{площадка}"]

    old = (
        "билетов на СЕГОДНЯШНИЙ концерт первым\n"
        "<b>Шоу сегодня в 20:00 в Эскобаре на м.Площадь Ильича ☝️</b>\n"
        "начало сегодня в 20:00, успеваете?\n"
        "📍 Адрес ESCOBAR, м. Площадь Ильича, ул. Сергия Радонежского, 15-17с17"
    )
    marked = ensure_best_placeholders(old)
    assert "{концерт}" in marked
    assert "{время}" in marked
    assert "{адрес}" in marked
    filled = apply_mailing_show_fields(marked, sunday)
    assert "на концерт первым" in filled
    assert "Шоу 20 сентября" in filled
    assert "на концерт 20 сентября" not in filled
    assert "19:00" in filled
    assert "Temple Bar" in filled
    assert "Сусальный" in filled
    assert "20:00" not in filled

    vk = {item["key"]: item for item in MAILING_TEMPLATE_SPECS}["best_vk"]
    vk_body = apply_mailing_show_fields(ensure_best_vk_once(vk["body_html"]), sunday)
    vk_follow = apply_mailing_show_fields(ensure_best_vk_once(vk["followup_html"]), sunday)
    assert vk_body.count("20 сентября") == 1
    assert "на концерт 20 сентября" in vk_body
    assert "начало в 19:00, 20 сентября" in vk_follow
    assert "успеваете" not in vk_follow
    assert "Если да" not in vk_follow
    assert vk_follow.startswith("Здравствуйте, начало в 19:00, 20 сентября")
    assert "Напишите Ваш номер" in vk_follow
    assert "Шоу в 19:00" in vk_body

    vk_follow_today = apply_mailing_show_fields(ensure_best_vk_once(vk["followup_html"]), thursday)
    assert "успеваете" in vk_follow_today
    assert "Если да, напишите" in vk_follow_today
    assert "17 сентября" not in vk_follow_today

    tg = {item["key"]: item for item in MAILING_TEMPLATE_SPECS}["best_tg"]
    tg_body = apply_mailing_show_fields(tg["body_html"], sunday)
    assert "на концерт 20 сентября" not in tg_body
    assert "на концерт первым" in tg_body
    assert "Шоу 20 сентября в 19:00" in tg_body
    print("mailing BEST show fill: OK")


def test_mailing_vk_denied_and_defaults():
    from pathlib import Path

    from bot.db.mailing import (
        MAIL_FOLLOWUP_DEDUPE_SEC,
        MAILING_TEST_USER_IDS,
        mailing_error_is_vk_denied,
    )

    assert mailing_error_is_vk_denied(
        "messages.send: Can't send messages for users without permission"
    )
    assert mailing_error_is_vk_denied("VKAPIError 901")
    assert not mailing_error_is_vk_denied("messages.send: Contact not found")
    assert not mailing_error_is_vk_denied("")
    assert not mailing_error_is_vk_denied(None)
    assert MAILING_TEST_USER_IDS["telegram"] == 243
    assert MAILING_TEST_USER_IDS["vkontakte"] == 20622
    assert MAIL_FOLLOWUP_DEDUPE_SEC == 900.0
    from bot.db.mailing import mailing_worker_channels

    assert mailing_worker_channels("telegram") == ("telegram", "both")
    assert mailing_worker_channels("vkontakte") == ("vkontakte", "both")
    worker_src = Path("bot/admin/mailing_worker.py").read_text(encoding="utf-8")
    assert 'mailing_worker_loop("telegram")' in worker_src
    assert 'mailing_worker_loop("vkontakte")' in worker_src
    loop_fn = worker_src[
        worker_src.find("async def mailing_worker_loop") : worker_src.find(
            "def start_mailing_worker"
        )
    ]
    assert "ensure_mailing_tables()" not in loop_fn
    mailing_src = Path("bot/db/mailing.py").read_text(encoding="utf-8")
    assert "_ENSURE_LOCK" in mailing_src
    assert "_ENSURED = True" in mailing_src
    from bot.admin.mailing_worker import _vk_photo_send_failed

    assert _vk_photo_send_failed(RuntimeError("invalid photo attachment"))
    assert not _vk_photo_send_failed(RuntimeError("timeout"))
    print("mailing vk denied and defaults: OK")


def test_mailing_send_timeout_does_not_hang():
    import asyncio

    from bot.admin import mailing_worker as mw

    async def _hang(*_args, **_kwargs):
        await asyncio.sleep(30)

    async def _run():
        original = mw.send_one
        old_timeout = mw.MAILING_SEND_TIMEOUT_SEC
        mw.send_one = _hang
        mw.MAILING_SEND_TIMEOUT_SEC = 0.05
        try:
            try:
                await mw._send_with_flood_retry({"id": 1}, {"id": 2, "channel": "telegram"})
            except RuntimeError as exc:
                assert "timeout" in str(exc).lower()
            else:
                raise AssertionError("expected send timeout")
        finally:
            mw.send_one = original
            mw.MAILING_SEND_TIMEOUT_SEC = old_timeout

    asyncio.run(_run())
    print("mailing send timeout: OK")


def test_mailing_photo_paths():
    from pathlib import Path

    from bot.db.mailing import MAILING_PHOTO_MAX, campaign_photo_paths

    assert MAILING_PHOTO_MAX == 3
    assert campaign_photo_paths(None) == []
    assert campaign_photo_paths({}) == []
    assert campaign_photo_paths({"photo_path": "a.jpg"}) == ["a.jpg"]
    assert campaign_photo_paths({"photo_paths": [], "photo_path": "old.jpg"}) == ["old.jpg"]
    assert campaign_photo_paths({"photo_paths": ["a.jpg", "b.jpg", "c.jpg"]}) == [
        "a.jpg",
        "b.jpg",
        "c.jpg",
    ]
    assert campaign_photo_paths({"photo_paths": ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]}) == [
        "a.jpg",
        "b.jpg",
        "c.jpg",
    ]
    assert campaign_photo_paths({"photo_paths": ["a.jpg", "a.jpg", "b.jpg"]}) == [
        "a.jpg",
        "b.jpg",
    ]
    assert campaign_photo_paths({"photo_paths": '["x.jpg","y.jpg"]'}) == ["x.jpg", "y.jpg"]
    worker_src = Path("bot/admin/mailing_worker.py").read_text(encoding="utf-8")
    assert "send_media_group" in worker_src
    assert 'return ",".join(parts)' in worker_src
    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    assert 'name="photo2"' in tab_src
    assert 'name="photo3"' in tab_src
    mailing_src = Path("bot/db/mailing.py").read_text(encoding="utf-8")
    assert "photo_paths JSONB" in mailing_src
    assert "def set_campaign_photos" in mailing_src
    print("mailing photo paths: OK")


def test_mailing_followup_expires_after_show_start():
    from datetime import date, datetime, time

    from bot.db.mailing import (
        MAIL_FLOW_ELKA_REHEARSAL,
        MAIL_FLOW_RAFFLE,
        MAIL_FLOW_RESIDENTS_DATES,
        campaign_followup_expired,
        parse_mailing_show_clock,
    )
    from bot.utils.ticket import MSK

    assert parse_mailing_show_clock("Здравствуйте, начало в 20:00, успеваете?") == time(20, 0)
    assert parse_mailing_show_clock("<b>Шоу в 20:00 в Эскобаре на м.Площадь Ильича") == time(20, 0)
    assert parse_mailing_show_clock("начало сегодня в 20:30, успеваете?") == time(20, 30)
    assert parse_mailing_show_clock("СЕГОДНЯ, <b>01 августа в 20:30</b> пройдёт") == time(20, 30)
    assert parse_mailing_show_clock("без времени") is None

    campaign = {
        "followup_until": date(2026, 10, 5),
        "followup_html": "Здравствуйте, начало в 20:00, успеваете? 😊",
        "body_html": "<b>Шоу в 20:00 в Эскобаре на м.Площадь Ильича ☝️</b>",
        "filters": {},
    }
    before = datetime(2026, 10, 5, 17, 15, tzinfo=MSK)
    at_start = datetime(2026, 10, 5, 20, 0, tzinfo=MSK)
    after = datetime(2026, 10, 5, 22, 5, tzinfo=MSK)
    next_day = datetime(2026, 10, 6, 0, 1, tzinfo=MSK)
    assert not campaign_followup_expired(campaign, now=before)
    assert not campaign_followup_expired(campaign, now=at_start)
    assert campaign_followup_expired(campaign, now=after)
    assert campaign_followup_expired(campaign, now=next_day)

    no_clock = {
        "followup_until": date(2026, 10, 5),
        "followup_html": "Напишите имя и телефон",
        "body_html": "",
        "filters": {},
    }
    assert not campaign_followup_expired(no_clock, now=after)
    assert campaign_followup_expired(no_clock, now=next_day)

    dates_flow = {
        "followup_until": date(2026, 10, 7),
        "followup_html": MAIL_FLOW_RESIDENTS_DATES,
        "body_html": "",
        "filters": {},
    }
    week_later = datetime(2026, 10, 14, 12, 0, tzinfo=MSK)
    assert not campaign_followup_expired(
        dates_flow,
        now=week_later,
        residents_shows=[{"date_iso": "2026-10-14"}, {"date_iso": "2026-11-11"}],
    )
    assert campaign_followup_expired(dates_flow, now=week_later, residents_shows=[])

    raffle_flow = {
        "followup_until": date(2026, 10, 5),
        "followup_html": MAIL_FLOW_RAFFLE,
        "body_html": "начало в 20:00",
        "filters": {},
    }
    assert not campaign_followup_expired(raffle_flow, now=after)
    assert not campaign_followup_expired(raffle_flow, now=next_day)

    elka_flow = {
        "followup_until": date(2026, 12, 7),
        "followup_html": MAIL_FLOW_ELKA_REHEARSAL,
        "body_html": "",
        "filters": {},
    }
    elka_before = datetime(2026, 12, 7, 18, 59, tzinfo=MSK)
    elka_start = datetime(2026, 12, 7, 19, 0, tzinfo=MSK)
    elka_after = datetime(2026, 12, 7, 19, 1, tzinfo=MSK)
    assert not campaign_followup_expired(elka_flow, now=elka_before)
    assert not campaign_followup_expired(elka_flow, now=elka_start)
    assert campaign_followup_expired(elka_flow, now=elka_after)
    print("mailing followup expires after show start: OK")


def test_db_schema():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        path = tmp.name
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute(
        """
        CREATE TABLE bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER,
            username TEXT,
            name TEXT,
            phone TEXT,
            event_date TEXT,
            event_time TEXT,
            event_address TEXT,
            event_location TEXT,
            guests INTEGER,
            status TEXT DEFAULT 'booked',
            created_at TEXT,
            reminder_24h_sent INTEGER DEFAULT 0,
            reminder_day_sent INTEGER DEFAULT 0,
            annulled_at TEXT
        )
        """
    )
    c.execute(
        """
        INSERT INTO bookings (telegram_id, username, name, phone, event_date, event_time,
            event_address, event_location, guests, status, created_at)
        VALUES (1, 'u', 'Иван', '+7999', '04.07.2026', '19:30', 'адрес', 'Escobar', 2, 'booked', '2026-06-29')
        """
    )
    row = c.execute("SELECT * FROM bookings WHERE id=1").fetchone()
    conn.close()
    # indices: 5=date, 6=time, 7=address, 8=location, 9=guests
    assert row[5] == "04.07.2026"
    assert row[6] == "19:30"
    assert row[8] == "Escobar"
    assert row[9] == 2
    print("db schema indices: OK")


def test_vk_manager_dialog_link():
    from pathlib import Path

    from bot.vk.config import VK_MANAGER_DIALOG_URL, resolve_vk_manager_link

    assert VK_MANAGER_DIALOG_URL == "https://vk.ru/im/convo/174719462"
    assert resolve_vk_manager_link("") == VK_MANAGER_DIALOG_URL
    assert resolve_vk_manager_link("https://vk.com/") == VK_MANAGER_DIALOG_URL
    assert resolve_vk_manager_link("https://vk.com") == VK_MANAGER_DIALOG_URL
    assert resolve_vk_manager_link("https://vk.ru/") == VK_MANAGER_DIALOG_URL
    custom = "https://vk.ru/im/convo/174719462?tab=all"
    assert resolve_vk_manager_link(custom) == custom
    src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "link=manager_link or \"https://vk.com\"" not in src
    assert "VK_MANAGER_DIALOG_URL" in src
    print("vk manager dialog link: OK")


def test_vk_message_item_has_photo():
    from pathlib import Path

    from bot.vk.client import VKClient

    assert VKClient.message_item_has_photo(
        {"attachments": [{"type": "photo", "photo": {"id": 1, "owner_id": -123}}]}
    )
    assert not VKClient.message_item_has_photo({"attachments": []})
    assert not VKClient.message_item_has_photo({"attachments": [{"type": "doc", "doc": {"id": 1}}]})
    assert not VKClient.message_item_has_photo(None)

    client_src = Path("bot/vk/client.py").read_text(encoding="utf-8")
    assert "for delay in (0.5, 1.2, 2.0, 3.0):" in client_src
    assert "seen_empty" in client_src
    booking_src = Path("bot/vk/booking.py").read_text(encoding="utf-8")
    assert "VK ticket photo verify recovered" in booking_src
    assert "alert_ticket_unrecorded" in booking_src
    assert "VK ticket in chat but DB incomplete" in booking_src
    alerts_src = Path("bot/utils/tech_alerts.py").read_text(encoding="utf-8")
    assert "Билет ушёл, база не обновлена" in alerts_src
    tg_src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    assert "TG ticket in chat but DB incomplete" in tg_src
    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "Не удалось отправить билет картинкой с первого раза." not in app_src
    assert "_vk_ticket_already_delivered" in app_src
    print("vk message photo check: OK")


def test_residents_format():
    from bot.db.events_admin import AFISHA_FORMATS, AFISHA_FORMAT_LABELS
    from bot.handlers.formats import FREE_FORMATS_TEXT, FORMATS_TEXT
    from pathlib import Path

    from bot.utils.show_formats import (
        BEST,
        BOOKING_FORMAT_CHECK,
        ELKA,
        EVENT_FORMAT_CHECK,
        FREE_BOOKING_FORMATS,
        HITLOTO,
        MANAGER_STATA_BOOKING_FORMATS,
        MANAGER_STATA_FORMATS,
        MY_BOOKINGS_FORMATS,
        OFFLINE_GIFT_EVENT_FORMATS,
        PROVERKA,
        RESIDENTS,
        RESIDENTS_LABEL,
    )

    assert RESIDENTS == "residents"
    assert RESIDENTS in AFISHA_FORMATS
    assert AFISHA_FORMAT_LABELS[RESIDENTS] == "Резиденты"
    assert RESIDENTS in EVENT_FORMAT_CHECK
    assert RESIDENTS in BOOKING_FORMAT_CHECK
    assert RESIDENTS in MANAGER_STATA_FORMATS
    assert RESIDENTS in MY_BOOKINGS_FORMATS
    assert ELKA in BOOKING_FORMAT_CHECK
    assert ELKA in FREE_BOOKING_FORMATS
    assert ELKA in MY_BOOKINGS_FORMATS
    assert ELKA in MANAGER_STATA_BOOKING_FORMATS
    assert ELKA not in MANAGER_STATA_FORMATS
    assert OFFLINE_GIFT_EVENT_FORMATS == (PROVERKA, BEST, HITLOTO, RESIDENTS)
    crud_src = Path("bot/db/crud.py").read_text(encoding="utf-8")
    assert "OFFLINE_GIFT_EVENT_FORMATS" in crud_src
    assert "e.format IN ('proverka', 'best', 'hitloto')" not in crud_src
    assert RESIDENTS_LABEL == "StandUp Сольники от резидентов"
    assert "StandUp Сольники от резидентов" in FORMATS_TEXT
    assert "StandUp Проверка материала" in FREE_FORMATS_TEXT
    assert "StandUp Сольники от резидентов" in FREE_FORMATS_TEXT
    print("residents format: OK")


def test_vk_residents_deeplink_back_button():
    import json
    from pathlib import Path

    from bot.vk.app import _dates_keyboard, _keyboard_has_menu_labeled_book

    deep = json.loads(
        _dates_keyboard(
            ["07.10.2026", "14.10.2026"],
            "residents_date",
            0,
            "residents_home",
            back_label="В главное меню",
            payload_extra={"rdl": 1},
        )
    )
    deep_flat = [btn for row in deep["buttons"] for btn in row]
    deep_back = deep_flat[-1]
    assert deep_back["action"]["label"] == "В главное меню"
    assert json.loads(deep_back["action"]["payload"]) == {"cmd": "residents_home", "rdl": 1}
    assert json.loads(deep_flat[0]["action"]["payload"]).get("rdl") == 1

    inner = json.loads(
        _dates_keyboard(
            ["07.10.2026", "14.10.2026"],
            "residents_date",
            0,
            "book",
            back_label="◀️ Назад",
        )
    )
    inner_flat = [btn for row in inner["buttons"] for btn in row]
    inner_back = inner_flat[-1]
    assert inner_back["action"]["label"] == "◀️ Назад"
    assert json.loads(inner_back["action"]["payload"]) == {"cmd": "book"}
    assert "rdl" not in json.loads(inner_flat[0]["action"]["payload"])
    assert not _keyboard_has_menu_labeled_book(inner)

    mailing = json.loads(
        _dates_keyboard(
            ["07.10.2026", "14.10.2026", "21.10.2026", "28.10.2026"],
            "residents_date",
            0,
            "residents_home",
            back_label="В главное меню",
            payload_extra={"rml": 1},
        )
    )
    mailing_flat = [btn for row in mailing["buttons"] for btn in row]
    assert json.loads(mailing_flat[0]["action"]["payload"]).get("rml") == 1
    assert mailing_flat[-1]["action"]["label"] == "В главное меню"
    assert json.loads(mailing_flat[-1]["action"]["payload"]) == {
        "cmd": "residents_home",
        "rml": 1,
    }

    legacy = json.loads(
        _dates_keyboard(
            ["07.10.2026", "14.10.2026"],
            "residents_date",
            0,
            "book",
        )
    )
    assert _keyboard_has_menu_labeled_book(legacy)

    src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    send_menu = src[src.find("async def send_menu") : src.find("async def _leave_offline_gift_to_menu")]
    assert "force_new=True" in send_menu
    assert "residents_home" in src
    assert 'if cmd in {"residents_home"}' in src or "cmd in {\"residents_home\"}" in src
    print("vk residents deeplink back button: OK")


def test_vk_main_menu_keeps_ticket_message():
    from pathlib import Path

    from bot.vk.app import clicked_ref_is_protected, filter_deletable_message_ids

    assert clicked_ref_is_protected({161528}, cmid=161528)
    assert clicked_ref_is_protected({161528}, cmid=99, message={"id": 161528})
    assert clicked_ref_is_protected({161528}, cmid=99, message={"conversation_message_id": 161528})
    assert not clicked_ref_is_protected({161528}, cmid=99, message={"id": 1})
    assert not clicked_ref_is_protected(set(), cmid=161528)

    assert filter_deletable_message_ids([10, 161528, 11, 161528], {161528}) == [10, 11]
    assert filter_deletable_message_ids([161528], {161528, 161527}) == []
    assert filter_deletable_message_ids([5], set()) == [5]

    from bot.vk.app import message_is_issued_ticket
    import json

    ticket_kb = json.dumps(
        {
            "buttons": [
                [
                    {
                        "action": {
                            "type": "text",
                            "label": "Отменить бронь",
                            "payload": json.dumps({"cmd": "mb_cancel_confirm", "booking_id": 1}),
                        }
                    }
                ],
                [
                    {
                        "action": {
                            "type": "text",
                            "label": "Что, если я хочу прийти не один?",
                            "payload": json.dumps({"cmd": "rz_not_alone"}),
                        }
                    }
                ],
            ]
        }
    )
    assert message_is_issued_ticket({"keyboard": ticket_kb, "id": 9, "conversation_message_id": 3})
    dates_kb = json.dumps(
        {
            "buttons": [
                [
                    {
                        "action": {
                            "type": "text",
                            "label": "5 октября",
                            "payload": json.dumps({"cmd": "rz_date", "date": "05.10.2026"}),
                        }
                    }
                ]
            ]
        }
    )
    assert not message_is_issued_ticket({"keyboard": dates_kb})
    assert not message_is_issued_ticket(None)

    src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "message_is_issued_ticket" in src
    assert "_keyboard_is_main_menu" in src
    menu_fn = src.find("async def send_menu")
    menu_chunk = src[menu_fn : src.find("async def _leave_offline_gift")]
    assert "replace_nav=False" in menu_chunk
    assert "replace_nav=True" not in menu_chunk
    send_fn = src.find("async def _send_text")
    send_chunk = src[send_fn : src.find("def _remember_dates_attachment")]
    assert "if _keyboard_is_main_menu(keyboard):" in send_chunk
    assert "replace_nav = False" in send_chunk
    assert src.count("delete_ticket_message") == 2
    assert "if ticket_mid:" in src
    booking_src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    assert booking_src.count("await _delete_ticket(") == 2
    raffle_src = Path("bot/handlers/rozygrysh.py").read_text(encoding="utf-8")
    assert "delete_ticket=True" in raffle_src
    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    mm = start_src.find('F.data == "main_menu"')
    mm_chunk = start_src[mm : mm + 450]
    assert "_delete_previous_menu_message" not in mm_chunk
    print("vk/tg keep ticket except cancel/date change: OK")


def test_tg_keeps_ticket_message():
    from pathlib import Path

    from bot.utils import nav_messages as nm

    nm._EXTRA_TICKET_MSG_BY_BOOKING.clear()
    nm._EXTRA_TICKET_MSG_BY_CHAT.clear()
    nm.remember_issued_ticket_message(1001, 702, 555)
    assert nm.is_protected_ticket_message(1001, 555)
    extras = nm.pop_extra_ticket_messages(702, chat_id=1001)
    assert extras == {555}
    assert 555 not in nm._EXTRA_TICKET_MSG_BY_CHAT.get(1001, set())

    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    assert "remember_issued_ticket_message" in start_src
    assert "is_protected_ticket_message(call.from_user.id, old_id)" in start_src
    booking_src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    assert "pop_extra_ticket_messages" in booking_src
    assert "remember_issued_ticket_message" in booking_src
    raffle_src = Path("bot/handlers/rozygrysh.py").read_text(encoding="utf-8")
    assert "is_protected_ticket_message(telegram_id, mid)" in raffle_src
    formats_src = Path("bot/handlers/formats.py").read_text(encoding="utf-8")
    assert "is_protected_ticket_message" in formats_src
    print("tg keep ticket except cancel/date change: OK")


def test_change_guests_buttons_after_confirmation():
    from pathlib import Path

    vk_ticket_src = Path("bot/vk/booking.py").read_text(encoding="utf-8")
    assert "def manage_ticket_keyboard" in vk_ticket_src
    assert "can_change_guests: bool = False" in vk_ticket_src
    assert '"Изменить количество гостей"' in vk_ticket_src
    assert "can_change_guests = fmt in FREE_BOOKING_FORMATS and not is_raffle" in vk_ticket_src

    vk_my_src = Path("bot/vk/my_bookings.py").read_text(encoding="utf-8")
    confirmed_vk = vk_my_src[
        vk_my_src.find('if status == "confirmed"') : vk_my_src.find("else:", vk_my_src.find('if status == "confirmed"'))
    ]
    assert "FREE_BOOKING_FORMATS" in vk_my_src
    assert '"Изменить количество гостей"' in confirmed_vk
    assert "can_change_guests = format_name in FREE_BOOKING_FORMATS" in vk_my_src

    tg_my_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    confirmed_tg = tg_my_src[
        tg_my_src.find('text="🎟 Билет по брони"') : tg_my_src.find("nav_count = 0")
    ]
    assert "FREE_BOOKING_FORMATS" in tg_my_src
    assert "change_guests_confirm_" in confirmed_tg
    assert "can_change_guests = format_name in FREE_BOOKING_FORMATS" in tg_my_src

    resend_src = Path("bot/admin/ticket_resend.py").read_text(encoding="utf-8")
    assert "can_change_guests=(row.get(\"booking_format\") or \"\") in FREE_BOOKING_FORMATS" in resend_src
    print("change guests buttons after confirmation: OK")


def test_formats_module_imports_load_events():
    from pathlib import Path

    src = Path("bot/handlers/formats.py").read_text(encoding="utf-8")
    assert "from bot.services.sheets import load_events" in src
    assert src.find("from bot.services.sheets import load_events") < src.find("async def _best_dates_kb")
    print("formats module imports load_events: OK")


def test_tg_check_dates_back_uses_random_photo():
    from pathlib import Path

    src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    chunk = src[src.find("async def check_dates") : src.find("async def by_venue")]
    assert "edit_media(" not in chunk
    assert "InputMediaPhoto" not in chunk
    assert "_delete_previous_menu_message(call)" in chunk
    assert "_answer_with_check_photo" in chunk
    print("tg check dates back uses random photo: OK")


def test_vk_dates_card_back_uses_random_photo():
    from pathlib import Path

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    body = app_src[app_src.find("async def _send_or_edit_dates_card") :]
    body = body[: body.find("async def _load_events")]
    assert "force_new=True" in body
    assert "_random_cover_attachment(exclude=prev_att)" in body
    media_src = Path("bot/vk/media.py").read_text(encoding="utf-8")
    assert "exclude: str | None = None" in media_src
    print("vk dates card back uses random photo: OK")


def test_vk_platka_flow():
    from pathlib import Path

    from bot.admin.vk_entry import FLOWS, MINI_APP_DIRECT_FLOWS

    assert "platka" in FLOWS
    assert FLOWS["platka"]["ref"] == "standup_platka"
    assert "platka" in MINI_APP_DIRECT_FLOWS

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    assert 'if flow_key == "platka"' in entry_src
    assert "landing_platka" in entry_src
    assert 'platka: "platka"' in entry_src
    assert "platka_entry_link" in Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert 'add_get("/vk/platka"' in entry_src

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "_is_platka_ref" in app_src
    assert 'cmd == "platka"' in app_src
    assert "paid_formats_keyboard()" in app_src
    print("vk platka flow: OK")


def test_booking_best_deeplink():
    from pathlib import Path

    from bot.admin.vk_entry import FLOWS, MINI_APP_DIRECT_FLOWS, parse_mini_app_flow

    assert parse_mini_app_flow("booking_best") == "booking_best"
    assert parse_mini_app_flow("#flow=booking_best") == "booking_best"
    assert parse_mini_app_flow("standup_booking_best") == "booking_best"
    assert parse_mini_app_flow("best") == ""
    assert parse_mini_app_flow("platka") == "platka"
    assert "booking_best" in FLOWS
    assert FLOWS["booking_best"]["ref"] == "standup_booking_best"
    assert "booking_best" in MINI_APP_DIRECT_FLOWS

    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    assert "BOOKING_BEST_START" in start_src
    assert "hide_menu=True" in start_src
    assert "hide_menu=False" in start_src
    config_src = Path("bot/config.py").read_text(encoding="utf-8")
    assert 'BOOKING_BEST_START = "booking_best"' in config_src
    formats_src = Path("bot/handlers/formats.py").read_text(encoding="utf-8")
    assert "async def best_format_entry(message, *, hide_menu: bool = False)" in formats_src
    assert "if not hide_menu:" in formats_src
    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    assert 'if flow_key == "booking_best"' in entry_src
    assert 'booking_best: "booking_best"' in entry_src
    assert 'payload_extra={"bdl": 1}' in entry_src
    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "_is_booking_best_ref" in app_src
    assert 'cmd == "booking_best"' in app_src
    assert "include_menu=False" in app_src
    assert 'payload_extra={"bdl": 1}' in app_src
    assert "def event_search_keyboard(" in app_src
    assert "include_menu: bool = True" in app_src
    print("booking_best deeplink: OK")


def test_tg_platka_start():
    from pathlib import Path

    config_src = Path("bot/config.py").read_text(encoding="utf-8")
    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    assert 'PAID_PLATKA_START = "platka"' in config_src
    assert "PAID_PLATKA_START" in start_src
    assert "send_buy_ticket_formats" in start_src
    assert 'str(PAID_PLATKA_START).casefold()' in start_src
    assert '"buy_ticket"' in start_src
    assert '"standup_platka"' in start_src
    print("tg platka start: OK")


def test_card_gift_start():
    from pathlib import Path

    from aiogram.enums import ChatMemberStatus

    from bot.handlers.card_gift import (
        CARD_GIFT_START,
        GREETING_TEXT,
        NOT_SUBSCRIBED_TEXT,
        READY_TEXT,
        classify_guest_photo,
        counts_as_subscribed,
        moderation_caption,
        moderation_kb,
        ready_kb,
        subscribe_kb,
    )

    assert CARD_GIFT_START == "get_gift"
    assert "электронный сертификат" in GREETING_TEXT
    assert "не вижу подписку" in NOT_SUBSCRIBED_TEXT
    assert "Нажмите кнопку ниже и пришлите фото" in READY_TEXT
    assert "После проверки вам будет отправлен электронный сертификат" in READY_TEXT
    assert "Анастасии" not in READY_TEXT
    assert counts_as_subscribed(ChatMemberStatus.MEMBER)
    assert counts_as_subscribed(ChatMemberStatus.ADMINISTRATOR)
    assert not counts_as_subscribed(ChatMemberStatus.LEFT)
    assert not counts_as_subscribed(ChatMemberStatus.KICKED)

    sub_rows = subscribe_kb().inline_keyboard
    assert sub_rows[0][0].text == "Подписаться на канал"
    assert "MoscowStandupShow" in sub_rows[0][0].url
    assert sub_rows[1][0].text == "Проверить подписку"
    assert sub_rows[1][0].callback_data == "card_sub_check"

    claim = ready_kb().inline_keyboard[0][0]
    assert claim.text == "Забрать подарок"
    assert not claim.url
    assert claim.callback_data == "cg_photo"
    assert classify_guest_photo(is_album=True, has_photo=True, mime="image/jpeg") == "album"
    assert classify_guest_photo(is_album=False, has_photo=True, mime=None) == "photo"
    assert classify_guest_photo(is_album=False, has_photo=False, mime="image/png") == "photo"
    assert classify_guest_photo(is_album=False, has_photo=False, mime="application/pdf") == "not_image"
    caption = moderation_caption(
        {"id": 7, "full_name": "Анна", "username": "anna", "telegram_id": 42}
    )
    assert "КАРТОЧКУ ПОДАРКА" in caption
    assert "Заявка #7" in caption
    labels = [button.text for row in moderation_kb(7).inline_keyboard for button in row]
    assert labels == ["ОТКЛОНИТЬ без комментария", "ОТКЛОНИТЬ с комментарием"]
    assert "ПРИНЯТЬ" not in " ".join(labels)

    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    card_at = start_src.find('payload_key == "get_gift"')
    gift_at = start_src.find('{"offline_gift", "gift", "podarok"}')
    assert card_at != -1 and gift_at != -1 and card_at < gift_at
    handler_src = Path("bot/handlers/card_gift.py").read_text(encoding="utf-8")
    assert "ROZYGRYSH_SKIP_SUB_CHECK" not in handler_src
    assert "include_router(card_gift.router)" in Path("main.py").read_text(encoding="utf-8")
    admin_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert "Карточка подарка" in admin_src
    assert "/admin/card-gift-photo/" in admin_src
    assert "/admin/card-gift-cert/" in admin_src
    assert "save_card_gift_certificate" in handler_src
    analytics_src = Path("bot/db/analytics.py").read_text(encoding="utf-8")
    assert "THEN 'get_gift'" in analytics_src
    print("card gift start: OK")


def test_vk_get_gift_flow():
    from pathlib import Path

    from bot.admin.vk_entry import (
        FLOWS,
        MINI_APP_DIRECT_FLOWS,
        MINI_APP_VISIBLE_FLOWS,
        parse_mini_app_flow,
    )
    from bot.handlers.card_gift import moderation_caption
    from bot.vk.card_gift import (
        CMD_PHOTO,
        CMD_START,
        CMD_SUB,
        GREETING_TEXT,
        NOT_SUBSCRIBED_TEXT,
        ready_keyboard,
        subscribe_keyboard,
    )

    assert parse_mini_app_flow("get_gift") == "get_gift"
    assert parse_mini_app_flow("#flow=get_gift") == "get_gift"
    assert parse_mini_app_flow("flow=get_gift") == "get_gift"
    assert parse_mini_app_flow("standup_get_gift") == "get_gift"
    assert parse_mini_app_flow("gift") == "offline_gift"
    assert "get_gift" in FLOWS
    assert "get_gift" in MINI_APP_DIRECT_FLOWS
    assert "get_gift" not in MINI_APP_VISIBLE_FLOWS
    assert "сообщество" in GREETING_TEXT
    assert "канал" not in GREETING_TEXT.lower()
    assert "сообщество" in NOT_SUBSCRIBED_TEXT
    assert CMD_START == "get_gift"
    assert CMD_SUB == "cg_sub"
    assert CMD_PHOTO == "cg_photo"

    sub = subscribe_keyboard("https://vk.ru/moscowstandupshow")
    assert "Подписаться на сообщество" in sub
    assert "https://vk.ru/moscowstandupshow" in sub
    assert "cg_sub" in sub
    ready = ready_keyboard()
    assert "Забрать подарок" in ready
    assert "cg_photo" in ready
    assert "main_menu" not in ready

    caption = moderation_caption(
        {"id": 9, "full_name": "Олег", "username": "", "vk_id": 123, "telegram_id": None}
    )
    assert "VK id 123" in caption
    assert "КАРТОЧКУ ПОДАРКА" in caption

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    assert '"get_gift"' in entry_src
    assert "landing_get_gift" in entry_src
    assert "/vk/get-gift" in entry_src
    body = entry_src[entry_src.find("async def _send_flow_chain_body") :]
    gift_at = body.find('if flow_key == "get_gift"')
    offline_at = body.find("get_offline_gift_today_events")
    assert gift_at != -1 and offline_at != -1 and gift_at < offline_at

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "_is_get_gift_ref" in app_src
    assert "vk_card_gift.handle_command" in app_src
    assert "vk_card_gift.handle_photo" in app_src
    gift_photo_at = app_src.find("vk_card_gift.handle_photo")
    cert_at = app_src.find("from bot.vk.certificate import handle_incoming")
    assert gift_photo_at != -1 and cert_at != -1 and gift_photo_at < cert_at
    card_src = Path("bot/vk/card_gift.py").read_text(encoding="utf-8")
    assert "close_drafts" in card_src
    handler_src = Path("bot/handlers/card_gift.py").read_text(encoding="utf-8")
    assert "deliver_certificate" in handler_src
    assert "notify_rejected" in handler_src
    assert "close_submission" in handler_src
    assert "kind=kind" in handler_src
    client_src = Path("bot/vk/client.py").read_text(encoding="utf-8")
    assert "async def upload_message_doc" in client_src
    assert "docs.getMessagesUploadServer" in client_src
    vk_card_src = Path("bot/vk/card_gift.py").read_text(encoding="utf-8")
    assert "upload_message_doc" in vk_card_src
    assert "render_pdf_pages" in vk_card_src
    assert "pymupdf" in Path("requirements.txt").read_text(encoding="utf-8")
    vk_bot_src = Path("vk_bot.py").read_text(encoding="utf-8")
    assert "ensure_card_gift_tables" in vk_bot_src
    print("vk get_gift flow: OK")


def test_offline_gift_stale_event_recovery():
    from unittest.mock import patch

    from bot.db.crud import resolve_offline_gift_join_target

    today = {
        "id": 15904,
        "format": "best",
        "time": "20:00",
        "location": "Escobar",
    }
    with patch("bot.db.crud.get_offline_gift_event", return_value=today), patch(
        "bot.db.crud.get_offline_gift_today_events", return_value=[today]
    ):
        event, extra, how = resolve_offline_gift_join_target(15904)
        assert how == "ok"
        assert event["id"] == 15904
        assert extra == []

    with patch("bot.db.crud.get_offline_gift_event", return_value=None), patch(
        "bot.db.crud.get_offline_gift_today_events", return_value=[today]
    ):
        event, extra, how = resolve_offline_gift_join_target(111)
        assert how == "fallback_today"
        assert event["id"] == 15904
        assert extra == []

    with patch("bot.db.crud.get_offline_gift_event", return_value=None), patch(
        "bot.db.crud.get_offline_gift_today_events",
        return_value=[today, {**today, "id": 15905, "location": "Temple Bar"}],
    ):
        event, extra, how = resolve_offline_gift_join_target(111)
        assert how == "pick"
        assert event is None
        assert len(extra) == 2

    with patch("bot.db.crud.get_offline_gift_event", return_value=None), patch(
        "bot.db.crud.get_offline_gift_today_events", return_value=[]
    ):
        event, extra, how = resolve_offline_gift_join_target(111)
        assert how == "none"
        assert event is None
        assert extra == []

    from pathlib import Path

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "Шоу не найдено или уже недоступно" not in app_src
    assert "Выполни задание ведущего и снова нажми кнопку Готово" in app_src
    assert "VK не видит подписку на сообщество" not in app_src
    assert "_recover_offline_gift_event" in app_src
    assert "_offline_gift_subscribed" in app_src
    print("offline gift stale event recovery: OK")


def test_vk_raffle_vs_show_gift_routing():
    from datetime import datetime
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from bot.vk.app import in_evening_offline_gift_window

    msk = ZoneInfo("Europe/Moscow")
    assert in_evening_offline_gift_window(datetime(2026, 10, 5, 19, 0, tzinfo=msk))
    assert in_evening_offline_gift_window(datetime(2026, 10, 5, 21, 59, tzinfo=msk))
    assert not in_evening_offline_gift_window(datetime(2026, 10, 5, 22, 0, tzinfo=msk))
    assert not in_evening_offline_gift_window(datetime(2026, 10, 5, 18, 59, tzinfo=msk))

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert '"розыгрыш": "raffle"' in app_src
    assert '"участвовать в розыгрыше": "raffle"' in app_src
    assert '"розыгрыш": "offline_gift"' not in app_src
    assert "Evening window: raffle start → offline gift" not in app_src
    assert "Ignore offline_gift deeplink outside" not in app_src
    assert 'text_key == "подарок" and in_evening_offline_gift_window()' in app_src
    assert "is_start_text and in_evening_offline_gift_window()" in app_src

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    assert "mini-app raffle → offline gift" not in entry_src
    assert "flow_key == \"raffle\" and in_evening_offline_gift_window()" not in entry_src
    assert "giftSession && flow === \"raffle\"" in entry_src
    assert "_remember_mini_flow(request, \"offline_gift\")" in entry_src

    from bot.admin.vk_entry import remap_raffle_button_in_gift_session

    assert remap_raffle_button_in_gift_session("raffle", "#flow=offline_gift") == "offline_gift"
    assert remap_raffle_button_in_gift_session("raffle", "offline_gift") == "offline_gift"
    assert remap_raffle_button_in_gift_session("raffle", "#flow=raffle") == "raffle"
    assert remap_raffle_button_in_gift_session("booking", "#flow=offline_gift") == "booking"
    print("vk raffle vs show gift routing: OK")


def test_vk_chek_list_flow():
    from pathlib import Path

    from bot.admin.vk_entry import (
        FLOWS,
        MINI_APP_DIRECT_FLOWS,
        MINI_APP_VISIBLE_FLOWS,
        parse_mini_app_flow,
        remap_raffle_button_in_gift_session,
    )

    assert parse_mini_app_flow("chek_list") == "chek_list"
    assert parse_mini_app_flow("#flow=chek_list") == "chek_list"
    assert parse_mini_app_flow("flow=chek_list") == "chek_list"
    assert parse_mini_app_flow("check_list") == "chek_list"
    assert parse_mini_app_flow("checklist") == "chek_list"
    assert "chek_list" in FLOWS
    assert "chek_list" in MINI_APP_DIRECT_FLOWS
    assert "chek_list" not in MINI_APP_VISIBLE_FLOWS
    assert remap_raffle_button_in_gift_session("raffle", "#flow=chek_list") == "raffle"

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    body = entry_src[entry_src.find("async def _send_flow_chain_body") :]
    chek_at = body.find('if flow_key == "chek_list"')
    gift_at = body.find("get_offline_gift_today_events")
    assert chek_at != -1 and gift_at != -1 and chek_at < gift_at
    assert 'chek_list: "chek_list"' in entry_src

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "async def send_check_list_start_message" in app_src
    assert "async def _handle_check_list_flow" in app_src
    assert '"чек лист": "chek_list"' in app_src
    assert '"розыгрыш": "offline_gift"' not in app_src
    print("vk chek_list flow: OK")


def test_tg_offline_gift_guest_flow():
    from pathlib import Path

    from bot.handlers.tg_offline_gift import OFFLINE_GIFT_START_KEYS

    assert "offline_gift" in OFFLINE_GIFT_START_KEYS
    assert "gift" in OFFLINE_GIFT_START_KEYS

    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    gift_src = Path("bot/handlers/tg_offline_gift.py").read_text(encoding="utf-8")
    main_src = Path("main.py").read_text(encoding="utf-8")
    crud_src = Path("bot/db/crud.py").read_text(encoding="utf-8")

    assert 'payload_key in {"offline_gift", "gift", "podarok"}' in start_src
    assert "send_guest_start" in start_src
    assert "Ты не подписан" in gift_src
    assert "Ты ещё не подписался" in gift_src
    assert "задание ведущего" not in gift_src
    assert "CHANNEL_USERNAME" in gift_src
    assert "tgog_join" in gift_src
    assert "_is_channel_subscribed" in gift_src
    assert "from bot.handlers.rozygrysh import _is_subscribed" not in gift_src
    assert "ROZYGRYSH_SKIP_SUB_USERNAMES" not in gift_src
    assert "отписался от канала" in gift_src
    assert "tg_offline_gift_timer_loop" in main_src
    assert "tg_offline_gift_pending" in crud_src
    assert "telegram_id" in crud_src
    assert "uniq_vk_offline_gift_tg" in crud_src
    assert "should_notify_hall_unsubscribe" in gift_src
    print("tg offline gift guest flow: OK")


def test_tg_offline_gift_unsubscribe_notice_window():
    from datetime import datetime

    from bot.handlers.tg_offline_gift import should_notify_hall_unsubscribe
    from bot.utils.ticket import MSK

    show = "09.12.2026"
    during = datetime(2026, 12, 9, 20, 0, tzinfo=MSK)
    assert should_notify_hall_unsubscribe([show], during)
    assert should_notify_hall_unsubscribe([show], datetime(2026, 12, 9, 19, 0, tzinfo=MSK))
    assert should_notify_hall_unsubscribe([show], datetime(2026, 12, 9, 21, 59, tzinfo=MSK))
    assert not should_notify_hall_unsubscribe([show], datetime(2026, 12, 9, 18, 59, tzinfo=MSK))
    assert not should_notify_hall_unsubscribe([show], datetime(2026, 12, 9, 22, 0, tzinfo=MSK))
    assert not should_notify_hall_unsubscribe([show], datetime(2026, 12, 9, 23, 0, tzinfo=MSK))
    assert not should_notify_hall_unsubscribe([show], datetime(2026, 12, 10, 20, 0, tzinfo=MSK))
    assert not should_notify_hall_unsubscribe([], during)
    print("tg offline gift unsubscribe notice window: OK")


def test_vk_new_stata_all_flow():
    from pathlib import Path

    from bot.admin.vk_entry import (
        FLOWS,
        MINI_APP_DIRECT_FLOWS,
        MINI_APP_VISIBLE_FLOWS,
        parse_mini_app_flow,
        remap_raffle_button_in_gift_session,
    )

    assert parse_mini_app_flow("new_stata_all") == "new_stata_all"
    assert parse_mini_app_flow("#flow=new_stata_all") == "new_stata_all"
    assert parse_mini_app_flow("stata_all") == "new_stata_all"
    assert "new_stata_all" in FLOWS
    assert "new_stata_all" in MINI_APP_DIRECT_FLOWS
    assert "new_stata_all" not in MINI_APP_VISIBLE_FLOWS
    assert remap_raffle_button_in_gift_session("raffle", "#flow=new_stata_all") == "raffle"

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    body = entry_src[entry_src.find("async def _send_flow_chain_body") :]
    stata_at = body.find('if flow_key == "new_stata_all"')
    gift_at = body.find("get_offline_gift_today_events")
    assert stata_at != -1 and gift_at != -1 and stata_at < gift_at

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "async def send_manager_stata_all_start_message" in app_src
    assert "async def _handle_manager_stata_all_flow" in app_src
    assert "build_stata_report_all" in app_src
    print("vk new_stata_all flow: OK")


def test_vk_start_menu_flow():
    from pathlib import Path

    from bot.admin.vk_entry import (
        FLOWS,
        MINI_APP_DIRECT_FLOWS,
        MINI_APP_VISIBLE_FLOWS,
        parse_mini_app_flow,
        remap_raffle_button_in_gift_session,
    )

    assert parse_mini_app_flow("start") == "start"
    assert parse_mini_app_flow("#flow=start") == "start"
    assert parse_mini_app_flow("flow=start") == "start"
    assert parse_mini_app_flow("standup_start") == "start"
    assert parse_mini_app_flow("menu") == "start"
    assert "start" in FLOWS
    assert "start" in MINI_APP_DIRECT_FLOWS
    assert "start" not in MINI_APP_VISIBLE_FLOWS
    assert remap_raffle_button_in_gift_session("raffle", "#flow=start") == "raffle"

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    body = entry_src[entry_src.find("async def _send_flow_chain_body") :]
    start_at = body.find('if flow_key == "start"')
    gift_at = body.find("get_offline_gift_today_events")
    assert start_at != -1 and gift_at != -1 and start_at < gift_at
    assert "async def landing_start" in entry_src
    assert '"/vk/start"' in entry_src

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "async def send_start_menu_message" in app_src
    assert "def _is_start_menu_ref" in app_src
    assert "is_start_menu_deeplink" in app_src
    assert "include_evening_hint=False" in app_src
    assert 'claim_flow_send(int(vk_id), "start")' in app_src
    assert 'recent_flow_send(int(vk_id), "start", within_sec=45.0)' in app_src
    assert "VK skip evening gift after start-menu link" in app_src
    print("vk start menu flow: OK")


def test_vk_certificate_flow():
    from pathlib import Path

    from bot.admin.vk_entry import (
        FLOWS,
        MINI_APP_DIRECT_FLOWS,
        MINI_APP_VISIBLE_FLOWS,
        _certificate_handoff_from_entry,
        parse_mini_app_flow,
        remap_raffle_button_in_gift_session,
    )

    assert parse_mini_app_flow("certificate") == "certificate"
    assert parse_mini_app_flow("#flow=certificate") == "certificate"
    assert parse_mini_app_flow("flow=certificate") == "certificate"
    assert parse_mini_app_flow("msscert") == "certificate"
    from bot.services.cert_codes import looks_like_certificate_start, parse_certificate_start

    assert looks_like_certificate_start("certificate")
    assert parse_certificate_start("certificate") == ("", "")
    assert "certificate" in FLOWS
    assert "certificate" in MINI_APP_DIRECT_FLOWS
    assert "certificate" not in MINI_APP_VISIBLE_FLOWS
    assert remap_raffle_button_in_gift_session("raffle", "#flow=certificate") == "raffle"

    ref, source = _certificate_handoff_from_entry(
        {"ref": "msscert_abc123", "ref_source": "mss_certificate", "hash": "#flow=certificate"},
        {},
    )
    assert ref == "msscert_abc123"
    assert source == "mss_certificate"
    ref2, _ = _certificate_handoff_from_entry(
        {"hash": "#flow=certificate&ref=msscert_num_MSS-000001"},
        {},
    )
    assert ref2 == "msscert_num_MSS-000001"
    ref3, _ = _certificate_handoff_from_entry(
        {"hash": "#flow=certificate"},
        {"vk_ref": "msscert_from_site"},
    )
    assert ref3 == "msscert_from_site"

    entry_src = Path("bot/admin/vk_entry.py").read_text(encoding="utf-8")
    body = entry_src[entry_src.find("async def _send_flow_chain_body") :]
    cert_at = body.find('if flow_key == "certificate"')
    gift_at = body.find("get_offline_gift_today_events")
    assert cert_at != -1 and gift_at != -1 and cert_at < gift_at
    assert "begin_from_ref" in body[cert_at:gift_at]
    assert '"certificate", ""' in body[cert_at:gift_at]
    cert_vk_src = Path("bot/vk/certificate.py").read_text(encoding="utf-8")
    assert "get_user_display_name" in cert_vk_src
    assert 'full_name=""' not in cert_vk_src
    from bot.services.cert_moderation import moderation_caption

    vk_caption = moderation_caption(
        session_id=129,
        code="0129",
        channel="vk",
        telegram_id=None,
        vk_id=42,
        username="",
        full_name="Анна Смирнова",
    )
    assert "Анна Смирнова" in vk_caption
    assert 'href="https://vk.ru/id42"' in vk_caption
    assert "профиль VK" not in vk_caption
    assert "Гость" not in vk_caption
    empty_caption = moderation_caption(
        session_id=1,
        code="0001",
        channel="vk",
        telegram_id=None,
        vk_id=1,
        username="",
        full_name="",
    )
    assert ">Гость</a>" in empty_caption
    tg_caption = moderation_caption(
        session_id=127,
        code="0141",
        channel="telegram",
        telegram_id=1001,
        vk_id=None,
        username="rita_test",
        full_name="Рита",
    )
    assert "Рита @rita_test (id 1001)" in tg_caption
    print("vk certificate flow: OK")


def test_raffle_review_links():
    from pathlib import Path

    from bot.config import (
        AFISHA_REVIEW_URL_BEST,
        AFISHA_REVIEW_URL_ELKA,
        AFISHA_REVIEW_URL_HITLOTO,
        RAFFLE_REVIEW_TEXT,
    )
    from bot.vk.raffle import REVIEW_TEXT as vk_review

    assert vk_review == RAFFLE_REVIEW_TEXT
    assert (
        "<b>Оставляем отзыв по ссылке, в зависимости от того, на каком шоу были 😊:</b>"
        in RAFFLE_REVIEW_TEXT
    )
    assert f'<a href="{AFISHA_REVIEW_URL_BEST}"><b>Стендап BEST</b></a>' in RAFFLE_REVIEW_TEXT
    assert f'<a href="{AFISHA_REVIEW_URL_HITLOTO}"><b>ХитЛото</b></a>' in RAFFLE_REVIEW_TEXT
    assert f'<a href="{AFISHA_REVIEW_URL_ELKA}"><b>Ёлка для взрослых</b></a>' in RAFFLE_REVIEW_TEXT
    assert "<b>одним фото</b>" in RAFFLE_REVIEW_TEXT
    assert "Оставляем отзыв по ссылке шоу BEST:" not in RAFFLE_REVIEW_TEXT
    from bot.vk.formatting import prepare_vk_message

    plain, fmt = prepare_vk_message(RAFFLE_REVIEW_TEXT)
    assert "Стендап BEST" in plain
    assert "ХитЛото" in plain
    assert "Ёлка для взрослых" in plain
    assert "afisha.yandex.ru" not in plain
    assert fmt and ("bold" in fmt) and ("url" in fmt)
    tg_src = Path("bot/handlers/rozygrysh.py").read_text(encoding="utf-8")
    assert "REVIEW_TEXT = RAFFLE_REVIEW_TEXT" in tg_src
    start = tg_src.find("async def rz_review")
    end = tg_src.find("async def _arm_screenshot_wait")
    assert "disable_web_page_preview=True" in tg_src[start:end]
    vk_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    review_fn = vk_src[vk_src.find("async def _send_raffle_review") : vk_src.find("async def _send_raffle_screen_wait")]
    assert "dont_parse_links=True" in review_fn
    assert "await self._ensure_cover_attachment(peer_id, key)" in review_fn
    assert 'for key in ("rozygrysh_otzyv_1", "rozygrysh_otzyv_2")' in review_fn
    client_src = Path("bot/vk/client.py").read_text(encoding="utf-8")
    assert "dont_parse_links" in client_src
    print("raffle review links: OK")


def test_vk_raffle_screenshot_avoids_tg_handler_import():
    from pathlib import Path

    from bot.vk.raffle import SCREEN_OK_TEXT, SCREEN_WAIT_TEXT

    app_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "from bot.handlers.rozygrysh import" not in app_src
    assert "from bot.services.raffle_moderation import send_to_moderation" in app_src
    assert "Не удалось отправить скрин. Пришли фото ещё раз одним фото" in app_src
    assert "async def _send_raffle_screen_wait" in app_src
    assert "async def _finish_raffle_screen_wait" in app_src
    wait_at = app_src.find("wait_id = await self._send_raffle_screen_wait")
    download_at = app_src.find("await vk_raffle.download_screenshot_bytes")
    ok_at = app_src.find("vk_raffle.SCREEN_OK_TEXT")
    assert wait_at != -1 and download_at != -1 and wait_at < download_at
    assert ok_at != -1 and download_at < ok_at
    assert SCREEN_WAIT_TEXT == "Скрин на месте — сейчас отправлю на проверку 👌"
    assert "в течение часа" in SCREEN_OK_TEXT

    mod_src = Path("bot/services/raffle_moderation.py").read_text(encoding="utf-8")
    assert "from bot.utils.nav_messages" not in mod_src
    assert "import nav_messages" not in mod_src
    assert "from bot.handlers.rozygrysh" not in mod_src
    assert "async def send_to_moderation" in mod_src

    raffle_src = Path("bot/handlers/rozygrysh.py").read_text(encoding="utf-8")
    assert "from bot.services.raffle_moderation import send_to_moderation" in raffle_src
    print("vk raffle screenshot avoids tg handler import: OK")


def test_residents_reminder_24h_text():
    from pathlib import Path

    from bot.utils.booking_texts import proverka_reminder_24h_text, reminder_24h_show_phrase

    assert reminder_24h_show_phrase("residents") == "завтрашний сольник от резидентов"
    assert reminder_24h_show_phrase("proverka") == "завтрашнюю проверку материала"
    assert reminder_24h_show_phrase(None) == "завтрашнюю проверку материала"
    elka_phrase = reminder_24h_show_phrase(
        "proverka",
        event_date="07.12.2026",
        event_time="19:00",
        event_location="Temple Bar",
    )
    assert elka_phrase == "завтрашнюю репетицию «Ёлки для взрослых»"
    elka_24h = proverka_reminder_24h_text(
        date_str="7 декабря",
        event_time="19:00",
        address_line="Temple Bar",
        guests=2,
        expandable=False,
        booking_format="proverka",
        event_date="07.12.2026",
        event_location="Temple Bar",
    )
    assert "репетицию «Ёлки для взрослых»" in elka_24h
    assert "проверку материала" not in elka_24h
    assert "19:00" in elka_24h
    assert "7 декабря" in elka_24h
    residents = proverka_reminder_24h_text(
        date_str="18 ноября",
        event_time="20:00",
        address_line="Escobar",
        guests=1,
        expandable=False,
        booking_format="residents",
    )
    proverka = proverka_reminder_24h_text(
        date_str="18 ноября",
        event_time="18:00",
        address_line="Temple Bar",
        guests=1,
        expandable=False,
        booking_format="proverka",
    )
    assert "завтрашний сольник от резидентов" in residents
    assert "проверку материала" not in residents
    assert "завтрашнюю проверку материала" in proverka
    tg_src = Path("bot/handlers/reminders.py").read_text(encoding="utf-8")
    vk_src = Path("bot/vk/reminders.py").read_text(encoding="utf-8")
    assert "booking_format=booking_format" in tg_src
    assert "booking_format=booking_format" in vk_src
    print("residents reminder 24h text: OK")


def test_elka_rehearsal_mailing_and_ticket():
    from pathlib import Path

    from bot.utils.elka_rehearsal import (
        ELKA_REHEARSAL_TICKET,
        ELKA_REHEARSAL_TICKET_TIME_LINE,
        ELKA_REHEARSAL_TIME_LINE,
        allow_change_date,
        elka_rehearsal_ticket_path,
        is_elka_rehearsal_slot,
        rehearsal_booking_format,
        rehearsal_time_line,
        without_elka_rehearsal,
    )
    from bot.utils.ticket import (
        _datetime_centers,
        generate_ticket,
        list_ticket_templates,
        ticket_datetime_lines,
    )

    assert is_elka_rehearsal_slot("07.12.2026", "19:00", "Temple Bar")
    assert is_elka_rehearsal_slot("07.12.2026", "19:00", None)
    assert is_elka_rehearsal_slot(
        "07.12.2026",
        "19:00",
        "Temple Bar, м. Курская, Нижний Сусальный переулок, дом 5, стр. 4а",
    )
    assert not is_elka_rehearsal_slot("07.12.2026", "19:00", "Escobar")
    assert not is_elka_rehearsal_slot("07.12.2026", "18:00", "Temple Bar")
    assert not is_elka_rehearsal_slot("08.12.2026", "19:00", "Temple Bar")
    assert rehearsal_booking_format("07.12.2026", "19:00", "Temple Bar") == "elka"
    assert rehearsal_booking_format("08.12.2026", "19:00", "Temple Bar") == "proverka"
    assert rehearsal_time_line("07.12.2026", "19:00", "Temple Bar") == ELKA_REHEARSAL_TIME_LINE
    assert rehearsal_time_line("08.12.2026", "19:00", "Temple Bar") == "19:00"
    assert not allow_change_date(
        event_date="07.12.2026", event_time="19:00", event_location="Temple Bar"
    )
    assert allow_change_date(
        event_date="08.12.2026", event_time="19:00", event_location="Temple Bar"
    )
    assert allow_change_date(
        event_date="07.12.2026", event_time="20:00", event_location="Escobar"
    )
    hidden = without_elka_rehearsal(
        [
            {"date": "07.12.2026", "time": "19:00", "location": "Temple Bar"},
            {"date": "08.12.2026", "time": "19:00", "location": "Temple Bar"},
        ]
    )
    assert [e["date"] for e in hidden] == ["08.12.2026"]
    path = elka_rehearsal_ticket_path("07.12.2026", "19:00", "Temple Bar")
    assert path and Path(path).is_file()
    assert Path(path) == ELKA_REHEARSAL_TICKET
    poster = Path("фото") / "afisha" / "elka-dlya-vzroslyh.png"
    assert poster.is_file()
    assert not any("elka_rehearsal" in item.replace("\\", "/") for item in list_ticket_templates())
    assert ELKA_REHEARSAL_TICKET_TIME_LINE == "начало в 19.00"
    assert ticket_datetime_lines("07.12.2026", "19:00", "Temple Bar") == [
        "07.12.2026",
        "начало в 19.00",
    ]
    assert ticket_datetime_lines("08.12.2026", "19:00", "Temple Bar") == ["08.12.2026  19:00"]
    assert _datetime_centers(1, 1) == [175]
    assert _datetime_centers(2, 1) == [164, 195]
    buf = generate_ticket("Тест", "07.12.2026", "19:00", "Temple Bar", 2)
    assert buf.getbuffer().nbytes > 1000
    other = generate_ticket("Тест", "08.12.2026", "19:00", "Temple Bar", 2)
    assert buf.getvalue() != other.getvalue()
    from PIL import Image as _TicketImage
    import numpy as _np

    title = _np.array(_TicketImage.open(buf).convert("RGB"))
    th, tw = title.shape[:2]
    band = title[int(th * 0.08) : int(th * 0.22), int(tw * 0.22) : int(tw * 0.48)]
    r, g, b = band[:, :, 0].astype(int), band[:, :, 1].astype(int), band[:, :, 2].astype(int)
    gold_share = ((r > 190) & (g > 150) & (b < 170)).mean()
    assert gold_share > 0.04, gold_share

    mailing_src = Path("bot/handlers/mailing_callbacks.py").read_text(encoding="utf-8")
    vk_src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    tab_src = Path("bot/admin/mailing_tab.py").read_text(encoding="utf-8")
    assert "start_elka_rehearsal_booking_from_call" in mailing_src
    assert "Skip duplicate mailing elka rehearsal" not in mailing_src
    assert "followup_is_elka_rehearsal_flow" in vk_src
    assert "Skip duplicate mailing elka rehearsal" not in vk_src
    assert 'name="starts_elka_rehearsal"' in tab_src
    assert "Зарегистрироваться" in tab_src
    booking_src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    admin_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert 'booking_format="elka"' in booking_src
    assert '"elka": "елка"' in admin_src
    assert '("elka", "Репетиция ёлки")' in admin_src
    elka_src = Path("bot/utils/elka_rehearsal.py").read_text(encoding="utf-8")
    assert "Сбор гостей с 18:30, начало в 19:00" in elka_src
    assert "rehearsal_time_line" in booking_src
    assert "allow_change_date" in booking_src
    reminders_src = Path("bot/handlers/reminders.py").read_text(encoding="utf-8")
    start_src = Path("bot/handlers/start.py").read_text(encoding="utf-8")
    vk_booking_src = Path("bot/vk/booking.py").read_text(encoding="utf-8")
    vk_mb_src = Path("bot/vk/my_bookings.py").read_text(encoding="utf-8")
    assert "include_change_date" in reminders_src
    assert "can_change_date" in start_src
    assert "include_change_date" in vk_booking_src
    assert "can_change_date" in vk_mb_src
    from bot.handlers.manager_stata import _show_header

    elka_header = _show_header(
        {
            "event_date": "07.12.2026",
            "event_time": "19:00",
            "location": "Temple Bar",
            "address": "Temple Bar, м. Курская, Нижний Сусальный переулок, дом 5, стр. 4а",
            "event_format": "proverka",
            "booking_format": "elka",
        }
    )
    assert elka_header.startswith("19:00 - Temple Bar")
    assert elka_header.endswith(" · репетиция ёлки")
    residents_header = _show_header(
        {
            "event_time": "20:00",
            "location": "ESCOBAR",
            "address": "м. Площадь Ильича",
            "event_format": "residents",
            "booking_format": "residents",
        }
    )
    assert residents_header.endswith(" · резиденты")
    check_header = _show_header(
        {
            "event_date": "08.12.2026",
            "event_time": "19:00",
            "location": "Temple Bar",
            "event_format": "proverka",
            "booking_format": "proverka",
        }
    )
    assert "репетиция" not in check_header
    print("elka rehearsal mailing and ticket: OK")


def test_vk_same_day_warning_import():
    from pathlib import Path

    src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    assert "from bot.utils.booking_texts import same_day_booking_warning" in src
    from bot.utils.booking_texts import same_day_booking_warning

    assert callable(same_day_booking_warning)
    print("vk same-day warning import: OK")


def test_random_show_covers():
    from pathlib import Path

    from bot.utils.show_covers import (
        RANDOM_SHOW_COVERS,
        is_random_show_cover_name,
        list_random_show_cover_paths,
    )
    from bot.vk.media import _DEFAULT_SHOW_COVER, _is_random_cover_file, _live_random_cover_ids

    photos = Path("фото")
    shows = sorted(photos.glob("show_*.jpg"))
    assert len(shows) == 11
    assert RANDOM_SHOW_COVERS == tuple(path.name for path in shows)
    for path in shows:
        assert _is_random_cover_file(path)
        assert is_random_show_cover_name(path.name)
    assert not is_random_show_cover_name("elka_rehearsal_ticket.jpg")
    assert not _is_random_cover_file(photos / "elka_rehearsal_ticket.jpg")
    assert not is_random_show_cover_name("elka_start.png")
    assert (photos / "elka_rehearsal_ticket.jpg").is_file()
    assert not (photos / "IMG_20220511_201818.jpg").exists()
    assert not list(photos.glob("show_*.png"))
    assert Path(_DEFAULT_SHOW_COVER).is_file()
    live = _live_random_cover_ids()
    assert "show_01.jpg" in live
    assert "show_01" in live
    assert "escobar.jpg" not in live
    assert "residents_start.jpg" not in live
    assert "elka_rehearsal_ticket.jpg" not in live
    assert "elka_start.png" not in live
    listed = {path.name for path in list_random_show_cover_paths(photos)}
    assert listed == set(RANDOM_SHOW_COVERS)
    print("random show covers: OK")


def test_stata_phone_format():
    from bot.utils.phone import format_stata_phone

    assert format_stata_phone("9001234567") == "+79001234567"
    assert format_stata_phone("+9001234567") == "+79001234567"
    assert format_stata_phone("4951234567") == "+74951234567"
    assert format_stata_phone("89001234567") == "+79001234567"
    assert format_stata_phone("+7 900 123-45-67") == "+79001234567"
    assert format_stata_phone("+380501112233") == "+380501112233"
    assert format_stata_phone("380501112233") == "380501112233"
    assert format_stata_phone("") == "—"
    print("stata phone format: OK")


def test_vk_dispatch_ensures_user_name():
    from pathlib import Path

    src = Path("bot/vk/app.py").read_text(encoding="utf-8")
    start = src.find("async def _dispatch_message")
    chunk = src[start : start + 400]
    assert "await self._ensure_user(vk_id)" in chunk
    print("vk dispatch ensures user name: OK")


def test_tech_alerts_and_health_watch():
    from pathlib import Path

    from bot.utils.health_checks import HealthIssue, apply_strikes, empty_state, load_watch_state
    from bot.utils.tech_alerts import (
        TECH_ALERT_CATALOG_HTML,
        format_alert,
        is_stale_callback_error,
    )

    assert "Какие алерты бывают" in TECH_ALERT_CATALOG_HTML
    assert "Билет ушёл, база не обновлена" in TECH_ALERT_CATALOG_HTML
    html = format_alert("Заголовок", "details", source="health-watch", meaning="Пояснение для людей")
    assert "Пояснение для людей" in html
    assert "<pre>details</pre>" in html
    assert is_stale_callback_error(
        "Telegram server says - Bad Request: query is too old and response timeout expired or query ID is invalid"
    )
    assert not is_stale_callback_error("connection reset")

    api_issue = HealthIssue(
        "telegram_api",
        "telegram getMe: timeout",
        "API молчит",
        strikes_needed=2,
    )
    unit_issue = HealthIssue(
        "unit:standup-bot.service",
        "standup-bot.service: inactive",
        "Бот не запущен",
        strikes_needed=1,
    )
    state, new, resolved = apply_strikes(empty_state(), [api_issue])
    assert new == []
    assert resolved == []
    assert state["strikes"]["telegram_api"] == 1
    state, new, resolved = apply_strikes(state, [api_issue])
    assert [issue.key for issue in new] == ["telegram_api"]
    assert resolved == []

    state, new, resolved = apply_strikes(empty_state(), [unit_issue])
    assert [issue.key for issue in new] == ["unit:standup-bot.service"]
    state, new, resolved = apply_strikes(state, [])
    assert resolved == ["unit:standup-bot.service"]
    assert state["problems"] == {}

    old = load_watch_state(["standup-bot.service: failed"])
    assert "unit:standup-bot.service" in old["problems"] or "standup-bot.service" in old["problems"]

    tg_src = Path("bot/handlers/booking.py").read_text(encoding="utf-8")
    assert "is_stale_callback_error" in tg_src
    assert "TG ticket post-send UI cleanup failed" in tg_src
    vk_src = Path("bot/vk/booking.py").read_text(encoding="utf-8")
    assert "VK ticket keyboard clear failed" in vk_src
    deploy_src = Path(".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
    assert "standup_health_watch.py" in deploy_src
    help_src = Path("bot/handlers/tech_ops.py").read_text(encoding="utf-8")
    assert "TECH_ALERT_CATALOG_HTML" in help_src
    print("tech alerts and health watch: OK")


def test_hide_notify_audience_includes_tickets():
    from pathlib import Path

    notify_src = Path("bot/admin/event_notify.py").read_text(encoding="utf-8")
    assert "def normalize_notify_audience" in notify_src
    assert '"booked": ("booked",)' in notify_src
    assert '"both": ("booked", "confirmed")' in notify_src
    tab = Path("bot/admin/events_tab.py").read_text(encoding="utf-8")
    assert 'value="both"> активная бронь + получили билет</label>' in tab
    assert 'value="confirmed"> получили билет</label>' in tab
    assert 'value="booked"> только активная бронь (без тех кто получил билет)</label>' in tab
    assert "всем с активной бронью</label>" not in tab
    app_src = Path("bot/admin/app.py").read_text(encoding="utf-8")
    assert "normalize_notify_audience" in app_src
    print("hide notify audience includes tickets: OK")


async def main():
    test_callback_parsing()
    test_mailing_booking_button_fields()
    test_mailing_schedule_and_templates()
    test_mailing_skip_users()
    test_mailing_exclude_queued()
    test_mailing_exclude_elka_rehearsal()
    test_mailing_filter_event_ids()
    test_mailing_edit_scheduled_content()
    test_mailing_real_remaining_time()
    test_mailing_best_show_fill()
    test_mailing_vk_denied_and_defaults()
    test_mailing_send_timeout_does_not_hang()
    test_mailing_photo_paths()
    test_mailing_followup_expires_after_show_start()
    test_db_schema()
    test_vk_manager_dialog_link()
    test_vk_message_item_has_photo()
    test_residents_format()
    test_vk_residents_deeplink_back_button()
    test_vk_main_menu_keeps_ticket_message()
    test_tg_keeps_ticket_message()
    test_change_guests_buttons_after_confirmation()
    test_formats_module_imports_load_events()
    test_tg_check_dates_back_uses_random_photo()
    test_vk_dates_card_back_uses_random_photo()
    test_vk_platka_flow()
    test_booking_best_deeplink()
    test_tg_platka_start()
    test_card_gift_start()
    test_vk_get_gift_flow()
    test_offline_gift_stale_event_recovery()
    test_vk_raffle_vs_show_gift_routing()
    test_vk_chek_list_flow()
    test_tg_offline_gift_guest_flow()
    test_tg_offline_gift_unsubscribe_notice_window()
    test_vk_new_stata_all_flow()
    test_vk_start_menu_flow()
    test_vk_certificate_flow()
    test_raffle_review_links()
    test_vk_raffle_screenshot_avoids_tg_handler_import()
    test_residents_reminder_24h_text()
    test_elka_rehearsal_mailing_and_ticket()
    test_vk_same_day_warning_import()
    test_random_show_covers()
    test_stata_phone_format()
    test_vk_dispatch_ensures_user_name()
    test_tech_alerts_and_health_watch()
    test_hide_notify_audience_includes_tickets()
    events = await load_events()
    print(f"events loaded: {len(events)}")
    if not events:
        print("WARNING: no aktual events — check CSV URL or status column encoding")
        return
    for e in events[:3]:
        print(f"  {e['date']} {e['time']} @ {e['location']} (max {e['max_seats']})")
    print("all checks passed")


if __name__ == "__main__":
    asyncio.run(main())
