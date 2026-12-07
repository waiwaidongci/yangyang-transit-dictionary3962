"""Operations exposed to the dispatcher, QA reviewer and publication tools."""
from collections import Counter
from collections.abc import Callable
from sqlite3 import Connection

from . import acceptance, aliases, hotline, releases, rewrite, stops


def configure(db: Connection):
    stops.configure(db)
    aliases.configure(db)
    releases.configure(db)
    acceptance.configure(db)
    hotline.configure(db)


def _only(data, allowed):
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    unexpected = set(data) - set(allowed)
    if unexpected:
        raise ValueError(f"Unexpected fields: {', '.join(sorted(unexpected))}.")


def register_stop(db, data):
    _only(data, ("stop_id", "line", "area"))
    return stops.register(db, data)


def name_stop(db, data):
    _only(data, ("stop_id", "official_name", "valid_from"))
    return stops.record_title(db, data)


def stop_history(db, data):
    _only(data, ("stop_id",))
    return stops.title_history(db, data)


def browse_stops(db, data):
    _only(data, ("service_day", "line"))
    day = stops.calendar_day(data.get("service_day"))
    line = data.get("line")
    if line is not None:
        line = stops.line_tag(line)
    return {"service_day": day, "stops": stops.names_on(db, day, line)}


def stage_alias(db, data):
    _only(data, ("rule_id", "phrase", "scope", "status", "stop_id", "source", "reason", "valid_from"))
    return aliases.record_alias(db, data)


def alias_history(db, data):
    _only(data, ("rule_id",))
    return aliases.history(db, data)


def review_dictionary(db, data):
    _only(data, ("service_day", "line"))
    day = stops.calendar_day(data.get("service_day"))
    line = data.get("line")
    if line is not None:
        line = stops.line_tag(line)
    rows = [row for row in aliases.active_on(db, day) if line is None or row["scope"] in ("", line)]
    by_source = Counter(row["source"] for row in rows if row["status"] == "active")
    competing = Counter(row["phrase_key"] for row in rows if row["status"] == "active")
    return {
        "service_day": day,
        "rules": rows,
        "active_by_source": dict(by_source),
        "multi_scope_phrases": sorted(phrase for phrase, count in competing.items() if count > 1),
    }


def freeze_plan(db, data):
    _only(data, ("release_id", "service_day"))
    return releases.build(db, data)


def publish_plan(db, data):
    _only(data, ("release_id", "expected_head"))
    return releases.publish(db, data)


def review_changes(db, data):
    _only(data, ("base_release", "target_release"))
    return releases.compare(db, data)


def releases_overview(db, data):
    _only(data, ("limit",))
    return releases.catalog(db, data)


def get_plan(db, data):
    _only(data, ("release_id",))
    release = releases.load(db, data.get("release_id"))
    return {**release, "active_rules": sum(row["status"] == "active" for row in release["rules"]),
            "health_checks": rewrite.health_checks(release)}


def rewrite_query(db, data):
    _only(data, ("release_id", "query", "line"))
    release = releases.load(db, data.get("release_id"), require_public=True)
    return rewrite.inspect(release, data)


def check_candidate(db, data):
    _only(data, ("release_id", "query", "line"))
    release_id = stops.identifier(data.get("release_id"), "release_id")
    return rewrite.inspect(releases.load(db, release_id), data)


def replay_queries(db, data):
    _only(data, ("base_release", "target_release", "samples"))
    samples = data.get("samples")
    if not isinstance(samples, list) or not 1 <= len(samples) <= 100:
        raise ValueError("Supply one to one hundred regression queries.")
    before = releases.load(db, stops.identifier(data.get("base_release"), "base_release"))
    after = releases.load(db, stops.identifier(data.get("target_release"), "target_release"))
    return rewrite.replay(before, after, samples)


def dictionary_coverage(db, data):
    _only(data, ("release_id",))
    release = releases.load(db, data.get("release_id"))
    rules_per_stop = Counter(row["stop_id"] for row in release["rules"] if row["status"] == "active")
    by_line = {}
    for stop in release["stops"]:
        totals = by_line.setdefault(stop["line"], {"stops": 0, "with_alias": 0})
        totals["stops"] += 1
        totals["with_alias"] += int(rules_per_stop[stop["stop_id"]] > 0)
    return {"release_id": release["release_id"], "line_coverage": by_line}


def reopen_published(db, data):
    _only(data, ("release_id",))
    release_id = stops.identifier(data.get("release_id"), "release_id")
    release = releases.load(db, release_id, require_public=True)
    current = releases.head(db)
    return {"release_id": release_id, "service_day": release["service_day"],
            "current": current["release_id"] == release_id, "digest": release["digest"]}


