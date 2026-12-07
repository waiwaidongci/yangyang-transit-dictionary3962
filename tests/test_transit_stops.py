"""Regression cases for stops behavior."""
from service.domain import aliases, releases, rewrite, stops, workflow
from tests.transit_setup import DAY, NEXT, Setup, database, rule, stop


class StopsTests(Setup):
    def test_repeat_registration(self):
        self.assertFalse(stops.register(self.db, {"stop_id": "park-one", "line": "a1", "area": "west"})["created"])

    def test_line_mutation_rejected(self):
        with self.assertRaisesRegex(ValueError, "original line"):
            stops.register(self.db, {"stop_id": "park-one", "line": "b2", "area": "west"})

    def test_rename_has_inclusive_boundary(self):
        stops.record_title(self.db, {"stop_id": "park-one", "official_name": "New River", "valid_from": NEXT})
        self.assertEqual(stops.names_on(self.db, DAY)[0]["official_name"], "Riverside Exchange")
        self.assertEqual(stops.names_on(self.db, NEXT)[0]["official_name"], "New River")

    def test_bad_calendar_day(self):
        with self.assertRaises(ValueError):
            stops.calendar_day("2026-02-30")

    def test_future_name_absent_from_old_search(self):
        self.assertEqual(stops.names_on(self.db, "2026-09-19"), [])

    def test_filter_uses_normalized_line(self):
        other = stops.line_tag(" Ａ１ ")
        self.assertEqual(stops.names_on(self.db, DAY, other)[0]["stop_id"], "park-one")
