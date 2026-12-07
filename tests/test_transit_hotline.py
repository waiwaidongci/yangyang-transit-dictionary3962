"""Hotline triage: policy choice, session recovery, edition drift and retries."""
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain import hotline, releases, stops, workflow
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests.transit_setup import DAY, NEXT, Setup, rule

ROOT = Path(__file__).parents[1]
HOTLINE_FIXTURE = ROOT / "fixtures" / "hotline.json"

# The four stations from the hotline brief: one East station carrying 80% of
# calls, three West stations; lines jia/yi each hold two stations.
GEOMETRY = [
    ("qwan-east", "jia", "east", "琼湾东站", 0.8),
    ("qwan-west-1", "jia", "west", "琼湾西站", 0.08),
    ("qwan-west-2", "yi", "west", "琼湾桥站", 0.06),
    ("qwan-west-3", "yi", "west", "琼湾广场站", 0.06),
]
WEIGHTS = {stop_id: weight for stop_id, _, _, _, weight in GEOMETRY}


def seed_geometry(db, day=DAY):
    for stop_id, line, area, name, _ in GEOMETRY:
        stops.register(db, {"stop_id": stop_id, "line": line, "area": area})
        stops.record_title(db, {"stop_id": stop_id, "official_name": name, "valid_from": day})


def start_call(db, session_id="call-1", **patch):
    data = {"session_id": session_id, "prefix": "琼湾", "service_day": DAY, "weights": WEIGHTS}
    data.update(patch)
    return workflow.hotline_start(db, data)


class PolicyChoiceTests(Setup):
    def setUp(self):
        super().setUp()
        seed_geometry(self.db)

    def test_area_question_wins_because_east_branch_is_one_weighted_station(self):
        result = start_call(self.db)
        self.assertEqual(result["phase"], "asking")
        self.assertEqual(result["chosen_dimension"], "area")
        question = result["question"]
        self.assertEqual(question["dimension"], "area")
        self.assertIn("东区", question["prompt"])
        self.assertIn("西区", question["prompt"])

        scores = question["evaluations"]
        area = scores["area"]
        line = scores["line"]
        self.assertAlmostEqual(area["direct_share"], 0.8)
        self.assertEqual(area["singleton_group_count"], 1)
        self.assertEqual(area["max_group_size"], 3)
        self.assertEqual(area["worst_list_size"], 3)
        self.assertEqual(line["direct_share"], 0.0)
        self.assertEqual(line["max_group_size"], 2)
        self.assertEqual(line["worst_list_size"], 2)

        options = {option["value"]: option for option in question["options"]}
        self.assertEqual(options["east"]["label"], "东区")
        self.assertEqual(options["east"]["stop_ids"], ["qwan-east"])
        self.assertAlmostEqual(options["east"]["weight"], 0.8)
        self.assertEqual(options["west"]["label"], "西区")
        self.assertEqual(options["west"]["stop_count"], 3)
        self.assertEqual(options["west"]["stop_ids"],
                         ["qwan-west-1", "qwan-west-2", "qwan-west-3"])

        line_options = {option["value"]: option for option in line["groups"]}
        self.assertEqual(line_options["jia"]["stop_ids"], ["qwan-east", "qwan-west-1"])
        self.assertEqual(line_options["yi"]["stop_ids"], ["qwan-west-2", "qwan-west-3"])

    def test_policy_is_deterministic_and_matches_pure_function(self):
        catalog, candidates = hotline.search_candidates(
            self.db, "琼湾", service_day=DAY, weights=WEIGHTS)
        self.assertEqual(len(candidates), 4)
        self.assertEqual(hotline.choose_dimension(candidates), "area")
        again = workflow.hotline_plan(self.db, {"prefix": "琼湾", "service_day": DAY,
                                               "weights": WEIGHTS})
        self.assertEqual(again["chosen_dimension"], "area")
        self.assertEqual([c["stop_id"] for c in again["candidates"]],
                         ["qwan-east", "qwan-west-1", "qwan-west-2", "qwan-west-3"])

    def test_equal_weights_still_choose_area(self):
        result = workflow.hotline_start(self.db, {"session_id": "equal", "prefix": "琼湾",
                                                   "service_day": DAY})
        self.assertEqual(result["chosen_dimension"], "area")
        self.assertAlmostEqual(result["question"]["evaluations"]["area"]["direct_share"], 0.25)

    def test_prefix_normalization_accepts_fullwidth_and_case(self):
        self.assertTrue(hotline.name_matches("Ｏｌｄ Ｍill Riverside", "old mill"))
        self.assertTrue(hotline.name_matches("琼湾东站", " 琼 湾 "))
        self.assertFalse(hotline.name_matches("海港广场站", "琼湾"))

    def test_weight_profile_table_drives_scoring(self):
        workflow.hotline_record_weights(self.db, {"weights": WEIGHTS})
        result = workflow.hotline_start(self.db, {"session_id": "profile", "prefix": "琼湾",
                                                   "service_day": DAY})
        self.assertAlmostEqual(result["question"]["evaluations"]["area"]["direct_share"], 0.8)
        with self.assertRaisesRegex(ValueError, "non-negative"):
            workflow.hotline_record_weights(self.db, {"weights": {"qwan-east": -1}})
        with self.assertRaisesRegex(ValueError, "Unknown stop"):
            workflow.hotline_record_weights(self.db, {"weights": {"ghost": 1}})


