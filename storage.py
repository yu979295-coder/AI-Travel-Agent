"""Keep validated itinerary snapshots locally so progress updates have a reliable baseline."""
import json
import os
import sqlite3
import uuid
from pathlib import Path


def _connect():
    path = Path(os.environ.get("TRIP_DB_PATH") or Path(__file__).parent / "data" / "journeys.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    return db


def save(plan: dict) -> dict:
    plan = dict(plan, planId=uuid.uuid4().hex)
    db = _connect()
    try:
        with db:
            db.execute("INSERT INTO plans VALUES (?,?)", (plan["planId"], json.dumps(plan, ensure_ascii=False)))
    finally:
        db.close()
    return plan


def load(reference: dict | None) -> dict | None:
    if not reference:
        return None
    key = reference.get("planId")
    if not isinstance(key, str) or len(key) != 32:
        return None
    db = _connect()
    try:
        row = db.execute("SELECT payload FROM plans WHERE id = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None
    finally:
        db.close()
