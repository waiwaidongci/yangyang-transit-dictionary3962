"""Regression cases for aliases behavior."""
from service.domain import aliases, releases, rewrite, stops, workflow
from tests.transit_setup import DAY, NEXT, Setup, database, rule, stop


class AliasesTests(Setup):
    def test_fullwidth_alias_canonicalized(self):
        self.assertEqual(rule(self.db, phrase="Ｏｌｄ　Ｈａｌｌ")["phrase_key"], "old hall")

    def test_alias_normalized_collision_rejected(self):
        rule(self.db)
        with self.assertRaisesRegex(ValueError, "another alias"):
            rule(self.db, "copy-rule", phrase="old hall")

    def test_scoped_alias_checks_target_line(self):
        with self.assertRaisesRegex(ValueError, "target a stop on that line"):
            rule(self.db, scope="b2")

    def test_blocked_alias_rejects_target(self):
        with self.assertRaisesRegex(ValueError, "cannot have a stop"):
            rule(self.db, status="blocked")

    def test_future_block_preserves_history(self):
        rule(self.db)
        rule(self.db, status="blocked", stop_id=None, valid_from=NEXT)
        self.assertEqual(aliases.active_on(self.db, DAY)[0]["status"], "active")
        self.assertEqual(aliases.active_on(self.db, NEXT)[0]["status"], "blocked")
        self.assertEqual(len(aliases.history(self.db, {"rule_id": "old-hall"})["edits"]), 2)

    def test_alias_vocabulary_boundary(self):
        with self.assertRaisesRegex(ValueError, "eight"):
            aliases.phrase_key("one two three four five six seven eight nine")