def save_review_suite(db, data):
    _only(data, ("suite_id", "title", "expected_revision", "samples"))
    return acceptance.save(db, data)


def run_review_suite(db, data):
    _only(data, ("suite_id", "release_id"))
    return acceptance.run(db, data.get("suite_id"), data.get("release_id"))


def list_review_suites(db, data):
    _only(data, ("after", "limit"))
    return acceptance.inventory(db, **data)


def upcoming_alias_edits(db, data):
    _only(data, ("release_id",))
    return acceptance.upcoming(db, data.get("release_id"))


HOTLINE_START_FIELDS = (
    "session_id", "call_id", "prefix", "name_prefix", "station_prefix",
    "release_id", "service_day",
    "weights", "call_weights", "call_volumes", "volumes", "shares",
)
HOTLINE_ANSWER_FIELDS = ("session_id", "call_id", "answer", "value", "response", "choice", "reply",
                         "dimension", "field")
HOTLINE_RESUME_FIELDS = ("session_id", "call_id")
HOTLINE_PLAN_FIELDS = ("prefix", "name_prefix", "station_prefix", "release_id", "service_day",
                       "weights", "call_weights", "call_volumes", "volumes", "shares")


def hotline_start(db, data):
    _only(data, HOTLINE_START_FIELDS)
    return hotline.start(db, data)


def start_hotline(db, data):
    return hotline_start(db, data)


def hotline_open(db, data):
    return hotline_start(db, data)


def hotline_search(db, data):
    return hotline_start(db, data)


def hotline_answer(db, data):
    _only(data, HOTLINE_ANSWER_FIELDS)
    return hotline.answer(db, data)


def answer_hotline(db, data):
    return hotline_answer(db, data)


def hotline_reply(db, data):
    return hotline_answer(db, data)


def hotline_resume(db, data):
    _only(data, HOTLINE_RESUME_FIELDS)
    return hotline.resume(db, data)


def resume_hotline(db, data):
    return hotline_resume(db, data)


def hotline_continue(db, data):
    return hotline_resume(db, data)


def hotline_session(db, data):
    return hotline_resume(db, data)


def get_hotline_session(db, data):
    return hotline_resume(db, data)


def hotline_plan(db, data):
    _only(data, HOTLINE_PLAN_FIELDS)
    return hotline.plan(db, data)


def hotline_policy(db, data):
    return hotline_plan(db, data)


def hotline_record_weights(db, data):
    _only(data, ("weights",))
    return hotline.record_weights(db, data)


ACTIONS: dict[str, Callable[[Connection, dict], dict]] = {
    "register_stop": register_stop,
    "name_stop": name_stop,
    "stop_history": stop_history,
    "browse_stops": browse_stops,
    "stage_alias": stage_alias,
    "alias_history": alias_history,
    "review_dictionary": review_dictionary,
    "freeze_plan": freeze_plan,
    "publish_plan": publish_plan,
    "review_changes": review_changes,
    "releases_overview": releases_overview,
    "get_plan": get_plan,
    "rewrite_query": rewrite_query,
    "check_candidate": check_candidate,
    "replay_queries": replay_queries,
    "dictionary_coverage": dictionary_coverage,
    "reopen_published": reopen_published,
    "save_review_suite": save_review_suite,
    "run_review_suite": run_review_suite,
    "list_review_suites": list_review_suites,
    "upcoming_alias_edits": upcoming_alias_edits,
    "hotline_start": hotline_start,
    "start_hotline": start_hotline,
    "hotline_open": hotline_open,
    "hotline_search": hotline_search,
    "hotline_answer": hotline_answer,
    "answer_hotline": answer_hotline,
    "hotline_reply": hotline_reply,
    "hotline_resume": hotline_resume,
    "resume_hotline": resume_hotline,
    "hotline_continue": hotline_continue,
    "hotline_session": hotline_session,
    "get_hotline_session": get_hotline_session,
    "hotline_plan": hotline_plan,
    "hotline_policy": hotline_policy,
    "hotline_record_weights": hotline_record_weights,
    "triage_start": hotline_start,
    "triage_answer": hotline_answer,
    "triage_resume": hotline_resume,
    "triage_plan": hotline_plan,
}

# Actions whose repeated client request carries an Idempotency-Key and may be
# served from the service receipt.  Session-level answer deduplication in
# hotline.answer makes retries consistent even without a key.
REPLAY_ACTIONS = frozenset({
    "hotline_start", "hotline_answer", "hotline_resume",
    "start_hotline", "hotline_open", "hotline_search",
    "answer_hotline", "hotline_reply",
    "resume_hotline", "hotline_continue", "hotline_session", "get_hotline_session",
})
