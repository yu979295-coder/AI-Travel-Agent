"""Read-only weather questions for the selected destination and follow-up turns."""
from datetime import date, timedelta
import re

import providers
from city_search import CitySearchUnavailable, domestic_matches
from conversation import _INTEGER, _ORDINAL, _TIME, _clock, number
from places import destinations, search_destinations


_WEATHER = re.compile(
    r"天气|气象|下雨|有雨|降雨|降水|雨大|雨停|雨会|雨量|雨.{0,6}停|[小中大阵雷暴]雨|淋雨|雨伞|[打带用拿备].{0,3}伞|"
    r"下雪|有雪|晴天|晴吗|阴天|多云|刮风|大风|风力|风速|风大|几级风|湿度|气温|温度|多少度|几度|"
    r"冷不冷|热不热|冷吗|热吗|会冷|会热|穿什么|穿啥|怎么穿|穿衣|穿搭|外套|短袖|紫外线|防晒|晒不晒|"
    r"适合(?:户外|骑车|骑行|出门|爬山)|weather|forecast|rain(?:ing)?\b|temperature", re.I)
_CHANGE = re.compile(r"重排|重新(?:安排|规划|生成)|改[去成为线]|换[成去到]|(?:调整|改改?).{0,4}(?:路线|行程)|"
                     r"(?:安排|规划).{0,8}(?:游|行程|路线|室内)|模拟|演示|切换场景|改到室内|取消行程|避开(?:雨|室外)")
_REPORT = re.compile(r"(?:下雨了|下起雨|正在下雨|开始下雨|下大雨了|有雨了|突然下雨|雨太大)")
_QUESTION = re.compile(r"吗|么|呢|[?？]|会不|要不|是否|怎样|如何|几时|什么时候|几点|需要|查|预报")
_WHEN = re.compile(r"大后天|后天|明天|明早|明晚|明日|今天|今日|今晚|今早|现在|此刻|目前|实时|正在|昨天|today|tomorrow", re.I)
_WEEKDAY = re.compile(r"(下周|本周|这周|周|星期)([一二三四五六日天])")
_DATE = re.compile(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})[日号]?")
_PERIODS = {"凌晨": (0, 5), "早上": (6, 9), "今早": (6, 9), "明早": (6, 9),
            "上午": (6, 11), "中午": (11, 13), "下午": (12, 17), "傍晚": (17, 19),
            "晚上": (18, 23), "今晚": (18, 23), "明晚": (18, 23), "夜里": (20, 23)}
_PERIOD = re.compile("|".join(_PERIODS))
_FOLLOWUP = re.compile(rf"(?:那|那么|再看看|还有)?(?:{_WHEN.pattern}|这几天|周末|{_WEEKDAY.pattern}|"
                       rf"{_DATE.pattern}|第{_INTEGER}[天日]|出发那天|最后一天|{_PERIOD.pattern}|{_TIME.pattern})"
                       rf"(?:{_PERIOD.pattern})?(?:呢|怎么样|如何)?[？?。!！]*$")
_RAIN_TIMING = re.compile(r"(?:几点|什么时候|哪个时段|哪些时段|啥时候|多久|何时).{0,4}(?:下|开始|停|结束)|雨.{0,6}停")
_CITY_FOLLOWUP = re.compile(r"那?([\u4e00-\u9fff]{2,9})呢[？?。!！]*")


def _is_question(text):
    if _CHANGE.search(text) or (_REPORT.search(text) and not _QUESTION.search(text)):
        return False
    return bool(_WEATHER.search(text))


def _followup(text):
    if _FOLLOWUP.fullmatch(text) or _RAIN_TIMING.fullmatch(text.rstrip("呢吗?？")):
        return True
    city = _CITY_FOLLOWUP.fullmatch(text)
    return bool(city and domestic_matches(city[1]))


def _weather_thread(text, history):
    """Only carry weather context across consecutive weather turns."""
    earlier = []
    for turn in reversed(history):
        if turn.get("role") != "user":
            continue
        previous = re.sub(r"\s+", "", turn["content"])
        if not (_is_question(previous) or _followup(previous)):
            if (_is_question(text) and not earlier and re.search("出门|去玩|游玩|出发|出游", previous)
                    and (_WHEN.search(previous) or _PERIOD.search(previous) or _DATE.search(previous))):
                return [text, previous]
            break
        earlier.append(previous)
    if not any(_is_question(q) for q in earlier):
        earlier = []
    if _is_question(text) or (earlier and _followup(text)):
        return [text, *earlier]
    return []


