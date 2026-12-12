"""Persist a city snapshot so planning and replanning use the same place IDs."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from threading import Lock

DB = Path(__file__).resolve().parent / "data" / "destinations.sqlite3"
_locks = [Lock() for _ in range(31)]


def _sight_store():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("""CREATE TABLE IF NOT EXISTS sights (
        city TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(city, id)
    )""")
    return conn


def remember_sights(city, places):
    if not places:
        return
    with closing(_sight_store()) as conn, conn:
        conn.executemany("INSERT OR IGNORE INTO sights(city, id, payload) VALUES (?, ?, ?)",
                         [(city, place["id"], json.dumps(place, ensure_ascii=False)) for place in places])


def read_sights(city, ids):
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with closing(_sight_store()) as conn:
        rows = conn.execute(f"SELECT id, payload FROM sights WHERE city=? AND id IN ({placeholders})",
                            (city, *ids)).fetchall()
    found = dict(rows)
    if any(ident not in found for ident in ids):
        raise ValueError("部分自选景点不属于当前城市或尚未定位，请在「想去的景点」中重新搜索并选择。")
    return [json.loads(found[ident]) for ident in ids]


def cached(kind, city, max_age, build):
    cache_kind = kind + ".1"
    with _locks[hash((kind, city)) % len(_locks)]:
        DB.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB, timeout=10)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS snapshots (kind TEXT, city TEXT, fetched REAL, payload TEXT, PRIMARY KEY(kind, city))")
            row = conn.execute("SELECT fetched, payload FROM snapshots WHERE kind=? AND city=?", (cache_kind, city)).fetchone()
            if row and time.time() - row[0] < max_age:
                return json.loads(row[1])
            try:
                fresh = build()
            except (ValueError, RuntimeError, OSError):
                if not row:
                    raise
                fresh = json.loads(row[1])
                if kind == "catalog":
                    fresh["sources"] = [*fresh.get("sources", []), "景点服务暂时不可用，沿用上次取得的本城目录。"]
                return fresh
            if kind == "cover" and not fresh.get("cover"):
                return json.loads(row[1]) if row else fresh
            if kind == "catalog" and not fresh.get("places"):
                if row:
                    previous = json.loads(row[1])
                    previous["sources"].append("当前查询没有可用景点，沿用上次取得的本城目录。")
                    return previous
                return fresh
            with conn:
                conn.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?)",
                             (cache_kind, city, time.time(), json.dumps(fresh, ensure_ascii=False)))
            return fresh
