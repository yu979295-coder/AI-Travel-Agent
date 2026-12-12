"""Optional weather, routing, venue bulletin and chat services for the itinerary planner."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from execution import step
from places import catalog as city_catalog
from schemas import MAX_TRIP_DAYS, TransportPreference


LOCAL = timezone(timedelta(hours=8))
AMAP = "https://restapi.amap.com"
MAX_RESPONSE = 2_000_000
MAX_LEGS = 10
ROUTE_SPEED_KMH = 28
_cache = {}
_lock = threading.Lock()


class Unavailable(Exception):
    """A short public reason that never contains connection URLs or credentials."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _env(name):
    return os.environ.get(name, "").strip()


def capabilities():
    return {
        "weather": bool(_env("QWEATHER_API_HOST") and (_env("QWEATHER_TOKEN") or _env("QWEATHER_API_KEY"))),
        "routes": bool(_env("AMAP_API_KEY")),
        "model": bool(_env("OPENAI_MODEL") and _env("OPENAI_API_KEY")),
        "venueBulletins": bool(_env("TRIP_VENUE_EVENTS_FILE")),
    }


def _clock():
    return datetime.now(LOCAL)


def _stamp(value):
    return value.astimezone(LOCAL).strftime("%Y-%m-%d %H:%M")


def _date_range(req):
    first = date.fromisoformat(req["date"])
    return [first + timedelta(days=n) for n in range(min(MAX_TRIP_DAYS, max(1, int(req.get("days", 1)))))]


def _json(url, headers=None, body=None, timeout=4):
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    common = {"Accept": "application/json", "Accept-Encoding": "gzip", "User-Agent": "ShanheTravel/1.0"}
    if payload is not None:
        common["Content-Type"] = "application/json"
    req = Request(url, headers={**common, **(headers or {})}, data=payload)
    try:
        with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise Unavailable("响应超过大小限制")
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                    raw = compressed.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise Unavailable("解压后的响应过大")
            item = json.loads(raw)
            if not isinstance(item, dict):
                raise Unavailable("响应格式异常")
            return item
    except HTTPError as err:
        raise Unavailable(f"服务返回 HTTP {err.code}") from None
    except (URLError, OSError, TimeoutError):
        raise Unavailable("连接失败或请求超时") from None
    except (ValueError, EOFError):
        raise Unavailable("响应格式异常") from None


def _cached(key, ttl, query):
    now = time.monotonic()
    with _lock:
        if key in _cache and now < _cache[key][0]:
            return _cache[key][1]
    value = query()
    with _lock:
        if len(_cache) >= 256:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic() + ttl, value)
    return value


def _token_id(token):
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def _points(catalog, req=None):
    points = {p["id"]: p for group in ("places", "hotels", "transit") for p in catalog.get(group, [])}
    custom = (req or {}).get("customHotel")
    if isinstance(custom, dict) and custom.get("id") == "custom":
        points["custom"] = custom
    return points


def _number(value, low, high):
    try:
        if isinstance(value, bool):
            return None
        num = float(value)
        return num if math.isfinite(num) and low <= num <= high else None
    except (TypeError, ValueError):
        return None


def _weather_details(row, modern):
    """Normalize optional observation and hourly fields for weather questions."""
    def field(name, key):
        obj = row.get(name)
        return obj.get(key) if isinstance(obj, dict) else None

    text = field("condition", "text") if modern else row.get("text")
    temperature = field("temperature", "value") if modern else row.get("temp")
    wind = field("wind", "scale") if modern else row.get("windScale")
    humidity = _number(row.get("humidity"), 0, 1 if modern else 100)
    values = {"text": text[:30] if isinstance(text, str) and text else None,
              "temperature": _number(temperature, -100, 70), "wind": _number(wind, 0, 17),
              "humidity": round(humidity * (100 if modern else 1)) if humidity is not None else None}
    return {k: v for k, v in values.items() if v is not None}


def _forecast_data(raw, dates, modern, zone=LOCAL, detailed=False):
    rows = raw.get("hours" if modern else "hourly")
    if not isinstance(rows, list):
        raise Unavailable("未返回逐小时数据")
    days = {d.isoformat() for d in dates}
    weather = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            instant = datetime.fromisoformat(row["forecastTime" if modern else "fxTime"].replace("Z", "+00:00"))
            if zone is not None:
                instant = instant.astimezone(zone) if instant.tzinfo else instant.replace(tzinfo=zone)
            rain = _number((row.get("precipitation") or {}).get("probability"), 0, 1) if modern else _number(row.get("pop"), 0, 100)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        day = instant.date().isoformat()
        if day in days and (rain is not None or detailed):
            hour = {"hour": instant.hour, "rain": rain if modern or rain is None else rain / 100,
                    "uv": _number(row.get("uvIndex"), 0, 15)}
            if detailed:
                hour.update(_weather_details(row, modern))
            weather.setdefault(day, []).append(hour)
    return weather


def weather_zone(catalog):
    info = catalog.get("cityInfo") or {}
    try:
        if info.get("timeZone"):
            return ZoneInfo(info["timeZone"])
    except (ZoneInfoNotFoundError, ValueError):
        pass
    return LOCAL if info.get("countryCode") in (None, "CN") else None


def _weather_location(req, catalog):
    point = _points(catalog, req).get(req.get("hotel"), {})
    lat, lon = _number(point.get("lat"), -90, 90), _number(point.get("lon"), -180, 180)
    if lat is not None and lon is not None:
        return lat, lon, "住处附近"
    center = catalog.get("cityInfo", {}).get("center")
    if not center:
        raise Unavailable("缺少目的地的位置坐标")
    return center[1], center[0], "城市中心"


def _qweather(path, current=False):
    host = _env("QWEATHER_API_HOST").removeprefix("https://").rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise Unavailable("API Host 格式有误")
    token = _env("QWEATHER_TOKEN")
    credential = token or _env("QWEATHER_API_KEY")
    headers = {"Authorization": f"Bearer {credential}"} if token else {"X-QW-Api-Key": credential}

    def fetch():
        data = _json("https://" + host + path, headers)
        if not token and str(data.get("code")) != "200":
            raise Unavailable("天气接口未返回有效数据")
        return data, _clock()

    return _cached(("weather", host, path, _token_id(credential)), 300 if current else 1800, fetch)