class SessionFlowTests(Setup):
    def setUp(self):
        super().setUp()
        seed_geometry(self.db)

    def test_east_answer_reports_the_single_station(self):
        start_call(self.db)
        result = workflow.hotline_answer(self.db, {"session_id": "call-1", "answer": "东区"})
        self.assertEqual(result["phase"], "report")
        self.assertEqual(result["status"], "report")
        outcome = result["outcome"]
        self.assertEqual(outcome["status"], "report")
        self.assertEqual(outcome["state"], "resolved")
        self.assertTrue(outcome["resolved"])
        self.assertEqual(outcome["stop"]["stop_id"], "qwan-east")
        self.assertEqual(outcome["names"], ["琼湾东站"])
        self.assertIn("琼湾东站", outcome["message"])

    def test_west_answer_reads_three_names_in_weight_order(self):
        start_call(self.db, "call-west")
        result = workflow.hotline_answer(self.db, {"session_id": "call-west", "answer": "west"})
        self.assertEqual(result["phase"], "choose")
        outcome = result["outcome"]
        self.assertEqual(outcome["status"], "choose")
        self.assertEqual(outcome["state"], "ambiguous")
        self.assertFalse(outcome["resolved"])
        self.assertEqual(outcome["candidate_count"], 3)
        self.assertEqual([station["stop_id"] for station in outcome["stations"]],
                         ["qwan-west-1", "qwan-west-2", "qwan-west-3"])
        self.assertEqual(outcome["names"], ["琼湾西站", "琼湾桥站", "琼湾广场站"])
        self.assertEqual(len(outcome["names"]), 3)

    def test_chinese_and_alias_answers_are_equivalent(self):
        for index, answer in enumerate(("西区", "西", "West", "W", "west")):
            session = f"alias-{index}"
            start_call(self.db, session)
            result = workflow.hotline_answer(self.db, {"session_id": session, "answer": answer})
            self.assertEqual(result["phase"], "choose", msg=answer)
            self.assertEqual([s["stop_id"] for s in result["outcome"]["stations"]],
                             ["qwan-west-1", "qwan-west-2", "qwan-west-3"])

    def test_retry_of_same_answer_is_consistent(self):
        start_call(self.db)
        first = workflow.hotline_answer(self.db, {"session_id": "call-1", "answer": "东区"})
        second = workflow.hotline_answer(self.db, {"session_id": "call-1", "answer": "东区"})
        self.assertTrue(second["retry"])
        self.assertEqual(second["outcome"], first["outcome"])
        self.assertEqual(second["phase"], first["phase"])
        # Same semantic answer written differently also replays the result.
        third = workflow.hotline_answer(self.db, {"session_id": "call-1", "answer": "east"})
        self.assertTrue(third["retry"])
        self.assertEqual(third["outcome"], first["outcome"])

    def test_different_answer_after_answer_is_rejected(self):
        start_call(self.db, "call-x")
        workflow.hotline_answer(self.db, {"session_id": "call-x", "answer": "东区"})
        with self.assertRaisesRegex(ValueError, "already answered"):
            workflow.hotline_answer(self.db, {"session_id": "call-x", "answer": "西区"})

    def test_interrupted_call_resumes_the_same_pending_question(self):
        started = start_call(self.db, "resume-me")
        resumed = workflow.hotline_resume(self.db, {"session_id": "resume-me"})
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["phase"], "asking")
        self.assertEqual(resumed["question"], started["question"])
        self.assertTrue(resumed["recovery"]["pending_question"])
        # The alias action names reach the same session.
        via_alias = workflow.ACTIONS["get_hotline_session"](self.db, {"session_id": "resume-me"})
        self.assertEqual(via_alias["question"]["dimension"], "area")

    def test_resume_after_answer_returns_the_result(self):
        start_call(self.db, "done-me")
        answered = workflow.hotline_answer(self.db, {"session_id": "done-me", "answer": "东区"})
        resumed = workflow.hotline_resume(self.db, {"session_id": "done-me"})
        self.assertEqual(resumed["phase"], "report")
        self.assertEqual(resumed["outcome"], answered["outcome"])
        self.assertFalse(resumed["recovery"]["pending_question"])

    def test_unknown_session_and_bad_answer_are_business_errors(self):
        with self.assertRaisesRegex(ValueError, "Unknown hotline session"):
            workflow.hotline_answer(self.db, {"session_id": "ghost", "answer": "东区"})
        with self.assertRaisesRegex(ValueError, "Unknown hotline session"):
            workflow.hotline_resume(self.db, {"session_id": "ghost"})
        start_call(self.db, "bad-answer")
        with self.assertRaisesRegex(ValueError, "does not match"):
            workflow.hotline_answer(self.db, {"session_id": "bad-answer", "answer": "北区"})
        with self.assertRaisesRegex(ValueError, "answer is required"):
            workflow.hotline_answer(self.db, {"session_id": "bad-answer"})

    def test_empty_prefix_match_asks_for_rescan(self):
        result = workflow.hotline_start(self.db, {"session_id": "empty-search",
                                                 "prefix": "完全不存在的站名开头"})
        self.assertEqual(result["phase"], "empty")
        self.assertIsNone(result["question"])
        self.assertEqual(result["outcome"]["status"], "empty")
        self.assertEqual(result["outcome"]["action"], "search_again")

    def test_single_prefix_match_reports_immediately_without_question(self):
        result = workflow.hotline_start(self.db, {"session_id": "single", "prefix": "琼湾东",
                                                   "service_day": DAY})
        self.assertEqual(result["phase"], "report")
        self.assertIsNone(result["question"])
        self.assertEqual(result["outcome"]["stop"]["stop_id"], "qwan-east")

    def test_start_with_existing_session_id_is_idempotent(self):
        first = start_call(self.db, "same-id")
        second = start_call(self.db, "same-id")
        self.assertEqual(second["session_id"], first["session_id"])
        self.assertEqual(second["question"], first["question"])
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM hotline_session").fetchone()[0], 1)

    def test_unexpected_fields_rejected_by_workflow_contract(self):
        with self.assertRaisesRegex(ValueError, "Unexpected fields"):
            workflow.hotline_start(self.db, {"session_id": "x", "prefix": "琼湾", "bogus": 1})
        with self.assertRaisesRegex(ValueError, "Unexpected fields"):
            workflow.hotline_answer(self.db, {"session_id": "x", "answer": "东区", "extra": 1})

    def test_call_id_and_name_prefix_aliases_with_chinese_area(self):
        stops.register(self.db, {"stop_id": "cn-a", "line": "jia", "area": "东区"})
        stops.record_title(self.db, {"stop_id": "cn-a", "official_name": "临海一号站",
                                     "valid_from": DAY})
        stops.register(self.db, {"stop_id": "cn-b", "line": "yi", "area": "西区"})
        stops.record_title(self.db, {"stop_id": "cn-b", "official_name": "临海二号站",
                                     "valid_from": DAY})
        result = workflow.hotline_start(
            self.db, {"call_id": "call-alias", "name_prefix": "临海", "service_day": DAY})
        self.assertEqual(result["session_id"], "call-alias")
        self.assertEqual(result["chosen_dimension"], "area")
        self.assertEqual({option["label"] for option in result["question"]["options"]},
                         {"东区", "西区"})
        answered = workflow.hotline_answer(self.db, {"call_id": "call-alias", "answer": "东"})
        self.assertEqual(answered["phase"], "report")
        self.assertEqual(answered["outcome"]["stop"]["stop_id"], "cn-a")
        resumed = workflow.hotline_resume(self.db, {"call_id": "call-alias"})
        self.assertEqual(resumed["phase"], "report")


