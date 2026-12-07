"""In-memory builders for transit dictionary tests."""
import sqlite3
import unittest

from service.domain import aliases, stops, workflow


DAY = "2026-09-20"
NEXT = "2026-10-01"


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    workflow.configure(db)
    return db


def stop(db, key, title, line="a1"):
    stops.register(db, {"stop_id": key, "line": line, "area": "west"})
    stops.record_title(db, {"stop_id": key, "official_name": title, "valid_from": DAY})


def rule(db, key="old-hall", **fields):
    return aliases.record_alias(db, {
        "rule_id": key, "phrase": "Old Hall", "source": "dispatcher", "stop_id": "park-one",
        "reason": "market relocation", "valid_from": DAY, **fields,
    })


class Setup(unittest.TestCase):
    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)
        stop(self.db, "park-one", "Riverside Exchange")


