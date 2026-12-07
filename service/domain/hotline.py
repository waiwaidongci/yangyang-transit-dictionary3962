"""Hotline triage: prefix search, one-question routing and call recovery.

A caller only speaks the beginning of a station name and several stations can
share that prefix.  The dispatcher may ask exactly one discriminating question,
about either the service area (east/west) or the line (jia/yi).  The question is
chosen lexicographically to match the dispatcher's two goals:

1. maximise the call weight of answer branches that already leave a single
   station, so most callers settle the station with one answer;
2. minimise the largest candidate list the hardest branch has to hear read out.

Sessions are durable so an interrupted call resumes with the very same pending
question.  If the dictionary is re-released while a call is open, the original
anchored candidates are re-checked against the current edition: only stations
that still match the spoken prefix and the recorded answer survive.  Stations
introduced by the new edition are never added to an existing call.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from datetime import date

from . import releases, stops
from .aliases import terms

# Session identifiers share the service receipt identifier charset.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")


def compact(value: str) -> str:
    """NFKC/casefold normalise and concatenate word tokens (CJK included)."""
    return "".join(terms(value))


# The only two question dimensions the hotline script is allowed to ask about.
DIMENSIONS = ("area", "line")
DIMENSION_LABEL = {"area": "片区", "line": "线路"}

# Speech labels for the canonical branches used by the seeded scenario.
CANONICAL_LABEL = {
    ("area", "east"): "东区",
    ("area", "west"): "西区",
    ("line", "jia"): "甲线",
    ("line", "yi"): "乙线",
}

# Tolerant answer vocabulary.  Keys are compacted (NFKC + casefold + token join)
# at lookup time, so full-width text, spaces and punctuation all normalise.
_ANSWER_WORDS = {
    "area": {
        "east": "east", "e": "east", "edistrict": "east", "earea": "east",
        "eastdistrict": "east", "eastarea": "east", "eastside": "east",
        "东": "east", "东区": "east", "东部": "east", "东侧": "east",
        "东边": "east", "东面": "east", "东方": "east",
        "west": "west", "w": "west", "wdistrict": "west", "warea": "west",
        "westdistrict": "west", "westarea": "west", "westside": "west",
        "西": "west", "西区": "west", "西部": "west", "西侧": "west",
        "西边": "west", "西面": "west", "西方": "west",
    },
    "line": {
        "jia": "jia", "j": "jia", "a": "jia", "linea": "jia",
        "line1": "jia", "l1": "jia", "1": "jia",
        "甲": "jia", "甲线": "jia", "甲号线": "jia", "甲路": "jia",
        "yi": "yi", "y": "yi", "b": "yi", "lineb": "yi",
        "line2": "yi", "l2": "yi", "2": "yi",
        "乙": "yi", "乙线": "yi", "乙号线": "yi", "乙路": "yi",
    },
}
ANSWER_ALIASES = {
    dimension: {compact(word): canonical for word, canonical in table.items()}
    for dimension, table in _ANSWER_WORDS.items()
}

# Request field aliases for call-volume input; different callers may name the
# same concept differently.
WEIGHT_FIELDS = ("weights", "call_weights", "call_volumes", "volumes", "shares")

# Outcome vocabulary.  ``status`` is the action the operator takes; the other
# keys are stable aliases for the same three terminal states.
OUTCOME_REPORT = "report"
OUTCOME_CHOOSE = "choose"
OUTCOME_RESCAN = "empty"
PHASES = ("asking", OUTCOME_REPORT, OUTCOME_CHOOSE, OUTCOME_RESCAN)


def prefix_key(prefix: str) -> str:
    key = compact(prefix)
    if not key:
        raise ValueError("Station prefix must contain a letter or number.")
    return key


def name_matches(name: str, prefix: str) -> bool:
    """True when the station's current printed name begins with the prefix."""
    return compact(name).startswith(prefix_key(prefix))


