"""Look up a visitor attraction by name within the selected destination."""

import os
import re
import time
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from threading import Lock
from urllib.parse import quote, urlencode

import destination_pois as poi
from city_search import _search_bounds
import providers


class SightSearchUnavailable(RuntimeError):
    """A provider failed and local sources had no matching sight."""


_OSM_LOCK = Lock()
_osm_next_request = 0.0
_OSM_TYPES = {
    "tourism": {"aquarium", "artwork", "attraction", "gallery", "museum", "theme_park", "viewpoint", "zoo"},
    "leisure": {"park", "garden", "nature_reserve", "water_park"},
    "amenity": {"arts_centre", "theatre", "place_of_worship", "marketplace", "planetarium"},
    "natural": {"beach", "cave_entrance", "peak", "spring", "water", "waterfall"},
    "man_made": {"bridge", "lighthouse", "tower", "observatory", "windmill"},
    "building": {"castle", "cathedral", "church", "mosque", "palace", "shrine", "temple"},
    "place": {"island", "islet", "square"},
}
_AUXILIARY = re.compile(r"(?:景区|景点|公园|乐园|博物馆|寺|古镇)[（(\s-]*[东西南北正大]?[门門](?:[（(].*)?[)）]?$|"
                        r"停车|接送点|出发点|上下客|售票|检票|游客服务|旅游专线|公交车站|便利店|纪念品店")
_GENERIC_TERMS = {"博物馆", "公园", "美术馆", "动物园", "植物园", "展览馆", "科技馆", "纪念馆", "广场", "景区", "景点",
                  "museum", "park", "gallery", "garden", "square"}


def _key(name):
    return poi._fold("".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)))


def _city_names(info):
    values = [info.get("name"), info.get("englishName"), info.get("localName"), *(info.get("aliases") or [])]
    return {_key(s).removesuffix("市") for s in values if s}


def _names(item):
    return {_key(name) for name in [item["name"], *(item.get("aliases") or [])] if name}


def _match(terms, item):
    names = _names(item)
    if terms & names:
        return 2
    return int(any(len(term) >= 2 and term in name for term in terms for name in names))


def _usable_name(name):
    return isinstance(name, str) and name.strip() and not poi.NON_SIGHTS.search(name) and not _AUXILIARY.search(name)


def _scope(info, point):
    return point and (poi._within_bounds(info["bounds"], point) if info.get("bounds") else poi._near(info, point))


def _guide_sights(info, terms=None):
    groups, by_name = [], defaultdict(list)
    for p in sorted(poi._guide_candidates(info, named_search=True), key=lambda x: -x["score"]):
        if not _usable_name(p["name"]):
            continue
        names = _names(p)
        # Different language editions may use the same name and mark different entrances.
        other = next((old for key in sorted(names) for old in by_name[key]
                      if poi._distance(p["point"], old["point"]) <= .8), None)
        if other is None:
            other = p
            groups.append(p)
        else:
            aliases = {*p["aliases"], p["name"], *other["aliases"]} - {other["name"]}
            other["aliases"] = sorted(aliases)
        for key in names:
            if other not in by_name[key]:
                by_name[key].append(other)
    return [{**poi._record(p), "aliases": p["aliases"]} for p in groups if terms is None or _match(terms, p)]


def _amap_sights(info, query, key):
    params = {"keywords": query, "region": info.get("cityCode") or info["name"],
              "city_limit": "true", "page_size": "25"}
    rows = providers._amap("/v5/place/text", params, key).get("pois")
    return _amap_records(info, rows)


