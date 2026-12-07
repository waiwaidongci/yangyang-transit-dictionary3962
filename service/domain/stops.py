"""Canonical stop catalog and historical platform names."""
import re
import sqlite3
from datetime import date
from unicodedata import normalize


STOP_ID = re.compile(r"[a-z][a-z0-9-]{1,39}")
LINE_TAG = re.compile(r"[a-z0-9][a-z0-9-]{0,15}")


def clean_text(value, field, maximum=120):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text.")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{field} contains a control character.")
    cleaned = " ".join(normalize("NFKC", value).split())
    if not 1 <= len(cleaned) <= maximum:
        raise ValueError(f"{field} must contain 1–{maximum} characters.")
    return cleaned


def identifier(value, field="stop_id"):
    if not isinstance(value, str) or STOP_ID.fullmatch(value) is None:
        raise ValueError(f"{field} has an invalid identifier.")
    return value


def line_tag(value):
    normalized = clean_text(value, "line", 16).casefold()
    if LINE_TAG.fullmatch(normalized) is None:
        raise ValueError("Invalid line tag.")
    return normalized


def calendar_day(value, field="service_day"):
    if not isinstance(value, str):
        raise ValueError(f"{field} requires an ISO calendar day.")
    try:
        checked = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} requires an ISO calendar day.") from None
    if checked.isoformat() != value:
        raise ValueError(f"{field} requires YYYY-MM-DD.")
    return value


def configure(db: sqlite3.Connection):
    db.execute(
        """CREATE TABLE IF NOT EXISTS stop_identity (
            stop_id TEXT PRIMARY KEY,
            line TEXT NOT NULL,
            area TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS stop_titles (
            stop_id TEXT NOT NULL REFERENCES stop_identity(stop_id),
            valid_from TEXT NOT NULL,
            official_name TEXT NOT NULL,
            PRIMARY KEY(stop_id,valid_from)
        ) WITHOUT ROWID"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS stop_by_line
           ON stop_identity(line, stop_id)"""
    )


def register(db, data):
    stop_id = identifier(data.get("stop_id"))
    line = line_tag(data.get("line"))
    area = clean_text(data.get("area"), "area", 40)
    existing = identity(db, stop_id, required=False)
    if existing and (existing["line"], existing["area"]) != (line, area):
        raise ValueError("A registered stop keeps its original line and area.")
    db.execute(
        """INSERT INTO stop_identity(stop_id,line,area) VALUES (?,?,?)
           ON CONFLICT(stop_id) DO NOTHING""",
        (stop_id, line, area),
    )
    return {"stop_id": stop_id, "line": line, "area": area, "created": existing is None}


def identity(db, stop_id, required=True):
    row = db.execute(
        "SELECT stop_id,line,area FROM stop_identity WHERE stop_id=?",
        (stop_id,),
    ).fetchone()
    if row is None and required:
        raise ValueError(f"Unknown stop {stop_id}.")
    return row


def record_title(db, data):
    stop_id = identifier(data.get("stop_id"))
    identity(db, stop_id)
    name = clean_text(data.get("official_name"), "official_name")
    if not any(character.isalnum() for character in name):
        raise ValueError("An official name must contain a letter or number.")
    start = calendar_day(data.get("valid_from"), "valid_from")
    previous = db.execute(
        "SELECT official_name FROM stop_titles WHERE stop_id=? AND valid_from=?",
        (stop_id, start),
    ).fetchone()
    if previous is not None and previous["official_name"] != name:
        raise ValueError("Another printed stop name already starts on this day.")
    db.execute(
        """INSERT INTO stop_titles(stop_id,valid_from,official_name) VALUES (?,?,?)
           ON CONFLICT(stop_id,valid_from) DO NOTHING""",
        (stop_id, start, name),
    )
    return {"stop_id": stop_id, "valid_from": start, "official_name": name, "created": previous is None}


def names_on(db, day, line=None):
    return [
        dict(row)
        for row in db.execute(
            """SELECT i.stop_id,i.line,i.area,t.official_name,t.valid_from
               FROM stop_identity i JOIN stop_titles t ON t.stop_id=i.stop_id
               WHERE (? IS NULL OR i.line=?) AND t.valid_from=(
                 SELECT MAX(history.valid_from) FROM stop_titles history
                 WHERE history.stop_id=i.stop_id AND history.valid_from<=?
               )
               ORDER BY i.line,i.stop_id""",
            (line, line, day),
        )
    ]


def title_history(db, data):
    stop_id = identifier(data.get("stop_id"))
    stop = dict(identity(db, stop_id))
    stop["titles"] = [
        dict(row)
        for row in db.execute(
            """SELECT valid_from,official_name FROM stop_titles
               WHERE stop_id=? ORDER BY valid_from""",
            (stop_id,),
        )
    ]
    return stop
