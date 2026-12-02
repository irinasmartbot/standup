"""Одна демо-страница электронного сертификата на go.moscowstandupshow.ru.

Пока без пачки из 100 токенов: один номер E-001 и кнопки в бота.
"""

from __future__ import annotations

from html import escape

from aiohttp import web

DEMO_CODE = "E-001"
TG_URL = "https://telegram.me/StandUp_Show_bot?start=certificate_e"
VK_URL = "https://vk.ru/app54704296#flow=certificate_e"


def landing_html(*, code: str = DEMO_CODE) -> str:
    shown = escape(code)
    tg = escape(TG_URL, quote=True)
    vk = escape(VK_URL, quote=True)
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Cache-Control" content="no-store, no-cache, must-revalidate">
  <title>Электронный сертификат · Moscow StandUp Show</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Manrope:wght@500;600;700&family=Pacifico&display=swap" rel="stylesheet">
  <style>
    :root {{
      --bg0: #070708;
      --gold: #e8c56a;
      --gold-deep: #c9a227;
      --text: #f7f3ea;
      --muted: #d2c4b0;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; color: var(--text);
      font-family: Manrope, sans-serif;
      background:
        radial-gradient(ellipse 90% 55% at 50% 100%, rgba(180, 30, 45, .45) 0%, transparent 55%),
        radial-gradient(ellipse 70% 40% at 50% 0%, rgba(80, 10, 20, .55) 0%, transparent 50%),
        linear-gradient(180deg, #12080c 0%, var(--bg0) 45%, #14060a 100%);
    }}
    main {{
      width: min(440px, calc(100% - 32px)); margin: 0 auto; padding: 40px 0 72px;
    }}
    .brand {{
      margin: 0 0 18px; font-family: Pacifico, cursive; font-size: 22px;
      color: var(--gold); line-height: 1.2;
    }}
    h1 {{
      margin: 0 0 14px; font-size: clamp(26px, 7vw, 36px); font-weight: 700;
      line-height: 1.15;
    }}
    .lead {{
      margin: 0 0 22px; font-size: 16px; line-height: 1.45; color: var(--muted);
    }}
    .code {{
      margin: 0 0 22px; padding: 18px 16px; border-radius: 16px; text-align: center;
      border: 1px solid rgba(232, 197, 106, .35);
      background: rgba(0, 0, 0, .28);
    }}
    .code span {{
      display: block; font-size: 12px; letter-spacing: .08em; color: #b9a994;
      text-transform: uppercase; margin-bottom: 8px;
    }}
    .code strong {{
      font-size: 40px; letter-spacing: .06em; color: var(--gold); font-weight: 700;
    }}
    .cta {{
      display: block; width: 100%; min-height: 52px; border-radius: 14px;
      margin: 0 0 12px; padding: 14px 16px; text-align: center;
      text-decoration: none; font: 700 16px Manrope, sans-serif;
    }}
    .cta-tg {{
      background: linear-gradient(180deg, #f0d48a 0%, var(--gold-deep) 100%);
      color: #1a1208;
    }}
    .cta-vk {{
      background: rgba(255,255,255,.06); color: var(--text);
      border: 1px solid rgba(232, 197, 106, .28);
    }}
    .hint {{
      margin: 16px 0 0; font-size: 13px; line-height: 1.4; color: #b9a994;
    }}
  </style>
</head>
<body>
  <main>
    <p class="brand">Moscow StandUp Show</p>
    <h1>Электронный сертификат</h1>
    <p class="lead">Открой бота и напиши номер <b>E-001</b> одним сообщением — пришлём картинку сертификата. Можно несколько раз.</p>
    <div class="code">
      <span>Номер сертификата</span>
      <strong>{shown}</strong>
    </div>
    <a class="cta cta-tg" href="{tg}">Открыть в Telegram</a>
    <a class="cta cta-vk" href="{vk}">Открыть в VK</a>
    <p class="hint">Демо: номер не сгорает, можно заходить и писать E-001 снова.</p>
  </main>
</body>
</html>"""


def _html_response(text: str) -> web.Response:
    return web.Response(
        text=text,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


async def landing_page(request: web.Request) -> web.Response:
    return _html_response(landing_html())


def register_routes(app: web.Application) -> None:
    app.router.add_get("/sertifikat-e", landing_page)
    app.router.add_get("/sertifikat-e/{token}", landing_page)
    # Если nginx открывает только /vk/* — тот же экран.
    app.router.add_get("/vk/sertifikat-e", landing_page)
    app.router.add_get("/vk/sertifikat-e/{token}", landing_page)
