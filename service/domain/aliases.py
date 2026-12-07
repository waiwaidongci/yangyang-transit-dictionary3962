"""Record versioned aliases with source and line-level precedence."""
import re
from unicodedata import normalize

from .stops import calendar_day, clean_text, identifier, identity, line_tag


SOURCES = {"dispatcher", "printed_map", "rider_report"}
STATES = {"active", "blocked"}
PHRASE_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def terms(value):
    cleaned = normalize("NFKC", normalize("NFKC", value).casefold())
    return tuple(PHRASE_TOKEN.findall(cleaned))


def phrase_key(value):
    tokens = terms(value)
    if not tokens:
        raise ValueError("Alias phrase must contain a letter or number.")
    if not any(character.isalnum() for character in value):
        raise ValueError("Alias phrase cannot be just formatting.")
    if len(tokens) > 8:
        raise ValueError("Alias phrase can have at most eight tokens.")
    return " ".join(tokens)


def configure(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS transit_alias_rules (
            rule_id TEXT PRIMARY KEY,
            phrase_key TEXT NOT NULL,
            scope TEXT NOT NULL,
            UNIQUE(phrase_key,scope)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS transit_alias_edits (
            rule_id TEXT NOT NULL REFERENCES transit_alias_rules(rule_id),
            valid_from TEXT NOT NULL,
            display_phrase TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('active','blocked')),
            stop_id TEXT REFERENCES stop_identity(stop_id),
            source TEXT NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY(rule_id,valid_from),
            CHECK((status='active' AND stop_id IS NOT NULL) OR (status='blocked' AND stop_id IS NULL))
        ) WITHOUT ROWID"""
    )


def scope_from(value):
    return "" if value is None else line_tag(value)


def _edit_values(db, data, scope):
    status = data.get("status", "active")
    if not isinstance(status, str) or status not in STATES:
        raise ValueError("Alias status must be active or blocked.")
    source = data.get("source")
    if not isinstance(source, str) or source not in SOURCES:
        raise ValueError("Provide a dispatcher, printed_map or rider_report source.")
    raw_target = data.get("stop_id")
    if status == "blocked":
        if raw_target is not None:
            raise ValueError("A blocked alias cannot have a stop target.")
        target = None
    else:
        target = identifier(raw_target)
        linked_stop = identity(db, target)
        if scope and linked_stop["line"] != scope:
            raise ValueError("A line-specific alias must target a stop on that line.")
    reason = clean_text(data.get("reason"), "reason", 150)
    start = calendar_day(data.get("valid_from"), "valid_from")
    return status, target, source, reason, start


def record_alias(db, data):
    rule_id = identifier(data.get("rule_id"), "rule_id")
    phrase = clean_text(data.get("phrase"), "phrase", 80)
    key = phrase_key(phrase)
    scope = scope_from(data.get("scope"))
    status, target, source, reason, start = _edit_values(db, data, scope)
    rule = db.execute("SELECT phrase_key,scope FROM transit_alias_rules WHERE rule_id=?", (rule_id,)).fetchone()
    if rule and tuple(rule) != (key, scope):
        raise ValueError("An alias ID keeps its original phrase and scope.")
    taken = db.execute(
        "SELECT rule_id FROM transit_alias_rules WHERE phrase_key=? AND scope=?",
        (key, scope),
    ).fetchone()
    if taken and taken["rule_id"] != rule_id:
        raise ValueError("This normalized phrase and scope belong to another alias ID.")
    payload = (phrase, status, target, source, reason)
    prior = db.execute(
        """SELECT display_phrase,status,stop_id,source,reason
           FROM transit_alias_edits WHERE rule_id=? AND valid_from=?""",
        (rule_id, start),
    ).fetchone()
    if prior and tuple(prior) != payload:
        raise ValueError("An alias already has a different edit on this day.")
    db.execute(
        "INSERT INTO transit_alias_rules VALUES (?,?,?) ON CONFLICT(rule_id) DO NOTHING",
        (rule_id, key, scope),
    )
    db.execute(
        "INSERT INTO transit_alias_edits VALUES (?,?,?,?,?,?,?) ON CONFLICT(rule_id,valid_from) DO NOTHING",
        (rule_id, start, *payload),
    )
    return {"rule_id": rule_id, "phrase_key": key, "scope": scope or None, "status": status, "created": prior is None}


def active_on(db, day):
    return [dict(row) for row in db.execute(
        """SELECT r.rule_id,r.phrase_key,r.scope,e.valid_from,e.display_phrase,
                  e.status,e.stop_id,e.source,e.reason
           FROM transit_alias_rules r JOIN transit_alias_edits e ON e.rule_id=r.rule_id
           WHERE e.valid_from=(
               SELECT MAX(h.valid_from) FROM transit_alias_edits h
               WHERE h.rule_id=r.rule_id AND h.valid_from<=?
           )
           ORDER BY r.scope,r.phrase_key""",
        (day,),
    )]


def history(db, data):
    rule_id = identifier(data.get("rule_id"), "rule_id")
    rule = db.execute("SELECT * FROM transit_alias_rules WHERE rule_id=?", (rule_id,)).fetchone()
    if rule is None:
        raise ValueError("Alias does not exist.")
    edits = [
        dict(row) for row in db.execute(
            """SELECT valid_from,display_phrase,status,stop_id,source,reason
               FROM transit_alias_edits WHERE rule_id=? ORDER BY valid_from""",
            (rule_id,),
        )
    ]
    return {**dict(rule), "edits": edits}


def edits_after(db, day):
    return [dict(row) for row in db.execute(
        """SELECT r.rule_id, r.scope, r.phrase_key, e.valid_from, e.status, e.stop_id
           FROM transit_alias_rules r JOIN transit_alias_edits e USING(rule_id)
           WHERE e.valid_from>? ORDER BY e.valid_from, r.rule_id""",
        (calendar_day(day),),
    )]