class EditionDriftTests(Setup):
    def setUp(self):
        super().setUp()
        seed_geometry(self.db)
        # The shared review alias keeps every frozen release publishable.
        rule(self.db)
        releases.build(self.db, {"release_id": "v1", "service_day": DAY})
        releases.publish(self.db, {"release_id": "v1"})

    def _publish_edition_two(self):
        # One original West station is renamed away from the shared prefix and a
        # brand-new prefix-matching station joins the dictionary.
        stops.record_title(self.db, {"stop_id": "qwan-west-3",
                                     "official_name": "海港广场站", "valid_from": NEXT})
        stops.register(self.db, {"stop_id": "qwan-new", "line": "yi", "area": "west"})
        stops.record_title(self.db, {"stop_id": "qwan-new",
                                     "official_name": "琼湾新港站", "valid_from": NEXT})
        releases.build(self.db, {"release_id": "v2", "service_day": NEXT})
        releases.publish(self.db, {"release_id": "v2", "expected_head": "v1"})

    def test_edition_change_keeps_only_original_candidates_still_matching(self):
        started = workflow.hotline_start(
            self.db, {"session_id": "drift", "prefix": "琼湾", "weights": WEIGHTS})
        self.assertEqual(started["release_id"], "v1")
        self.assertEqual([c["stop_id"] for c in started["candidates"]],
                         ["qwan-east", "qwan-west-1", "qwan-west-2", "qwan-west-3"])

        self._publish_edition_two()

        answered = workflow.hotline_answer(self.db, {"session_id": "drift", "answer": "西区"})
        self.assertEqual(answered["dictionary_release_id"], "v2")
        self.assertEqual(answered["phase"], "choose")
        survivor_ids = [s["stop_id"] for s in answered["outcome"]["stations"]]
        # Renamed qwan-west-3 is dropped; the new qwan-new is never added.
        self.assertEqual(survivor_ids, ["qwan-west-1", "qwan-west-2"])
        self.assertEqual(answered["outcome"]["names"], ["琼湾西站", "琼湾桥站"])

        retried = workflow.hotline_answer(self.db, {"session_id": "drift", "answer": "西区"})
        self.assertTrue(retried["retry"])
        self.assertEqual([s["stop_id"] for s in retried["outcome"]["stations"]], survivor_ids)

    def test_drift_to_zero_survivors_asks_for_rescan_and_retry_stays_empty(self):
        workflow.hotline_start(self.db, {"session_id": "drift-empty", "prefix": "琼湾",
                                         "release_id": "v1", "weights": WEIGHTS})
        for stop_id, new_name in (("qwan-west-1", "海港西站"), ("qwan-west-2", "海港桥站"),
                                  ("qwan-west-3", "海港广场站")):
            stops.record_title(self.db, {"stop_id": stop_id, "official_name": new_name,
                                         "valid_from": NEXT})
        releases.build(self.db, {"release_id": "v2", "service_day": NEXT})
        releases.publish(self.db, {"release_id": "v2", "expected_head": "v1"})

        answered = workflow.hotline_answer(self.db, {"session_id": "drift-empty", "answer": "西区"})
        self.assertEqual(answered["phase"], "empty")
        self.assertEqual(answered["outcome"]["status"], "empty")
        self.assertEqual(answered["outcome"]["action"], "search_again")

        retried = workflow.hotline_answer(self.db, {"session_id": "drift-empty", "answer": "西区"})
        self.assertTrue(retried["retry"])
        self.assertEqual(retried["outcome"], answered["outcome"])

    def test_anchored_edition_is_used_when_caller_pins_release(self):
        # Start pinned to v1 even though v2 becomes the head later; the answer
        # re-validates names against the current head per the drift rule.
        workflow.hotline_start(self.db, {"session_id": "pinned", "prefix": "琼湾",
                                         "release_id": "v1"})
        self._publish_edition_two()
        answered = workflow.hotline_answer(self.db, {"session_id": "pinned", "answer": "东区"})
        self.assertEqual(answered["phase"], "report")
        self.assertEqual(answered["outcome"]["stop"]["stop_id"], "qwan-east")
        self.assertEqual(answered["outcome"]["stop"]["name"], "琼湾东站")


