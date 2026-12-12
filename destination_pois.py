"""Discover real, geolocated points for a resolved destination."""

import gzip
import hashlib
import json
import math
import os
import re
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode


GUIDE = Path(__file__).with_name("geo_data") / "wikivoyage-pois.jsonl.gz"
GUIDE_CREDIT = "景点目录 · 维基导游贡献者，CC BY-SA 4.0，2026-03-01 离线摘录。各地点附原文链接。"
OSM_CREDIT = "景点目录 · © OpenStreetMap contributors，ODbL 1.0，https://www.openstreetmap.org/copyright"
WIKI_CREDIT = "景点目录 · 维基百科贡献者，CC BY-SA 4.0。名称与位置来自附近地标条目。"
AMAP_CREDIT = "景点目录 · 高德地图地点搜索，包含已匹配的名称和坐标。"
NOTE = "门票待核实，未计入预算；游览时长、步行时间及可安排时段为规划估算。请在出发前核对当日开放和预约信息。"
NON_SIGHTS = re.compile(r"停车场|售票处|检票口|管理处|管理局|服务中心|游客中心|公交站|地铁站|出入口|卫生间|充电站|候车室|"
                        r"\b(?:car park|parking lot|ticket office|visitor cent(?:re|er)|bus stop|public toilet)\b", re.I)
TYPES = (
    (r"博物[馆館院]|美[术術][馆館]|展[览覽][馆館]|[纪紀]念[馆館]|艺[术術]馆|藝廊|\b(?:museum|mus[eé]e|museo|gallery|galleria)\b", "博物馆与展馆", True, 80, 16, ["art", "history"]),
    (r"公[园園]|花[园園]|植物[园園]|海[滩灘]|瀑布|自然保[护護]|湿地|海滨|海岸|海濱|湖畔|\b(?:park|garden|jardin|beach|waterfall|botanic|lake)\b", "公园与自然景观", False, 65, 25, ["nature", "city"]),
    (r"故[宫宮]|皇[宫宮]|[宫宮]殿|城堡|[遗遺]址|寺|神社|教堂|文庙|牌坊|皇陵|[长長]城|\b(?:temple|castle|palace|pagoda|ruins|cathedral|church|mosque|shrine|basilica|fortress)\b", "历史建筑与遗址", False, 60, 18, ["history", "city"]),
    (r"[广廣][场場]|[钟鐘]楼|城[楼樓]|[铁鐵]塔|觀景|观景|\b(?:square|tower|viewpoint|plaza|piazza)\b", "广场与地标", False, 45, 15, ["city", "history"]),
    (r"夜市|市场|市場|集市|\b(?:bazaar|market)\b", "市集街区", False, 50, 15, ["city", "food"]),
)
GENERIC = ("当地景点", False, 50, 15, ["city"])


def _fold(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(text)).casefold())


def _distance(a, b):
    lon1, lat1, lon2, lat2 = map(math.radians, [*a, *b])
    d = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 12742 * math.asin(min(1, math.sqrt(d)))


def _coordinates(lon, lat):
    try:
        lon, lat = float(lon), float(lat)
    except (TypeError, ValueError, OverflowError):
        return None
    return (lon, lat) if -180 <= lon <= 180 and -90 <= lat <= 90 else None


def _within_bounds(bounds, point):
    lon, lat = point
    west, south, east, north = bounds
    inside_lon = west <= lon <= east if west <= east else lon >= west or lon <= east
    return inside_lon and south <= lat <= north


def _near(info, point):
    return bool(point and (not info.get("bounds") or _within_bounds(info["bounds"], point))
                and _distance(info["center"], point) <= 30)


def _candidate(role, name, point, uid, source, priority, system="WGS84", hint=""):
    return {"role": role, "name": name.strip(), "point": point, "id": uid, "source": source,
            "score": priority, "coordSystem": system, "hint": hint}


