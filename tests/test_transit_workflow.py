"""Regression cases for workflow behavior."""
import json
from pathlib import Path
from service.domain import aliases, releases, rewrite, stops, workflow
from tests.transit_setup import DAY, NEXT, Setup, database, rule, stop


class WorkflowTests(Setup):
    def test_idempotent_configure(self):
        workflow.configure(self.db)
        self.assertEqual(len(stops.names_on(self.db, DAY)), 1)

    def test_unexpected_fields_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unexpected fields"):
            workflow.rewrite_query(self.db, {"text": "old hall"})

    def test_empty_regression_set_rejected(self):
        with self.assertRaisesRegex(ValueError, "one to one hundred"):
            workflow.replay_queries(self.db, {"samples": []})

    def test_draft_and_live_result_have_same_fields(self):
        rule(self.db)
        workflow.freeze_plan(self.db, {"release_id": "early", "service_day": DAY})
        preview = workflow.check_candidate(self.db, {"release_id": "early", "query": "old hall"})
        workflow.publish_plan(self.db, {"release_id": "early"})
        self.assertEqual(preview, workflow.rewrite_query(self.db, {"query": "old hall"}))

    def test_demo_steps_use_domain_actions(self):
        other = database()
        self.addCleanup(other.close)
        steps = json.loads((Path(__file__).parents[1] / "fixtures/demo.json").read_text())
        for step in steps:
            with self.subTest(action=step["action"]):
                result = workflow.ACTIONS[step["action"]](other, step["data"])
                self.assertEqual({key: result[key] for key in step["expect"]}, step["expect"])