def weather_observation(req, catalog):
    zone = weather_zone(catalog)
    if not zone or not capabilities()["weather"]:
        return None
    modern = bool(_env("QWEATHER_TOKEN"))
    try:
        lat, lon, _ = _weather_location(req, catalog)
        if modern:
            path = f"/weather/v1/current/{lat:.2f}/{lon:.2f}?lang=zh"
        else:
            path = "/v7/weather/now?" + urlencode({"location": f"{lon:.2f},{lat:.2f}", "lang": "zh"})
        raw, _ = _qweather(path, current=True)
        data = raw if modern else raw["now"]
        moment = datetime.fromisoformat(data["validTime" if modern else "obsTime"].replace("Z", "+00:00"))
        moment = moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)
        if not -timedelta(minutes=10) <= _clock().astimezone(zone) - moment <= timedelta(hours=2):
            return None
        return {**_weather_details(data, modern), "time": moment, "uv": _number(data.get("uvIndex"), 0, 15)}
    except (Unavailable, KeyError, TypeError, ValueError, AttributeError):
        return None


def _weather(req, catalog, dates, detailed=False):
    zone = weather_zone(catalog)
    if zone is None:
        return {}, ["天气 · 无法确认目的地时区，请按当地时间核对预报。"]
    now = _clock().astimezone(zone)
    city = catalog.get("city", "目的地")
    if req.get("scenario") == "rain":
        rows = []
        for hour in range(24):
            rainy = 13 <= hour <= 18
            uv = 6 if 10 <= hour <= 15 else 2 if 8 <= hour <= 17 else 0
            rows.append({"hour": hour, "rain": 0.85 if rainy else 0.1, "uv": min(uv, 2) if rainy else uv})
        return {d.isoformat(): rows for d in dates}, [f"天气 · 演示数据 · {city} · 午后降雨场景，仅供模拟。"]
    if not capabilities()["weather"]:
        return {}, ["天气未知 · 未配置逐小时天气服务，请在出发前核对预报。"]

    modern = bool(_env("QWEATHER_TOKEN"))
    hours_cap = 240 if modern else 168
    # AMAP and QWeather both accept GCJ-02 in mainland China. The v1 weather path
    # takes latitude first; the v7 "location" query takes longitude first.
    try:
        lat, lon, location_note = _weather_location(req, catalog)
    except Unavailable:
        return {}, [f"天气 · 缺少{city}的位置坐标，天气未知。"]
    lead = (dates[-1] - now.date()).days
    if dates[-1] < now.date() or (dates[0] - now.date()).days * 24 - now.hour >= hours_cap:
        return {}, ["天气 · 旅行日期超出当前逐小时预报时段，建议临近出发时复查。"]
    hours = min(hours_cap, max(24, (lead + 1) * 24 - now.hour))
    if modern:
        path = f"/weather/v1/hourly/{lat:.2f}/{lon:.2f}?" + urlencode({"hours": hours, "lang": "zh"})
    else:
        period = next(h for h in (24, 72, 168) if h >= hours)
        path = f"/v7/weather/{period}h?" + urlencode({"location": f"{lon:.2f},{lat:.2f}", "lang": "zh"})
    try:
        raw, fetched = _qweather(path)
        weather = _forecast_data(raw, dates, modern, zone, detailed=detailed)
        coverage = f"{city} · {location_note}逐小时格点预报" if modern else f"{city} · 城市逐小时预报（没有紫外线指数）"
        sources = [f"天气 · 和风天气 · {coverage}，用于本地行程参考 · 查询于 {_stamp(fetched)}。"]
        refs = raw.get("metadata", {}).get("attributions", []) if modern else raw.get("refer", {}).get("sources", [])
        if isinstance(refs, list):
            sources.extend(f"天气来源 · {str(ref)[:200]}" for ref in refs[:6])
        missing = [d for d in dates if d.isoformat() not in weather]
        if missing:
            sources.append("天气未知 · " + _date_intervals(missing) + " 暂无逐小时覆盖，请临近出发时复查。")
        first_hour = int(req.get("start", "09:00")[:2])
        last_hour = int(req.get("end", "19:00")[:2])
        tour_hours = set(range(first_hour, last_hour + 1))
        partial = [date.fromisoformat(day) for day, rows in weather.items() if tour_hours - {v["hour"] for v in rows}]
        if partial:
            sources.append("天气 · " + _date_intervals(partial) + " 的出游时段仅部分有预报，其余时段天气未知。")
        return weather, sources
    except (Unavailable, TypeError, AttributeError) as err:
        reason = str(err) if isinstance(err, Unavailable) else "响应格式异常"
        return {}, [f"天气 · 和风天气{reason}，本次天气未知，出发前请复查。"]


def _date_intervals(dates):
    spans = []
    for day in sorted(dates):
        if spans and (day - spans[-1][1]).days == 1:
            spans[-1][1] = day
        else:
            spans.append([day, day])
    return "、".join(str(start) if start == end else f"{start} 至 {end}" for start, end in spans)


def _venue_bulletins(catalog, dates):
    file = _env("TRIP_VENUE_EVENTS_FILE")
    if not file:
        return {}, ["景区 · 排队依据时段规则估算，预约余量与临时公告尚未实时核实。"]
    allowed = {p["id"] for p in catalog["places"]}
    events = {}
    sources = []
    try:
        with Path(file).open("rb") as stream:
            raw = stream.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError
        records = json.loads(raw)
        if not isinstance(records, list):
            raise ValueError
        for item in records:
            if not isinstance(item, dict) or item.get("place") not in allowed:
                continue
            if not all(isinstance(item.get(k), str) and item[k].strip() for k in ("startDate", "endDate", "source", "checkedAt")):
                continue
            try:
                start, end = date.fromisoformat(item["startDate"]), date.fromisoformat(item["endDate"])
                checked = datetime.fromisoformat(item["checkedAt"])
            except ValueError:
                continue
            details = {k: True for k in ("closed", "full") if item.get(k) is True}
            queue = item.get("queue")
            if type(queue) is int and 0 <= queue <= 480:
                details["queue"] = queue
            if not details:
                continue
            provenance = f"人工核对公告 · {item['source'][:140]}（核对 {checked:%Y-%m-%d %H:%M}）"
            details.update({k + "Source": provenance for k in tuple(details)})
            applied = False
            for day in dates:
                if start <= day <= end:
                    events.setdefault(day.isoformat(), {}).setdefault(item["place"], {}).update(details)
                    applied = True
            if applied:
                name = _points(catalog)[item["place"]]["name"]
                sources.append(f"人工核对公告 · {name} · {start} 至 {end} · {item['source'][:180]}（核对 {checked:%Y-%m-%d %H:%M}）")
    except (OSError, ValueError, TypeError):
        return {}, ["景区 · 本地公告文件不可读或格式异常；其余客流按时段估算。"]
    return events, sources + ["景区 · 仅上述人工录入记录覆盖对应日期，其余客流按时段估算，实时余票未知。"]