def _location(queries, directory):
    """A question about another city should not switch the user's trip."""
    current = directory["city"]
    for text in queries:
        if current in text or re.search(r"目的地|住处|行程|出发那天|出游当天", text):
            return directory
        for info in destinations():
            if info["name"] in text:
                return {"city": info["name"], "cityInfo": info}
        prefix = text.replace("有没有雨", "有雨").replace("下不下雨", "下雨")
        for token in (_WHEN, _WEEKDAY, _DATE, _ORDINAL, _TIME, _PERIOD):
            prefix = token.sub("", prefix)
        prefix = re.sub(r"^(?:请问|请|帮我|查一下|查询|查查|看看|我想知道|我在|在|那|去|[，,])+", "", prefix)
        match = _WEATHER.search(prefix)
        if match:
            city = re.sub(r"(?:的|在|会不会|有没有|会|是否|可能|要不要|需要|最高|最低|大概|有多|适合|要)+$",
                          "", prefix[:match.start()]).rstrip("，,")
        elif follow := _CITY_FOLLOWUP.fullmatch(text):
            city = follow[1]
        else:
            continue
        if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{2,12}", city):
            continue
        if re.search(r"这|那|怎样|如何|会不|是不是|出发|行程|当地|目的地|附近|时候|未来|最近|几天|下周|周末|第|"
                     r"想|看|查|可以|知道|酒店|住处|出门|出游|旅行|外面|预计|实际|还|应该|有没|能否|请|帮|"
                     r"适合|感觉|几点|容易|用不|下不|返程|最后一天|首日|接下来|一路|全天|全天候", city):
            continue
        if any(city in p["name"] for p in directory["places"]):
            return directory
        matches = domestic_matches(city)
        if not matches:
            if not re.match(r"(?:天气|气温|温度|下雨|有雨)", prefix[len(city):].lstrip("的会")):
                continue
            matches = search_destinations(city)
        exact = [p for p in matches if p["name"].removesuffix("市").casefold() == city.removesuffix("市").casefold()]
        if len(exact) != 1:
            raise ValueError(f"还不能确定「{city}」的位置，请补充城市全名。")
        return {"city": exact[0]["name"], "cityInfo": exact[0]}
    return directory


def _date_range(text, today, req):
    first = date.fromisoformat(req["date"])
    ordinal = _ORDINAL.search(text)
    if ordinal:
        day = int(number(ordinal[1]))
        if not 1 <= day <= req["days"]:
            raise ValueError(f"这次行程共 {req['days']} 天，请指定其中一天或直接说日期。")
        return first + timedelta(days=day - 1), 1
    if re.search(r"行程期间|这趟|旅行期间|出游期间|这次旅行", text):
        return first, req["days"]
    if re.search(r"出发[那当]?天|出游[那当]?天|首日|出发日", text):
        return first, 1
    if re.search(r"最后一天|返程[那当]?天", text):
        return first + timedelta(days=req["days"] - 1), 1
    hit = _DATE.search(text)
    if hit:
        try:
            d = date(int(hit[1] or today.year), int(hit[2]), int(hit[3]))
            if not hit[1] and d < today and today.month == 12 and d.month == 1:
                d = d.replace(year=today.year + 1)
            return d, 1
        except ValueError:
            raise ValueError("这个日期无效，请用“12月18日”这样的格式再问一次。") from None
    span = re.search(rf"(?:未来|接下来|近)({_INTEGER})天", text)
    if span:
        return today, min(30, max(1, int(number(span[1]))))
    if re.search(r"这几天|未来几天|最近几天|接下来几天", text):
        return today, 3
    if "周末" in text:
        saturday = today + timedelta(days=5 - today.weekday() + (7 if "下周末" in text else 0))
        return (today, 1) if saturday < today else (saturday, 2)
    weekday = _WEEKDAY.search(text)
    if weekday:
        delta = "一二三四五六日".index(weekday[2].replace("天", "日")) - today.weekday()
        if weekday[1] == "下周" or (delta < 0 and weekday[1] in ("周", "星期")):
            delta += 7
        return today + timedelta(days=delta), 1
    when = _WHEN.search(text)
    if when:
        shift = {"明天": 1, "明早": 1, "明晚": 1, "明日": 1, "tomorrow": 1, "后天": 2, "大后天": 3, "昨天": -1}
        return today + timedelta(days=shift.get(when[0].lower(), 0)), 1
    return None