def session_identifier(value, required=True) -> str | None:
    if value is None:
        if required:
            raise ValueError("session_id is required.")
        return "call-" + uuid.uuid4().hex
    if not isinstance(value, str) or SESSION_ID.fullmatch(value) is None:
        raise ValueError("session_id has an invalid identifier.")
    return value


def session_id_from(data: dict, required=True) -> str | None:
    """Accept session_id or the call-centric call_id spelling."""
    value = data.get("session_id")
    if value is None:
        value = data.get("call_id")
    return session_identifier(value, required=required)


def clean_prefix(value) -> str:
    cleaned = stops.clean_text(value, "prefix", 80)
    prefix_key(cleaned)
    return cleaned


def prefix_from(data: dict) -> str:
    value = data.get("prefix")
    if value is None:
        value = data.get("name_prefix")
    if value is None:
        value = data.get("station_prefix")
    return clean_prefix(value)


def coerce_weights(raw) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Call weights must be an object keyed by stop_id.")
    weights: dict[str, float] = {}
    for stop_id, value in raw.items():
        if not isinstance(stop_id, str) or not stop_id:
            raise ValueError("Weight keys must be stop identifiers.")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Call weight for {stop_id} must be a number.")
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError(f"Call weight for {stop_id} must be a non-negative finite number.")
        weights[stop_id] = number
    return weights


def _weights_from_data(data: dict) -> dict[str, float]:
    for field in WEIGHT_FIELDS:
        if field in data and data[field] is not None:
            return coerce_weights(data[field])
    return {}


