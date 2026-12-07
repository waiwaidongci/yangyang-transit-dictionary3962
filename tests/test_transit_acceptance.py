from service.domain import acceptance, releases
from tests.transit_setup import DAY, NEXT, Setup, rule


class AcceptanceTests(Setup):
    def setUp(self):
        super().setUp()
        rule(self.db)
        releases.build(self.db, {"service_day": DAY, "release_id": "plan-a"})
        rule(self.db, status="blocked", stop_id=None, valid_from=NEXT)
        releases.build(self.db, {"service_day": NEXT, "release_id": "plan-b"})

    def suite(self, **patch):
        return {"suite_id": "desk-set", "title": "West terminal reference", "expected_revision": 0,
                "samples": [{"case_id": "market-alias", "query": "Old Hall", "line": "a1",
                             "expected_rewrite": "Riverside Exchange", "expected_statuses": ["expanded"],
                             "expected_stop_ids": ["park-one"]}], **patch}

    def test_sample_passes_for_its_original_edition(self):
        acceptance.save(self.db, self.suite())
        result = acceptance.run(self.db, "desk-set", "plan-a")
        self.assertTrue(result["passed"])
        self.assertTrue(result["release_digest"])
        self.assertEqual(result["cases_by_line"], {"a1": 1})

    def test_sample_catches_planned_block_in_second_edition(self):
        acceptance.save(self.db, self.suite())
        result = acceptance.run(self.db, "desk-set", "plan-b")
        self.assertEqual(result["failed_cases"], ["market-alias"])
        self.assertEqual(result["results"][0]["differences"], ["rewritten", "statuses", "stop_ids"])

    def test_review_edits_use_revision_guard(self):
        acceptance.save(self.db, self.suite())
        with self.assertRaisesRegex(ValueError, "stale"):
            acceptance.save(self.db, self.suite(title="Outdated"))
        result = acceptance.save(self.db, self.suite(title="Current", expected_revision=1))
        self.assertEqual(result["revision"], 2)

    def test_duplicate_case_id_is_rejected(self):
        suite = self.suite()
        suite["samples"] *= 2
        with self.assertRaisesRegex(ValueError, "repeat"):
            acceptance.save(self.db, suite)

    def test_upcoming_edits_describe_frozen_release_day(self):
        report = acceptance.upcoming(self.db, "plan-a")
        self.assertEqual(report["changes_by_day"], {NEXT: 1})
        self.assertEqual(report["upcoming_changes"][0]["status"], "blocked")
        self.assertFalse(report["upcoming_changes"][0]["new_rule"])
        self.assertEqual(acceptance.upcoming(self.db, "plan-b")["upcoming_changes"], [])

    def test_review_suite_inventory_pages_through_suites(self):
        acceptance.save(self.db, self.suite())
        acceptance.save(self.db, self.suite(suite_id="east-set"))
        first = acceptance.inventory(self.db, limit=1)
        self.assertEqual(first["next_after"], "desk-set")
        tail = acceptance.inventory(self.db, after=first["next_after"])
        self.assertEqual(tail["suites"][0]["suite_id"], "east-set")
        self.assertEqual(tail["suites"][0]["case_count"], 1)
        self.assertIsNone(tail["next_after"])