def collect_context(req, catalog):
    dates = _date_range(req)
    with step("核对出游天气") as action:
        weather, sources = _weather(req, catalog, dates)
        if req.get("scenario") == "rain":
            action.finish("按你选择的午后降雨演示安排，未使用实际预报。", "notice")
        elif weather:
            action.finish(f"和风天气提供 {len(weather)}/{len(dates)} 天的部分或全部逐小时预报。",
                          "done" if len(weather) == len(dates) else "notice")
        else:
            action.finish("没有可用的逐小时预报，未将缺失数据视为晴天。", "notice")
    with step("核对场馆与排队信息") as action:
        venues, bulletins = _venue_bulletins(catalog, dates)
        count = sum(len(day) for day in venues.values())
        action.finish(f"核对 {count} 条场馆记录、{len(req.get('reports', []))} 条现场反馈，其余排队时间按时段估算。")
    sources.extend(bulletins)
    sources.append("交通 · 缺少道路数据的路段按两站坐标估算，并预留候车时间。")
    scenario = req.get("scenario", "normal")
    if scenario in ("crowded", "closure"):
        label = "客流拥挤" if scenario == "crowded" else "场馆闭馆"
        sources.append(f"场景 · {label}为面试演示事件，未关联现场实时公告。")
    return {"weather": weather, "routes": {}, "venues": {}, "venuesByDate": venues, "sources": sources}


def _amap(endpoint, params, api_key):
    raw = _json(AMAP + endpoint + "?" + urlencode({**params, "key": api_key}))
    if str(raw.get("status")) != "1":
        code = str(raw.get("infocode", ""))
        raise Unavailable("服务拒绝本次查询" + (f"（错误码 {code}）" if code.isdecimal() else ""))
    return raw


def _drive(origin, dest, key):
    pair = [f"{float(p['lon']):.6f},{float(p['lat']):.6f}" for p in (origin, dest)]
    def query():
        raw = _amap("/v5/direction/driving", {"origin": pair[0], "destination": pair[1], "show_fields": "cost"}, key)
        try:
            path = raw["route"]["paths"][0]
            duration = _number(path["cost"]["duration"], 1, 86400)
            distance = _number(path["distance"], 1, 1_000_000)
            if duration is None or distance is None:
                raise ValueError
        except (TypeError, KeyError, IndexError, ValueError):
            raise Unavailable("路段距离或时间缺失") from None
        return duration, distance, _clock()
    return _cached(("route", _token_id(key), *pair), 300, query)


def _osm_routes(req, catalog, days):
    """One public OSRM table query for all WGS84 stops in this itinerary."""
    points = _points(catalog, req)
    pairs = list(dict.fromkeys((a["id"], b["id"]) for day in days
                              for a, b in zip(day["stops"], day["stops"][1:])
                              if a["id"] != b["id"]))
    ids = list(dict.fromkeys(i for pair in pairs for i in pair if i in points
                             and points[i].get("coordSystem", "WGS84") == "WGS84"))
    if len(ids) < 2:
        return {}, []
    coords = ";".join(f"{points[i]['lon']:.5f},{points[i]['lat']:.5f}" for i in ids)
    url = "https://router.project-osrm.org/table/v1/driving/" + coords + "?annotations=duration"
    try:
        raw = _cached(("osrm", coords), 86400, lambda: _json(url, timeout=5))
        if raw.get("code") != "Ok":
            raise Unavailable("未找到可行车的道路")
        index = {ident: n for n, ident in enumerate(ids)}
        routes = {}
        for a, b in pairs:
            if a not in index or b not in index:
                continue
            i, j = index[a], index[b]
            # Avoid routing a remote landmark from an unrelated road far away.
            if any(_number(raw["sources"][n].get("distance"), 0, 800) is None for n in (i, j)):
                continue
            duration = _number(raw["durations"][i][j], 1, 86400)
            if duration is not None:
                routes[a + "|" + b] = math.ceil(duration / 60)
        if routes:
            return routes, [f"交通 · OSRM · 按 OpenStreetMap 道路网络核对 {len(routes)} 个路段的参考车程，其余路段按坐标估算。车程未计实时拥堵；轮渡和步行接驳需另行核对。"]
    except (Unavailable, KeyError, AttributeError, TypeError, IndexError):
        pass
    return {}, ["交通 · 道路服务未取得可用车程，本次按当地站点坐标估算。"]


