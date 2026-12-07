"""Freeze date-specific rewrite plans, compare them, and advance publication."""
import hashlib
import json

from . import aliases, stops


def configure(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS transit_release (
            release_id TEXT PRIMARY KEY,
            service_day TEXT NOT NULL,
            digest TEXT NOT NULL,
            payload TEXT NOT NULL,
            published INTEGER NOT NULL DEFAULT 0 CHECK(published IN (0,1))
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS transit_head (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            release_id TEXT NOT NULL REFERENCES transit_release(release_id)
        )"""
    )


def _digest(content):
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return encoded, hashlib.sha256(encoded.encode()).hexdigest()


def _collect(db, day):
    stop_rows = stops.names_on(db, day)
    stop_map = {row["stop_id"]: row for row in stop_rows}
    active = aliases.active_on(db, day)
    reserved = {}
    for row in stop_rows:
        key = (row["line"], " ".join(aliases.terms(row["official_name"])))
        if key in reserved:
            raise ValueError("Two stops on the same line share an effective official name.")
        reserved[key] = row["stop_id"]
    for row in active:
        if row["status"] == "blocked":
            continue
        target = stop_map.get(row["stop_id"])
        if target is None:
            raise ValueError(f"Alias {row['rule_id']} targets a stop without an effective printed name.")
        scope = row["scope"] or target["line"]
        collision = reserved.get((scope, row["phrase_key"]))
        if collision is not None and collision != row["stop_id"]:
            raise ValueError(f"Alias {row['rule_id']} conflicts with the official name of {collision}.")
    return {"service_day": day, "stops": stop_rows, "rules": active}


def build(db, data):
    release_id = stops.identifier(data.get("release_id"), "release_id")
    day = stops.calendar_day(data.get("service_day"))
    payload = _collect(db, day)
    encoded, digest = _digest(payload)
    existing = db.execute(
        "SELECT digest FROM transit_release WHERE release_id=?",
        (release_id,),
    ).fetchone()
    if existing and existing["digest"] != digest:
        raise ValueError("Release ID refers to a different frozen plan.")
    db.execute(
        """INSERT INTO transit_release(release_id,service_day,digest,payload) VALUES (?,?,?,?)
           ON CONFLICT(release_id) DO NOTHING""",
        (release_id, day, digest, encoded),
    )
    return {"release_id": release_id, "service_day": day, "digest": digest,
            "rule_count": len(payload["rules"]), "stop_count": len(payload["stops"])}


def head(db):
    return db.execute(
        """SELECT r.release_id,r.service_day FROM transit_head h
           JOIN transit_release r USING(release_id) WHERE h.singleton=1"""
    ).fetchone()


def load(db, release_id=None, require_public=False):
    if release_id is None:
        current = head(db)
        if current is None:
            raise ValueError("No rewrite plan has been published.")
        release_id = current["release_id"]
    else:
        release_id = stops.identifier(release_id, "release_id")
    row = db.execute("SELECT * FROM transit_release WHERE release_id=?", (release_id,)).fetchone()
    if row is None or require_public and not row["published"]:
        raise ValueError("Rewrite release is unavailable.")
    return {**json.loads(row["payload"]), "release_id": release_id,
            "digest": row["digest"], "published": bool(row["published"])}


def publish(db, data):
    planned = load(db, data.get("release_id"))
    prior = head(db)
    current_id = prior["release_id"] if prior else None
    if data.get("expected_head") != current_id:
        raise ValueError("The publication head changed; inspect the current plan.")
    if prior and planned["service_day"] < prior["service_day"]:
        raise ValueError("Publication cannot move back to an older service day.")
    if not planned["stops"] or not planned["rules"]:
        raise ValueError("An empty plan cannot be published.")
    db.execute("UPDATE transit_release SET published=1 WHERE release_id=?", (planned["release_id"],))
    db.execute(
        """INSERT INTO transit_head(singleton,release_id) VALUES (1,?)
           ON CONFLICT(singleton) DO UPDATE SET release_id=excluded.release_id""",
        (planned["release_id"],),
    )
    return {"release_id": planned["release_id"], "previous_head": current_id, "published": True}


def _diff(old_rows, new_rows, key):
    old = {row[key]: row for row in old_rows}
    new = {row[key]: row for row in new_rows}
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(entity for entity in old.keys() & new.keys() if old[entity] != new[entity]),
    }


def compare(db, data):
    old = load(db, stops.identifier(data.get("base_release"), "base_release"))
    new = load(db, stops.identifier(data.get("target_release"), "target_release"))
    return {
        "base_release": old["release_id"], "target_release": new["release_id"],
        "rule_diff": _diff(old["rules"], new["rules"], "rule_id"),
        "stop_diff": _diff(old["stops"], new["stops"], "stop_id"),
    }


def catalog(db, data):
    limit = data.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Limit must be from 1 to 100.")
    rows = db.execute(
        """SELECT release_id,service_day,digest,published
           FROM transit_release ORDER BY service_day DESC,release_id LIMIT ?""",
        (limit,),
    )
    current = head(db)
    return {"head": current["release_id"] if current else None, "releases": [dict(row) for row in rows]}
