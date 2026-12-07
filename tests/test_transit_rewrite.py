"""Regression cases for rewrite behavior."""
from service.domain import aliases, releases, rewrite, stops, workflow
from tests.transit_setup import DAY, NEXT, Setup, database, rule, stop


class RewriteTests(Setup):
    def setUp(self):
        super().setUp()
        rule(self.db)

    def run_plan(self, text, line=None, day=DAY):
        releases.build(self.db, {"release_id": "rewrite-demo", "service_day": day})
        return rewrite.apply(releases.load(self.db, "rewrite-demo"), text, line)

    def test_fullwidth_query_preserves_original_span(self):
        out = self.run_plan("to Ｏｌｄ　Ｈａｌｌ, please")
        self.assertEqual(out["rewritten"], "to Riverside Exchange, please")
        start, end = out["steps"][0]["span"]
        self.assertEqual(out["query"][start:end], "Ｏｌｄ　Ｈａｌｌ")

    def test_longest_alias_wins(self):
        rule(self.db, "short-hall", phrase="Old")
        self.assertEqual(self.run_plan("Old-Hall")["steps"][0]["rule_ids"], ["old-hall"])

    def test_sentence_boundary_stops_joining_words(self):
        self.assertEqual(self.run_plan("Old. Hall")["rewritten"], "Old. Hall")

    def test_official_name_is_never_rewritten(self):
        self.assertEqual(self.run_plan("Riverside Exchange")["steps"][0]["status"], "official")

    def test_scoped_ambiguity_is_explicit(self):
        stop(self.db, "park-two", "South Exchange", "b2")
        rule(self.db, "south-rule", scope="b2", stop_id="park-two")
        self.assertEqual(self.run_plan("old hall")["steps"][0]["competing_stop_ids"], ["park-one", "park-two"])

    def test_scoped_block_shadows_default(self):
        rule(self.db, "line-block", scope="a1", status="blocked", stop_id=None)
        self.assertEqual(self.run_plan("old hall", "a1")["steps"][0]["status"], "blocked")