def fetch_selected_routes(req, catalog, days):
    key = _env("AMAP_API_KEY")
    info = catalog.get("cityInfo", {})
    osm_routes, osm_notes = {}, []
    if info.get("dynamic"):
        osm_routes, osm_notes = _osm_routes(req, catalog, days)
        if not key or info.get("countryCode") != "CN":
            return osm_routes, osm_notes
    if not key:
        return {}, ["交通 · 未配置高德地图，全部路段使用本地距离估算。"]
    points = _points(catalog, req)
    dynamic = bool(info.get("dynamic"))
    default_crs = "WGS84" if dynamic else "GCJ02"
    if req.get("extraPlaceIds") and info.get("countryCode") == "CN":
        visited = dict.fromkeys(stop["id"] for day in days for stop in day["stops"])
        gps = [ident for ident in visited if ident in points
               and (points[ident].get("coordSystem") or default_crs) == "WGS84"]
        try:
            converted = _amap_coordinates(points, gps, dynamic, key)
        except Unavailable:
            converted = {}
        for ident, coordinates in converted.items():
            lon, lat = map(float, coordinates.split(","))
            points[ident] = dict(points[ident], lon=lon, lat=lat, coordSystem="GCJ02")
    now = _clock()
    selected = {}
    for day in days:
        for a, b in zip(day["stops"], day["stops"][1:]):
            origin, dest = a["id"], b["id"]
            if origin == dest or origin not in points or dest not in points:
                continue
            if any((points[i].get("coordSystem") or default_crs) != "GCJ02" for i in (origin, dest)):
                continue
            try:
                dep = datetime.fromisoformat(f"{day['date']}T{a['end']}").replace(tzinfo=LOCAL)
                timely = -15 <= (dep - now).total_seconds() / 60 <= 90
            except (KeyError, ValueError):
                timely = False
            pair = (origin, dest)
            selected[pair] = selected.get(pair, True) and timely
    pairs = list(selected)[:MAX_LEGS]
    if not pairs:
        return osm_routes, osm_notes

    def fetch(pair):
        try:
            seconds, distance, updated = _drive(points[pair[0]], points[pair[1]], key)
            minutes = seconds / 60 if selected[pair] else distance / 1000 / ROUTE_SPEED_KMH * 60
            return max(1, math.ceil(minutes)), updated, ""
        except Unavailable as err:
            return None, None, str(err)

    first = fetch(pairs[0])
    if first[0] is None and any(code in first[2] for code in ("10001", "10003", "10004", "10009", "HTTP 401", "HTTP 403", "HTTP 429", "超时")):
        return osm_routes, osm_notes + [f"交通 · 高德{first[2]}，未核对的路段按距离估算。"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        answers = [first, *pool.map(fetch, pairs[1:])]
    routes = {}
    last_query = None
    now_count = base_count = 0
    failures = []
    for pair, (minutes, updated, error) in zip(pairs, answers):
        if minutes is None:
            failures.append(error)
            continue
        routes["|".join(pair)] = minutes
        last_query = min(last_query or updated, updated)
        if selected[pair]:
            now_count += 1
        else:
            base_count += 1
    sources = []
    if routes:
        sources.append(f"交通 · 高德地图 · 首轮候选路段核对，最早查询于 {_stamp(last_query)}。临近出发的 {now_count} 段采用接口车程，其余 {base_count} 段按高德道路里程和参考均速 {ROUTE_SPEED_KMH} 公里/小时估算。")
    if failures:
        sources.append(f"交通 · 有 {len(failures)} 段未取得高德结果（{failures[0]}），采用本地估算。")
    if len(selected) > MAX_LEGS:
        sources.append(f"交通 · 单次优先核对前 {MAX_LEGS} 条不同路段，其余按本地距离估算。")
    return {**osm_routes, **routes}, osm_notes + sources


MAX_TRANSIT_LEGS = 8


def _amap_coordinates(points, ids, dynamic, key):
    """Convert only GPS points, in a single batch for the selected route."""
    native, gps = {}, {}
    for ident in ids:
        p = points[ident]
        lon, lat = _number(p.get("lon"), -180, 180), _number(p.get("lat"), -90, 90)
        if lon is None or lat is None:
            continue
        coords = f"{lon:.6f},{lat:.6f}"
        system = p.get("coordSystem") or ("WGS84" if dynamic else "GCJ02")
        if system == "GCJ02":
            native[ident] = coords
        elif system == "WGS84":
            gps[ident] = coords
    if gps:
        group = tuple(dict.fromkeys(gps.values()))
        def convert():
            raw = _amap("/v3/assistant/coordinate/convert", {"locations": "|".join(group), "coordsys": "gps"}, key)
            rows = str(raw.get("locations", "")).split(";")
            if len(rows) != len(group):
                raise Unavailable("坐标转换结果不完整")
            converted = {}
            for original, row in zip(group, rows):
                values = row.split(",")
                if len(values) != 2:
                    raise Unavailable("坐标转换响应异常")
                lon, lat = _number(values[0], -180, 180), _number(values[1], -90, 90)
                if lon is None or lat is None:
                    raise Unavailable("坐标转换响应异常")
                converted[original] = f"{lon:.6f},{lat:.6f}"
            return converted
        converted = _cached(("amap-gps", _token_id(key), group), 86400, convert)
        native.update({ident: converted[coords] for ident, coords in gps.items()})
    return native


def _transit_option(option):
    """Read a complete walk/bus/metro/ferry alternative with its real endpoints."""
    if not isinstance(option, dict):
        return None
    seconds = _number(option.get("duration"), 1, 86400)
    segments = option.get("segments")
    if seconds is None or not isinstance(segments, list):
        return None
    alerts = option.get("emergency") or []
    if isinstance(alerts, dict):
        alerts = [alerts]
    if not isinstance(alerts, list) or any(isinstance(item, dict) and str(item.get("linetype")) == "1" for item in alerts):
        return None
    labels, instructions, walks = [], [], []
    reported_meters, uninterrupted = 0, 0
    known_walk_distances = True
    for segment in segments:
        if not isinstance(segment, dict):
            return None
        for field in ("railway", "taxi"):
            service = segment.get(field)
            if (any(service.values()) if isinstance(service, dict) else service):
                return None
        walking = segment.get("walking")
        if isinstance(walking, dict) and walking:
            duration = _number(walking.get("duration"), 0, 86400)
            meters = _number(walking.get("distance"), 0, 100000)
            if not duration and meters is None:
                return None
            reported_meters += meters or 0
            known_walk_distances &= meters is not None
            walk = math.ceil(duration / 60 if duration else meters / 70)
            if walk:
                uninterrupted += walk
                instructions.append(f"步行约 {walk} 分钟")
        bus = segment.get("bus")
        if not isinstance(bus, dict) or not bus:
            continue
        lines = bus.get("buslines")
        if lines == [] and isinstance(walking, dict) and walking:
            continue
        if not isinstance(lines, list) or not lines or not isinstance(lines[0], dict):
            return None
        if uninterrupted:
            walks.append(uninterrupted)
            uninterrupted = 0
        line = lines[0]  # Other lines in this segment are alternatives for the same boarding leg.
        name = line.get("name")
        stops = [line.get(field) for field in ("departure_stop", "arrival_stop")]
        if not isinstance(name, str) or not name.strip() or not all(
                isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip() for s in stops):
            return None
        kind = line.get("type") or name.split("(")[0].split("（")[0]
        if re.search("轮渡|渡轮|渡船|水上巴士|水上公交", str(kind)):
            label = "轮渡"
        elif re.search("地铁|轻轨|轨道交通", str(kind)):
            label = "地铁"
        else:
            label = "公交"
        labels.append(label)
        boarding = "上船" if label == "轮渡" else "上车"
        instructions.append(f"{stops[0]['name']}{boarding}，乘{name}至{stops[1]['name']}")
    if not labels:
        return None
    if uninterrupted:
        walks.append(uninterrupted)
    total_meters = _number(option.get("walking_distance"), 0, 100000)
    if total_meters is None and not walks:
        return None
    remainder = max(0, (total_meters or 0) - reported_meters)
    longest = max(walks, default=0)
    if remainder > 0 and known_walk_distances:
        walk = math.ceil(remainder / 70)
        # Unlocated walking could extend the longest known approach or transfer.
        longest += walk
        walks.append(walk)
        instructions.append(f"另预留步行接驳约 {walk} 分钟")
    minutes = math.ceil(seconds / 60)
    if sum(walks) > minutes + 1:
        return None
    kinds = list(dict.fromkeys(labels))
    mode = "mixed" if len(kinds) > 1 else "ferry" if kinds == ["轮渡"] else "transit"
    return {"mode": mode, "label": "＋".join(kinds), "containsFerry": "轮渡" in kinds,
            "minutes": minutes, "farePerPerson": _number(option.get("cost"), 0, 10000),
            "walkMin": sum(walks), "maxWalkMin": longest, "detail": " → ".join(instructions)}


def _transit_pairs(days, points):
    times, returns = {}, []
    for day in days:
        for a, b in zip(day["stops"], day["stops"][1:]):
            pair = a["id"], b["id"]
            if pair[0] == pair[1] or b.get("completed") or not all(i in points for i in pair):
                continue
            times.setdefault(pair, set()).add((day.get("date"), a.get("end")))
            if b.get("isReturn"):
                returns.append(pair)
    # Always consider the return legs even on a long multi-day itinerary.
    ordered = dict.fromkeys([*returns, *times])
    return [(pair, next(iter(times[pair])) if len(times[pair]) == 1 else (None, None)) for pair in ordered]


def _direct_km(a, b):
    scale = math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return 111.2 * math.hypot((a["lon"] - b["lon"]) * scale, a["lat"] - b["lat"])


def _verification_pairs(req, catalog, days, points):
    progress = req.get("replan") or {}
    days = days[max(0, progress.get("day", 1) - 1):]
    planned = _transit_pairs(days, points)
    if not days:
        return planned
    origin = progress.get("at") or days[0].get("origin") or req.get("hotel")
    home = days[0].get("destination") or req.get("hotel")
    scheduled = {s["id"] for d in days for s in d["stops"] if s.get("kind") == "visit"}
    missing = [p for p in req.get("must", []) if p in points and p not in scheduled]
    if not scheduled and origin in points:
        # A first pass with no verified bus or bike routes may never leave the hotel.
        nearby = sorted((p for p in catalog.get("places", []) if p["id"] not in req.get("avoid", [])),
                        key=lambda p: _direct_km(points[origin], p))
        missing.extend(p["id"] for p in nearby[:3] if p["id"] not in missing)
    needed = [(d["stops"][-1]["id"], d["destination"]) for d in days
              if d.get("returnConfirmed") is False and d.get("destination") and d.get("stops")]
    needed.extend(pair for p in missing for pair in ((origin, p), (p, home)))
    extra = [(pair, (None, None)) for pair in needed if pair[0] != pair[1] and all(i in points for i in pair)]
    return list(dict(planned[:1] + extra + planned).items())


def _cycling_path(raw):
    route = raw.get("route")
    paths = route.get("paths") if isinstance(route, dict) else None
    if not isinstance(paths, list):
        if str(raw.get("count")) == "0":
            return None
        raise Unavailable("骑行路线响应不完整")
    for path in paths:
        if not isinstance(path, dict):
            continue
        cost = path.get("cost")
        # AMap can return duration on the path itself, even with show_fields=cost.
        duration = cost.get("duration") if isinstance(cost, dict) else None
        seconds = _number(duration or path.get("duration"), 1, 86400)
        meters = _number(path.get("distance"), 1, 25000)
        if not seconds or not meters:
            continue
        for step in path.get("steps") or []:
            if not isinstance(step, dict):
                continue
            navi = step.get("navi")
            kind = navi.get("walk_type") if isinstance(navi, dict) else step.get("walk_type")
            if str(kind) in {"14", "30"} or "轮渡" in str(step.get("instruction", "")):
                break
        else:
            return {"minutes": math.ceil(seconds / 60), "distanceKm": meters / 1000}
    return None


def fetch_cycling_routes(req, catalog, days):
    info = catalog.get("cityInfo") or {}
    key = _env("AMAP_API_KEY")
    if not key or info.get("countryCode", "CN") != "CN" or req.get("transportPreference") == "taxi":
        return {}, []
    points = _points(catalog, req)
    pairs = [pair for pair, _ in _verification_pairs(req, catalog, days, points)
             if .15 <= _direct_km(points[pair[0]], points[pair[1]]) <= 15]
    if not pairs:
        return {}, []
    proposed = {(a["id"], b["id"]) for day in days for a, b in zip(day["stops"], day["stops"][1:])
                if (b.get("transport") or {}).get("mode") == "bike"}
    # Keep required stops in scope and check proposed rides before short walks.
    required = set(req.get("must", []))
    pairs.sort(key=lambda pair: not (pair in proposed or required.intersection(pair)))
    selected = pairs[:MAX_TRANSIT_LEGS]
    ids = list(dict.fromkeys(p for pair in selected for p in pair))
    try:
        coordinates = _amap_coordinates(points, ids, info.get("dynamic"), key)
    except Unavailable as error:
        return {}, [f"骑行 · 高德坐标转换失败（{error}），骑行线路待核实。"]
    routes = {}
    for a, b in selected:
        if a not in coordinates or b not in coordinates:
            continue
        params = {"origin": coordinates[a], "destination": coordinates[b], "show_fields": "cost,navi"}

        def query():
            return _cycling_path(_amap("/v5/direction/bicycling", params, key))
        try:
            routes[a + "|" + b] = _cached(("cycling", _token_id(key), *params.values()), 86400, query)
        except Unavailable as error:
            return routes, [f"骑行 · 已核对 {len(routes)} 段，高德{error}，其他路段以行程所列依据为准。"]
    confirmed = sum(leg is not None for leg in routes.values())
    return routes, [f"骑行 · 高德核对 {len(routes)} 个有向路段，其中 {confirmed} 段有自行车路线。时长以路线详情为准，取还车和租金为估算。"]


def fetch_transit_routes(req, catalog, days):
    info = catalog.get("cityInfo") or {}
    if info.get("countryCode", "CN") != "CN":
        return {}, ["公共交通 · 当前目的地暂无已接入的当地公交线路数据。"]
    key = _env("AMAP_API_KEY")
    if not key:
        return {}, ["公共交通 · 接入高德 Web 服务后可查询国内公交、地铁和线路中的轮渡接驳。"]
    city = info.get("name") or catalog.get("city")
    if not city:
        return {}, ["公共交通 · 缺少可查询的目的地城市。"]
    points = _points(catalog, req)
    all_pairs = _verification_pairs(req, catalog, days, points)
    selected = all_pairs[:MAX_TRANSIT_LEGS]
    if not selected:
        return {}, []
    ids = list(dict.fromkeys(ident for pair, _ in selected for ident in pair))
    try:
        coordinates = _amap_coordinates(points, ids, info.get("dynamic"), key)
    except Unavailable as error:
        return {}, [f"公共交通 · 高德坐标转换失败（{error}），公交线路待核实。"]
    max_walk = req.get("maxWalk", 45)
    def fetch(item):
        (a, b), (day, departure) = item
        if a not in coordinates or b not in coordinates or coordinates[a] == coordinates[b]:
            return None, ""
        params = {"origin": coordinates[a], "destination": coordinates[b], "city": city,
                  "strategy": 3 if max_walk <= 15 else 0, "extensions": "all", "nightflag": 1}
        if day and departure and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", departure):
            params.update(date=day, time=departure)
        def query():
            raw = _amap("/v3/direction/transit/integrated", params, key)
            route = raw.get("route")
            options = route.get("transits") if isinstance(route, dict) else None
            if not isinstance(options, list):
                return []
            return [leg for row in options if (leg := _transit_option(row))]
        try:
            options = _cached(("transit", _token_id(key), tuple(params.items())), 900, query)
        except Unavailable as error:
            return None, str(error)
        valid = [leg for leg in options if leg["maxWalkMin"] <= max_walk]
        if not valid:
            return None, ""
        leg = dict(min(valid, key=lambda r: (r["minutes"], r["walkMin"])))
        slot = params.get("time")
        leg["serviceDate"] = params.get("date")
        leg["departureMinute"] = int(slot[:2]) * 60 + int(slot[3:]) if slot else None
        when = f"按 {day} {slot} 首轮出发时间查询" if slot else "按通用线路查询"
        leg["basis"] = f"高德公交换乘，{when}。总耗时采用接口预计值，候车、班次和当日运营以现场为准。"
        return leg, ""

    answers = [fetch(selected[0])]
    if answers[0][1] and any(c in answers[0][1] for c in ("10001", "10003", "10004", "10009", "HTTP 401", "HTTP 403", "HTTP 429", "超时")):
        return {}, [f"公共交通 · 高德{answers[0][1]}，公交线路待核实。"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers.extend(pool.map(fetch, selected[1:]))
    routes = {"|".join(pair): leg for (pair, _), (leg, _) in zip(selected, answers) if leg}
    sources = [f"公共交通 · 高德公交换乘查询覆盖 {len(selected)} 个有向路段，其中 {len(routes)} 段取得符合步行上限的线路。票价和耗时为接口参考。"]
    if len(all_pairs) > len(selected):
        sources.append(f"公共交通 · 单次最多查询 {MAX_TRANSIT_LEGS} 段，优先核对每日返程。")
    return routes, sources


def geocode_hotel(query, city="yuncheng"):
    """Resolve a specific hotel/address within the selected destination."""
    info = city_catalog(city)["cityInfo"]
    city_name = info["name"]
    adcode_prefix = (info.get("cityCode") or "")[:4]
    west, south, east, north = info["bounds"]
    key = _env("AMAP_API_KEY")
    if info.get("countryCode", "CN") != "CN":
        raise ValueError("此地可选择住宿附近的地标，或从地图复制酒店的经纬度填入下方。")
    if not key:
        raise ValueError("未配置高德地图，请先选择附近地标。")
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError("请填写 2 至 100 字的酒店名称或具体地址。")
    query = query.strip()
    try:
        raw = _amap("/v3/geocode/geo", {"address": query, "city": info.get("cityCode") or city_name}, key)
    except Unavailable as err:
        raise ValueError(f"高德定位失败：{err}。请选附近地标或稍后重试。") from None
    candidates = []
    broad = {"国家", "省", "市", "区县", "乡镇", "村庄", "道路", "道路交叉路口", "未知"}
    for row in raw.get("geocodes") or []:
        if not isinstance(row, dict) or not re.fullmatch(adcode_prefix + (r"[0-9]{2}" if adcode_prefix else r"[0-9]{6}"), str(row.get("adcode", ""))):
            continue
        if not isinstance(row.get("level"), str) or row["level"] in broad:
            continue
        try:
            lon, lat = map(float, row["location"].split(","))
        except (AttributeError, ValueError, KeyError, TypeError):
            continue
        if west <= lon <= east and south <= lat <= north:
            name = row.get("formatted_address")
            candidates.append({"id": "custom", "name": name[:100] if isinstance(name, str) and name else query,
                               "lat": lat, "lon": lon, "coordSystem": "GCJ02"})
    if len(candidates) != 1:
        raise ValueError(f"没有唯一匹配的{city_name}住处，请补充酒店分店名、街道或门牌号，也可选择附近地标。")
    return candidates[0]


_FIELDS = {
    "hotel", "date", "days", "start", "end", "people", "budget", "pace", "must", "interests",
    "maxWalk", "transportPreference", "scenario", "lunch", "replan", "arrival", "departure", "nightHotels", "avoid"
}
_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_INTERESTS = {"历史文化", "艺术展览", "自然风光", "城市漫游", "地方美食", "艺术", "美食", "历史", "自然"}
_TOPICS = ("queue", "cost", "packing", "risks", "route", "transport", "weather")
_QUESTIONS = (
    "这次住在哪里？请提供住处名称或附近地标。",
    "准备哪天出发，计划玩几天？",
    "有几位同行者？预算是人均还是全队总额？",
    "每天大约几点出发，最晚几点想回到住处？",
    "哪一站想加入或移除？请告诉我具体地点。",
    "现在是第几天、几点、在哪一站？已经游览了哪些景点？",
    "固定午餐安排在哪个地点、几点开始？",
    "这次想调整哪个条件，或查看现有行程中的哪项信息？",
)


def _model_patch(patch, request, catalog):
    places = {p["id"] for p in catalog.get("places", [])}
    hotels = {p["id"] for p in catalog.get("hotels", [])}
    points = set(_points(catalog, request))
    if "custom" in points:
        hotels.add("custom")
    allowed = {"hotel": hotels, "arrival": points, "departure": points,
               "pace": {"easy", "normal", "full"}, "transportPreference": get_args(TransportPreference),
               "scenario": {"normal", "rain", "crowded", "closure"}}
    list_values = {"must": places, "avoid": places, "nightHotels": hotels, "interests": _INTERESTS}
    numbers = {"days": (1, MAX_TRIP_DAYS), "people": (1, 12), "budget": (0, 1_000_000), "maxWalk": (1, 240)}
    clean = {}
    for key, value in patch.items():
        if key not in _FIELDS or value == request.get(key):
            continue
        if value is None and key in {"lunch", "replan", "arrival", "departure"}:
            clean[key] = None
        elif key in allowed and isinstance(value, str) and value in allowed[key]:
            clean[key] = value
        elif key in numbers:
            number = _number(value, *numbers[key])
            if number is not None and (key == "budget" or number.is_integer()):
                clean[key] = number if key == "budget" else int(number)
        elif key in list_values and isinstance(value, list) and all(isinstance(v, str) and v in list_values[key] for v in value):
            if len(value) <= (MAX_TRIP_DAYS if key == "nightHotels" else 20):
                clean[key] = value if key == "nightHotels" else list(dict.fromkeys(value))
        elif key == "date" and isinstance(value, str):
            try:
                clean[key] = date.fromisoformat(value).isoformat()
            except ValueError:
                pass
        elif key in {"start", "end"} and isinstance(value, str) and _TIME.fullmatch(value):
            clean[key] = value
        elif key in {"lunch", "replan"} and isinstance(value, dict):
            clock = value.get("time")
            if not isinstance(clock, str) or not _TIME.fullmatch(clock):
                continue
            day = value.get("day", 1)
            if type(day) is not int or not 1 <= day <= MAX_TRIP_DAYS:
                continue
            if key == "lunch":
                where = value.get("place")
                duration = value.get("minutes", 45)
                if isinstance(where, str) and where in points and type(duration) is int and 10 <= duration <= 180:
                    clean[key] = {"place": where, "time": clock, "minutes": duration}
                    if "day" in value:
                        clean[key]["day"] = day
            else:
                where = value.get("at")
                done = value.get("completed", [])
                if not isinstance(where, str) or where not in points or not isinstance(done, list):
                    continue
                if all(isinstance(p, str) and p in places for p in done):
                    clean[key] = {"at": where, "time": clock, "completed": list(dict.fromkeys(done)), "day": day}
    return {k: v for k, v in clean.items() if request.get(k) != v}


def _tool_schema(directory):
    def enum(values):
        return {"type": "string", "enum": list(values)}

    def array(item, limit):
        return {"type": "array", "items": item, "maxItems": limit}

    def obj(fields, required=()):
        return {"type": "object", "properties": fields, "required": list(required), "additionalProperties": False}

    def tool(name, description, params):
        return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}

    hotels = enum(p["id"] for p in directory["hotels"])
    places = enum(p["id"] for p in directory["places"])
    points = enum(p["id"] for group in directory.values() for p in group)
    clock = {"type": "string", "pattern": r"^([01]\d|2[0-3]):[0-5]\d$"}
    day = {"type": "integer", "minimum": 1, "maximum": MAX_TRIP_DAYS}
    lunch = obj({"place": points, "time": clock, "minutes": {"type": "integer", "minimum": 10, "maximum": 180},
                 "day": day}, ("place", "time"))
    replan = obj({"at": points, "time": clock, "day": day, "completed": array(places, 20)}, ("at", "time", "day"))
    patch = obj({
        "hotel": hotels, "arrival": points, "departure": points, "nightHotels": array(hotels, MAX_TRIP_DAYS),
        "date": {"type": "string", "format": "date"}, "days": day, "start": clock, "end": clock,
        "people": {"type": "integer", "minimum": 1, "maximum": 12},
        "budget": {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000_000},
        "maxWalk": {"type": "integer", "minimum": 1, "maximum": 240}, "pace": enum(("easy", "normal", "full")),
        "transportPreference": enum(get_args(TransportPreference)),
        "must": array(places, 20), "avoid": array(places, 20), "interests": array(enum(sorted(_INTERESTS)), 10),
        "scenario": enum(("normal", "rain", "crowded", "closure")),
        "lunch": {"anyOf": [lunch, {"type": "null"}]}, "replan": {"anyOf": [replan, {"type": "null"}]},
    })
    return [
        tool("update_trip", "用户想生成或修改行程。提交用户要求变动的参数，排程程序负责计算。", obj({"patch": patch}, ("patch",))),
        tool("inspect_itinerary", "weather 查询天气、降水和气温，即使尚未生成行程也可使用。transport 查询各段搭乘方式、换乘或返程交通，route 查询游览顺序或时间，queue 查询排队，cost 查询费用，packing 查询携带提醒，risks 查询避雷。",
             obj({"topic": enum(_TOPICS), "place": points}, ("topic",))),
        tool("ask_traveler", "缺少必要信息时，从下列澄清问题中选择最相关的一项。",
             obj({"question": enum(_QUESTIONS)}, ("question",))),
    ]


def _validated_action(action, args, request, catalog, selection):
    if not isinstance(args, dict):
        return None
    result = {"action": action, "patch": {}, "reply": "", "selection": selection}
    if action == "update":
        if not isinstance(args.get("patch"), dict):
            return None
        result["patch"] = _model_patch(args["patch"], request, catalog)
    elif action == "inspect":
        if args.get("topic") not in _TOPICS:
            return None
        result["topic"] = args["topic"]
        if args.get("place") is not None:
            place = args["place"]
            if not isinstance(place, str) or place not in _points(catalog, request):
                return None
            result["place"] = place
    elif action == "clarify":
        question = args.get("question")
        result["reply"] = question if question in _QUESTIONS else _QUESTIONS[-1]
    else:
        return None
    return result


def _parse_action(model_message, request, catalog):
    calls = model_message.get("tool_calls")
    if calls:
        # Validate the entire batch before acting. An invalid or conflicting
        # batch must never leave a partially applied plan change.
        if not isinstance(calls, list) or not 1 <= len(calls) <= 4:
            return None
        actions = []
        for call in calls:
            if not isinstance(call, dict) or call.get("type") != "function":
                return None
            fn = call["function"]
            action = {"update_trip": "update", "inspect_itinerary": "inspect", "ask_traveler": "clarify"}.get(fn["name"])
            parsed = _validated_action(action, json.loads(fn["arguments"]), request, catalog, "tool")
            if not parsed:
                return None
            actions.append(parsed)
        if len(actions) == 1:
            return actions[0]
        updates = [a for a in actions if a["action"] == "update"]
        prompts = [a for a in actions if a["action"] == "clarify"]
        if prompts:
            # A provider may save the known preferences and ask for the
            # missing hotel in one turn. No route may run until it is supplied.
            if (len(actions) == 2 and len(updates) == 1 and prompts[0]["reply"] == _QUESTIONS[0]
                    and not request.get("hotel") and not updates[0]["patch"].get("hotel")):
                return {**updates[0], "reply": prompts[0]["reply"]}
            return None
        if len(updates) > 1:
            return None
        first = updates[0] if updates else actions[0]
        return {**first, "queries": [a for a in actions if a is not first]}
    text = model_message.get("content")
    if not isinstance(text, str):
        return None
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.IGNORECASE)
    args = json.loads(text)
    if not isinstance(args, dict):
        return None
    return _validated_action(args.get("action", "update"), args, request, catalog, "json")