@lru_cache(maxsize=1)
def _guide_index():
    cells = defaultdict(list)
    with gzip.open(GUIDE, "rt", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            cells[math.floor(row[1]), math.floor(row[0])].append(row)
    return cells


def _guide_candidates(info, named_search=False):
    lon, lat = info["center"]
    index = _guide_index()
    span = min(180, math.ceil(.3 / max(.001, math.cos(math.radians(lat)))))
    names = [info.get("name"), info.get("englishName"), info.get("localName"), *(info.get("aliases") or [])]
    if named_search:
        names.append(info.get("id"))  # Built-in destinations use their romanized names as IDs.
    local_names = {_fold(n).removesuffix("市") for n in names if n}
    china = info.get("countryCode", "").upper() == "CN"
    matches = []
    xs = range(math.floor(lon)-span, math.floor(lon)+span+1)
    ys = range(math.floor(lat)-1, math.floor(lat)+2)
    bounds = info.get("bounds")
    if named_search and bounds:
        west, south, east, north = map(math.floor, bounds)
        xs = range(west, (east if east >= west else east+360)+1)
        ys = range(south, north+1)
    for x in xs:
        for y in ys:
            for plat, plon, role, name, alt, lang, title in index.get(((x+180)%360-180, y), ()):
                point = (plon, plat)
                if named_search and bounds:
                    inside = _within_bounds(bounds, point)
                else:
                    inside = _near(info, point)
                if not inside or (named_search and role != "s"):
                    continue
                d = _distance((lon, lat), point)
                same_city = _fold(title.split("/")[0]).removesuffix("市") in local_names
                # Distant listings require a destination-specific article to avoid adjacent towns.
                if d > 14 and not same_city and not named_search:
                    continue
                local = name if lang == "zh" or not china else alt or name
                priority = (14 if same_city else 0) + (10 if lang == "zh" else 0)
                uid = hashlib.sha256(f"{lang}/{title}/{name}/{plat}/{plon}".encode()).hexdigest()[:16]
                url = f"https://{lang}.wikivoyage.org/wiki/" + quote(title.replace(" ", "_"))
                item = _candidate(role, local, point, "wv_"+uid, url, priority, hint=name)
                if named_search:
                    item["aliases"] = [value for value in (name, alt) if value and value != local]
                matches.append((same_city, d, item))
    # Near a well-covered town, keep outlying sights only when its own guide lists them.
    nearby_km = 7 if any(matched and row["role"] == "s" for matched, _, row in matches) else 14
    if named_search:
        # Themed guide articles may supply a Chinese alias for a distant attraction
        # independently located by the destination's own guide (e.g. Yuncheng's Yongle Palace).
        local_points = defaultdict(list)
        for matched, _, row in matches:
            if matched:
                local_points[math.floor(row["point"][1]*100)].append(row["point"])
        def corroborated(row):
            band = math.floor(row["point"][1]*100)
            return any(_distance(row["point"], other) <= .25 for k in (band-1, band, band+1)
                       for other in local_points.get(k, ()))
        return [row for matched, d, row in matches if matched or d <= nearby_km or corroborated(row)]
    return [row for matched, d, row in matches if matched or d <= nearby_km]


def _amap_candidates(info, key):
    from providers import Unavailable, _amap

    region = info.get("cityCode") or info["name"]
    def query(spec):
        role, types = spec
        params = {"types": types, "region": region, "city_limit": "true", "page_size": "25"}
        try:
            rows = _amap("/v5/place/text", params, key).get("pois") or []
        except (HTTPException, Unavailable):
            return []
        found = []
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            location = str(row.get("location", "")).split(",")
            name, pid = row.get("name"), row.get("id")
            if not isinstance(name, str) or not isinstance(pid, str) or len(location) != 2:
                continue
            point = _coordinates(*location)
            if _near(info, point):
                found.append(_candidate(role, name, point, "amap_"+pid, "https://www.amap.com/place/"+quote(pid, safe=""),
                                        65-i*.6, "GCJ02", str(row.get("type", ""))))
        return found
    with ThreadPoolExecutor(max_workers=3) as pool:
        groups = list(pool.map(query, [("s", "110000|140100|140400"), ("h", "100100"), ("t", "150100|150200")]))
    return [p for group in groups for p in group]


def _osm_candidates(info):
    from providers import Unavailable, _json

    lon, lat = info["center"]
    # Limit each class separately to leave room for museums, landmarks and transport.
    around = f"(around:8500,{float(lat):.5f},{float(lon):.5f})"
    queries = [
        ('[tourism~"^(museum|gallery|zoo|aquarium|attraction)$"][name]', 45),
        ('[historic~"^(castle|palace|archaeological_site|monastery|fort)$"][name]', 22),
        ('[leisure~"^(park|garden)$"][name][wikidata]', 15),
        ('[railway=station][train=yes][name]', 5),
    ]
    query = "[out:json][timeout:5];" + "".join(f"nwr{around}{selector};out center {limit};" for selector, limit in queries)
    url = "https://overpass-api.de/api/interpreter?" + urlencode({"data": query})
    try:
        elements = _json(url, timeout=7).get("elements", [])
    except (HTTPException, Unavailable):
        return []
    found = []
    for row in elements:
        tags = row.get("tags") or {}
        if tags.get("access") in {"private", "no"}:
            continue
        kind, element_id = row.get("type"), row.get("id")
        name = tags.get("name:zh-Hans") or tags.get("name:zh") or tags.get("name")
        pos = row.get("center", row)
        point = _coordinates(pos.get("lon"), pos.get("lat"))
        if kind not in {"node", "way", "relation"} or not isinstance(element_id, int) or not name or not _near(info, point):
            continue
        role = "t" if tags.get("railway") == "station" else "s"
        hint = " ".join(tags.get(k, "") for k in ("tourism", "historic", "leisure"))
        rank = 6 + 7*bool(tags.get("wikidata")) + 7*bool(tags.get("wikipedia"))
        found.append(_candidate(role, name, point, f"osm_{kind}_{element_id}", f"https://www.openstreetmap.org/{kind}/{element_id}", rank, hint=hint))
    return found


def _features(p):
    value = p["name"] + " " + p["hint"]
    for pattern, *fields in TYPES:
        if re.search(pattern, value, flags=re.I):
            return fields
    return GENERIC


def _wikipedia_candidates(info):
    from providers import Unavailable, _json

    lang = "zh" if info.get("countryCode") in {"CN", "TW", "HK", "MO"} else "en"
    lon, lat = info["center"]
    params = {"action":"query", "format":"json", "formatversion":2, "generator":"geosearch",
              "ggscoord":f"{lat}|{lon}", "ggsradius":10000, "ggslimit":50, "ggsnamespace":0,
              "prop":"coordinates|pageprops", "coprimary":"primary", "colimit":50, "ppprop":"disambiguation"}
    try:
        pages = _json(f"https://{lang}.wikipedia.org/w/api.php?"+urlencode(params), timeout=5).get("query", {}).get("pages", [])
    except (HTTPException, Unavailable):
        return []
    found = []
    excluded = re.compile(r"站(?:[（(].*[）)])?$|(?:村|[镇鎮鄉乡]|街道)$|车站|車站|公交|地铁|地鐵|街道办事处|村民委员会|社区|社區|管理局|小[学學]|中[学學]|"
                          r"\b(?:station|railway|school|university|district|municipality|ward|massacre|battle|demolition)\b", re.I)
    for page in pages:
        if not isinstance(page, dict) or "disambiguation" in (page.get("pageprops") or {}):
            continue
        coords = page.get("coordinates") or []
        name, ident = page.get("title"), page.get("pageid")
        if not coords or not isinstance(name, str) or not isinstance(ident, int) or excluded.search(name):
            continue
        coord = coords[0]
        point = _coordinates(coord.get("lon"), coord.get("lat"))
        if not _near(info, point):
            continue
        p = _candidate("s", name, point, f"wiki_{lang}_{ident}", f"https://{lang}.wikipedia.org/?curid={ident}", 5)
        # Only accept titles which explicitly identify a visitor attraction.
        if _features(p)[0] != GENERIC[0]:
            found.append(p)
    return found


def _select(rows, info):
    def score(p):
        named = _features(p)[0] != GENERIC[0]
        return p["score"] + 8*named - min(16, _distance(info["center"], p["point"])*.85)
    selected = {"s": [], "h": [], "t": []}
    limits = {"s": 20, "h": 3, "t": 4}
    for p in sorted(rows, key=score, reverse=True):
        role, name = p["role"], p["name"]
        bucket = selected[role]
        if len(bucket) >= limits[role] or (role == "s" and NON_SIGHTS.search(name)):
            continue
        if role == "t" and not re.search(r"站|机场|機場|碼頭|码头|station|airport|terminal|gare|bahnhof|aéroport|estaci[oó]n", name, re.I):
            continue
        if any(_fold(old["name"]) == _fold(name) or _distance(old["point"], p["point"]) < .075 for old in bucket):
            continue
        bucket.append(p)
    return selected


def _record(p):
    lon, lat = p["point"]
    item = {k: p[k] for k in ("id", "name", "source", "coordSystem")}
    item.update(lon=lon, lat=lat)
    if p["role"] == "s":
        category, indoor, minutes, walk, tags = _features(p)
        item.update(category=category, indoor=indoor, minutes=minutes, walkMin=walk, tags=tags,
                    opening="09:00", lastEntry="16:30", closing="18:00", fee=0, feeKnown=False,
                    scheduleEstimated=True, tip=NOTE)
    return item


def place_credits(places):
    ids = [p["id"] for p in places]
    return [text for prefix, text in (("amap_", AMAP_CREDIT), ("wv_", GUIDE_CREDIT),
                                      ("osm_", OSM_CREDIT), ("wiki_", WIKI_CREDIT))
            if any(identifier.startswith(prefix) for identifier in ids)]


def discover_pois(info: dict) -> dict:
    """Return planner-ready items for just this city; empty sights means no verified coverage."""
    key = os.environ.get("AMAP_API_KEY", "").strip()
    amap = _amap_candidates(info, key) if key and info.get("countryCode", "").upper() == "CN" else []
    try:
        guide = _guide_candidates(info)
    except (FileNotFoundError, EOFError, gzip.BadGzipFile):
        guide = []
    rows = amap + guide
    selected = _select(rows, info)
    if len(selected["s"]) < 6:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = pool.map(lambda fetch: fetch(info), (_osm_candidates, _wikipedia_candidates))
            for items in responses:
                rows += items
        selected = _select(rows, info)
    # City-centre accommodation is an explicitly approximate route anchor, never an invented hotel.
    lon, lat = info["center"]
    anchor = {"id": "area_"+info["id"], "name": info["name"].removesuffix("市")+"市中心附近（住处估算点）",
              "lon": lon, "lat": lat, "coordSystem": info.get("coordSystem") or "WGS84", "approximate": True}
    output = {key: [_record(row) for row in selected[role]] for key, role in (("places","s"),("hotels","h"),("transit","t"))}
    output["hotels"].insert(0, anchor)
    output["sources"] = place_credits(x for items in selected.values() for x in items)
    output["note"] = " ".join([*output["sources"], NOTE])
    return output
