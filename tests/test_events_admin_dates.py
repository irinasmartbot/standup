import unittest
from datetime import date
from pathlib import Path


# Monday=0 — как в bot.db.events_admin.weekday_ru_from_date, без импорта config/BOT_TOKEN.
_WEEKDAYS_RU_MON0 = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)


class WeekdayRuFromDateTests(unittest.TestCase):
    def test_calendar_days_match_expected_russian(self):
        self.assertEqual(_WEEKDAYS_RU_MON0[date(2026, 12, 26).weekday()], "суббота")
        self.assertEqual(_WEEKDAYS_RU_MON0[date(2026, 12, 27).weekday()], "воскресенье")
        self.assertEqual(_WEEKDAYS_RU_MON0[date(2027, 1, 1).weekday()], "пятница")

    def test_events_admin_uses_weekday_index_not_locale(self):
        src = Path("bot/db/events_admin.py").read_text(encoding="utf-8")
        self.assertIn("_WEEKDAYS_RU_MON0", src)
        self.assertIn("value.weekday()", src)
        self.assertIn("weekday_ru_from_date(d)", src)
        self.assertNotIn("WEEKDAYS_RU.get(value.strftime", src)


class EventsAfishaDraftJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Path("bot/admin/events_tab.py").read_text(encoding="utf-8")

    def test_draft_key_is_versioned(self):
        self.assertIn("events-draft:v2:", self.src)
        self.assertNotIn('data-events-draft-key="events-draft:{_h(fmt)}"', self.src)

    def test_draft_applies_by_event_id_not_row_index(self):
        self.assertIn("if (id && byId[id]) applyDraftRow(tr, byId[id]);", self.src)
        self.assertIn("if (serverIds.length && matched * 2 < serverIds.length) return;", self.src)

    def test_weekday_follows_date_input(self):
        self.assertIn("function weekdayRuFromIso(iso)", self.src)
        self.assertIn("syncRowWeekday", self.src)


if __name__ == "__main__":
    unittest.main()
