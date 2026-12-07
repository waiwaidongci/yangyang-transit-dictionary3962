"""Regression cases for release behavior."""
from service.domain import aliases, releases, rewrite, stops, workflow
from tests.transit_setup import DAY, NEXT, Setup, database, rule, stop


class ReleaseTests(Setup):
    def setUp(self):
        super().setUp()
        rule(self.db)
        self.first = releases.build(self.db, {"release_id": "early", "service_day": DAY})

    def test_release_is_deterministic(self):
        self.assertEqual(self.first, releases.build(self.db, {"release_id": "early", "service_day": DAY}))

    def test_missing_effective_target_title(self):
        stops.register(self.db, {"stop_id": "bare-stop", "line": "a1", "area": "west"})
        rule(self.db, "bare-rule", phrase="Bare", stop_id="bare-stop")
        with self.assertRaisesRegex(ValueError, "without an effective"):
            releases.build(self.db, {"release_id": "empty-target", "service_day": DAY})

    def test_frozen_bytes_are_not_live(self):
        rule(self.db, status="blocked", stop_id=None, valid_from=NEXT)
        self.assertEqual(releases.load(self.db, "early")["rules"][0]["status"], "active")

    def test_compare_identifies_changed_rule(self):
        rule(self.db, status="blocked", stop_id=None, valid_from=NEXT)
        releases.build(self.db, {"release_id": "late", "service_day": NEXT})
        diff = releases.compare(self.db, {"base_release": "early", "target_release": "late"})
        self.assertEqual(diff["rule_diff"]["changed"], ["old-hall"])

    def test_only_published_is_searchable(self):
        with self.assertRaisesRegex(ValueError, "unavailable"):
            releases.load(self.db, "early", require_public=True)

    def test_collision_with_printed_name_is_rejected(self):
        stop(self.db, "other-stop", "Old Hall")
        with self.assertRaisesRegex(ValueError, "conflicts with the official name"):
            releases.build(self.db, {"release_id": "colliding", "service_day": DAY})

    def test_stale_head_is_rejected(self):
        releases.publish(self.db, {"release_id": "early"})
        with self.assertRaisesRegex(ValueError, "head changed"):
            releases.publish(self.db, {"release_id": "early"})