def configure(db: sqlite3.Connection):
    db.execute(
        """CREATE TABLE IF NOT EXISTS hotline_session (
            session_id TEXT PRIMARY KEY,
            prefix_key TEXT NOT NULL,
            prefix TEXT NOT NULL,
            service_day TEXT,
            anchor_release_id TEXT,
            anchor_digest TEXT,
            asked_dimension TEXT,
            question_json TEXT,
            answer_json TEXT,
            outcome_json TEXT,
            status TEXT NOT NULL CHECK(status IN ('asking','report','choose','empty')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS hotline_candidate (
            session_id TEXT NOT NULL REFERENCES hotline_session(session_id) ON DELETE CASCADE,
            stop_id TEXT NOT NULL,
            official_name TEXT NOT NULL,
            line TEXT NOT NULL,
            area TEXT NOT NULL,
            call_weight REAL NOT NULL DEFAULT 1,
            position INTEGER NOT NULL,
            PRIMARY KEY(session_id, stop_id)
        ) WITHOUT ROWID"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS hotline_stop_weight (
            stop_id TEXT PRIMARY KEY REFERENCES stop_identity(stop_id),
            call_weight REAL NOT NULL CHECK(call_weight >= 0)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS hotline_candidate_stop ON hotline_candidate(stop_id)")


# ---------------------------------------------------------------------------
# Catalog access: a frozen release edition, the published head, or the live
# stop catalog effective on a service day.
# ---------------------------------------------------------------------------

def catalog_for(db, release_id=None, service_day=None):
    if release_id is not None:
        release = releases.load(db, release_id)
        return {"edition": f"release:{release['release_id']}", "release_id": release["release_id"],
                "digest": release["digest"], "day": release["service_day"],
                "stops": release["stops"]}
    head = releases.head(db)
    if head is not None:
        release = releases.load(db)
        return {"edition": f"release:{release['release_id']}", "release_id": release["release_id"],
                "digest": release["digest"], "day": release["service_day"],
                "stops": release["stops"]}
    day = stops.calendar_day(service_day or date.today().isoformat(), "service_day")
    return {"edition": f"calendar:{day}", "release_id": None, "digest": None,
            "day": day, "stops": stops.names_on(db, day)}


def _profile_weight(db, stop_id):
    row = db.execute("SELECT call_weight FROM hotline_stop_weight WHERE stop_id=?",
                     (stop_id,)).fetchone()
    return float(row["call_weight"]) if row is not None else 1.0


def search_candidates(db, prefix, release_id=None, service_day=None, weights=None):
    """Return the anchored candidate stations whose name starts with prefix."""
    cleaned = clean_prefix(prefix)
    key = prefix_key(cleaned)
    supplied = coerce_weights(weights)
    catalog = catalog_for(db, release_id, service_day)
    candidates = []
    for row in catalog["stops"]:
        if not name_matches(row["official_name"], key):
            continue
        stop_id = row["stop_id"]
        weight = supplied[stop_id] if stop_id in supplied else _profile_weight(db, stop_id)
        candidates.append({
            "stop_id": stop_id,
            "name": row["official_name"],
            "line": row["line"],
            "area": row["area"],
            "weight": weight,
        })
    candidates.sort(key=lambda item: item["stop_id"])
    return catalog, candidates


# ---------------------------------------------------------------------------
# Question policy
# ---------------------------------------------------------------------------

def attr_key(dimension: str, raw_value) -> str:
    """Canonical group key for a stored line/area value."""
    token = compact(raw_value) if isinstance(raw_value, str) else str(raw_value)
    return ANSWER_ALIASES[dimension].get(token, token)


def attr_label(dimension: str, key: str, raw_value) -> str:
    return CANONICAL_LABEL.get((dimension, key), raw_value if isinstance(raw_value, str) else str(raw_value))


def group_candidates(candidates, dimension: str):
    groups: dict[str, dict] = {}
    for candidate in candidates:
        raw = candidate[dimension]
        key = attr_key(dimension, raw)
        if key not in groups:
            groups[key] = {
                "value": key,
                "dimension": dimension,
                "raw_value": raw,
                "label": attr_label(dimension, key, raw),
                "aliases": sorted({word for word, canonical in _ANSWER_WORDS[dimension].items()
                                   if canonical == key}),
                "stop_ids": [],
                "count": 0,
                "weight": 0.0,
            }
        group = groups[key]
        group["stop_ids"].append(candidate["stop_id"])
        group["count"] += 1
        group["weight"] += candidate["weight"]
    result = list(groups.values())
    for group in result:
        group["weight"] = round(group["weight"], 9)
        group["stop_ids"] = sorted(group["stop_ids"])
        group["stop_count"] = group["count"]
    return result


def evaluate_dimension(candidates, dimension: str) -> dict:
    groups = group_candidates(candidates, dimension)
    total_weight = round(sum(candidate["weight"] for candidate in candidates), 9)
    singleton = [group for group in groups if group["count"] == 1]
    direct_weight = round(sum(group["weight"] for group in singleton), 9)
    ambiguous = [group for group in groups if group["count"] > 1]
    return {
        "dimension": dimension,
        "label": DIMENSION_LABEL[dimension],
        "groups": groups,
        "group_count": len(groups),
        "singleton_group_count": len(singleton),
        "direct_weight": direct_weight,
        "direct_share": round(direct_weight / total_weight, 9) if total_weight > 0 else 0.0,
        "max_group_size": max((group["count"] for group in groups), default=0),
        "worst_list_size": max((group["count"] for group in ambiguous), default=1),
        "expected_names": round(
            sum(group["weight"] * group["count"] for group in groups) / total_weight, 9
        ) if total_weight > 0 else 0.0,
    }


def choose_dimension(candidates) -> str:
    """Pick the one allowed question under the lexicographic operator goal."""
    evaluations = {dimension: evaluate_dimension(candidates, dimension) for dimension in DIMENSIONS}

    def rank(dimension):
        evaluation = evaluations[dimension]
        return (
            -evaluation["direct_share"],          # most callers settled by one answer
            evaluation["worst_list_size"],        # hardest branch hears fewest names
            evaluation["expected_names"],         # then fewer names on average
            DIMENSIONS.index(dimension),          # stable deterministic order
        )

    return min(DIMENSIONS, key=rank)


def build_question(candidates) -> dict:
    evaluations = {dimension: evaluate_dimension(candidates, dimension) for dimension in DIMENSIONS}
    dimension = min(DIMENSIONS, key=lambda d: (
        -evaluations[d]["direct_share"],
        evaluations[d]["worst_list_size"],
        evaluations[d]["expected_names"],
        DIMENSIONS.index(d),
    ))
    chosen = evaluations[dimension]
    prompt = f"请问您要选的{DIMENSION_LABEL[dimension]}是：{' 还是 '.join(group['label'] for group in chosen['groups'])}？"
    return {
        "dimension": dimension,
        "field": dimension,
        "kind": dimension,
        "label": DIMENSION_LABEL[dimension],
        "prompt": prompt,
        "options": chosen["groups"],
        "evaluations": evaluations,
        "selected_by": "max_direct_share_then_min_worst_list",
        "option_labels": [group["label"] for group in chosen["groups"]],
    }


def resolve_option(answer, dimension: str, options: list[dict]):
    if isinstance(answer, bool):
        return None
    token = compact(answer) if isinstance(answer, str) else str(answer).strip().casefold()
    if not token:
        return None
    canonical = ANSWER_ALIASES[dimension].get(token, token)
    for option in options:
        if option["value"] == canonical:
            return option
        if token == compact(option["label"]):
            return option
        if token in {compact(alias) for alias in option.get("aliases", ())}:
            return option
    return None


# ---------------------------------------------------------------------------
# Outcome shaping
# ---------------------------------------------------------------------------

def station_view(stop: dict) -> dict:
    return {"stop_id": stop["stop_id"], "name": stop["name"],
            "line": stop["line"], "area": stop["area"], "weight": stop.get("weight", 1.0)}


def report_outcome(stop: dict) -> dict:
    station = station_view(stop)
    return {
        "status": OUTCOME_REPORT,
        "state": "resolved",
        "action": "report_station",
        "resolved": True,
        "candidate_count": 1,
        "stop": station,
        "stations": [station],
        "names": [station["name"]],
        "message": f"只剩一站符合，请直接报站：{station['name']}（{station['stop_id']}）。",
    }


def choose_outcome(stops: list[dict]) -> dict:
    ordered = sorted(stops, key=lambda item: (-float(item.get("weight", 1.0)), item["stop_id"]))
    stations = [station_view(stop) for stop in ordered]
    names = [station["name"] for station in stations]
    return {
        "status": OUTCOME_CHOOSE,
        "state": "ambiguous",
        "action": "read_candidates",
        "resolved": False,
        "candidate_count": len(stations),
        "stop": None,
        "stations": stations,
        "names": names,
        "message": "仍有多个站点，请依次念出以下站名供乘客选择：" + "、".join(names) + "。",
    }


def rescan_outcome() -> dict:
    return {
        "status": OUTCOME_RESCAN,
        "state": "empty",
        "action": "search_again",
        "resolved": False,
        "candidate_count": 0,
        "stop": None,
        "stations": [],
        "names": [],
        "message": "没有同时符合开头和回答的站点，请引导乘客重新说出站名开头后重搜。",
    }


def classify(survivors: list[dict]) -> dict:
    if not survivors:
        return rescan_outcome()
    if len(survivors) == 1:
        return report_outcome(survivors[0])
    return choose_outcome(survivors)


# ---------------------------------------------------------------------------
# Durable session workflow
# ---------------------------------------------------------------------------

def _load_session(db, session_id):
    row = db.execute("SELECT * FROM hotline_session WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown hotline session {session_id}.")
    return row


def _candidate_rows(db, session_id):
    return [dict(row) for row in db.execute(
        "SELECT stop_id,official_name AS name,line,area,call_weight AS weight "
        "FROM hotline_candidate WHERE session_id=? ORDER BY position,stop_id",
        (session_id,),
    )]


def view(db, row) -> dict:
    session_id = row["session_id"]
    question = json.loads(row["question_json"]) if row["question_json"] else None
    answer = json.loads(row["answer_json"]) if row["answer_json"] else None
    outcome = json.loads(row["outcome_json"]) if row["outcome_json"] else None
    return {
        "session_id": session_id,
        "phase": row["status"],
        "status": row["status"],
        "prefix": row["prefix"],
        "service_day": row["service_day"],
        "release_id": row["anchor_release_id"],
        "release_digest": row["anchor_digest"],
        "chosen_dimension": question["dimension"] if question else None,
        "candidate_count": db.execute(
            "SELECT COUNT(*) FROM hotline_candidate WHERE session_id=?", (session_id,)
        ).fetchone()[0],
        "candidates": _candidate_rows(db, session_id),
        "question": question,
        "answer": answer,
        "outcome": outcome,
    }


def start(db, data):
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    session_id = session_id_from(data, required=False)
    existing = db.execute("SELECT * FROM hotline_session WHERE session_id=?", (session_id,)).fetchone()
    if existing is not None:
        # A retried start (or a reconnect that reopens the same call) returns
        # the stored call instead of creating a second session.
        return view(db, existing)

    prefix = prefix_from(data)
    weights = _weights_from_data(data)
    catalog, candidates = search_candidates(
        db, prefix, data.get("release_id"), data.get("service_day"), weights,
    )

    if not candidates:
        status, question, outcome = PHASES[3], None, rescan_outcome()
    elif len(candidates) == 1:
        status, question, outcome = OUTCOME_REPORT, None, report_outcome(candidates[0])
    else:
        question = build_question(candidates)
        status, outcome = "asking", None

    db.execute(
        """INSERT INTO hotline_session(
               session_id,prefix_key,prefix,service_day,anchor_release_id,anchor_digest,
               asked_dimension,question_json,answer_json,outcome_json,status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (session_id, prefix_key(prefix), prefix, catalog["day"], catalog["release_id"],
         catalog["digest"], question["dimension"] if question else None,
         json.dumps(question, ensure_ascii=False) if question else None,
         None, json.dumps(outcome, ensure_ascii=False) if outcome else None, status),
    )
    for position, candidate in enumerate(candidates):
        db.execute(
            """INSERT INTO hotline_candidate(
                   session_id,stop_id,official_name,line,area,call_weight,position)
               VALUES (?,?,?,?,?,?,?)""",
            (session_id, candidate["stop_id"], candidate["name"], candidate["line"],
             candidate["area"], candidate["weight"], position),
        )
    return view(db, _load_session(db, session_id))


def plan(db, data):
    """Stateless prefix search plus the question policy (nothing persisted)."""
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    prefix = prefix_from(data)
    catalog, candidates = search_candidates(
        db, prefix, data.get("release_id"), data.get("service_day"), _weights_from_data(data),
    )
    question = build_question(candidates) if len(candidates) >= 2 else None
    outcome = classify(candidates)
    return {
        "prefix": prefix,
        "edition": catalog["edition"],
        "release_id": catalog["release_id"],
        "candidate_count": len(candidates),
        "candidates": candidates,
        "question": question,
        "chosen_dimension": question["dimension"] if question else None,
        "outcome": outcome,
    }


def _extract_answer(data):
    for field in ("answer", "value", "response", "choice", "reply"):
        if field in data and data[field] is not None:
            raw = data[field]
            if isinstance(raw, dict):
                text = raw.get("value") or raw.get("answer") or raw.get("label")
                dimension = raw.get("dimension") or raw.get("field")
                return text, dimension
            return raw, data.get("dimension") or data.get("field")
    raise ValueError("An answer is required: provide \"answer\" as the caller's response.")


def _same_answer(prior: dict, text, dimension: str, options) -> bool:
    if prior.get("answer") == text:
        return True
    resolved = resolve_option(text, dimension, options)
    return resolved is not None and resolved["value"] == prior.get("value")


def answer(db, data):
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    session_id = session_id_from(data)
    row = _load_session(db, session_id)
    text, hint_dimension = _extract_answer(data)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Answer must be non-empty text.")

    question = json.loads(row["question_json"]) if row["question_json"] else None
    if question is None:
        raise ValueError("This session has no pending question; start a new search.")
    dimension = question["dimension"]
    if hint_dimension in DIMENSIONS and hint_dimension != dimension:
        raise ValueError("The answer does not belong to the question asked on this call.")

    prior = json.loads(row["answer_json"]) if row["answer_json"] else None
    if prior is not None:
        # Retried identical answer: replay the frozen report/list result so the
        # station reported for the same answer never changes.
        if _same_answer(prior, text, dimension, question["options"]):
            result = view(db, row)
            result["retry"] = True
            return result
        raise ValueError("This call already answered its pending question; open a new call for another search.")

    option = resolve_option(text, dimension, question["options"])
    if option is None:
        valid = "、".join(group["label"] for group in question["options"])
        raise ValueError(
            f"Answer {text!r} does not match the asked {DIMENSION_LABEL[dimension]}; expected one of: {valid}."
        )

    # Dictionary edition may have changed since the call started.  Re-validate
    # the ORIGINAL anchored candidates against the current edition only.
    if releases.head(db) is not None:
        catalog = catalog_for(db)
    else:
        catalog = catalog_for(db, service_day=row["service_day"])
    current_by_id = {stop["stop_id"]: stop for stop in catalog["stops"]}
    chosen_ids = set(option["stop_ids"])
    survivors = []
    for anchored in _candidate_rows(db, session_id):
        if anchored["stop_id"] not in chosen_ids:
            continue
        current = current_by_id.get(anchored["stop_id"])
        if current is None:
            continue  # station disappeared from the new edition
        if not name_matches(current["official_name"], row["prefix_key"]):
            continue  # renamed so it no longer matches the spoken prefix
        survivors.append({
            "stop_id": current["stop_id"],
            "name": current["official_name"],
            "line": current["line"],
            "area": current["area"],
            "weight": anchored["weight"],
        })

    outcome = classify(survivors)
    answer_record = {
        "dimension": dimension,
        "value": option["value"],
        "label": option["label"],
        "answer": text,
    }
    db.execute(
        """UPDATE hotline_session
           SET status=?, answer_json=?, outcome_json=?, updated_at=CURRENT_TIMESTAMP
           WHERE session_id=?""",
        (outcome["status"], json.dumps(answer_record, ensure_ascii=False),
         json.dumps(outcome, ensure_ascii=False), session_id),
    )
    result = view(db, _load_session(db, session_id))
    result["edition"] = catalog["edition"]
    result["dictionary_release_id"] = catalog["release_id"]
    return result


def resume(db, data):
    """Recover an interrupted call and hand back the pending question/result."""
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    session_id = session_id_from(data)
    row = _load_session(db, session_id)
    result = view(db, row)
    result["resumed"] = True
    result["recovery"] = {
        "step": "answer_pending_question" if row["status"] == "asking" else row["status"],
        "pending_question": row["question_json"] is not None and row["answer_json"] is None,
    }
    return result


# Descriptive aliases for callers that prefer session/call vocabulary.
select_question = build_question
choose_question = build_question
start_session = start
submit_answer = answer
resume_session = resume


def record_weights(db, data):
    """Persist call-volume weights per stop for policy scoring."""
    if not isinstance(data, dict):
        raise ValueError("Action arguments must be an object.")
    weights = coerce_weights(data.get("weights"))
    if not weights:
        raise ValueError("Supply a non-empty weights object keyed by stop_id.")
    for stop_id, weight in weights.items():
        stops.identity(db, stop_id)
        db.execute(
            """INSERT INTO hotline_stop_weight(stop_id,call_weight) VALUES (?,?)
               ON CONFLICT(stop_id) DO UPDATE SET call_weight=excluded.call_weight""",
            (stop_id, weight),
        )
    return {"recorded": len(weights), "weights": weights}
