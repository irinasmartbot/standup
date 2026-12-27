"""HTML + form parsing for admin «Мероприятия» tab."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from bot.db.events_admin import AFISHA_FORMAT_LABELS, AFISHA_FORMATS

TIME_PRESETS = ("19:00", "19:30", "20:00")
LOCATION_PRESETS = (
    ("Escobar", "ESCOBAR, м. Площадь Ильича, ул. Сергия Радонежского, 15-17с17"),
    ("Temple Bar", "Temple Bar, м. Курская, Нижний Сусальный переулок, дом 5, стр. 4а"),
)


def _h(value) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _events_link(fmt: str = "best", **extra) -> str:
    q = {"tab": "events", "ef": fmt}
    q.update({k: v for k, v in extra.items() if v not in (None, "")})
    return "/admin?" + urlencode(q)


def parse_events_form(post) -> tuple[str, list[dict]]:
    """Parse multipart/urlencoded save form into (format, rows)."""
    event_format = (post.get("ef") or post.get("format") or "best").strip()
    if event_format not in AFISHA_FORMATS:
        event_format = "best"

    def all_vals(name: str) -> list:
        if hasattr(post, "getall"):
            return list(post.getall(name, []))
        v = post.get(name)
        return [v] if v is not None else []

    ids = all_vals("e_id")
    n = len(ids)
    dates = all_vals("e_date")
    times = all_vals("e_time")
    locations = all_vals("e_location")
    addresses = all_vals("e_address")
    descriptions = all_vals("e_description")
    images = all_vals("e_image")
    seats = all_vals("e_seats")
    prices = all_vals("e_price")
    payments = all_vals("e_payment")
    hosts = all_vals("e_host")
    deletes = set(all_vals("e_delete"))
    purges = set(all_vals("e_purge"))

    def at(seq, i, default=""):
        return seq[i] if i < len(seq) else default

    rows = []
    for i in range(n):
        raw_id = (at(ids, i) or "").strip()
        event_id = int(raw_id) if raw_id.isdigit() else None
        rows.append(
            {
                "id": event_id,
                "date": at(dates, i),
                "time": at(times, i),
                "location": at(locations, i),
                "address": at(addresses, i),
                "description": at(descriptions, i),
                "image_url": at(images, i),
                "max_seats": at(seats, i),
                "price": at(prices, i),
                "payment_url": at(payments, i),
                "host": at(hosts, i),
                "delete": raw_id in deletes or str(event_id) in deletes,
                "purge": raw_id in purges or str(event_id) in purges,
            }
        )
    return event_format, rows


def _row_html(
    event: dict | None,
    paid: bool,
    blank: bool = False,
    fmt: str = "best",
    *,
    show_tickets: bool = True,
    show_seats: bool = False,
) -> str:
    e = event or {}
    eid = "" if blank else str(e.get("id") or "")
    date_val = "" if blank else (e.get("date_iso") or "")
    time_val = "" if blank else (e.get("time") or "")
    loc = "" if blank else (e.get("location") or "")
    addr = "" if blank else (e.get("address") or "")
    desc = "" if blank else (e.get("description") or "")
    image = "" if blank else (e.get("image_url") or "")
    seats = "" if blank else str(e.get("max_seats") if e.get("max_seats") is not None else "")
    price = "" if blank else str(e.get("price") if e.get("price") is not None else "")
    pay = "" if blank else (e.get("payment_url") or "")
    host = "" if blank else (e.get("host") or "")
    weekday = "" if blank else (e.get("weekday") or "")

    seats_cell = ""
    if show_seats:
        seats_cell = (
            f'<td class="events-col-seats" data-label="Мест">'
            f'<input name="e_seats" type="number" min="0" value="{_h(seats)}" placeholder="мест" inputmode="numeric"></td>'
        )
    else:
        seats_cell = f'<input type="hidden" name="e_seats" value="{_h(seats or "0")}">'

    if eid:
        tickets_link = ""
        if show_tickets:
            tickets_link = (
                f'<a class="pill events-tickets-link" '
                f'href="{_events_link(fmt, tickets=eid)}">билеты</a>'
            )
        del_class = "events-del" + (" events-del-with-tickets" if show_tickets else "")
        delete_cell = (
            f'<td class="{del_class}" data-label="Действия">'
            f'<label><input type="checkbox" name="e_delete" value="{_h(eid)}"> скрыть</label>'
            f'<label class="events-purge"><input type="checkbox" name="e_purge" value="{_h(eid)}"> удалить</label>'
            f"{tickets_link}"
            f"</td>"
        )
    else:
        delete_cell = '<td class="muted events-del events-del-new" data-label="Статус">новая</td>'

    # datalist once per row is redundant; keep one global in table footer via first row only — use shared ids
    loc_presets = "".join(
        f'<button type="button" class="events-tpl" data-events-tpl="location" '
        f'data-location="{_h(name)}" data-address="{_h(address)}">{_h(name)}</button>'
        for name, address in LOCATION_PRESETS
    )
    time_presets = "".join(
        f'<button type="button" class="events-tpl" data-events-tpl="time" data-value="{_h(t)}">{_h(t)}</button>'
        for t in TIME_PRESETS
    )

    if paid:
        paid_cells = (
            f'<td class="events-col-price events-col-more" data-label="Цена">'
            f'<input class="events-grow" name="e_price" type="number" min="0" step="1" value="{_h(price)}" placeholder="0" inputmode="numeric" title="{_h(price)}"></td>'
            f'<td class="events-col-url events-col-more" data-label="Оплата">'
            f'<input class="events-grow" name="e_payment" value="{_h(pay)}" placeholder="https://…" title="{_h(pay)}"></td>'
            f'<td class="events-col-host events-col-more" data-label="Состав">'
            f'<input class="events-grow" name="e_host" value="{_h(host)}" placeholder="Кто в составе" title="{_h(host)}"></td>'
        )
    else:
        paid_cells = (
            '<input type="hidden" name="e_price" value="0">'
            '<input type="hidden" name="e_payment" value="">'
            '<input type="hidden" name="e_host" value="">'
        )

    return (
        "<tr" + (' class="events-row-new"' if blank else "") + ">"
        f'<td class="events-id" data-label="ID"><input type="hidden" name="e_id" value="{_h(eid)}">'
        f'<span class="muted">{_h(eid or "—")}</span>'
        f'<div class="muted events-weekday">{_h(weekday)}</div></td>'
        f'<td class="events-col-date" data-label="Дата"><input name="e_date" type="date" value="{_h(date_val)}" autocomplete="off"></td>'
        f'<td class="events-col-time events-time-cell" data-label="Время">'
        f'<input name="e_time" type="time" value="{_h(time_val)}" list="events-time-presets" autocomplete="off">'
        f'<div class="events-tpls">{time_presets}</div></td>'
        f'<td class="events-col-loc events-loc-cell" data-label="Площадка">'
        f'<input name="e_location" value="{_h(loc)}" placeholder="Площадка" list="events-location-presets">'
        f'<div class="events-tpls">{loc_presets}</div></td>'
        f'<td class="events-col-addr" data-label="Адрес">'
        f'<input class="events-grow" name="e_address" value="{_h(addr)}" placeholder="Адрес" title="{_h(addr)}"></td>'
        f"{seats_cell}"
        f"{paid_cells}"
        f'<td class="events-col-desc events-col-more" data-label="Описание">'
        f'<input class="events-grow" name="e_description" value="{_h(desc)}" placeholder="Описание" title="{_h(desc)}"></td>'
        f'<td class="events-col-url events-col-more" data-label="Картинка">'
        f'<input class="events-grow" name="e_image" value="{_h(image)}" placeholder="URL картинки" title="{_h(image)}"></td>'
        f"{delete_cell}"
        "</tr>"
    )


def _table(
    events: list[dict],
    paid: bool,
    blank_rows: int = 2,
    fmt: str = "best",
    *,
    show_tickets: bool = True,
    show_seats: bool = False,
) -> str:
    head_paid = (
        '<th class="events-col-price">Цена</th>'
        '<th class="events-col-url">Оплата</th>'
        '<th class="events-col-host">Состав</th>'
        if paid
        else ""
    )
    head_seats = '<th class="events-col-seats">Мест</th>' if show_seats else ""
    blanks = "".join(
        _row_html(
            None, paid, blank=True, fmt=fmt, show_tickets=show_tickets, show_seats=show_seats
        )
        for _ in range(blank_rows)
    )
    body = blanks + "".join(
        _row_html(e, paid, fmt=fmt, show_tickets=show_tickets, show_seats=show_seats)
        for e in events
    )
    time_opts = "".join(f'<option value="{_h(t)}">' for t in TIME_PRESETS)
    loc_opts = "".join(f'<option value="{_h(name)}">' for name, _ in LOCATION_PRESETS)
    return (
        '<datalist id="events-time-presets">'
        f"{time_opts}</datalist>"
        '<datalist id="events-location-presets">'
        f"{loc_opts}</datalist>"
        '<div class="events-table-scroll">'
        '<div class="events-table-scroll-top" aria-hidden="true">'
        '<div class="events-table-scroll-top-inner"></div>'
        "</div>"
        '<div class="table-wrap events-table-wrap"><table class="events-edit">'
        "<thead><tr>"
        '<th class="events-id">ID</th>'
        '<th class="events-col-date">Дата</th>'
        '<th class="events-col-time">Время</th>'
        '<th class="events-col-loc">Площадка</th>'
        '<th class="events-col-addr">Адрес</th>'
        f"{head_seats}"
        f"{head_paid}"
        '<th class="events-col-desc">Описание</th>'
        '<th class="events-col-url">Картинка</th>'
        '<th class="events-del"></th>'
        "</tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
        "</div>"
    )


def render_events_tab(
    event_format: str,
    bundle: dict | None,
    *,
    flash: str = "",
    errors: list[str] | None = None,
    tickets_event_id: str = "",
    ticket_holders: list[dict] | None = None,
    can_resend_tickets: bool = True,
) -> str:
    fmt = event_format if event_format in AFISHA_FORMATS else "best"
    bundle = bundle or {"active": [], "past": [], "hidden": []}
    paid = fmt in {"best", "hitloto", "elka"}
    show_seats = fmt in {"proverka", "residents"}
    # Hit Loto: no per-row «билеты»; Update still available for all formats.
    show_tickets = can_resend_tickets and fmt in {"best", "proverka", "residents"}
    sub = "".join(
        f'<a class="pill {"active" if key == fmt else ""}" href="{_events_link(key)}">{label}</a>'
        for key, label in AFISHA_FORMAT_LABELS.items()
    )
    flash_html = f'<p class="events-flash">{_h(flash)}</p>' if flash else ""
    err_html = ""
    if errors:
        err_html = (
            '<div class="events-errors"><b>Не сохранено полностью:</b><ul>'
            + "".join(f"<li>{_h(e)}</li>" for e in errors)
            + "</ul></div>"
        )

    always_update = (
        '<p class="events-must-update">'
        "<b>Важно:</b> всегда нажимайте «Обновить», чтобы отправить применённые изменения в бот."
        "</p>"
    )
    hide_delete_note = (
        "«Скрыть» и «удалить» убирают из бота и <b>отменяют активные брони/билеты</b> по этому шоу "
        "(напоминания тоже прекращаются); «удалить» ещё и стирает дату насовсем. "
        "Вернуть скрытые — в блоке «Скрытые»."
    )
    if fmt == "best":
        help_body = (
            "<p class=\"muted\">BEST — платные шоу; даты отсюда же использует розыгрыш. "
            "Пустые <b>верхние</b> строки — для быстрого добавления (после «Обновить» дата встанет в общий список).<br>"
            "<b>Смена времени или площадки:</b> правьте нужную строку и нажмите «Обновить» — "
            f"изменения появятся в боте.<br>{hide_delete_note}</p>"
        )
    elif fmt == "residents":
        help_body = (
            "<p class=\"muted\">Резиденты — бесплатное шоу, бронь как у проверки. "
            "В боте гости выбирают только дату (без площадки). День недели не фиксирован — "
            "можно среда или другой день.<br>"
            "Картинка не обязательна. Пустые <b>верхние</b> строки — быстро добавить шоу.<br>"
            f"{hide_delete_note}</p>"
        )
    else:
        help_body = (
            "<p class=\"muted\">Пустые <b>верхние</b> строки — быстро добавить шоу "
            "(после «Обновить» попадёт в общий список).<br>"
            "<b>Смена времени или площадки:</b> правьте нужную строку и нажмите «Обновить» — "
            f"изменения появятся в боте.<br>{hide_delete_note}</p>"
        )
    note = (
        '<details class="events-afisha-help" open>'
        "<summary>Подсказка по афише</summary>"
        f'<div class="events-afisha-help-body">{help_body}</div>'
        "</details>"
        f"{always_update}"
    )

    holders = ticket_holders or []
    tickets_panel = ""
    if show_tickets and tickets_event_id:
        rows = []
        for h in holders:
            tid = h.get("telegram_id")
            vid = h.get("vk_id")
            source = (h.get("booking_source") or "").strip().lower()
            if source in {"vk", "vkontakte"} or (vid and not tid):
                channel = f"VK {_h(vid)}" if vid else "VK"
            elif tid:
                channel = f"TG {_h(tid)}"
            else:
                channel = "—"
            uname = f"@{h.get('username')}" if h.get("username") else "—"
            got = "да" if h.get("has_ticket_msg") else "нет msg id"
            is_raffle = (h.get("booking_format") or "") == "rozygrysh"
            guest = _h(h.get("name") or "—")
            if is_raffle:
                guest += ' <span class="badge events-raffle-badge">розыгрыш</span>'
            rows.append(
                "<tr>"
                f"<td>{_h(h.get('booking_id'))}</td>"
                f"<td>{guest}<br><span class='muted'>{_h(uname)}</span></td>"
                f"<td>{channel}</td>"
                f"<td>{_h(h.get('phone') or '—')}</td>"
                f"<td>{_h(h.get('guests'))}</td>"
                f"<td>{_h(got)}</td>"
                f"<td>"
                f'<form method="post" action="/admin/events/resend-ticket" class="inline-form ticket-resend-one">'
                f'<input type="hidden" name="ef" value="{_h(fmt)}">'
                f'<input type="hidden" name="tickets" value="{_h(tickets_event_id)}">'
                f'<input type="hidden" name="booking_id" value="{_h(h.get("booking_id"))}">'
                f'<input type="hidden" name="updated" value="1">'
                f'<input type="hidden" name="extra_note" value="">'
                '<button type="submit">Переотправить</button>'
                "</form></td>"
                "</tr>"
            )
        body = "".join(rows) or '<tr><td colspan="7" class="muted">Подтверждённых билетов на это шоу нет</td></tr>'
        tickets_panel = f"""
    <section class="card analytics-section events-tickets-panel">
      <h2>Билеты по шоу #{_h(tickets_event_id)}</h2>
      <p class="muted">Показаны только брони со статусом «подтверждено» (билет получен).
      Метка «розыгрыш» — билет выдан в рамках розыгрыша BEST.
      Переотправка шлёт новый билет с текущими датой/временем/местом из афиши
      (Telegram или VK — по каналу брони).</p>
      <label class="events-note-label" for="ticket-extra-note">
        Сообщение вместе с билетом <span class="muted">(необязательно)</span>
      </label>
      <textarea id="ticket-extra-note" class="events-extra-note" rows="3"
        placeholder="Например: дата и время изменились — вот актуальный билет"></textarea>
      <div class="events-toolbar">
        <form method="post" action="/admin/events/resend-ticket" class="ticket-resend-bulk">
          <input type="hidden" name="ef" value="{_h(fmt)}">
          <input type="hidden" name="tickets" value="{_h(tickets_event_id)}">
          <input type="hidden" name="event_id" value="{_h(tickets_event_id)}">
          <input type="hidden" name="updated" value="1">
          <input type="hidden" name="extra_note" value="">
          <button type="submit" {"disabled" if not holders else ""}>
            Переотправить всем ({len(holders)})
          </button>
        </form>
        <a class="pill" href="{_events_link(fmt)}">Закрыть список</a>
      </div>
      <div class="table-wrap"><table>
        <thead><tr>
          <th>booking</th><th>Гость</th><th>Канал</th><th>Телефон</th>
          <th>Гости</th><th>Уже слали</th><th></th>
        </tr></thead>
        <tbody>{body}</tbody>
      </table></div>
    </section>
    """

    def _archive_block(title: str, items: list[dict], persist_key: str, hint: str) -> str:
        if not items:
            return ""
        seat_th = "<th>Мест</th>" if show_seats else ""
        price_th = "<th>Цена</th>" if paid else ""
        rows_html = []
        for e in items:
            cells = [
                f'<td><label><input type="checkbox" name="e_restore" value="{_h(e.get("id"))}"> '
                f'{_h(e.get("id"))}</label></td>',
                f"<td>{_h(e.get('date_display'))}</td>",
                f"<td>{_h(e.get('time'))}</td>",
                f"<td>{_h(e.get('location'))}</td>",
                f"<td>{_h(e.get('address'))}</td>",
            ]
            if show_seats:
                cells.append(f"<td>{_h(e.get('max_seats'))}</td>")
            if paid:
                cells.append(f"<td>{_h(e.get('price'))}</td>")
            rows_html.append("<tr>" + "".join(cells) + "</tr>")
        rows_html = "".join(rows_html)
        return (
            f'<section class="card details-card analytics-section events-past">'
            f'<details data-persist-key="{_h(persist_key)}">'
            '<summary class="details-summary"><div>'
            f"<strong>{_h(title)} ({len(items)})</strong>"
            f'<span class="muted">{_h(hint)}</span>'
            "</div>"
            '<span class="details-action"><span class="closed-label">Развернуть</span>'
            '<span class="open-label">Свернуть</span></span></summary>'
            '<div class="details-body">'
            f'<form method="post" action="/admin/events/restore">'
            f'<input type="hidden" name="ef" value="{_h(fmt)}">'
            '<div class="table-wrap"><table><thead><tr>'
            "<th>Вернуть · ID</th><th>Дата</th><th>Время</th><th>Площадка</th>"
            f"<th>Адрес</th>{seat_th}{price_th}"
            f"</tr></thead><tbody>{rows_html}</tbody></table></div>"
            '<div class="events-restore-toolbar">'
            '<button type="submit">Вернуть</button>'
            "</div>"
            "</form></div></details></section>"
        )

    past_block = _archive_block(
        "Прошедшие",
        bundle.get("past") or [],
        f"events:past:{fmt}",
        "Дата уже прошла · можно вернуть, если поправите дату в актуальных после возврата",
    )
    hidden_block = _archive_block(
        "Скрытые",
        bundle.get("hidden") or [],
        f"events:hidden:{fmt}",
        "Убраны из бота · отметьте и нажмите «Вернуть»",
    )

    location_addresses_json = json.dumps(
        dict(LOCATION_PRESETS),
        ensure_ascii=False,
    ).replace("</", "<\\/")

    toolbar = (
        f'<div class="events-toolbar">'
        f'<button type="submit" form="events-save-form" class="events-update-btn">Обновить</button>'
        f'<a class="pill" href="{_events_link(fmt)}">Отменить правки</a>'
        f'<span class="muted">Актуальных: <b>{len(bundle.get("active") or [])}</b></span>'
        f"</div>"
    )

    return f"""
    <div class="filters events-filters">
      <div class="events-subtabs">{sub}</div>
    </div>
    {flash_html}{err_html}
    {tickets_panel}
    <section class="card analytics-section">
      <h2>Афиша · {_h(AFISHA_FORMAT_LABELS.get(fmt, fmt))}</h2>
      {note}
      <p class="events-edit-hint" id="events-edit-hint" hidden>
        <b>Вы начали редактирование.</b> Чтобы изменения появились в боте, нажмите синюю кнопку «Обновить».
      </p>
      {toolbar}
      <form method="post" action="/admin/events/save" class="events-form" id="events-save-form"
            autocomplete="off"
            data-events-draft-key="events-draft:v2:{_h(fmt)}" data-events-paid="{1 if paid else 0}">
        <input type="hidden" name="ef" value="{_h(fmt)}">
        {_table(bundle.get("active") or [], paid=paid, blank_rows=5, fmt=fmt, show_tickets=show_tickets, show_seats=show_seats)}
        {"" if not can_resend_tickets else '''
        <div class="events-notify-box">
          <b>Сообщение гостям при скрытии / удалении</b>
          <span class="muted">Необязательно. Уйдёт только по строкам, где отмечено «скрыть» или «удалить».
          Сами брони и билеты по скрытому шоу отменяются всегда.
          Превью ниже обновляется при выборе «скрыть» и аудитории.</span>
          <textarea name="notify_message" rows="3"
            placeholder="Например: внимание, это мероприятие отменено. Приносим извинения."></textarea>
          <div class="events-notify-audience">
            <label><input type="radio" name="notify_audience" value="" checked> не отправлять</label>
            <label><input type="radio" name="notify_audience" value="both"> активная бронь + получили билет</label>
            <label><input type="radio" name="notify_audience" value="confirmed"> получили билет</label>
            <label><input type="radio" name="notify_audience" value="booked"> только активная бронь (без тех кто получил билет)</label>
          </div>
        </div>
        '''}
        <div id="events-impact-preview" class="events-impact-host" hidden></div>
      </form>
      <div class="events-toolbar events-toolbar-bottom">
        <button type="submit" form="events-save-form" class="events-update-btn">Обновить</button>
        <a class="pill" href="{_events_link(fmt)}">Отменить правки</a>
        <span class="muted">Актуальных: <b>{len(bundle.get("active") or [])}</b></span>
      </div>
    </section>
    {hidden_block}
    {past_block}
    <div class="events-scroll-fab" aria-label="Быстрая прокрутка">
      <button type="button" class="events-scroll-up" title="Наверх" data-events-scroll="top">↑</button>
      <button type="button" class="events-scroll-down" title="Вниз" data-events-scroll="bottom">↓</button>
    </div>
    <script>
    (function () {{
      var LOCATION_ADDRESSES = {location_addresses_json};
      var COMPACT = {{
        e_address: 200,
        e_payment: 180,
        e_host: 160,
        e_description: 150,
        e_image: 150,
        e_price: 72
      }};
      var EXPAND_MAX = 720;
      var editHint = document.getElementById("events-edit-hint");
      var helpBox = document.querySelector(".events-afisha-help");
      function isMobileEvents() {{
        return window.matchMedia && window.matchMedia("(max-width: 820px)").matches;
      }}
      if (helpBox && isMobileEvents()) {{
        helpBox.open = false;
      }}
      document.querySelectorAll("[data-events-scroll]").forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var to = btn.getAttribute("data-events-scroll");
          var y = to === "top" ? 0 : document.documentElement.scrollHeight;
          window.scrollTo({{ top: y, behavior: "smooth" }});
        }});
      }});
      function showEditHint() {{
        if (editHint) editHint.hidden = false;
      }}
      function syncTitle(el) {{
        if (!el || el.tagName !== "INPUT") return;
        el.title = el.value || el.placeholder || "";
      }}
      function measure(el) {{
        var style = window.getComputedStyle(el);
        var canvas = measure._c || (measure._c = document.createElement("canvas"));
        var ctx = canvas.getContext("2d");
        ctx.font = style.font || "13px sans-serif";
        var text = el.value || el.placeholder || "";
        return Math.ceil(ctx.measureText(text).width + 36);
      }}
      function fitGrow(el, expanded) {{
        if (!el || !el.classList.contains("events-grow")) return;
        if (isMobileEvents()) {{
          el.style.width = "";
          el.style.maxWidth = "";
          if (expanded) el.classList.add("events-grow-open");
          else el.classList.remove("events-grow-open");
          return;
        }}
        var compact = COMPACT[el.name] || 140;
        if (!expanded) {{
          el.style.maxWidth = "100%";
          el.style.width = compact + "px";
          el.classList.remove("events-grow-open");
          return;
        }}
        var w = measure(el);
        el.classList.add("events-grow-open");
        el.style.maxWidth = "none";
        el.style.width = Math.max(compact, Math.min(EXPAND_MAX, w)) + "px";
      }}
      function collectDraft(form) {{
        var rows = [];
        form.querySelectorAll("tbody tr").forEach(function (tr) {{
          var get = function (name) {{
            var el = tr.querySelector('[name="' + name + '"]');
            return el ? el.value : "";
          }};
          var delEl = tr.querySelector('input[name="e_delete"]');
          var purEl = tr.querySelector('input[name="e_purge"]');
          rows.push({{
            id: get("e_id"),
            date: get("e_date"),
            time: get("e_time"),
            location: get("e_location"),
            address: get("e_address"),
            seats: get("e_seats"),
            price: get("e_price"),
            payment: get("e_payment"),
            host: get("e_host"),
            description: get("e_description"),
            image: get("e_image"),
            delete: !!(delEl && delEl.checked),
            purge: !!(purEl && purEl.checked)
          }});
        }});
        var notify = form.querySelector('[name="notify_message"]');
        var audience = form.querySelector('input[name="notify_audience"]:checked');
        return {{
          rows: rows,
          notify_message: notify ? notify.value : "",
          notify_audience: audience ? audience.value : ""
        }};
      }}
      var WEEKDAYS_RU_SUN0 = [
        "воскресенье", "понедельник", "вторник", "среда",
        "четверг", "пятница", "суббота"
      ];
      function weekdayRuFromIso(iso) {{
        var raw = (iso || "").trim();
        var p = raw.split("-");
        if (p.length !== 3) return "";
        var y = Number(p[0]), m = Number(p[1]), d = Number(p[2]);
        if (!y || !m || !d) return "";
        var dt = new Date(y, m - 1, d);
        if (isNaN(dt.getTime())) return "";
        return WEEKDAYS_RU_SUN0[dt.getDay()] || "";
      }}
      function syncRowWeekday(tr) {{
        if (!tr) return;
        var wd = tr.querySelector(".events-weekday");
        var dateEl = tr.querySelector('[name="e_date"]');
        if (!wd || !dateEl) return;
        wd.textContent = weekdayRuFromIso(dateEl.value);
      }}
      function applyDraftRow(tr, row) {{
        if (!tr || !row) return;
        var set = function (name, val) {{
          var el = tr.querySelector('[name="' + name + '"]');
          if (el && val != null) el.value = val;
        }};
        set("e_date", row.date);
        set("e_time", row.time);
        set("e_location", row.location);
        set("e_address", row.address);
        set("e_seats", row.seats);
        set("e_price", row.price);
        set("e_payment", row.payment);
        set("e_host", row.host);
        set("e_description", row.description);
        set("e_image", row.image);
        var del = tr.querySelector('input[name="e_delete"]');
        var pur = tr.querySelector('input[name="e_purge"]');
        if (del) del.checked = !!row.delete;
        if (pur) pur.checked = !!row.purge;
        syncRowWeekday(tr);
      }}
      function applyDraft(form, draft) {{
        if (!draft || !draft.rows) return;
        var trs = Array.prototype.slice.call(form.querySelectorAll("tbody tr"));
        var byId = {{}};
        var blankDrafts = [];
        draft.rows.forEach(function (row) {{
          var id = String((row && row.id) || "").trim();
          if (id) byId[id] = row;
          else blankDrafts.push(row);
        }});
        var serverIds = [];
        trs.forEach(function (tr) {{
          var el = tr.querySelector('[name="e_id"]');
          var id = el ? String(el.value || "").trim() : "";
          if (id) serverIds.push(id);
        }});
        var matched = 0;
        serverIds.forEach(function (id) {{ if (byId[id]) matched += 1; }});
        if (serverIds.length && matched * 2 < serverIds.length) return;
        trs.forEach(function (tr) {{
          var el = tr.querySelector('[name="e_id"]');
          var id = el ? String(el.value || "").trim() : "";
          if (id && byId[id]) applyDraftRow(tr, byId[id]);
        }});
        var blankTrs = trs.filter(function (tr) {{
          var el = tr.querySelector('[name="e_id"]');
          return !el || !String(el.value || "").trim();
        }});
        blankDrafts.forEach(function (row, idx) {{
          if (idx < blankTrs.length) applyDraftRow(blankTrs[idx], row);
        }});
        var notify = form.querySelector('[name="notify_message"]');
        if (notify && draft.notify_message != null) notify.value = draft.notify_message;
        if (draft.notify_audience) {{
          var rad = form.querySelector('input[name="notify_audience"][value="' + draft.notify_audience + '"]');
          if (rad) rad.checked = true;
        }}
        showEditHint();
      }}
      function saveDraft(form) {{
        var key = form.getAttribute("data-events-draft-key");
        if (!key) return;
        try {{
          localStorage.setItem(key, JSON.stringify(collectDraft(form)));
        }} catch (e) {{}}
      }}
      function clearDraft(form) {{
        var key = form.getAttribute("data-events-draft-key");
        if (!key) return;
        try {{ localStorage.removeItem(key); }} catch (e) {{}}
      }}
      function loadDraft(form) {{
        var key = form.getAttribute("data-events-draft-key");
        if (!key) return;
        try {{
          var raw = localStorage.getItem(key);
          if (!raw) return;
          applyDraft(form, JSON.parse(raw));
        }} catch (e) {{}}
      }}

      document.querySelectorAll(".events-form").forEach(function (form) {{
        form.querySelectorAll("input.events-grow").forEach(function (el) {{
          syncTitle(el);
          fitGrow(el, false);
        }});
        loadDraft(form);
        form.querySelectorAll("tbody tr").forEach(syncRowWeekday);
        form.querySelectorAll("input.events-grow").forEach(function (el) {{
          syncTitle(el);
          fitGrow(el, false);
        }});
        form.querySelectorAll(".events-table-scroll").forEach(function (root) {{
          var top = root.querySelector(".events-table-scroll-top");
          var inner = root.querySelector(".events-table-scroll-top-inner");
          var bottom = root.querySelector(".events-table-wrap");
          var table = bottom ? bottom.querySelector("table") : null;
          if (!top || !inner || !bottom || !table) return;
          var syncing = false;
          function syncWidth() {{
            inner.style.width = table.scrollWidth + "px";
            top.style.display = table.scrollWidth > bottom.clientWidth + 1 ? "" : "none";
          }}
          function onTopScroll() {{
            if (syncing) return;
            syncing = true;
            bottom.scrollLeft = top.scrollLeft;
            syncing = false;
          }}
          function onBottomScroll() {{
            if (syncing) return;
            syncing = true;
            top.scrollLeft = bottom.scrollLeft;
            syncing = false;
          }}
          top.addEventListener("scroll", onTopScroll, {{ passive: true }});
          bottom.addEventListener("scroll", onBottomScroll, {{ passive: true }});
          syncWidth();
          if (window.ResizeObserver) {{
            var ro = new ResizeObserver(syncWidth);
            ro.observe(table);
            ro.observe(bottom);
          }} else {{
            window.addEventListener("resize", syncWidth);
          }}
        }});
        form.addEventListener("focusin", function (ev) {{
          var t = ev.target;
          if (!t) return;
          if (t.classList && t.classList.contains("events-grow")) fitGrow(t, true);
          if (t.matches && t.matches("input, textarea, select")) showEditHint();
        }});
        form.addEventListener("focusout", function (ev) {{
          if (ev.target && ev.target.classList.contains("events-grow")) fitGrow(ev.target, false);
        }});
        form.addEventListener("input", function (ev) {{
          showEditHint();
          if (ev.target) {{
            syncTitle(ev.target);
            if (ev.target.classList.contains("events-grow")) fitGrow(ev.target, true);
            if (ev.target.name === "e_date") syncRowWeekday(ev.target.closest("tr"));
          }}
          saveDraft(form);
        }});
        form.addEventListener("change", function (ev) {{
          showEditHint();
          if (ev.target && ev.target.name === "e_location") {{
            applyLocationPreset(ev.target);
          }}
          if (ev.target && ev.target.name === "e_date") {{
            syncRowWeekday(ev.target.closest("tr"));
          }}
          saveDraft(form);
        }});
        form.addEventListener("click", function (ev) {{
          var btn = ev.target.closest("[data-events-tpl]");
          if (!btn || !form.contains(btn)) return;
          ev.preventDefault();
          showEditHint();
          var cell = btn.closest("td");
          if (!cell) return;
          var kind = btn.getAttribute("data-events-tpl");
          if (kind === "time") {{
            var timeInput = cell.querySelector('input[name="e_time"]');
            if (timeInput) timeInput.value = btn.getAttribute("data-value") || "";
          }} else if (kind === "location") {{
            var locInput = cell.querySelector('input[name="e_location"]');
            if (locInput) {{
              locInput.value = btn.getAttribute("data-location") || "";
              applyLocationPreset(locInput, btn.getAttribute("data-address") || "");
            }}
          }}
          saveDraft(form);
        }});
      }});

      function applyLocationPreset(locInput, forcedAddress) {{
        if (!locInput) return;
        var row = locInput.closest("tr");
        var addrInput = row ? row.querySelector('input[name="e_address"]') : null;
        if (!addrInput) return;
        var addr = forcedAddress || LOCATION_ADDRESSES[(locInput.value || "").trim()] || "";
        if (!addr) return;
        addrInput.value = addr;
        syncTitle(addrInput);
        fitGrow(addrInput, document.activeElement === addrInput);
      }}

      document.querySelectorAll('a.pill[href*="tab=events"]').forEach(function (a) {{
        if ((a.textContent || "").indexOf("Отменить") === -1) return;
        a.addEventListener("click", function () {{
          document.querySelectorAll(".events-form").forEach(clearDraft);
        }});
      }});

      var note = document.getElementById("ticket-extra-note");
      function fillTicketNotes() {{
        var text = note ? note.value : "";
        document.querySelectorAll("input[name='extra_note']").forEach(function (el) {{
          el.value = text;
        }});
      }}
      if (note) {{
        note.addEventListener("input", fillTicketNotes);
        document.querySelectorAll(".ticket-resend-one, .ticket-resend-bulk").forEach(function (f) {{
          f.addEventListener("submit", fillTicketNotes);
        }});
      }}

      var impactHost = document.getElementById("events-impact-preview");
      var impactTimer = null;
      var impactSeq = 0;
      function selectedHideIds(form) {{
        var ids = [];
        form.querySelectorAll('input[name="e_delete"]:checked, input[name="e_purge"]:checked').forEach(function (el) {{
          if (el.value) ids.push(el.value);
        }});
        return ids;
      }}
      function selectedAudience(form) {{
        var rad = form.querySelector('input[name="notify_audience"]:checked');
        var msg = form.querySelector('[name="notify_message"]');
        var audience = rad ? rad.value : "";
        if (!audience) return "";
        if (msg && !(msg.value || "").trim()) return "";
        return audience;
      }}
      function refreshImpact() {{
        var form = document.getElementById("events-save-form");
        if (!form || !impactHost) return;
        var ids = selectedHideIds(form);
        if (!ids.length) {{
          impactHost.hidden = true;
          impactHost.innerHTML = "";
          return;
        }}
        impactHost.hidden = false;
        impactHost.innerHTML = '<div class="events-impact-box"><b>Превью…</b><p class="muted">Считаем, кого затронет скрытие.</p></div>';
        var seq = ++impactSeq;
        var audience = selectedAudience(form);
        var url = "/admin/events/hide-preview?ids=" + encodeURIComponent(ids.join(","))
          + "&audience=" + encodeURIComponent(audience);
        fetch(url, {{ credentials: "same-origin" }})
          .then(function (r) {{ return r.json(); }})
          .then(function (data) {{
            if (seq !== impactSeq) return;
            impactHost.innerHTML = (data && data.html) ? data.html : "<p class='muted'>Не удалось загрузить превью.</p>";
            impactHost.hidden = false;
          }})
          .catch(function () {{
            if (seq !== impactSeq) return;
            impactHost.innerHTML = "<div class='events-impact-box'><b>Превью недоступно</b><p class='muted'>Проверьте соединение и обновите страницу.</p></div>";
          }});
      }}
      function scheduleImpact() {{
        clearTimeout(impactTimer);
        impactTimer = setTimeout(refreshImpact, 200);
      }}
      document.querySelectorAll('input[name="e_delete"], input[name="e_purge"]').forEach(function (el) {{
        el.addEventListener("change", scheduleImpact);
      }});
      document.querySelectorAll('input[name="notify_audience"]').forEach(function (el) {{
        el.addEventListener("change", scheduleImpact);
      }});
      var notifyMsg = document.querySelector('[name="notify_message"]');
      if (notifyMsg) {{
        notifyMsg.addEventListener("input", scheduleImpact);
      }}
      function isHttpUrl(value) {{
        var s = (value || "").trim();
        if (!s) return false;
        try {{
          var u = new URL(s);
          return u.protocol === "http:" || u.protocol === "https:";
        }} catch (e) {{
          return /^https?:\\/\\/\\S+/i.test(s);
        }}
      }}
      function rowCaption(tr, index) {{
        var val = function (name) {{
          var el = tr.querySelector('[name="' + name + '"]');
          return el ? (el.value || "").trim() : "";
        }};
        var bits = [val("e_date"), val("e_time"), val("e_location")].filter(Boolean);
        if (bits.length) return bits.join(" · ");
        var id = val("e_id");
        if (id) return "#" + id;
        return "новая строка " + index;
      }}
      function rowHasContent(tr, paid) {{
        var val = function (name) {{
          var el = tr.querySelector('[name="' + name + '"]');
          return el ? (el.value || "").trim() : "";
        }};
        if (val("e_date") || val("e_time") || val("e_location") || val("e_address")
            || val("e_description") || val("e_image")) {{
          return true;
        }}
        var seats = val("e_seats");
        if (seats && seats !== "0") return true;
        if (paid) {{
          var price = val("e_price");
          if (val("e_payment") || val("e_host") || (price && price !== "0")) return true;
        }}
        return false;
      }}
      function validateEventsForm(form) {{
        var paid = form.getAttribute("data-events-paid") === "1";
        var errors = [];
        var rows = form.querySelectorAll("tbody tr");
        rows.forEach(function (tr, idx) {{
          var val = function (name) {{
            var el = tr.querySelector('[name="' + name + '"]');
            return el ? (el.value || "").trim() : "";
          }};
          var del = tr.querySelector('input[name="e_delete"]');
          var pur = tr.querySelector('input[name="e_purge"]');
          if ((del && del.checked) || (pur && pur.checked)) return;
          var id = val("e_id");
          if (!id && !rowHasContent(tr, paid)) return;
          var date = val("e_date");
          var time = val("e_time");
          var loc = val("e_location");
          var addr = val("e_address");
          var desc = val("e_description");
          var image = val("e_image");
          var price = val("e_price");
          var pay = val("e_payment");
          var host = val("e_host");
          var label = rowCaption(tr, idx + 1);
          var missing = [];
          if (!date) missing.push("дата");
          if (!time) missing.push("время");
          if (!loc) missing.push("площадка");
          if (!addr) missing.push("адрес");
          if (paid) {{
            if (!price) missing.push("цена");
            if (!pay) missing.push("оплата");
            if (!image) missing.push("картинка");
          }}
          if (missing.length) {{
            errors.push(label + ": не заполнены поля — " + missing.join(", "));
          }}
          if (pay && !isHttpUrl(pay)) {{
            errors.push(label + ": «Оплата» должна быть ссылкой вида https://…");
          }}
          if (image && !isHttpUrl(image)) {{
            errors.push(label + ": «Картинка» должна быть ссылкой вида https://…");
          }}
        }});
        return errors;
      }}
      var saveForm = document.getElementById("events-save-form");
      if (saveForm) {{
        saveForm.addEventListener("submit", function (ev) {{
          var problems = validateEventsForm(saveForm);
          if (problems.length) {{
            ev.preventDefault();
            window.alert(
              "Проверьте афишу перед сохранением:\\n\\n"
              + problems.slice(0, 12).join("\\n")
              + (problems.length > 12 ? "\\n…и ещё " + (problems.length - 12) : "")
            );
            return;
          }}
          var ids = selectedHideIds(saveForm);
          if (ids.length) {{
            var box = impactHost ? impactHost.innerText || "" : "";
            var summary = "Скрыть/удалить отмеченные шоу?\\n\\n"
              + "Будут отменены активные брони и билеты по этим шоу, напоминания прекратятся.";
            if (selectedAudience(saveForm)) {{
              summary += "\\nТакже уйдёт сообщение выбранной группе гостей.";
            }}
            if (box) {{
              summary += "\\n\\nСводка:\\n" + box.replace(/\\s+/g, " ").trim().slice(0, 500);
            }}
            if (!window.confirm(summary)) {{
              ev.preventDefault();
              return;
            }}
          }}
          clearDraft(saveForm);
        }});
      }}
      scheduleImpact();
    }})();
    </script>
    """