def _amap_records(info, rows):
    if not isinstance(rows, list):
        raise providers.Unavailable("地点搜索响应格式异常")
    found = []
    city_names = _city_names(info)
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, pid = row.get("name"), row.get("id")
        location = str(row.get("location", "")).split(",")
        if not _usable_name(name) or not isinstance(pid, str) or not pid or len(location) != 2:
            continue
        point = poi._coordinates(*location)
        if not _scope(info, point):
            continue
        if row.get("cityname") and not any(_key(s).removesuffix("市") in city_names
                                           for k in ("cityname", "adname") if isinstance(s := row.get(k), str)):
            continue
        hint = str(row.get("type") or "")
        code = str(row.get("typecode") or "")
        # Include museums, historic sites, parks and natural features, excluding
        # businesses and facilities that merely have the same landmark in their name.
        candidate = poi._candidate("s", name, point, "amap_"+pid,
                                   "https://www.amap.com/place/"+quote(pid, safe=""), 0, "GCJ02", hint)
        if not (code.startswith(("11", "1401", "1402", "1403", "1404", "1405", "1406", "1902"))
                or re.search(r"风景名胜|博物馆|美术馆|展览馆|科技馆|特色商业街|步行街|动物园|水族馆|游乐场|主题公园", hint)
                or (not hint and not code and poi._features(candidate)[0] != poi.GENERIC[0])):
            continue
        item = poi._record(candidate)
        address = "".join(s for k in ("cityname", "adname", "address") if isinstance(s := row.get(k), str))
        if address:
            item["address"] = address
        found.append(item)
    return found


# Use different searches for museums and outdoor sites so small features inside a
# large scenic area don't take up every slot in the nearby results.
_NEARBY_TYPES = ("140100|140200|140400|140500|110204|110205",
                 "110101|110102|110103|110105|110202|110203|110206",
                 "110200|110201|110207|110208")
_FACILITY = re.compile(r"码头|游船|门票|办事处|营业厅|收银|观光车|观光巴士|社区|小广场|道侧|街心|"
                       r"图书馆|书房|阅览室|电瓶车|出租|公交|旅行社|停车|公共设施|展示厅|店[)）]?$|"
                       r"健身|站前广场|站广场|下沉式|休闲广场|商业广场|公司|售楼|体育器材|宠物|萌宠|"
                       r"[-·][东西南北]?[0-9一二三四五六七八九十]+公园$|[-·][东西南北]?[0-9一二三四五六七八九十]*号?门$")
_LANDMARK = re.compile(r"博物[馆院]|纪念[馆园堂碑]|陈列[馆室]|科技馆|美术馆|展览馆|艺术馆|海洋馆|海底世界|"
                       r"遗址|故居|旧居|旧址|名人馆|历史街区|古街|步行街|古镇|老街|文化街|寺庙|教堂|书院|"
                       r"动物园|植物园|公园|湿地|园林|风景区|旅游区|森林|古迹|名胜区$|古城|古村|古塔|"
                       r".{2,}(?:寺|阁|塔|庙|宫|祠|观|城墙|广场|清真寺|大教堂|花园|乐园|海滩|瀑布)$")


