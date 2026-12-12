"""Bounded route search with time windows, round-trip fares and fixed commitments."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from math import ceil, cos, hypot, isfinite, radians
import re

from places import PLACES, catalog
from schemas import DayRule, MAX_TRIP_DAYS


# Retain the original default-city lookup for callers importing it directly.
# Requests below build their own place and anchor indexes from the selected catalog.
PLACES_BY_ID = {p["id"]: p for p in PLACES}
INTERESTS = {"历史文化": "history", "历史人文": "history", "人文古建": "history",
             "历史": "history", "自然风光": "nature", "自然": "nature", "山水自然": "nature",
             "美食": "food", "地方美食": "food", "艺术": "art", "艺术展览": "art",
             "城市漫游": "city", "城市漫步": "city", "城市": "city"}
PACE = {"easy": (3, 15), "normal": (4, 10), "full": (5, 5)}
BUFFER = 10
# Short offline cycling estimates are limited to these urban districts. In
# Hangzhou the western boundary stays on the east shore of West Lake.
BIKE_ESTIMATE_AREAS = {
    "yuncheng": (110.97, 35.005, 111.06, 35.065),
    "xian": (108.90, 34.20, 109.00, 34.29),
    "hangzhou": (120.161, 30.23, 120.19, 30.29),
    "chengdu": (104.02, 30.635, 104.09, 30.68),
}


def minutes(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("时间请使用 00:00 至 23:59 的格式。")
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def clock(value):
    return f"{value // 60:02d}:{value % 60:02d}"


def number(value, label, lo, hi, integer=True):
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}需要填写数字。") from None
    if isinstance(value, bool) or not isfinite(out) or not lo <= out <= hi or (integer and out != int(out)):
        raise ValueError(f"{label}应在 {lo} 到 {hi} 之间。")
    return int(out) if integer else out


def validate(req, directory=None):
    r = dict(req)
    if directory is None:
        directory = catalog(r.get("city", "yuncheng"), r.get("extraPlaceIds"))
    if not directory["places"]:
        raise ValueError(f"暂时没有取得{directory['city']}可定位的景点，请稍后重试或选择附近城市。")
    city = directory["cityInfo"]
    r["city"] = city["id"]
    r["_cityInfo"] = city
    r["_note"] = directory["note"]
    r["_places"] = {p["id"]: p for p in directory["places"]}
    points = {p["id"]: p for p in directory["hotels"] + directory["places"] + directory["transit"]}
    hotels = {p["id"] for p in directory["hotels"]}
    custom = r.get("customHotel")
    if custom:
        if not isinstance(custom, dict) or custom.get("id") != "custom" or not isinstance(custom.get("name"), str) or not 1 <= len(custom["name"].strip()) <= 100:
            raise ValueError("自定义住处名称不正确。")
        west, south, east, north = city["bounds"]
        points["custom"] = {"id":"custom", "name":custom["name"].strip(),
                            "lat":number(custom.get("lat"),f"{city['name']}住处纬度",south,north,False),
                            "lon":number(custom.get("lon"),f"{city['name']}住处经度",west,east,False)}
        hotels.add("custom")
    r["_points"] = points
    if not isinstance(r.get("hotel"), str) or r.get("hotel") not in hotels:
        raise ValueError("请先选择住处或附近地标，才能规划返程。")
    try:
        trip_date = date.fromisoformat(r["date"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("请选择有效的出行日期。") from None
    r["days"] = number(r.get("days", 1), "天数", 1, MAX_TRIP_DAYS)
    try:
        trip_date + timedelta(days=r["days"] - 1)
    except OverflowError:
        raise ValueError("出行日期超出可规划范围。") from None
    nights = r.get("nightHotels") or []
    if not isinstance(nights, list) or len(nights)>r["days"] or any(not isinstance(p,str) or p not in hotels for p in nights):
        raise ValueError("每日住处须选择有效酒店。")
    r["nightHotels"] = nights + [r["hotel"]] * (r["days"] - len(nights))
    for field in ("arrival", "departure"):
        if r.get(field) and (not isinstance(r[field],str) or r[field] not in points):
            raise ValueError("未找到抵达或离开的地点。")
    r["people"] = number(r.get("people", 1), "人数", 1, 20)
    r["budget"] = number(r.get("budget", 500), "全队全程预算", 0, 1000000, False)
    r["maxWalk"] = number(r.get("maxWalk", 40), "最长连续步行分钟数", 1, 240)
    r["transportPreference"] = r.get("transportPreference", "auto")
    if r["transportPreference"] not in ("auto", "walk", "transit", "bike", "taxi"):
        raise ValueError("请选择有效的交通偏好。")
    r["pace"] = r.get("pace", "normal")
    if r["pace"] not in PACE:
        raise ValueError("请选择有效的游玩强度。")
    r["scenario"] = r.get("scenario", "normal")
    if r["scenario"] not in {"normal", "rain", "crowded", "closure"}:
        raise ValueError("请选择有效的场景。")
    r["startMin"], r["endMin"] = minutes(r.get("start", "09:00")), minutes(r.get("end", "19:00"))
    if r["endMin"] <= r["startMin"]:
        raise ValueError("回到住处的时间须晚于出发时间。")
    for key in ("interests", "must"):
        if not isinstance(r.get(key, []), list) or not all(isinstance(i, str) for i in r.get(key, [])):
            raise ValueError("兴趣和必去地点应为选项列表。")
    r["must"] = set(r.get("must", []))
    if r["must"] - r["_places"].keys():
        raise ValueError(f"必去地点中有不属于{city['name']}目录的地点。")
    rules = r.get("dayRules", [])
    if not isinstance(rules, list) or len(rules) > r["days"]:
        raise ValueError("请为每一天提供至多一条设置。")
    r["_rules"] = {}
    for item in rules:
        rule = DayRule.model_validate(item)
        if rule.day > r["days"] or rule.day in r["_rules"]:
            raise ValueError("请检查单日设置是否重复或超出旅行日期。")
        if set(rule.avoid) - r["_places"].keys():
            raise ValueError(f"第 {rule.day} 天要移除的景点不在{city['name']}目录中。")
        r["_rules"][rule.day] = rule
    r["interests"] = {INTERESTS.get(t, t) for t in r.get("interests", [])}
    if r.get("lunch"):
        meal = r["lunch"]
        if not isinstance(meal, dict) or meal.get("place") not in points:
            raise ValueError("固定午餐需要选定一个地图地点。")
        r["lunch"] = {**meal, "minute": minutes(meal.get("time", "12:00")),
                      "minutes": number(meal.get("minutes", 45), "午餐时长", 5, 240)}
        if meal.get("day") is not None:
            r["lunch"]["day"] = number(meal["day"], "午餐日期序号", 1, r["days"])
    return r, trip_date


def distance(p, q):
    dy = (p["lat"] - q["lat"]) * 111.2
    dx = (p["lon"] - q["lon"]) * cos(radians((p["lat"] + q["lat"]) / 2)) * 111.2
    return hypot(dx, dy) * 1.35


def transport(mode, label, duration, fare, basis, detail, walk=0, longest=None):
    return {"mode": mode, "label": label, "minutes": duration, "fare": fare, "basis": basis,
            "detail": detail, "walkMin": walk, "maxWalkMin": walk if longest is None else longest}


def public_leg(data, people, km):
    """Map a verified public route to whole-party fare and door-to-door time."""
    if not data or data.get("mode") not in ("transit", "ferry", "mixed"):
        return None
    duration = data.get("minutes")
    if not isinstance(duration, (int, float)) or not isfinite(duration) or not 0 < duration < 1440:
        return None
    mode = data["mode"]
    per_person = data.get("farePerPerson")
    basis = data.get("basis") or "公共交通线路资料，班次请于出发前复核。"
    if per_person is None:
        per_person = max(4, ceil(3 + km * .45))
        basis += f" 票价待核实，预算暂按每人 {per_person} 元预留。"
    fare = ceil(per_person * people + (data.get("taxiFare") or 0))
    walk = ceil(data.get("walkMin") or 0)
    longest = ceil(data.get("maxWalkMin", walk))
    labels = {"transit": "公共交通", "ferry": "轮渡", "mixed": "公共交通换乘"}
    leg = transport(mode, data.get("label") or labels[mode], max(ceil(duration), walk), fare, basis,
                    data.get("detail") or "", walk, longest)
    if data.get("sourceUrl"):
        leg["sourceUrl"] = data["sourceUrl"]
    leg["fareEstimated"] = data.get("farePerPerson") is None or bool(data.get("taxiFare"))
    leg["containsFerry"] = mode == "ferry" or bool(data.get("containsFerry"))
    return leg


def bike_leg(routes, key, city, start, end, km, people):
    if key in routes:
        route = routes[key]
        if not isinstance(route, dict):
            return None
        ride, km = route.get("minutes"), route.get("distanceKm")
        if not all(type(v) in (int, float) and isfinite(v) and v > 0 for v in (ride, km)):
            return None
        if ride > 50 or km > 8:
            return None
        ride = ceil(ride)
        basis = "骑行路线与骑行时间采用高德地图参考值。"
    else:
        bounds = BIKE_ESTIMATE_AREAS.get(city)
        if not bounds or km > 5:
            return None
        west, south, east, north = bounds
        if not all(west <= p["lon"] <= east and south <= p["lat"] <= north for p in (start, end)):
            return None
        ride = ceil(km / 12 * 60)
        basis = "骑行路线待核实，按两地坐标估算绕行距离和每小时 12 公里的骑行速度。"
    per_person = 3 * ceil(ride / 30)
    detail = (f"约 {km:.1f} 公里，骑行 {ride} 分钟，另留 6 分钟取还车（含两端各步行 2 分钟）。"
              f"租车费按每人 {per_person} 元预留，出发前确认车辆供应、还车点和实际计费。")
    leg = transport("bike", "骑行", ride + 6, per_person * people, basis, detail, walk=4, longest=2)
    leg["fareEstimated"] = True
    return leg


def make_leg_tool(ctx, req):
    people, points = req["people"], req["_points"]
    maximum, preference = req["maxWalk"], req["transportPreference"]
    roads = ctx.get("routes") or {}
    bikes = ctx.get("bikeRoutes") or {}
    local = ctx.get("localTransitRoutes") or {}
    public = ctx.get("transitRoutes") or {}
    pedestrian = ctx.get("pedestrianPairs") or set()

    @lru_cache(maxsize=2048)
    def candidates(a, b):
        key = f"{a}|{b}"
        km = distance(points[a], points[b])
        sources = [s for s in (local.get(key), public.get(key)) if s]
        ferry_only = any(s.get("requiresFerry") or s.get("mode") == "ferry" or s.get("containsFerry")
                         for s in sources)
        if a == b or (km < .03 and not ferry_only):
            return [(transport("stay", "原地停留", 0, 0, "同一地图位置", ""), None)]
        choices = []
        for source in sources:
            if preference != "taxi" and (source.get("taxiFare") or source.get("containsTaxi")):
                continue
            transit = public_leg(source, people, km)
            if transit and transit["maxWalkMin"] <= maximum and (not ferry_only or transit["containsFerry"]):
                choices.append((transit, source))
        if ferry_only:
            return choices
        walk_minutes = max(1, ceil(km / 4.5 * 60))
        walking = transport("walk", "步行", walk_minutes, 0, "按坐标和每小时 4.5 公里的步速估算，请核对步行入口。",
                            f"估算步行距离约 {km:.1f} 公里。", walk_minutes) if walk_minutes <= maximum else None
        if key in pedestrian:
            return [(walking, None)] if walking else []
        if walking:
            choices.append((walking, None))
        if maximum >= 2:
            bike = bike_leg(bikes, key, req["city"], points[a], points[b], km, people)
            if bike:
                choices.append((bike, None))
        if preference != "taxi":
            return choices
        duration = roads.get(key)
        if isinstance(duration, (int, float)) and isfinite(duration) and duration > 0:
            travel, basis = ceil(duration) + 5, "按地图参考车程加 5 分钟候车，车费按距离估算。"
        else:
            travel, basis = max(8, ceil(km * 2.5) + 5), "按两站坐标估算车程和车费，含 5 分钟候车。"
        cars = ceil(people / 4)
        taxi = transport("taxi", "打车", travel, ceil(max(9, 6 + km * 2.1)) * cars, basis,
                         f"按 {cars} 辆车估算，请在可停靠处上下车。")
        choices.append((taxi, None))
        return choices

    def options(a, b, day, departure, wet):
        choices = []
        for candidate, source in candidates(a, b):
            mode = candidate["mode"]
            if mode == "bike" and wet:
                continue
            if source:
                if source.get("serviceDate") and source["serviceDate"] != day:
                    continue
                queried_at = source.get("departureMinute")
                if queried_at is not None and abs(queried_at - departure) > 30:
                    continue
                last = minutes(source["latestDeparture"]) if source.get("latestDeparture") else None
                if queried_at is not None:
                    last = min(queried_at + 30, last if last is not None else 1439)
                if last is not None:
                    if departure > last:
                        continue
                    candidate = {**candidate, "latestDepartureMin": last}
                if source.get("earliestDeparture"):
                    wait = max(0, minutes(source["earliestDeparture"]) - departure)
                    if wait:
                        candidate = {**candidate, "minutes": candidate["minutes"] + wait,
                                     "detail": f"等至 {source['earliestDeparture']} 再出发。"+candidate["detail"]}
            choices.append(candidate)
        def priority(v):
            mode = v["mode"]
            if wet and mode == "walk" and v["maxWalkMin"] > 5:
                return 5
            if mode == preference or (preference == "transit" and mode in ("ferry", "mixed")):
                return 0
            if mode == "walk" and v["walkMin"] <= 15:
                return 1
            return {"transit": 2, "ferry": 2, "mixed": 2, "bike": 3, "walk": 4, "stay": 0}[mode]
        return sorted(choices, key=priority)
    return options, candidates


@dataclass
class State:
    at: str
    time: int
    stops: list
    visits: frozenset
    cost: int
    score: float
    ate: bool


def stop(points, point_id, kind, name, start, end, extra=0, connection=None, from_id=None, **details):
    p = points[point_id]
    travel, fare = 0, 0
    if connection is not None:
        travel, fare = connection["minutes"], connection["fare"]
        details.update(transport={**connection, "fromId": from_id, "fromName": points[from_id]["name"]},
                       routeBasis=connection["basis"])
    return {"id": point_id, "kind": kind, "name": name, "lat": p["lat"],
            "lon": p["lon"], "start": clock(start), "end": clock(end),
            "travelMin": travel, "queueMin": 0, "walkMin": 0, "cost": fare + extra,
            "fare": fare, "fee": extra, "tip": "", **details}


class DaySearch:
    def __init__(self, req, ctx, day, day_num, leg, remaining_budget, used, endpoint):
        self.r, self.ctx, self.day, self.leg = req, ctx, day, leg
        self.budget, self.used = remaining_budget, used
        self.hotel = endpoint
        self.places = req["_places"]
        self.closure_id = req["_cityInfo"]["closureId"]
        self.crowded_ids = req["_cityInfo"]["crowdedIds"]
        rule = req.get("_rules", {}).get(day_num)
        self.limit, self.rest = PACE[(rule and rule.pace) or req["pace"]]
        # A requested shelter window is a constraint, not a precipitation forecast.
        self.shelter = (range(rule.rainStart, rule.rainEnd + 1)
                        if rule and rule.rainStart is not None else range(0))
        self.weather = {v["hour"]: v for v in (ctx.get("weather") or {}).get(day.isoformat(), [])
                        if isinstance(v, dict) and isinstance(v.get("hour"), int)}
        self.venues = dict(ctx.get("venues") or {})
        for pid, data in ((ctx.get("venuesByDate") or {}).get(day.isoformat()) or {}).items():
            self.venues[pid] = {**self.venues.get(pid, {}), **data}
        self.fixed = req.get("lunch")
        if self.fixed and self.fixed.get("day", day_num) != day_num:
            self.fixed = None
        self.meal_due = bool(self.fixed) or (req["startMin"] <= 12*60 and req["endMin"] >= 13*60)
        self.avoid = set(ctx.get("avoid") or ()) & self.places.keys()
        if rule:
            self.avoid.update(rule.avoid)
        self.reasons = {pid: "按用户要求跳过" for pid in self.avoid}
        self.scenario = req["scenario"]

    def rain(self, hour):
        val = self.weather.get(hour, {}).get("rain")
        if self.scenario == "rain" and 13 <= hour <= 18:
            return max(0.85, val or 0)
        return val

    def wet(self, hour):
        return hour in self.shelter or (self.rain(hour) or 0) >= .65

    def options(self, a, b, departure):
        hour = departure // 60
        wet = self.wet(hour) or self.wet((departure + 10) // 60)
        choices = self.leg(a, b, self.day.isoformat(), departure, wet)
        return [v for v in choices if v["mode"] != "bike" or all(
            not self.wet(h) for h in range(hour, (departure + v["minutes"] - 1) // 60 + 1))]

    def homeward(self, origin, departure, spent):
        return next((v for v in self.options(origin, self.hotel, departure)
                     if departure + v["minutes"] <= self.r["endMin"] - BUFFER
                     and spent + v["fare"] <= self.budget), None)

    def meal(self, s, point, leg, penalty):
        if s.ate or not self.meal_due:
            return None
        duration = self.fixed["minutes"] if self.fixed else 40
        travel, fare = leg["minutes"], leg["fare"]
        arrival = s.time + travel
        if self.fixed:
            start = self.fixed["minute"]
            if arrival > start:
                return None
        else:
            start = max(11*60+40, arrival)
            if start > 13*60+20:
                return None
        end = start + duration
        food = 30 * self.r["people"]
        if self.homeward(point, end, s.cost + fare + food) is None:
            return None
        location = self.r["_points"][point]["name"]
        row = stop(self.r["_points"], point, "lunch", f"午餐 · {location}附近", start, end, extra=food,
                   connection=leg, from_id=s.at, mealCost=food, tip="餐费按人均 30 元估算，可提前确认餐厅等位情况。")
        return State(point, end, s.stops + [row], s.visits, s.cost + row["cost"],
                     s.score - penalty - travel * .65 - max(0, start-arrival)*.12, True)

    def queue(self, place, arrival, info):
        queue = info.get("queue")
        if isinstance(queue, (float, int)) and isfinite(queue) and queue >= 0:
            return ceil(queue), info.get("queueSource") or info.get("source") or "人工核对记录"
        if self.scenario == "crowded" and place["id"] in self.crowded_ids:
            return 55, "拥挤演示情景"
        busy = self.day.weekday() >= 5 and 10 <= arrival // 60 <= 15
        return (20 if busy else 8) if place["indoor"] else (10 if busy else 3), "时段规则估算"

    def visit(self, s, p, leg, penalty, extra_rest):
        pid = p["id"]
        if pid in self.avoid:
            return None
        info = self.venues.get(pid, {})
        if (pid == self.closure_id and self.scenario == "closure") or info.get("closed"):
            self.reasons[pid] = "闭馆或临时关闭"
            return None
        if info.get("full"):
            self.reasons[pid] = "预约已满"
            return None
        if p["walkMin"] > self.r["maxWalk"]:
            self.reasons[pid] = "预计连续步行超过上限"
            return None
        travel, fare = leg["minutes"], leg["fare"]
        arrive = s.time + extra_rest + travel
        queue, queue_basis = self.queue(p, arrive, info)
        entry = max(arrive, minutes(p["opening"])) + queue
        end = entry + p["minutes"]
        if entry > minutes(p["lastEntry"]) or end > minutes(p["closing"]):
            self.reasons.setdefault(pid, "入场或游览时间不足")
            return None
        if not p["indoor"] and self.shelter and arrive < 60 * self.shelter.stop and end > 60 * self.shelter.start:
            self.reasons.setdefault(pid, "与当天指定的避雨时段冲突")
            return None
        rainfall = [self.rain(h) for h in range(entry//60, (end-1)//60+1)]
        if not p["indoor"] and any(v is not None and v >= .65 for v in rainfall):
            self.reasons.setdefault(pid, "预计游览时段降雨概率较高")
            return None
        if not s.ate and self.meal_due:
            last_meal = self.fixed["minute"] if self.fixed else 13*60+20
            if end > last_meal or (self.fixed and not any(
                    end + transfer["minutes"] <= last_meal for transfer in self.options(pid, self.fixed["place"], end))):
                return None
        fee = p["fee"] * self.r["people"]
        cost = s.cost + fare + fee
        if self.homeward(pid, end, cost) is None:
            self.reasons.setdefault(pid, "交通方式、返程时限或预算无法同时满足")
            return None
        tag_score = len(self.r["interests"].intersection(p["tags"])) * 32
        day_cost = fare + fee
        score = s.score + 110 + tag_score - penalty - travel*.65 - queue*.9 - day_cost*.17 - max(0, entry-arrive-queue)*.12
        if pid in self.r["must"]:
            score += 650
        if any(self.rain(h) is not None and self.rain(h) >= .65 for h in range(13, 17)) and not p["indoor"] and end <= 13*60:
            score += 20
        if not p["indoor"] and any(v is not None and .35 <= v < .65 for v in rainfall):
            score -= 15
        row = stop(self.r["_points"], pid, "visit", p["name"], entry, end, extra=fee, connection=leg, from_id=s.at,
                   queueMin=queue, walkMin=p["walkMin"], tip=p["tip"], indoor=p["indoor"],
                   ticketCost=fee, category=p["category"], queueBasis=queue_basis,
                   arrive=clock(arrive), restBefore=extra_rest,
                   lastEntry=p["lastEntry"], dataBasis=p.get("source") or "样例场馆资料",
                   feeKnown=p.get("feeKnown", True))
        return State(pid, end, s.stops+[row], s.visits|{pid}, cost, score, s.ate)

    def search(self, init):
        levels = [init]
        best, best_rank = None, float("-inf")
        # Each extension adds exactly one visit or a meal. Cap the beam while
        # retaining different endpoints and sets of places already visited.
        for _ in range(max(0, self.limit-len(init.visits)) + 2):
            candidates = {}
            for s in levels:
                home = self.homeward(s.at, s.time, s.cost)
                if (s.ate or not self.meal_due) and home is not None:
                    rank = s.score - home["minutes"]*.65 - home["fare"]*.17
                    if rank > best_rank:
                        best, best_rank = s, rank
                extensions = []
                penalty = 12 if self.r["transportPreference"] == "auto" else 45
                if self.meal_due and not s.ate:
                    meal_at = self.fixed["place"] if self.fixed else s.at
                    for index, leg in enumerate(self.options(s.at, meal_at, s.time)):
                        extensions.append(self.meal(s, meal_at, leg, index * penalty))
                if len(s.visits) < self.limit:
                    rest = self.rest if s.stops and s.stops[-1]["kind"] == "visit" else 0
                    for p in self.places.values():
                        if p["id"] not in self.used and p["id"] not in s.visits:
                            options = self.options(s.at, p["id"], s.time + rest)
                            if not options:
                                self.reasons.setdefault(p["id"], "未找到符合交通偏好、步行上限和当时天气的接驳方式")
                            for index, leg in enumerate(options):
                                extensions.append(self.visit(s, p, leg, index * penalty, rest))
                for new in extensions:
                    if new is None:
                        continue
                    key = (new.at, new.visits, new.ate)
                    prev = candidates.get(key)
                    if prev is None or new.score - new.time*.1 > prev.score - prev.time*.1:
                        candidates[key] = new
            # Give meal-completed and meal-pending paths their own slots.
            ranked = sorted(candidates.values(), key=lambda v: v.score, reverse=True)
            levels = [v for v in ranked if v.ate][:28] + [v for v in ranked if not v.ate][:28]
            if not levels:
                break
        return best


def day_endpoints(r, day_num):
    origin = (r.get("arrival") or r["hotel"]) if day_num == 1 else r["nightHotels"][day_num - 2]
    endpoint = (r.get("departure") if day_num == r["days"] else None) or r["nightHotels"][day_num - 1]
    return origin, endpoint


def replan_info(r, first, focus=None):
    update = r.get("replan")
    if not update and not focus:
        return None, []
    if update:
        if not isinstance(update, dict):
            raise ValueError("途中改线信息格式不正确。")
        day_num = number(update.get("day", 1), "当前行程天数", 1, r["days"])
        if focus and focus < day_num:
            raise ValueError("不能重排已结束的日期，请选择当前或之后的行程。")
        now = minutes(update.get("time", ""))
        if now < r["startMin"] or not isinstance(update.get("at"),str) or update["at"] not in r["_points"]:
            raise ValueError("请确认当前时间与所在地点。")
        update = {**update, "number": day_num, "now": now}
    prior = r.get("priorPlan")
    prior_days = prior.get("days") if isinstance(prior, dict) else None
    through = r["days"] if focus else update["number"]
    if not isinstance(prior_days, list) or len(prior_days) < through:
        raise ValueError("途中改线需要原行程，请先规划再修改。")
    if focus and len(prior_days) != r["days"]:
        raise ValueError("行程总天数已变更，请先重新规划。")
    if prior.get("city", "yuncheng") != r["city"]:
        raise ValueError("原行程与当前目的地不同，请先为本目的地生成行程。")
    if focus and prior.get("people") != r["people"]:
        raise ValueError("原行程人数与当前设置不一致或未记录，请先按当前人数重新计算全程费用。")
    for index, old in enumerate(prior_days[:through]):
        if not isinstance(old, dict) or old.get("date") != (first+timedelta(days=index)).isoformat():
            raise ValueError("原行程日期与本次改线不符。")
        rows = old.get("stops")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 40:
            raise ValueError("原行程缺少可核对的站点记录。")
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                    or row["id"] not in r["_points"]):
                raise ValueError("原行程地点已变更，请重新规划。")
            if focus and row["id"] == "custom" and any(
                    row.get(key) != r["_points"]["custom"][key] for key in ("lat", "lon")):
                raise ValueError("自定义住处的位置已更改，请先重新规划。")
            if row.get("kind") not in ("hotel", "visit", "lunch", "current"):
                raise ValueError("原行程站点类型无效。")
            if not isinstance(row.get("name"), str):
                raise ValueError("原行程缺少站点名称。")
            for key in ("cost", "fare", "travelMin", "walkMin", "queueMin", "fee"):
                if (not isinstance(row.get(key), int) or isinstance(row[key], bool)
                        or not 0 <= row[key] <= 1_000_000):
                    raise ValueError("原行程费用或时长数据无效。")
            connection = row.get("transport")
            if connection is not None:
                if (not isinstance(connection, dict) or connection.get("minutes") != row["travelMin"]
                        or connection.get("fare") != row["fare"]
                        or any(type(connection.get(key)) is not int or not 0 <= connection[key] <= row["travelMin"]
                               for key in ("walkMin", "maxWalkMin"))):
                    raise ValueError("原行程的交通费用或时长记录无效。")
            for key in ("ticketCost", "mealCost"):
                if not isinstance(row.get(key,0),int) or not 0 <= row.get(key,0) <= 1_000_000:
                    raise ValueError("原行程费用数据无效。")
            if row["kind"] == "visit":
                if row["id"] not in r["_places"] or not isinstance(row.get("queueBasis"),str):
                    raise ValueError("原行程的景点记录无效。")
                minutes(row.get("lastEntry"))
            minutes(row.get("start"))
            minutes(row.get("end"))
        if focus:
            if old.get("number") != index + 1 or (old.get("origin"), old.get("destination")) != day_endpoints(r, index + 1):
                raise ValueError("原行程的出发或返回地点已变更，请先重新规划。")
            if index + 1 != focus:
                if not old.get("returnConfirmed"):
                    raise ValueError(f"第 {index+1} 天的返程尚未安排，请先处理该日行程。")
                if old.get("cost") != sum(s["cost"] for s in rows):
                    raise ValueError("原行程费用记录不一致，请重新规划。")
                if old.get("maxWalk", 0) > r["maxWalk"]:
                    raise ValueError(f"第 {index+1} 天的步行时长超过新上限，请先重新规划。")
                if minutes(rows[0]["start"]) < r["startMin"] or minutes(rows[-1]["end"]) > r["endMin"]:
                    raise ValueError(f"第 {index+1} 天的原行程与新时间冲突，请先重新规划。")
                meal = r.get("lunch")
                if meal and meal.get("day", index + 1) == index + 1 and not any(
                        s["kind"] == "lunch" and s["id"] == meal["place"] and s["start"] == meal["time"]
                        and minutes(s["end"]) == meal["minute"] + meal["minutes"] for s in rows):
                    raise ValueError(f"第 {index+1} 天的午餐约定已改变，无法只调整第 {focus} 天。")
    completed = (update or {}).get("completed")
    if completed is not None and (not isinstance(completed,list) or any(not isinstance(i,str) or i not in r["_places"] for i in completed)):
        raise ValueError("已完成景点列表无效。")
    return update, prior_days


def planned_prefix(old, cutoff):
    """Preserve the prior plan before a requested change, without asserting a visit took place."""
    rows = [deepcopy(old["stops"][0])]
    for row in old["stops"][1:]:
        # A lunch already scheduled across the cutoff stays at its agreed time.
        if row.get("isReturn") or (minutes(row["end"]) > cutoff and
                                  not (row["kind"] == "lunch" and minutes(row["start"]) < cutoff)):
            break
        rows.append(deepcopy(row))
    at = rows[-1]["id"]
    ready = max(cutoff, minutes(rows[-1]["end"]))
    return State(at, ready, rows, frozenset(s["id"] for s in rows if s["kind"] == "visit"),
                 sum(s["cost"] for s in rows), 0, any(s["kind"] == "lunch" for s in rows))


def day_start(r, day_num, origin, update, previous):
    points = r["_points"]
    if not update or day_num != update["number"]:
        t = r["startMin"]
        row = stop(points, origin, "hotel" if origin in r["nightHotels"]+[r["hotel"]] else "current",
                   points[origin]["name"], t, t, tip="出发前复核天气和当天预约。")
        return State(origin, t, [row], frozenset(), 0, 0, False)
    t, at = update["now"], update["at"]
    selected = update.get("completed")
    original = previous["stops"]
    history = []
    for row in original:
        if row["kind"] in {"hotel","current"} and row is not original[0]:
            continue
        if minutes(row["end"]) > t:
            continue
        if row["kind"] == "visit" and selected is not None and row["id"] not in selected:
            continue
        history.append({**row,"completed":True})
    done = frozenset(s["id"] for s in history if s["kind"] == "visit")
    if selected is not None and set(selected) - done:
        raise ValueError("已完成清单包含原行程中尚未结束或未安排的景点。")
    history.append(stop(points, at, "current", "当前位置 · "+points[at]["name"], t,t,
                        tip="从此处重新评估交通、余量与剩余预算。"))
    return State(at, t, history, done, sum(s["cost"] for s in history), 0,
                 any(s["kind"]=="lunch" for s in history))


def queue_limits(rows, deadline, meal, places_by_id=None, first_mutable=0):
    """Back-propagate closing times and fixed appointments to each pending visit."""
    latest_arrival = deadline - BUFFER
    if places_by_id is None:
        places_by_id = PLACES_BY_ID
    for index in range(len(rows) - 2, first_mutable - 1, -1):
        row, following = rows[index], rows[index + 1]
        if row.get("completed") or row["kind"] in ("hotel", "current"):
            break
        latest_departure = latest_arrival - following["travelMin"]
        service_deadline = (following.get("transport") or {}).get("latestDepartureMin")
        if service_deadline is not None:
            latest_departure = min(latest_departure, service_deadline)
        latest_end = latest_departure - following.get("restBefore", 0)
        duration = minutes(row["end"]) - minutes(row["start"])
        if row["kind"] == "lunch":
            latest_arrival = min(latest_end - duration, meal["minute"] if meal else 13*60+20)
            continue
        venue = places_by_id[row["id"]]
        latest_entry = min(latest_end - duration, minutes(venue["lastEntry"]),
                           minutes(venue["closing"]) - duration)
        earliest = max(minutes(row["arrive"]), minutes(venue["opening"]))
        row["maxQueueMin"] = max(0, latest_entry - earliest)
        latest_arrival = latest_entry - row["queueMin"]


def free_day(day, day_num, start, reason, weather):
    tip = "餐饮和临时活动自行安排，费用未计入。"
    if not weather:
        tip += " 当天暂无逐小时预报，出门前请复核天气。"
    return {"date": day.isoformat(), "number": day_num, "freeDay": True, "stops": start.stops,
            "origin": start.at, "destination": start.at, "returnConfirmed": True, "returnTime": None,
            "bufferMin": None, "visitCount": 0, "travelMin": 0, "walkMin": 0, "maxWalk": 0,
            "cost": 0, "costBreakdown": {"transport": 0, "meals": 0, "tickets": 0},
            "warnings": [reason], "tips": [tip]}


def plan_trip(req, ctx=None, directory=None):
    """Return a JSON-compatible itinerary. A partial plan explicitly names conflicts."""
    if not isinstance(req, dict):
        raise ValueError("规划请求需要是对象。")
    r, first = validate(req, directory)
    places = r["_places"]
    city = r["_cityInfo"]
    ctx = ctx or {}
    focus = None
    if ctx.get("focusDay") is not None and r.get("priorPlan"):
        focus = number(ctx["focusDay"], "调整日期", 1, r["days"])
    update, previous = replan_info(r, first, focus)
    leg, connections = make_leg_tool(ctx, r)
    warnings, trace, tips = [], [], []
    all_used, days, exclusions = set(), [], {}
    candidates = places.keys() - set(ctx.get("avoid", []))
    total, status = 0, "ok"
    if focus:
        # Reserve future days too, so today's search cannot borrow a committed
        # fare or schedule a visit that is still on another day's itinerary.
        for old in previous:
            if old["number"] != focus:
                total += old["cost"]
                all_used.update(row["id"] for row in old["stops"] if row["kind"] == "visit")
        if all_used.intersection(ctx.get("avoid") or ()):
            raise ValueError("要移除的景点在保留日期中，请选择相应日期进行调整。")
        if total > r["budget"]:
            raise ValueError("保留其他日期的开销已超过预算，无法只调整一天。")
        trace.append(f"仅重排第 {focus} 天，其他日期已保留 {len(all_used)} 处景点和 {total:g} 元开销。")
    long_trip = r["days"] > 3 and not focus
    if long_trip:
        # Size daily targets by reachable round trips. More distant candidates still
        # participate in the route search (e.g. on arrival or via another stop).
        bases = set(r["nightHotels"]) | {r["hotel"]}
        reachable = {pid for pid in candidates if places[pid]["walkMin"] <= r["maxWalk"]
                     and any(connections(h, pid) and connections(pid, h) for h in bases)}
        paced = reachable | (r["must"] & candidates)
    for index in range(r["days"]):
        day = first + timedelta(days=index)
        day_num = index + 1
        origin, endpoint = day_endpoints(r, day_num)
        if focus and day_num != focus:
            old = deepcopy(previous[index])
            days.append(old)
            tips.extend(t for t in old.get("tips", []) if t not in tips)
            warnings.extend(f"第 {day_num} 天：{w}" for w in old.get("warnings", []))
            if not old.get("visitCount") and not old.get("freeDay") and status == "ok":
                status = "partial"
            continue
        if update and day_num < update["number"]:
            old = deepcopy(previous[index])
            old["cost"] = sum(s["cost"] for s in old["stops"])
            old["costBreakdown"] = {
                "transport": sum(s["fare"] for s in old["stops"]),
                "meals": sum(s.get("mealCost", 0) for s in old["stops"]),
                "tickets": sum(s.get("ticketCost", 0) for s in old["stops"]),
            }
            old["maxWalk"] = max((max(s["walkMin"], (s.get("transport") or {}).get("maxWalkMin", 0))
                                  for s in old["stops"]), default=0)
            old["walkMin"] = sum(s["walkMin"] + (s.get("transport") or {}).get("walkMin", 0)
                                 for s in old["stops"])
            for s in old["stops"]:
                s["completed"] = True
            days.append(old)
            total += old["cost"]
            all_used.update(s["id"] for s in old["stops"] if s["kind"]=="visit")
            continue
        progress_today = update and day_num == update["number"]
        frozen_count = 0
        if focus and not progress_today and ctx.get("keepBeforeHour") is not None:
            cutoff = number(ctx["keepBeforeHour"], "调整起始时段", 0, 23)
            init = planned_prefix(previous[index], cutoff * 60)
            frozen_count = len(init.stops)
            trace.append(f"第 {day_num} 天保留 {cutoff:02d}:00 前的原定行程，未将计划标为已完成。")
        else:
            init = day_start(r, day_num, origin, update, previous[index] if progress_today else None)
        remaining = r["budget"]-total
        # Spread flexible costs across days. Retry with the whole remaining sum
        # if a daily share prevents lunch or leaves an empty itinerary.
        days_left = 1 if focus else r["days"]-index
        available = candidates - all_used
        outing_days = min(days_left, max(1, len(paced - all_used))) if long_trip else days_left
        share = init.cost + max(0,remaining-init.cost)/outing_days
        search = DaySearch(r, ctx, day, day_num, leg, share, all_used, endpoint)
        can_leave_open = (r["days"] > 3 and not search.fixed and origin == endpoint == init.at
                          and origin in r["nightHotels"] and all(s["id"] == origin and not s["cost"]
                          and s["kind"] in {"current", "hotel"} for s in init.stops))
        if long_trip:
            # Spread verified, unique sights across the booked dates. Give required sights
            # an early opportunity in case a later date has a closure or poor weather.
            due = ceil(day_num * len(paced) / r["days"]) - len(all_used)
            pending_must = r["must"] & available
            search.limit = min(search.limit, max(1, due, len(pending_must), len(init.visits)))
            if can_leave_open and not pending_must and ((paced and due <= 0) or not available):
                days.append(free_day(day, day_num, init, "当天留作自由活动，可搜索并添加其他想去的景点。", search.weather))
                continue
        best = search.search(init)
        missing_today = r["must"] - all_used - (best.visits if best else set())
        if share < remaining and (not best or not best.visits or missing_today):
            reserve_meals = 30 * r["people"] * (outing_days-1) if search.meal_due else 0
            search.budget = max(share, remaining - reserve_meals)
            alternative = search.search(init)
            if alternative and (not best or (len(alternative.visits & r["must"]),alternative.score)
                                > (len(best.visits & r["must"]),best.score)):
                best = alternative
        exclusions.update(search.reasons)
        if can_leave_open and (not best or not best.visits):
            reason = "当天的时间、预算及可用交通内没有排入新景点，已留作自由活动。"
            days.append(free_day(day, day_num, init, reason, search.weather))
            if status == "ok":
                status = "partial"
            continue
        if not best:
            best = init
            status = "infeasible"
            if search.fixed and not init.ate:
                warnings.append(f"第 {day_num} 天的固定午餐无法同时满足出发、返程和预算要求；请调整时间、地点或预算。")
            elif search.meal_due and not init.ate:
                warnings.append(f"第 {day_num} 天无法同时安排午餐、返程及预算。")
            elif search.options(init.at, endpoint, init.time):
                warnings.append(f"第 {day_num} 天可用时间或费用不足，请核对直接返程的预计到达时间与费用。")
        home = search.homeward(best.at, best.time, best.cost)
        if home is None:
            home = next(iter(search.options(best.at, endpoint, best.time)), None)
        target_name = r["_points"][endpoint]["name"]
        if home is None:
            status = "infeasible"
            warnings.append(f"第 {day_num} 天从{r['_points'][best.at]['name']}到{target_name}的返程待安排。当前交通偏好、步行上限、天气和班次下缺少可用路线，请核对当地公交或轮渡班次，也可调整出发地点或时间。")
        home_at = best.time + (home["minutes"] if home else 0)
        overdue = max(0, home_at-r["endMin"])
        if home_at > 1439:
            raise ValueError("当前时间太晚，返程将跨日，请调整返程安排。")
        away = bool(day_num == r["days"] and r.get("departure"))
        if home is not None:
            ending = stop(r["_points"], endpoint, "current" if away else "hotel", target_name,
                          home_at, home_at, connection=home, from_id=best.at, isReturn=True,
                          tip=f"预计{clock(home_at)}抵达，约定最晚{clock(r['endMin'])}。")
        else:
            ending = stop(r["_points"], best.at, "current", r["_points"][best.at]["name"],
                          best.time, best.time, tip=f"返程待安排，请核对前往{target_name}的交通。")
        rows = best.stops+[ending]
        queue_limits(rows, r["endMin"], search.fixed, places, frozen_count)
        day_cost = sum(s["cost"] for s in rows)
        total += day_cost
        if overdue or total > r["budget"]:
            status = "infeasible"
            if overdue:
                warnings.append(f"直接到达{target_name}仍比约定晚 {overdue} 分钟。")
            if total > r["budget"]:
                warnings.append(f"已发生和必要返程的预计费用超出预算 {total-r['budget']:g} 元。")
        visits = [s for s in rows if s["kind"]=="visit"]
        if not visits and status=="ok":
            status="partial"
            warnings.append(f"第 {day_num} 天未找到能满足时间、步行和预算要求的景点组合。")
        elif len(visits) == 1 and status == "ok" and search.limit > 1:
            status = "partial"
            warnings.append(f"第 {day_num} 天仅排入一处景点；时间、步行或预算限制了多站组合。")
        all_used.update(s["id"] for s in visits)
        outdoor = [s for s in visits if not s.get("indoor", True)]
        rain_hours = [h for h in range(r["startMin"]//60,r["endMin"]//60+1)
                      if search.rain(h) is not None and search.rain(h)>=.4]
        day_tips = []
        if search.shelter:
            window = f"{search.shelter.start:02d}:00–{search.shelter.stop-1:02d}:59"
            day_tips.append(f"第 {day_num} 天按避雨要求，在 {window} 避开露天游览和骑行。")
        if rain_hours:
            day_tips.append("预计部分时段有雨，带折叠伞，提前确认上下车地点。")
        if outdoor:
            sunny = any((search.weather.get(h,{}).get("uv") or 0) >= 5
                        for s in outdoor for h in range(minutes(s["start"])//60,(minutes(s["end"])-1)//60+1))
            day_tips.append("户外行程紫外线较强，带好防晒霜与遮阳帽。" if sunny else "有露天步行，随身带水；出门前按紫外线预报准备防晒用品。")
        if any(max(s["walkMin"], (s.get("transport") or {}).get("walkMin", 0)) >= 15 for s in rows):
            day_tips.append("穿舒适的步行鞋，景点之间留出休息时间。")
        if not search.weather:
            day_tips.append("缺少该日逐小时预报，临行前复核天气，保留室内备选。")
        day_warnings = []
        for s in visits:
            if s["queueMin"] >= 20:
                day_warnings.append(f"{s['name']}预计排队 {s['queueMin']} 分钟（{s['queueBasis']}），到场后复核。")
            if minutes(s["lastEntry"])-minutes(s["start"]) < 30:
                day_warnings.append(f"{s['name']}距规划采用的停止入场时间不足半小时，请核对当日入场安排。")
        for pid, info in search.venues.items():
            if pid not in places:
                continue
            field = "closed" if info.get("closed") else "full" if info.get("full") else None
            if field:
                label = "临时关闭" if field == "closed" else "预约已满"
                basis = info.get(f"{field}Source") or info.get("source") or "人工核对记录"
                day_warnings.append(f"{places[pid]['name']}{label}（{basis}），已从当日备选移除。")
        if r["scenario"]=="closure":
            day_warnings.append(f"闭馆演示：{places[search.closure_id]['name']}已从当天候选中移除。")
        if r["scenario"]=="crowded":
            simulated = [places[pid]["name"] for pid in search.crowded_ids
                         if search.venues.get(pid,{}).get("queue") is None and pid not in search.avoid]
            if simulated:
                day_warnings.append("客流演示："+"、".join(simulated)+"按排队 55 分钟重新比较。")
        if r["scenario"]=="rain":
            day_warnings.append("降雨演示：13:00–18:59 的露天游览已避开。")
        if not home:
            day_warnings.append(f"最终抵达{target_name}的交通与时间待安排。")
        if not day_warnings:
            day_warnings.append("出发前核对当天开放与预约信息，最后一段交通已计入。")
        if home and r["endMin"]-home_at<30:
            day_warnings.append(f"抵达{target_name}后仅剩 {max(0,r['endMin']-home_at)} 分钟余量，留意路况。")
        day_label=day.isoformat()
        traffic=sum(v["fare"] for v in rows)
        food=sum(v.get("mealCost",0) for v in rows)
        tickets=sum(v.get("ticketCost",0) for v in rows)
        for msg in day_tips:
            if msg not in tips:
                tips.append(msg)
        warnings.extend(f"第 {day_num} 天：{s}" for s in day_warnings)
        return_note = f"预计 {clock(home_at)} 抵达{target_name}" if home else "返程待安排"
        trace.append(f"{day_label} 比较{city['name']}的 {len(places)} 个候选的天气、入场、排队与步行约束，选定 {len(visits)} 站，交通约 {sum(s['travelMin'] for s in rows)} 分钟，{return_note}。")
        days.append({"date":day_label,"number":day_num,"stops":rows,"cost":day_cost,
                     "origin":origin,"destination":endpoint,"returnTime":clock(home_at) if home else None,
                     "returnConfirmed":bool(home),"bufferMin":r["endMin"]-home_at if home else None,"visitCount":len(visits),
                     "travelMin":sum(s["travelMin"] for s in rows),
                     "walkMin":sum(s["walkMin"] + (s.get("transport") or {}).get("walkMin", 0) for s in rows),
                     "maxWalk":max(max(s["walkMin"], (s.get("transport") or {}).get("maxWalkMin", 0)) for s in rows),
                     "costBreakdown":{"transport":traffic,"meals":food,"tickets":tickets},
                     "warnings":day_warnings,"tips":day_tips})
        if home is None and day_num < r["days"]:
            warnings.append("当晚尚未抵达住处，后续日期需在确认住宿和交通后重新安排。")
            if not focus:
                break
    for pid in sorted(r["must"]-all_used):
        if status=="ok":
            status="partial"
        reason = exclusions.get(pid,"未能在时间、预算和已有约定内排入")
        warnings.insert(0,f"必去地点「{places[pid]['name']}」未排入：{reason}。")
    skipped = (set(ctx.get("avoid") or ()) & places.keys()) - r["must"]
    if skipped:
        trace.append("按用户要求跳过："+"、".join(places[pid]["name"] for pid in sorted(skipped))+"。")
    unpriced = sum(s.get("feeKnown") is False for d in days for s in d["stops"] if s["kind"] == "visit")
    return {"city":city["id"],"cityName":city["name"],"status":status,"days":days,"totalCost":total,"budget":r["budget"],
            "people":r["people"],
            "unpricedVisits":unpriced,
            "maxWalk":max(d.get("maxWalk",0) for d in days),"visitCount":len(all_used),
            "costBreakdown":{key:sum(d.get("costBreakdown",{}).get(key,0) for d in days)
                             for key in ("transport","meals","tickets")},
            "warnings":warnings,"tips":tips,"trace":trace,"note":r["_note"],
            "sources":ctx.get("sources",[])}
