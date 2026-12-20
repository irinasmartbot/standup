import unittest

from bot.admin.app import _booking_show_sort_key, _user_tickets_html


def _ticket(booking_id: int, date: str, time: str = "20:00") -> dict:
    return {
        "id": booking_id,
        "status": "cancelled",
        "confirmed_at_raw": "2026-12-21 00:41:00+03",
        "event_date": date,
        "event_time": time,
        "format": "residents",
        "location": "Escobar",
        "guests": 3,
    }


class AdminBookingDateSortTests(unittest.TestCase):
    def test_show_sort_uses_calendar_not_day_number(self):
        rows = [
            _ticket(1468, "25.11.2026"),
            _ticket(1776, "21.12.2026"),
            _ticket(207, "23.08.2026"),
            _ticket(1075, "25.10.2026"),
        ]
        ordered = sorted(rows, key=_booking_show_sort_key, reverse=True)
        self.assertEqual([row["id"] for row in ordered], [1776, 1468, 1075, 207])

    def test_user_tickets_carousel_newest_show_first(self):
        html = _user_tickets_html(
            [
                _ticket(1468, "25.11.2026"),
                _ticket(1776, "21.12.2026"),
                _ticket(207, "23.08.2026"),
            ]
        )
        first = html.find("Билет #1776")
        second = html.find("Билет #1468")
        third = html.find("Билет #207")
        self.assertNotEqual(first, -1)
        self.assertNotEqual(second, -1)
        self.assertNotEqual(third, -1)
        self.assertLess(first, second)
        self.assertLess(second, third)


if __name__ == "__main__":
    unittest.main()
