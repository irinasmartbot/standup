"""Демо-страница электронного сертификата не ходит в сеть."""

import unittest

from aiohttp import web

from bot.admin.cert_landing import DEMO_CODE, TG_URL, VK_URL, landing_html, register_routes


class CertLandingTests(unittest.TestCase):
    def test_html_shows_demo_code_and_bot_links(self):
        html = landing_html()
        self.assertIn(DEMO_CODE, html)
        self.assertIn(TG_URL, html)
        self.assertIn("start=certificate_e", html)
        self.assertIn("flow=certificate_e", html)
        self.assertIn(VK_URL, html)
        self.assertIn("Электронный сертификат", html)
        self.assertNotIn("?ref=", html)

    def test_routes_registered(self):
        app = web.Application()
        register_routes(app)
        paths = []
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            paths.append(info.get("path") or info.get("formatter") or "")
        self.assertIn("/sertifikat-e", paths)
        self.assertTrue(any("vf1frwhjz9" in p or "{token}" in p for p in paths))


if __name__ == "__main__":
    unittest.main()
