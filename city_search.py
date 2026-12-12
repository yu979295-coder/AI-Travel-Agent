"""City identities from GeoNames and Open-Meteo's GeoNames-backed geocoder."""
import gzip
import json
import math
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from copy import deepcopy
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import destination_cache


class CitySearchUnavailable(RuntimeError):
    """The geocoder could not answer, as distinct from a successful empty search."""


_SETTLEMENTS = {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLA5", "PPL", "PPLL", "PPLG"}
_DOMESTIC = Path(__file__).with_name("geography") / "cn-cities.json.gz"
_SERVICE_ERROR = "城市地名服务暂时无法连接，请稍后重试。"


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", value).replace("’", "'").casefold().split())


def _search_bounds(lon, lat):
    # GeoNames supplies a point. These are search bounds around it, not a city boundary.
    dy = 45 / 111.2
    dx = dy / max(math.cos(math.radians(lat)), 0.01)
    return [round(n, 6) for n in
            (max(-180, lon - dx), max(-90, lat - dy), min(180, lon + dx), min(90, lat + dy))]


def _metadata(record, source="Open-Meteo / GeoNames"):
    if not isinstance(record, dict) or record.get("feature_code") not in _SETTLEMENTS:
        return None
    try:
        identifier = str(record["id"])
        lon, lat = float(record["longitude"]), float(record["latitude"])
        population = int(record.get("population") or 0)
    except (ValueError, TypeError, KeyError):
        return None
    code = record.get("country_code", "")
    name = record.get("name")
    if (not re.fullmatch(r"[1-9][0-9]{0,9}", identifier) or not name
            or not isinstance(name, str) or not isinstance(code, str)
            or not re.fullmatch(r"[A-Z]{2}", code) or not (-180 <= lon <= 180 and -90 <= lat <= 90)):
        return None
    return {"id": "geo-" + identifier, "name": name, "aliases": record.get("aliases") or [name],
            "englishName": record.get("englishName") or "", "wikidataId": record.get("wikidataId") or "",
            "province": record.get("admin1") or "", "district": record.get("admin2") or "",
            "country": record.get("country") or code, "countryCode": code, "cityCode": "",
            "center": [lon, lat], "bounds": _search_bounds(lon, lat), "boundsKind": "城市中心周边搜索范围",
            "timeZone": record.get("timezone") or "", "source": source,
            "sourceUrl": f"https://www.geonames.org/{identifier}/",
            "featureCode": record["feature_code"], "population": population}


@lru_cache(maxsize=1)
def _domestic_index():
    with gzip.open(_DOMESTIC, "rt", encoding="utf-8") as stream:
        records = json.load(stream)
    by_name, by_id = {}, {}
    for record in records:
        info = _metadata(record, "GeoNames")
        if info is None:
            continue
        by_id[info["id"]] = info
        keys = {_key(alias) for alias in [info["name"], *info["aliases"]]}
        keys |= {name[:-1] for name in keys if name.endswith("市") and len(name) > 2}
        for name in keys:
            by_name.setdefault(name, []).append(info)
    return by_name, by_id


def _request(endpoint, **params):
    url = "https://geocoding-api.open-meteo.com/v1/" + endpoint + "?" + urlencode(params, encoding="utf-8")
    request = Request(url, headers={"User-Agent": "TravelPlannerDemo/1.0", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read(256_000))
        if not isinstance(payload, dict) or payload.get("error"):
            raise CitySearchUnavailable(_SERVICE_ERROR)
        return payload
    except HTTPError as exc:
        if endpoint == "get" and exc.code in (400, 404):
            raise ValueError("这个城市编号不存在，请重新搜索城市。") from exc
        raise CitySearchUnavailable(_SERVICE_ERROR) from exc
    except (HTTPException, URLError, OSError, ValueError) as exc:
        raise CitySearchUnavailable(_SERVICE_ERROR) from exc


def _connection():
    path = destination_cache.DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS geocoding_records "
                 "(key TEXT PRIMARY KEY, saved REAL NOT NULL, payload TEXT NOT NULL)")
    return conn


def _read(key):
    with closing(_connection()) as conn:
        row = conn.execute("SELECT saved,payload FROM geocoding_records WHERE key=?", (key,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, None)


def _save(cities, query=None):
    now = time.time()
    entries = [(info["id"], now, json.dumps(info, ensure_ascii=False)) for info in cities]
    if query:
        entries.append(("query:" + query, now, json.dumps(cities, ensure_ascii=False)))
    with closing(_connection()) as conn, conn:
        conn.executemany("INSERT OR REPLACE INTO geocoding_records VALUES (?,?,?)", entries)


def _search_remote(term):
    records = _request("search", name=term, count=20, language="zh").get("results", [])
    if not isinstance(records, list):
        raise CitySearchUnavailable(_SERVICE_ERROR)
    return [info for record in records if (info := _metadata(record))]


def domestic_matches(query):
    """Look up exact city aliases without sending conversation text to a geocoder."""
    term = _key(query)
    by_name, _ = _domestic_index()
    options = by_name.get(term) or (by_name.get(term[:-1]) if term.endswith("市") else []) or []
    return sorted(options, key=lambda item: item["population"], reverse=True)


def search_cities(query):
    """Return candidates with stable IDs. An unavailable service never masquerades as no matches."""
    if not isinstance(query, str) or len(query) > 100:
        raise ValueError("请输入 100 个字符以内的城市名。")
    term = _key(query)
    if not term:
        return []
    local = domestic_matches(term)
    # Exact Chinese domestic aliases can be resolved locally even on first use.
    han = bool(re.fullmatch(r"[\u3400-\u9fff]+", term))
    if local and han:
        return deepcopy(local[:12])
    saved, cached = _read("query:" + term)
    if cached is not None and time.time() - saved < (86400 * 7 if cached else 300):
        return cached
    candidates = {info["id"]: info for info in local}
    try:
        found = _search_remote(term)
        if han and len(term) > 1 and not any(i["featureCode"].startswith(("PPLA", "PPLC")) for i in found):
            other_name = term[:-1] if term.endswith("市") else term + "市"
            try:
                found = _search_remote(other_name) + found
            except CitySearchUnavailable:
                if not found:
                    raise
        for info in found:
            candidates.setdefault(info["id"], info)
    except CitySearchUnavailable:
        if cached:
            return cached
        if local:
            return deepcopy(local[:12])
        raise
    # Keep server matching order for prefixes and localized aliases; the first result is a suggestion.
    result = list(candidates.values())[:12]
    _save(result, term)
    return deepcopy(result)


def resolve_city_id(city_id):
    """Resolve bookmarks and itinerary snapshots without accepting client-supplied geography."""
    if not isinstance(city_id, str) or not re.fullmatch(r"geo-[1-9][0-9]{0,9}", city_id):
        raise ValueError("无效的城市编号，请重新搜索城市。")
    _, by_id = _domestic_index()
    if city_id in by_id:
        return deepcopy(by_id[city_id])
    _, saved = _read(city_id)
    if saved is not None:
        return saved
    payload = _request("get", id=city_id[4:], language="zh")
    info = _metadata(payload)
    if info is None or info["id"] != city_id:
        raise ValueError("这个编号没有对应到可游玩的城市，请重新搜索。")
    _save([info])
    return info
