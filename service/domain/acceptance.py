"""Keep a repeatable acceptance suite for service-day publication reviews."""
from collections import Counter
import json

from . import aliases, releases, rewrite, stops

STATUSES = ("official", "expanded", "ambiguous", "blocked", "unchanged")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS rewrite_suite (
            suite_id TEXT PRIMARY KEY,
            revision INTEGER NOT NULL,
            title TEXT NOT NULL,
            samples TEXT NOT NULL
        )
    """)


def _sample(raw):
    if not isinstance(raw, dict):
        raise ValueError("Review case must be an object.")
    optional = {"line", "expected_stop_ids"}
    required = {"case_id", "query", "expected_rewrite", "expected_statuses"}
    if required - set(raw) or set(raw) - required - optional:
        raise ValueError("Review case has missing or unexpected fields.")
    identifier = stops.identifier(raw["case_id"], "case_id")
    query = raw["query"]
    expected = raw["expected_rewrite"]
    stops.clean_text(query, "query", 240)
    stops.clean_text(expected, "expected_rewrite", 1000)
    states = raw["expected_statuses"]
    if not isinstance(states, list) or len(states) > 100 or any(state not in STATUSES for state in states):
        raise ValueError("Invalid expected rewrite statuses.")
    selectors = raw.get("expected_stop_ids")
    if selectors is not None:
        if not isinstance(selectors, list) or len(selectors) != len(states):
            raise ValueError("Expected stop IDs must correspond to expected steps.")
        for selector in selectors:
            if selector is not None:
                stops.identifier(selector)
    line = stops.line_tag(raw["line"]) if raw.get("line") is not None else None
    if len(query) > 240 or len(expected) > 1000:
        raise ValueError("Review case text is too long.")
    return {"case_id": identifier, "query": query, "line": line, "expected_rewrite": expected,
            "expected_statuses": states, "expected_stop_ids": selectors}


def _load(db, suite_id):
    suite_id = stops.identifier(suite_id, "suite_id")
    row = db.execute("SELECT * FROM rewrite_suite WHERE suite_id=?", (suite_id,)).fetchone()
    if row is None:
        return None
    return {"suite_id": suite_id, "revision": row["revision"], "title": row["title"],
            "samples": json.loads(row["samples"])}


def save(db, data):
    suite_id = stops.identifier(data.get("suite_id"), "suite_id")
    title = stops.clean_text(data.get("title"), "title", 120)
    revision = data.get("expected_revision")
    if type(revision) is not int or not 0 <= revision < 999_999:
        raise ValueError("Invalid expected review suite revision.")
    samples = data.get("samples")
    if not isinstance(samples, list) or not 1 <= len(samples) <= 100:
        raise ValueError("A review suite needs between one and one hundred cases.")
    parsed = [_sample(sample) for sample in samples]
    if len({sample["case_id"] for sample in parsed}) != len(parsed):
        raise ValueError("A review suite cannot repeat a case identifier.")
    existing = _load(db, suite_id)
    current_revision = existing["revision"] if existing else 0
    if current_revision != revision:
        raise ValueError("Review suite revision is stale.")
    db.execute("""
        INSERT INTO rewrite_suite(suite_id,revision,title,samples) VALUES(?,?,?,?)
        ON CONFLICT(suite_id) DO UPDATE SET revision=excluded.revision,title=excluded.title,samples=excluded.samples
    """, (suite_id, revision + 1, title, json.dumps(parsed, ensure_ascii=False)))
    return {"suite_id": suite_id, "revision": revision + 1, "case_count": len(parsed)}


def _run_case(release, sample):
    observed = rewrite.apply(release, sample["query"], sample["line"])
    actual = {
        "rewritten": observed["rewritten"],
        "statuses": [step["status"] for step in observed["steps"]],
        "stop_ids": [step["stop_id"] for step in observed["steps"]],
    }
    fields = {
        "rewritten": sample["expected_rewrite"],
        "statuses": sample["expected_statuses"],
    }
    if sample["expected_stop_ids"] is not None:
        fields["stop_ids"] = sample["expected_stop_ids"]
    differences = sorted(field for field, value in fields.items() if actual[field] != value)
    return {"case_id": sample["case_id"], "passed": not differences, "differences": differences, **actual}


def run(db, suite_id, release_id):
    suite = _load(db, suite_id)
    if suite is None:
        raise ValueError("Review suite does not exist.")
    release = releases.load(db, stops.identifier(release_id, "release_id"))
    results = [_run_case(release, sample) for sample in suite["samples"]]
    by_line = Counter(sample["line"] or "network" for sample in suite["samples"])
    failed = [entry["case_id"] for entry in results if not entry["passed"]]
    return {"suite_id": suite_id, "suite_revision": suite["revision"], "release_id": release["release_id"],
            "release_digest": release["digest"], "passed": not failed, "failed_cases": failed,
            "cases_by_line": dict(sorted(by_line.items())), "results": results}


def upcoming(db, release_id):
    release = releases.load(db, stops.identifier(release_id, "release_id"))
    planned = aliases.edits_after(db, release["service_day"])
    published_keys = {rule["rule_id"] for rule in release["rules"]}
    days = Counter(item["valid_from"] for item in planned)
    return {
        "release_id": release["release_id"],
        "service_day": release["service_day"],
        "upcoming_changes": [
            {**item, "new_rule": item["rule_id"] not in published_keys} for item in planned
        ],
        "changes_by_day": dict(sorted(days.items())),
    }


def inventory(db, after=None, limit=25):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Review suite limit must be between 1 and 100.")
    after = stops.identifier(after, "after") if after is not None else ""
    rows = db.execute(
        "SELECT suite_id, revision, title, samples FROM rewrite_suite WHERE suite_id>? ORDER BY suite_id LIMIT ?",
        (after, limit + 1),
    ).fetchall()
    results = [
        {"suite_id": row["suite_id"], "revision": row["revision"],
         "title": row["title"], "case_count": len(json.loads(row["samples"]))}
        for row in rows[:limit]
    ]
    return {"suites": results, "next_after": rows[limit - 1]["suite_id"] if len(rows) > limit else None}
