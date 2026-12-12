"""Known pedestrian island and its published daytime visitor ferry in Xiamen."""
import json
import math
from functools import lru_cache
from pathlib import Path


TIMETABLE = "https://www.xmferry.com/hxjpj/yk/hx/21069.htm"


@lru_cache(maxsize=1)
def _geography():
    return json.loads(Path(__file__).with_name("geography").joinpath("gulangyu.json").read_text(encoding="utf8"))


def _position(point, geo):
    lon, lat = point["lon"], point["lat"]
    if point.get("coordSystem") == "GCJ02":
        # Local alignment in this harbour only, for approximate shore/access calculations.
        lon, lat = lon - .0049, lat + .0028
    if 118.05 < lon < 118.08 and 24.43 < lat < 24.46:
        # Guidebook pins may be offset onto the water. Use the mapped venue on this island.
        anchor = geo["landmarks"].get(point["name"])
        if anchor:
            return anchor
    return lon, lat


def _on_island(position, ring):
    x, y = position
    inside = False
    for (a, b), (c, d) in zip(ring, ring[1:]):
        if (b > y) != (d > y) and x < (c - a) * (y - b) / (d - b) + a:
            inside = not inside
    return inside


def _access_distance(a, b):
    return 1.35 * math.hypot((a[0] - b[0]) * 101.3, (a[1] - b[1]) * 111.2)


def _clock(minute):
    return f"{minute//60:02d}:{minute%60:02d}"


def _crossing(mainland, island, inbound, req, geo):
    km = _access_distance(mainland, geo["dongdu"])
    dock_walk = math.ceil(km / 4.5 * 60)
    island_walk = math.ceil(_access_distance(island, geo["sanqiutian"]) / 4.5 * 60)
    allow_taxi = req.get("transportPreference", "auto") == "taxi"
    on_foot = dock_walk <= min(req["maxWalk"], 15 if allow_taxi else 45)
    if not on_foot and not allow_taxi:
        # Keep the crossing constraint so a verified transit/ferry route can
        # still serve this pair. The mainland approach is otherwise unknown.
        return {"requiresFerry": True}
    access = dock_walk if on_foot else max(8, math.ceil(km * 2.5) + 5)
    taxi = 0 if on_foot else math.ceil(max(9, 6 + km * 2.1)) * math.ceil(req["people"] / 4)
    land = "步行" if on_foot else "打车"
    estimates = "陆上步行和候船时间" if on_foot else "陆上时间、候船和车费"
    wait, sailing = 30, 20
    if inbound:
        detail = f"{land}约 {access} 分钟到东渡客运码头，预留 {wait} 分钟安检候船，乘船约 {sailing} 分钟到三丘田码头，再步行约 {island_walk} 分钟。"
    else:
        detail = f"步行约 {island_walk} 分钟到三丘田码头，预留 {wait} 分钟候船，乘船约 {sailing} 分钟到东渡客运码头，再{land}约 {access} 分钟。"
    before_boat = (access if inbound else island_walk) + wait
    return {"mode": "ferry", "requiresFerry": True, "label": "轮渡＋" + ("步行" if on_foot else "打车和步行"),
            "detail": detail, "minutes": access + wait + sailing + island_walk,
            "farePerPerson": 35 if inbound else 0, "taxiFare": taxi,
            "walkMin": island_walk + (dock_walk if on_foot else 0),
            "maxWalkMin": max(island_walk, dock_walk if on_foot else 0),
            # Use a conservative daylight planning window inside the published service period.
            "earliestDeparture": _clock(max(0, 8*60 - before_boat)),
            "latestDeparture": _clock(max(0, 17*60 - before_boat)),
            "sourceUrl": TIMETABLE,
            "basis": ("厦门轮渡公布的日间航线。普通往返票按每人 35 元起在进岛时计入，出岛按已持有效返程票估算。"
                      f"{estimates}为估算，预订时需核对当日班次、票档和余票。")}


def ferry_access(req, directory):
    if directory["cityId"] != "geo-1790645":
        return {}
    geo = _geography()
    points = {p["id"]: _position(p, geo) for group in ("places", "hotels", "transit") for p in directory[group]}
    if req.get("customHotel"):
        points["custom"] = _position(req["customHotel"], geo)
    island = {ident for ident, xy in points.items() if _on_island(xy, geo["ring"])}
    pairs = {}
    for a in island:
        for b in points.keys() - island:
            pairs[b + "|" + a] = _crossing(points[b], points[a], True, req, geo)
            pairs[a + "|" + b] = _crossing(points[b], points[a], False, req, geo)
    return {"localTransitRoutes": pairs, "pedestrianPairs": {a + "|" + b for a in island for b in island if a != b}}