def _nearby_amap(info, anchors, key, target):
    points = {p["id"]: p for p in anchors}
    try:
        coords = providers._amap_coordinates(points, list(points), info.get("dynamic"), key)
    except providers.Unavailable:
        return []
    centers = list(dict.fromkeys(coords.values()))
    if not centers:
        return []
    searches = [(centers[(index + page - 1) % len(centers)], types, page)
                for page in (1, 2) for index, types in enumerate(_NEARBY_TYPES)]

    def nearby(spec):
        location, types, page = spec
        params = {"location": location, "types": types, "radius": 4500, "region": info.get("cityCode") or info["name"],
                  "city_limit": "true", "sortrule": "weight", "page_size": 25, "page_num": page}
        def fetch():
            return _amap_records(info, providers._amap("/v5/place/around", params, key).get("pois"))
        try:
            return providers._cached(("nearby", providers._token_id(key), info["id"], *params.values()), 86400, fetch)
        except (providers.Unavailable, HTTPException):
            return []

    with ThreadPoolExecutor(max_workers=2) as pool:
        pages = pool.map(nearby, searches[:min(6, max(2, (target + 14) // 15))])
        return [s for rows in pages for s in rows]


def _sight_keys(place):
    keys = _names(place)
    name = re.sub(r"[（(].*?[)）]", "", place["name"])
    if "-" in name:
        parent, name = name.rsplit("-", 1)
        if not parent.endswith(("风景名胜区", "风景区")):
            keys.add(_key(parent))
    keys.add(_key(name))
    return keys - {""}


def _distinct_sights(candidates, existing, limit):
    seen = {p["id"] for p in existing}
    names = {name for p in existing for name in _sight_keys(p)}
    points = [(p["lon"], p["lat"]) for p in existing]
    additions = []
    for p in candidates:
        if p["id"] in seen or not _usable_name(p["name"]) or _FACILITY.search(p["name"]):
            continue
        if p["id"].startswith("amap_") and not _LANDMARK.search(p["name"]):
            continue
        keys = _sight_keys(p)
        point = (p["lon"], p["lat"])
        if keys & names or any(poi._distance(point, other) < .12 for other in points):
            continue
        additions.append(p)
        seen.add(p["id"])
        names.update(keys)
        points.append(point)
        if len(additions) >= limit:
            break
    return additions


def discover_trip_sights(directory, req, *, indoor_only=False):
    """Find extra candidates for this trip only. A candidate is never automatically mandatory."""
    if req["days"] <= 3 and not indoor_only:
        return []
    info = directory["cityInfo"]
    hotels = {p["id"]: p for p in directory["hotels"]}
    if req.get("customHotel"):
        hotels["custom"] = req["customHotel"]
    stays = dict.fromkeys([req["hotel"], *req.get("nightHotels", [])])
    anchors = [hotels[i] for i in stays if i in hotels]
    if not anchors:
        return []

    def distance(p):
        return min(poi._distance((h["lon"], h["lat"]), (p["lon"], p["lat"])) for h in anchors)

    target = req["days"] * {"easy": 2, "normal": 3, "full": 4}[req["pace"]]
    near_km = min(4.5, req["maxWalk"] * 4.5 / 60 / 1.35)
    existing = directory["places"]
    nearby = sum(p["id"] not in req["avoid"] and distance(p) <= near_km for p in existing)
    if indoor_only:
        # A first pass left an unscheduled day. Probe one more bounded set of
        # distinct indoor venues, even when outdoor landmarks are plentiful.
        target = nearby + 8
    if nearby >= target:
        return []
    try:
        guide = _guide_sights(info)
    except (OSError, EOFError, ValueError):
        guide = []
    key = providers._env("AMAP_API_KEY")
    extra = []
    if info.get("countryCode") == "CN" and key:
        extra = _nearby_amap(info, anchors, key, target - nearby)
    elif not indoor_only and info.get("countryCode") != "CN" and sum(distance(p) <= near_km for p in guide) < target:
        def load():
            return [poi._record(p) for p in poi._osm_candidates(info) if p["role"] == "s"]
        extra = providers._cached(("trip-osm", info["id"]), 86400, load)

    def rank(p):
        km = distance(p)
        return (km > near_km, p["category"] == "当地景点", km)

    if info.get("countryCode") == "CN" and extra:
        # Localized guide listings can be reconciled with the map's Chinese POI names.
        guide = [p for p in guide if re.search(r"[\u4e00-\u9fff]", p["name"])]
    candidates = sorted([*extra, *guide], key=rank)
    if indoor_only:
        candidates = [p for p in candidates if p.get("indoor") and distance(p) <= 7]
    return [dict(p, discovered=True) for p in _distinct_sights(candidates, existing, target - nearby)]


def _osm_sights(info, query):
    bounds = info.get("bounds") or _search_bounds(*info["center"])
    params = {"q": query+", "+info["name"], "format": "geojson", "viewbox": ",".join(map(str, bounds)),
              "bounded": 1, "countrycodes": info["countryCode"].lower(), "addressdetails": 1, "namedetails": 1,
              "accept-language": "zh-CN,zh,en", "limit": 15}
    endpoint = os.environ.get("NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org").rstrip("/")
    url = endpoint+"/search?"+urlencode(params)

    def fetch():
        global _osm_next_request
        with _OSM_LOCK:
            delay = _osm_next_request - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            _osm_next_request = time.monotonic() + 1.01
            return providers._json(url, timeout=5)

    rows = providers._cached(("sight-osm", url), 86400, fetch).get("features")
    if not isinstance(rows, list):
        raise providers.Unavailable("地点搜索响应格式异常")
    found = []
    city_names = _city_names(info)
    for row in rows:
        if not isinstance(row, dict):
            continue
        props, geometry = row.get("properties") or {}, row.get("geometry") or {}
        coords = geometry.get("coordinates")
        if geometry.get("type") != "Point" or not isinstance(coords, list) or len(coords) != 2:
            continue
        point = poi._coordinates(*coords)
        if not _scope(info, point):
            continue
        address = props.get("address") or {}
        if str(address.get("country_code") or "").upper() != info["countryCode"].upper():
            continue
        towns = [address[k] for k in ("city", "town", "village", "municipality") if address.get(k)]
        if towns and not any(_key(t).removesuffix("市") in city_names for t in towns):
            continue
        kind, ident = props.get("osm_type"), str(props.get("osm_id", ""))
        category, subtype = props.get("category"), props.get("type")
        if kind not in {"node", "way", "relation"} or not ident.isdecimal():
            continue
        if category != "historic" and subtype not in _OSM_TYPES.get(category, ()):
            continue
        detail = props.get("namedetails") or {}
        name = detail.get("name:zh-Hans") or detail.get("name:zh") or props.get("name") or detail.get("name")
        if not _usable_name(name):
            continue
        item = poi._record(poi._candidate("s", name, point, f"osm_{kind}_{ident}",
                           f"https://www.openstreetmap.org/{kind}/{ident}", 0, hint=str(subtype)))
        item["aliases"] = sorted({s for k, s in detail.items() if isinstance(s, str)
                                  and (k.startswith("name:") or k in {"name", "official_name", "short_name"})
                                  and s != name})
        if props.get("display_name"):
            item["address"] = props["display_name"]
        found.append(item)
    return found


def _same_place(a, b):
    if a["id"] == b["id"]:
        return True
    if not (_names(a) & _names(b)):
        return False
    if a["id"].startswith("amap_") and b["id"].startswith("amap_"):
        return False  # Distinct provider IDs may be separate venues at neighbouring addresses.
    # GCJ02 and WGS84 coordinates of the same Chinese landmark can differ by several hundred metres.
    guides = a["id"].startswith("wv_") and b["id"].startswith("wv_")
    threshold = .8 if guides or a["coordSystem"] != b["coordSystem"] else .15
    return poi._distance((a["lon"], a["lat"]), (b["lon"], b["lat"])) <= threshold


def search_sights(directory, query):
    """Return named catalog and provider sights, preserving stable catalog identities."""
    if not isinstance(query, str) or len(query) > 80 or not poi._fold(query):
        raise ValueError("请输入 1 至 80 个字符的景点名。")
    query = query.strip()
    info = directory["cityInfo"]
    term = _key(query)
    terms = {term}
    # Users often include a city qualifier which is absent from the official POI name.
    for name in _city_names(info):
        if name and term.startswith(name):
            suffix = term[len(name):].removeprefix("市")
            if len(suffix) >= 2 and suffix not in _GENERIC_TERMS:
                terms.add(suffix)
    existing = [{**p, "coordSystem": p.get("coordSystem") or ("WGS84" if info.get("dynamic") else "GCJ02"),
                 "source": p.get("source") or "本城演示目录"} for p in directory["places"]]
    local = [p for p in existing if _match(terms, p)]
    guide = []
    unavailable = False
    try:
        guide = _guide_sights(info, terms)
    except (OSError, EOFError, ValueError):
        unavailable = True
    remote = []
    try:
        if info.get("countryCode", "").upper() == "CN":
            key = os.environ.get("AMAP_API_KEY", "").strip()
            if key:
                remote = _amap_sights(info, query, key)
        elif not any(_match(terms, p) == 2 for p in local+guide):
            remote = _osm_sights(info, query)
    except (providers.Unavailable, HTTPException):
        unavailable = True
    results = {p["id"]: p for p in local}
    existing_ids = {p["id"]: p for p in existing}
    for p in [*remote, *guide]:
        if not _match(terms, p):
            continue
        # A translated name can be new to the catalog even though the landmark is already there.
        original = existing_ids.get(p["id"]) or results.get(p["id"])
        if original is None:
            original = next((old for old in [*existing, *results.values()] if _same_place(p, old)), None)
        if original:
            original = results.get(original["id"], original)
            aliases = set(original.get("aliases", [])) | set(p.get("aliases", [])) | {p["name"]}
            matched = {**original, "aliases": sorted(aliases - {original["name"]})}
            if p.get("address") and not original.get("address"):
                matched["address"] = p["address"]
            p = matched
        results[p["id"]] = p
    if unavailable and not results:
        raise SightSearchUnavailable("景点查询服务暂时不可用，本城离线目录也没有匹配；请稍后重试。")
    return sorted(results.values(), key=lambda p: -_match(terms, p))[:12]