class ApplicationAndHttpContracts(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "hotline.sqlite3"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS)

    def seed(self):
        with self.app.storage.connection() as db:
            seed_geometry(db)

    def test_idempotent_answer_receipt_returns_same_report(self):
        self.seed()
        start_body, start_replayed = self.app.dispatch(
            "hotline_start", {"session_id": "app-call", "prefix": "琼湾",
                              "service_day": DAY, "weights": WEIGHTS}, "start-key")
        self.assertFalse(start_replayed)
        self.assertEqual(start_body["chosen_dimension"], "area")
        first, first_replayed = self.app.dispatch(
            "hotline_answer", {"session_id": "app-call", "answer": "东区"}, "answer-key")
        second, second_replayed = self.app.dispatch(
            "hotline_answer", {"session_id": "app-call", "answer": "东区"}, "answer-key")
        self.assertFalse(first_replayed)
        self.assertTrue(second_replayed)
        self.assertEqual(second, first)
        # A conflicting payload under the same key is a 409.
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("hotline_answer",
                              {"session_id": "app-call", "answer": "西区"}, "answer-key")
        self.assertEqual(caught.exception.status, 409)

    def test_session_survives_application_restart(self):
        self.seed()
        self.app.dispatch("hotline_start", {"session_id": "restart-call", "prefix": "琼湾",
                                            "service_day": DAY, "weights": WEIGHTS})
        restarted = Application(self.path, workflow.configure, workflow.ACTIONS)
        resumed = restarted.dispatch("hotline_resume", {"session_id": "restart-call"})[0]
        self.assertEqual(resumed["phase"], "asking")
        self.assertEqual(resumed["question"]["dimension"], "area")
        answered = restarted.dispatch(
            "hotline_answer", {"session_id": "restart-call", "answer": "西区"})[0]
        self.assertEqual(answered["phase"], "choose")
        self.assertEqual(len(answered["outcome"]["stations"]), 3)

    def test_http_flow_with_idempotency_header(self):
        self.seed()
        api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(api.server_close)
        worker = Thread(target=api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(api.shutdown)

        def post(action, body, key=None):
            conn = HTTPConnection(*api.server_address, timeout=3)
            self.addCleanup(conn.close)
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Idempotency-Key"] = key
            conn.request("POST", f"/v1/actions/{action}", json.dumps(body).encode(), headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, body = post("hotline_start",
                            {"session_id": "http-call", "prefix": "琼湾",
                             "service_day": DAY, "weights": WEIGHTS}, "http-start")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["chosen_dimension"], "area")
        status, body = post("hotline_answer", {"session_id": "http-call", "answer": "东区"},
                            "http-answer")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["phase"], "report")
        self.assertFalse(body["replayed"])
        status, replay = post("hotline_answer", {"session_id": "http-call", "answer": "东区"},
                              "http-answer")
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["result"], body["result"])

        status, actions = self._get_actions(api)
        self.assertEqual(status, 200)
        self.assertIn("hotline_start", actions["actions"])
        self.assertIn("hotline_answer", actions["actions"])
        self.assertIn("hotline_resume", actions["actions"])

    def _get_actions(self, api):
        conn = HTTPConnection(*api.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("GET", "/v1/actions")
        response = conn.getresponse()
        return response.status, json.loads(response.read())


class HotlineFixtureScenario(unittest.TestCase):
    def test_hotline_fixture_replays_all_steps(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hotline-scenario.sqlite3"
            app = Application(path, workflow.configure, workflow.ACTIONS)
            steps = load_steps(HOTLINE_FIXTURE)
            result = play(app, steps)
            self.assertEqual(result["passed"], len(steps))
            self.assertTrue(app.recent_actions())

    def test_cli_runs_hotline_fixture(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "cli-hotline.sqlite3"
            completed = subprocess.run(
                [sys.executable, "-m", "service", "--db", str(db_path),
                 "demo", "--scenario", str(HOTLINE_FIXTURE)],
                cwd=ROOT, check=False, capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0, msg=completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["passed"], 23)

    def test_cli_help_lists_hotline_actions(self):
        completed = subprocess.run([sys.executable, "-m", "service", "--help"],
                                   cwd=ROOT, check=True, capture_output=True, text=True)
        for name in ("hotline_start", "hotline_answer", "hotline_resume", "hotline_plan"):
            self.assertIn(name, completed.stdout)


if __name__ == "__main__":
    unittest.main()