def _window(text):
    clock = _TIME.search(text)
    if clock:
        hour, minute = map(int, _clock(clock).split(":"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("时间无效，请用“下午3点”或“15:30”这样的格式再问一次。")
        return hour, hour
    period = _PERIOD.search(text)
    return _PERIODS[period[0]] if period else None


def _time_range(queries, today, req):
    # A new day resets the time window. “那下午呢” changes only the hours,
    # while “要带伞吗” carries both the last date and its time window.
    window = None
    for query in queries:
        window = window or _window(query)
        span = _date_range(query, today, req)
        if span:
            return *span, window or (0, 23)
    return today, 1, window or (0, 23)


def _rain_timing(rows):
    # Only use hours explicitly marked as rain. A probability peak is not an onset time.
    groups = []
    for row in rows:
        if "雨" not in row.get("text", ""):
            continue
        h = row["hour"]
        if groups and groups[-1][1] == h - 1:
            groups[-1][1] = h
        else:
            groups.append([h, h])
    if not groups:
        return "暂时看不出具体降雨时段"
    intervals = "、".join(f"{a:02d}～{b:02d} 时" if a != b else f"{a:02d} 时" for a, b in groups)
    return f"预报有雨的时段为 {intervals}，具体起止时间可能变化"


def _summary(rows, focus, observation=False):
    conditions = list(dict.fromkeys(r["text"] for r in rows if r.get("text")))
    temps = [r["temperature"] for r in rows if r.get("temperature") is not None]
    wet = [r for r in rows if r.get("rain") is not None]
    parts = []
    if conditions:
        parts.append("、".join(conditions[:3]))
    if temps:
        lo, hi = round(min(temps)), round(max(temps))
        parts.append(f"{lo}～{hi}℃" if lo != hi else f"{lo}℃")
    if wet:
        peak = max(wet, key=lambda r: r["rain"])
        prob = round(peak["rain"] * 100)
        if len(wet) == 1:
            parts.append(f"降水概率 {prob}%")
        elif prob:
            parts.append(f"逐小时降水概率最高 {prob}%（{peak['hour']:02d} 时）")
        else:
            parts.append("各小时降水概率均为 0%")
    elif not observation and re.search("雨|伞|降水", focus):
        parts.append("暂无降水概率数据")
    for pattern, key, label, unit in (("风|骑行|骑车", "wind", "风力", "级"),
                                       ("湿度", "humidity", "相对湿度", "%"),
                                       ("防晒|紫外线|晒不晒", "uv", "紫外线指数", "")):
        if re.search(pattern, focus):
            values = [r[key] for r in rows if r.get(key) is not None]
            label_with_peak = label + ("最高" if len(values) > 1 else "")
            parts.append(f"{label_with_peak} {max(values):g}{unit}" if values else f"暂无{label}数据")
    if not temps and re.search("温度|气温|几度|多少度|穿|冷|热", focus):
        parts.append("暂无气温数据")
    if not observation and _RAIN_TIMING.search(focus):
        parts.append(_rain_timing(rows))
    return "，".join(parts)


def _advice(rows, focus, observation=False):
    temperatures = [r["temperature"] for r in rows if r.get("temperature") is not None]
    probs = [r["rain"] for r in rows if r.get("rain") is not None]
    rain_types = list(dict.fromkeys(r["text"] for r in rows if "雨" in r.get("text", "")))
    rainy = bool(rain_types) or max(probs, default=0) >= .4
    if re.search("穿|衣|外套|短袖|冷|热", focus) and temperatures:
        if min(temperatures) < 10:
            clothing = "偏冷，建议穿保暖外套。"
        elif min(temperatures) < 20:
            clothing = "建议带一件方便穿脱的外套。"
        else:
            clothing = "可以穿轻薄透气的衣物。"
        return clothing + ("出门记得带伞。" if rainy else "")
    if re.search("骑车|骑行|爬山|户外|出门", focus):
        if rainy or any(r.get("wind", 0) >= 5 for r in rows):
            return "建议优先选室内活动，出行可考虑公交或地铁。"
        return "出发前请再确认当地风雨和路况。"
    if re.search("防晒|紫外线|晒不晒", focus):
        return "白天在户外久留，建议带帽子和防晒霜。"
    if rainy:
        if observation:
            return "出门记得带伞。"
        if "伞" in focus:
            return "建议带伞，尤其是长时间在户外时。"
        if rain_types:
            return "预报有" + "、".join(rain_types[:2]) + "，建议带伞。"
        return "有降水可能，建议带伞。"
    if probs and re.search("雨|伞|降水|rain", focus, re.I):
        return "降水可能性较低，长时间在户外可备折叠伞。" if max(probs) < .2 else "有降水可能，建议备一把折叠伞。"
    return ""


def answer_weather(message, req, directory, history, *, inferred=False):
    text = re.sub(r"\s+", "", message)
    queries = _weather_thread(text, history)
    if not queries and not inferred:
        return None
    queries = queries or [text]
    focus = next((q for q in queries if _WEATHER.search(q) or _RAIN_TIMING.search(q)), text)
    try:
        location = _location(queries, directory)
        city = location["city"]
        zone = providers.weather_zone(location)
        if zone is None:
            return f"暂时无法确认{city}的当地时区，请核对目的地。"
        now = providers._clock().astimezone(zone)
        today = now.date()
        start, count, (low, high) = _time_range(queries, today, req)
    except OverflowError:
        return "时间超出可查询的范围，请换个时间再试。"
    except (ValueError, CitySearchUnavailable) as exc:
        return str(exc)
    if start < today:
        return f"{city}当地 {start:%m月%d日} 已过去，当前只能查询实况和未来预报。"
    if not providers.capabilities()["weather"]:
        return f"暂时无法查询{city}的天气，和风天气服务尚未配置。"
    request = dict(req, scenario="normal")
    if location is not directory:
        request.pop("customHotel", None)
        request["hotel"] = ""
    current = (start == today and (low, high) == (0, 23)
               and re.search(r"现在|目前|此刻|实时|正在", text)
               and not re.search(r"伞|预报|会下|会有|接下来|接着", text))
    if current:
        obs = providers.weather_observation(request, location)
        if obs and (obs.get("text") or obs.get("temperature") is not None):
            facts = _summary([obs], focus, observation=True)
            advice = _advice([obs], focus, observation=True)
            return f"{city}当地 {obs['time']:%m月%d日 %H:%M} 实况，{facts}。{advice}\n来源：和风天气"
    dates = [start + timedelta(days=i) for i in range(count)]
    if start == today and high < now.hour and count == 1:
        return f"{city}当地这个时段已过去，可以查询接下来的逐小时预报。"
    weather, sources = providers._weather(request, location, dates, detailed=True)
    if not weather:
        if "超出" in sources[0]:
            return f"{city} {start:%m月%d日} 超出当前逐小时预报范围，临近出发时再查会更准确。"
        return f"暂时没查到{city} {start:%m月%d日} 的逐小时预报，请稍后再试。"
    lines, covered = [], []
    for day in dates:
        begin = max(low, now.hour) if day == today else low
        rows = [r for r in weather.get(day.isoformat(), []) if begin <= r["hour"] <= high]
        rows.sort(key=lambda r: r["hour"])
        facts = _summary(rows, focus) if rows else ""
        if not facts:
            continue
        covered.extend(rows)
        hours = f"{rows[0]['hour']:02d} 时" if len(rows) == 1 else f"{rows[0]['hour']:02d}～{rows[-1]['hour']:02d} 时"
        if len({r["hour"] for r in rows}) < rows[-1]["hour"] - rows[0]["hour"] + 1:
            hours += "（部分时段）"
        lines.append(f"{day:%m月%d日} {hours}，{facts}。")
    if not lines:
        return f"和风天气暂未覆盖{city} {start:%m月%d日} 你问的时段，请稍后再查。"
    if len(lines) < count:
        lines.append("其余日期暂无对应时段的预报。")
    advice = _advice(covered, focus)
    label = "实况暂缺，以下是逐小时预报" if current else "当地预报"
    if advice:
        label += " · " + advice
    return f"{city}{label}\n" + "\n".join(lines) + "\n来源：和风天气"