def interpret_with_model(message, request, catalog, history=None):
    """Select bounded tools. The workflow queries live data and computes the actual itinerary."""
    if not capabilities()["model"]:
        return None
    base = (_env("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    try:
        url = urlsplit(base)
        if url.query or url.fragment or url.username or not url.hostname:
            return None
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
            return None
    except ValueError:
        return None
    city_name = catalog.get("city", "当前目的地")
    system = (
        f"你是旅行助手，当前目的地为{city_name}。一条消息可以包含多件事，合并为至多一次更新行程，再按需查询不同主题，工具总数不超过四个。"
        "缺少住处时可先提交已知偏好再追问住处，其他追问单独调用。只修改用户明确提出的字段，未指定的信息保持现状。"
        "不自行填写住处，不回答或承诺路程、票价、余票、天气或排程结果。入住地点只从 hotels 中匹配，"
        "名称无法匹配就请用户用界面定位具体地址；不猜坐标。只使用当前目的地目录中的地点。"
        "字段 hotel=住处ID；arrival/departure=首日出发／末日终点ID；nightHotels=每晚住处ID列表；"
        f"date=YYYY-MM-DD；days=1..{MAX_TRIP_DAYS}；“第N天”表示行程中的日期序号，不能据此修改行程总天数；start/end=每天出门／最晚抵达时间HH:MM；people；budget=全队全程人民币，"
        "预算明确为人均时乘人数；maxWalk=最长连续步行分钟数；pace=easy/normal/full；"
        "transportPreference=auto/walk/transit/bike/taxi，分别为自动选择、步行优先、公交地铁优先、骑行优先、打车优先。仅用户明确偏好打车时设为 taxi。询问已排路线的交通时用 inspect_itinerary 的 transport 主题。"
        "must=完整必去景点ID列表；avoid=完整移除景点ID列表；interests=从历史文化、自然风光、艺术展览、城市漫游、地方美食选；"
        "scenario=normal/rain/crowded/closure（用户明确要切换演示时使用）；"
        "lunch={day,time,minutes,place}（地点取目录ID；取消时用null）；"
        "replan={day,time,at,completed}（用户说明当前位置和时间才使用，已完成景点用ID，不假设）。"
        "询问天气或天气相关建议时选择 inspect_itinerary 的 weather 主题，由天气服务回答。"
        "提到天气时不要改变出发日期，不要自动模拟。单日调整不能修改全程节奏或总天数。"
        "询问行程风险、排队、费用、携带物或顺序时选择 inspect_itinerary。"
        "用户要求规划且已知设置完整时，用空 patch 也可以触发更新。缺必要信息用 ask_traveler。"
        "如接口仅支持文本，请返回 JSON：更新用 action=update 和 patch，查看用 action=inspect、topic 和可选 place，"
        "追问用 action=clarify 和 question。禁止输出代码或自行编写行程结论。"
    )
    directory = {k: [{"id": p["id"], "name": p["name"]} for p in catalog.get(k, [])]
                 for k in ("hotels", "transit", "places")}
    if request.get("customHotel") and "custom" in _points(catalog, request):
        directory["hotels"].append({"id": "custom", "name": request["customHotel"].get("name", "已选住处")})
    recent = []
    if isinstance(history, list):
        for turn in history[-6:]:
            if isinstance(turn, dict) and turn.get("role") in ("user", "assistant"):
                body = turn.get("content", turn.get("text", ""))
                if isinstance(body, str):
                    recent.append({"role": turn["role"], "content": body[:600]})
    context = {"today": _clock().date().isoformat(), "destination": city_name, "directory": directory, "recent": recent,
               "current": {k: request[k] for k in _FIELDS if k in request}, "message": str(message)[:3000]}
    payload = {"model": _env("OPENAI_MODEL"), "messages": [{"role": "system", "content": system},
               {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]}
    url = base + "/chat/completions"
    headers = {"Authorization": "Bearer " + _env("OPENAI_API_KEY")}
    try:
        try:
            raw = _json(url, headers, {**payload, "tools": _tool_schema(directory), "tool_choice": "auto"}, timeout=18)
        except Unavailable as err:
            if str(err) not in {"服务返回 HTTP 400", "服务返回 HTTP 415", "服务返回 HTTP 422", "服务返回 HTTP 501"}:
                raise
            fallback = {**context, "availableTopics": _TOPICS, "clarificationQuestions": _QUESTIONS}
            messages = [payload["messages"][0], {"role": "user", "content": json.dumps(fallback, ensure_ascii=False)}]
            raw = _json(url, headers, {**payload, "messages": messages}, timeout=18)
        return _parse_action(raw["choices"][0]["message"], request, catalog)
    except (Unavailable, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return None
