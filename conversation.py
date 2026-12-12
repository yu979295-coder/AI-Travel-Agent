"""Offline Chinese intent parsing for the demo. Open-ended phrasing can use the model adapter."""
from datetime import date, timedelta
import re

from schemas import local_today
from places import destinations, search_destinations


_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
_DIGITS["两"] = 2
_NUMBER = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千]+)"
_INTEGER = r"(?:\d+|[零一二两三四五六七八九十百千]+)"
_DURATION = rf"{_INTEGER}(?:天|日游)"
_ORDINAL = re.compile(rf"第({_INTEGER})[天日]")


def number(token):
    if token[0].isdigit():
        return float(token) if "." in token else int(token)
    total = digit = 0
    for char in token:
        if char in _DIGITS:
            digit = _DIGITS[char]
        else:
            total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = 0
    return total + digit


def _clock(match):
    period, hours, minutes = match.group("period", "hours", "minutes")
    hour = int(number(hours))
    if period in ("下午", "傍晚", "晚上") and hour < 12:
        hour += 12
    if period == "中午" and hour < 9:
        hour += 12
    minute = 30 if minutes == "半" else int(number(minutes)) if minutes else 0
    return f"{hour:02}:{minute:02}"


_TIME = re.compile(r"(?P<period>早上|上午|中午|下午|傍晚|晚上)?\s*(?P<hours>" + _NUMBER
                   + r")\s*(?:[:：点时])(?P<minutes>半|" + _NUMBER + r")?分?")


def _aliases(item):
    name = item["name"].split("（")[0].replace("附近住处", "")
    aliases = [name, *item.get("aliases", [])]
    if item["id"] == "museum":
        aliases.append("博物馆")
    if item["id"] == "salt_lake":
        aliases.append("盐湖")
    if item["id"] == "nanguan":
        aliases.append("盬街")
    return aliases


def _mentions(text, items):
    matches = []
    for item in items:
        for alias in _aliases(item):
            offset = text.find(alias)
            if offset >= 0:
                matches.append((offset, -len(alias), item["id"], alias))
    result, occupied = [], set()
    for offset, length, ident, alias in sorted(matches, key=lambda m: m[1]):
        span = set(range(offset, offset - length))
        if not occupied.intersection(span):
            occupied.update(span)
            result.append((offset, ident, alias))
    return sorted(result)


def requested_city(message, directory):
    """Resolve an explicit destination before interpreting any city-local identifiers."""
    text = re.sub(r"\s+", "", message)
    options = {item["name"]: item["id"] for item in destinations()}
    names = "|".join(map(re.escape, options))
    if text.removesuffix("市") in options:
        return options[text.removesuffix("市")], ""
    # A later explicit change takes precedence over an earlier city mentioned in passing.
    switches = list(re.finditer(r"改去|换去|目的地(?:改为|改成|换成|设为)", text))
    if switches and not re.search(r"不(?:想|要)?$|别$", text[:switches[-1].start()]):
        text = text[switches[-1].start():]
    # "从杭州去成都" chooses the destination, while "从杭州出发" alone is an origin.
    intent = r"(?:目的地(?:改为|改成|换成|设为|选|是|为)?|换到|改去|换去|改成|换成|想去|要去|打算去|去|前往|到)"
    target = None
    for hit in re.finditer(intent + f"({names})", text):
        if re.search(r"不(?:打算|想|要)?$|别$|取消$", text[:hit.start()]):
            continue
        target = options[hit[1]]
    if target:
        return target, ""
    at_start = re.match(rf"({names})市?(?=[，,。！!]|(?:游玩|玩|游)?{_DURATION}|旅游|旅行|自由行|攻略|怎么玩)", text)
    if at_start:
        return options[at_start[1]], ""
    explicit = re.search(rf"(?:目的地(?:改为|改成|换成|设为|选|是|为)|(?:改去|换去|前往|想去|去))([\u4e00-\u9fff]{{2,12}}?)(?:市?(?:旅游|旅行|自由行)|市?(?:游玩|玩|游)?{_DURATION}|市(?=[，。！,!?？]|$))", text)
    if not explicit:
        explicit = re.fullmatch(r"(?:目的地(?:改为|改成|换成|设为|选|是|为)|改去|换去)([\u4e00-\u9fff]{2,6})[！。!]?", text)
    if not explicit:
        explicit = re.search(r"(?:目的地(?:改为|改成|换成|设为|是)|改去|换去|前往|打算去|准备去|想去|要去|去)([\u4e00-\u9fffA-Za-z·-]{2,24}?)(?=[，。！,!?？]|$)", text)
    if not explicit and not _ORDINAL.search(text) and not re.match(rf"(?:如果|假如|要是|第|我|想|计划|安排|总共|游玩|玩|只玩|改|缩短|延长|这次|行程|骑行|全程|{_DURATION})", text):
        explicit = re.match(rf"([\u4e00-\u9fffA-Za-z·-]{{2,24}}?)(?={_DURATION}|自由行|怎么玩|攻略)", text)
    if not explicit or re.search(r"不(?:打算|想|要)?$|别$|取消$", text[:explicit.start()]):
        return None, ""
    name = explicit[1].removesuffix("游玩").removesuffix("玩").removesuffix("市")
    if (not name or name in ("玩", "游玩", "看看") or re.fullmatch(r"(?:室内|室外|户外)(?:景点|场馆|活动|场所)?", name) or
            _mentions(name, directory["places"] + directory["hotels"] + directory["transit"])):
        return None, ""
    matches = search_destinations(name)
    if len(matches) == 1:
        return matches[0]["id"], ""
    if matches:
        options = "、".join(" · ".join(dict.fromkeys(filter(None, (c["name"], c.get("province"), c.get("country"))))) for c in matches[:3])
        return None, f"「{name}」有多个匹配地点，包括{options}。请在页面顶部搜索城市，选中具体目的地。"
    return None, f"没有查到名为「{name}」的城市。请在顶部搜索完整城市名；如果指的是景点，可以从当前城市的候选景点中选择。"


def parse_local(message: str, req: dict, catalog: dict, prior: dict | None):
    text = re.sub(r"\s+", "", message)
    patch = {}
    modes = {"步行": "walk", "走路": "walk", "公交": "transit", "公共交通": "transit", "地铁": "transit",
             "骑行": "bike", "骑车": "bike", "骑单车": "bike", "骑自行车": "bike", "骑共享单车": "bike",
             "自行车": "bike", "共享单车": "bike", "单车": "bike", "打车": "taxi", "出租车": "taxi", "网约车": "taxi"}
    for clause in re.split(r"[，,。；;！!]", text):
        if re.search(r"(?:吗|么|怎么|怎样|哪|能否|可否|是否|[？?])", clause):
            continue
        if re.search(r"自动(?:选择|安排|推荐)(?:交通|出行)|交通(?:方式|偏好)?(?:改为|用|设为)?自动", clause):
            patch["transportPreference"] = "auto"
            continue
        for match in re.finditer("|".join(modes), clause):
            prefix, suffix = clause[:match.start()], clause[match.end():]
            if re.search(r"(?:不想|不要|不愿|不|避免|少|禁止|别)(?:默认|优先|乘坐|搭乘|乘|坐|再|多)*$", prefix):
                if req.get("transportPreference") == "taxi" and modes[match[0]] == "taxi":
                    patch.setdefault("transportPreference", "auto")
                continue
            if (clause == match[0] or re.search(r"优先|为主|出行|代步", suffix)
                    or re.search(r"(?:优先|偏好|想|希望|改成|改为|尽量|全程|乘坐|搭乘|选择|坐|用)$", prefix)):
                patch["transportPreference"] = modes[match[0]]
    today = local_today()
    explicit = re.search(r"\d{4}-\d{2}-\d{2}", text)
    if explicit:
        patch["date"] = explicit.group()
    elif "后天" in text or "明天" in text or "今天" in text:
        shift = 2 if "后天" in text else 1 if "明天" in text else 0
        patch["date"] = (today + timedelta(days=shift)).isoformat()
    else:
        weekday = re.search(r"(下周|本周|这周|周|星期)([一二三四五六日天])", text)
        if weekday:
            n = "一二三四五六日".index(weekday[2].replace("天", "日"))
            delta = n - today.weekday()
            if weekday[1] == "下周":
                delta += 7
            elif delta < 0:
                delta += 7
            patch["date"] = (today + timedelta(days=delta)).isoformat()
    # “第三天轻松点，其他两天不动” describes scope, not a two-day trip.
    duration_text = re.sub(rf"(?:其[他它余]|剩[下余]|另外|前面?|后面?)({_INTEGER})天", "", text)
    duration = re.search(rf"({_INTEGER})(?:天|日游)", _ORDINAL.sub("", duration_text))
    if duration:
        patch["days"] = int(number(duration[1]))
    for key, pattern in (("people", rf"({_NUMBER})(?:个)?(?:人|位游客)"),
                         ("maxWalk", rf"(?:步行|走路|连续走|最多走)[^，。；]{{0,9}}?({_NUMBER})分钟")):
        match = re.search(pattern, text)
        if match:
            patch[key] = int(number(match[1]))
    if re.search(r"(?:步行|走路|连续走|最多走).{0,8}半小时", text):
        patch["maxWalk"] = 30
    money = re.search(rf"(?:人均|预算|合计|一共|不超过|不超|控制在)\D{{0,5}}?({_NUMBER})(?:块|元)?", text)
    if not money:
        money = re.search(rf"({_NUMBER})(?:块钱|元|块)(?:预算|以内|左右)?", text)
    if money:
        patch["budget"] = number(money[1]) * (patch.get("people", req.get("people", 1)) if "人均" in text else 1)
    for key, tokens in {"easy": ("轻松", "少走", "慢游", "悠闲"), "full": ("紧凑", "多看", "尽量多", "多逛"),
                        "normal": ("正常节奏", "标准节奏")}.items():
        if any(t in text for t in tokens):
            patch["pace"] = key
    interests = [k for k, hints in {"历史文化": ("历史", "古建", "文博"), "自然风光": ("自然", "风景", "山水"),
                                    "美食": ("美食", "小吃"), "艺术": ("艺术", "展览")}.items() if any(h in text for h in hints)]
    if interests:
        patch["interests"] = interests
    place_hits = _mentions(text, catalog["places"])
    hotels = _mentions(text, catalog["hotels"])
    for offset, ident, alias in hotels:
        before = re.split(r"[，,。；;]", text[:offset])[-1]
        before = re.sub(re.escape(catalog["city"]) + r"市?的?$", "", before)
        after = text[offset + len(alias):]
        if re.search(r"(?:住|住宿|酒店|宾馆|民宿)(?:店|处|在|靠近|选在|订在|是|附近|离|就)*$", before) or re.match(r"(?:附近|旁边)?(?:的)?(?:住处|酒店|民宿)", after) or text in {alias, alias + "附近"}:
            patch["hotel"] = ident
            break
    for offset, ident, alias in _mentions(text, catalog.get("transit", [])):
        near = text[max(0, offset - 12):offset]
        after = text[offset + len(alias):offset + len(alias) + 8]
        if "从" in near or "出发" in after or near.endswith("抵达"):
            patch["arrival"] = ident
        elif re.search(r"赶|送|到|去", near):
            patch["departure"] = ident
    if re.search(r"模拟|演示|切换.{0,4}场景", text) and re.search(r"下雨|有雨|雨天|降雨", text):
        patch["scenario"] = "rain"
    if "恢复常规" in text or "取消模拟" in text:
        patch["scenario"] = "normal"
    must = list(req.get("must", []))
    avoid = list(req.get("avoid", []))
    reports = list(req.get("reports", []))
    progress = req.get("replan") or {}
    clauses = []
    stated_day = None
    for clause in re.split(r"[，,。；;！!]", text):
        ordinal = _ORDINAL.search(clause)
        if ordinal:
            stated_day = int(number(ordinal[1]))
        clauses.append((clause, stated_day))
    for clause, stated_day in clauses:
        for _, ident, alias in _mentions(clause, catalog["places"]):
            queue = re.search(rf"排(?:队|了).{{0,6}}?({_NUMBER})分钟", clause)
            kind = "closed" if re.search(r"闭馆|关闭|闭园|停开", clause) else "full" if re.search(r"约满|满员|无票", clause) else "queue" if queue else ""
            if kind:
                first_date = date.fromisoformat(patch.get("date", req.get("date") or today.isoformat()))
                day = stated_day or progress.get("day", 1)
                if not 1 <= day <= patch.get("days", req.get("days", 1)):
                    raise ValueError("现场反馈日期超出这次旅行的天数。")
                if (date.max - first_date).days < day - 1:
                    raise ValueError("旅行日期超出可规划的范围。")
                report_date = (first_date + timedelta(days=day - 1)).isoformat()
                reports = [r for r in reports if (r["place"], r["date"], r["kind"]) != (ident, report_date, kind)]
                reports.append({"place": ident, "date": report_date, "kind": kind, "minutes": int(number(queue[1])) if queue else 0})
            elif re.search(r"不去|不想去|取消|删掉|去掉", clause):
                if ident in must:
                    must.remove(ident)
                if ident not in avoid:
                    avoid.append(ident)
            elif re.search(r"想去|必去|加上|加一个|一定|要去|加一站|喜欢去", clause) and ident not in must:
                must.append(ident)
                if ident in avoid:
                    avoid.remove(ident)
    if must != req.get("must", []):
        patch["must"] = must
    if avoid != req.get("avoid", []):
        patch["avoid"] = avoid
    if reports != req.get("reports", []):
        patch["reports"] = reports
    if not place_hits and re.search(r"人多|拥挤|客流高峰", text):
        patch["scenario"] = "crowded"
    all_places = catalog["places"] + catalog["hotels"] + catalog.get("transit", [])
    for clause, stated_day in clauses:
        time = _TIME.search(clause)
        if time is None:
            continue
        clock = _clock(time)
        hits = _mentions(clause, all_places)
        if re.search(r"午饭|用餐|午餐", clause):
            if hits:
                patch["lunch"] = {"place": hits[0][1], "time": clock, "minutes": 60}
            elif req.get("lunch"):
                patch["lunch"] = dict(req["lunch"], time=clock)
            if "lunch" in patch and stated_day is not None:
                patch["lunch"]["day"] = stated_day
        elif "现在" in clause and prior and hits:
            day = stated_day or progress.get("day", 1)
            completed = progress.get("completed", []) if progress.get("day") == day else []
            if re.search(r"按原计划|按计划|前面都逛完", text):
                if not 1 <= day <= len(prior["days"]):
                    raise ValueError("原行程没有这一天，请先核对重排日期。")
                completed = [s["id"] for s in prior["days"][day - 1]["stops"] if s["kind"] == "visit" and s["end"] <= clock]
            patch["replan"] = {"day": day, "time": clock, "at": hits[0][1], "completed": completed}
        elif re.search(r"回|返|赶|之前到|前到|最晚|抵达|到站", clause):
            patch["end"] = clock
        elif re.search(r"出发|开始|离开酒店", clause):
            patch["start"] = clock
    return patch


def question_topic(message):
    topics = {
        "transport": r"交通工具|什么交通|怎么(?:坐|乘|换乘|回|去|骑)|坐什么|坐哪|如何(?:乘|换乘|回|去|骑)|交通方式|能坐(?:公交|地铁)吗|(?:能|可以)骑(?:行|车|自行车|单车)吗",
        "queue": r"能排多久|排队上限|最多排|能等多[久长]|排队要多久",
        "packing": r"带什么|带啥|要带伞吗|小贴士|携带清单|需要带伞|要带防晒",
        "risks": r"避雷|需要注意什么|有哪些风险",
        "cost": r"多少钱|花费多少|费用多少|预算明细",
        "route": r"路线是什么|路线怎么走|几点回[酒住]|几时回[酒住]",
    }
    for topic, pattern in topics.items():
        if re.search(pattern, message):
            return topic
    return None


def inspect_plan(prior, topic, message, directory, place_id=None):
    if not prior:
        return "先告诉我住处并生成行程，我就能按你的路线回答这个问题。"
    if topic == "packing":
        return "随身提醒：" + " ".join(prior.get("tips", []))
    if topic == "risks":
        return "这份行程的提醒：" + " ".join(prior.get("warnings", []))
    if topic == "cost":
        costs = prior["costBreakdown"]
        tickets = (f"{prior['unpricedVisits']} 处门票待核实，需另计" if prior.get("unpricedVisits")
                   else f"门票 {costs['tickets']:g} 元")
        return (f"全程预计 {prior['totalCost']:g} 元，其中全队交通 {costs['transport']:g} 元，"
                f"安排的午餐 {costs['meals']:g} 元，{tickets}。住宿和购物另计。")
    days = prior["days"]
    ordinal = _ORDINAL.search(re.sub(r"\s+", "", message))
    if ordinal:
        index = int(number(ordinal[1])) - 1
        if not 0 <= index < len(days):
            return f"这份行程共有 {len(days)} 天，请核对要查看的日期。"
        days = [days[index]]
    if topic == "transport":
        hits = _mentions(message, directory["places"] + directory["hotels"] + directory.get("transit", []))
        target = place_id or (hits[-1][1] if hits else None)
        returns_only = bool(re.search(r"返程|回(?:酒店|住处|宾馆|民宿)", message))
        replies = []
        for day in days:
            if day.get("freeDay"):
                if returns_only or not target:
                    replies.append(f"第 {day['number']} 天当天住处不变，自由活动。")
                continue
            if returns_only and day.get("returnConfirmed") is False:
                replies.append(f"第 {day['number']} 天的返程尚待安排。")
                continue
            legs = []
            for first, end in zip(day["stops"], day["stops"][1:]):
                if (returns_only and not end.get("isReturn")) or (target and target != end["id"]):
                    continue
                transport = end.get("transport") or {}
                if first["id"] == end["id"] or transport.get("mode") == "stay":
                    continue
                line = f"{first['name']}到{end['name']}，{transport.get('label') or '原行程未记录方式'}约 {end['travelMin']} 分钟"
                if transport.get("detail") and (target or returns_only):
                    line += f"（{transport['detail']}）"
                legs.append(line)
            if legs:
                replies.append(f"第 {day['number']} 天，" + "。".join(legs) + "。")
        return " ".join(replies) or "当前行程没有对应的移动路段。"
    if topic == "queue":
        hits = _mentions(message, directory["places"])
        pid = place_id or (hits[0][1] if hits else None)
        stops = [s for d in days for s in d["stops"] if s["kind"] == "visit" and not s.get("completed")
                 and (not pid or s["id"] == pid) and "maxQueueMin" in s]
        if not stops:
            return "当前待游览的安排中没有对应的景点。可以指定另一站，或先把它加入行程。"
        return "按当前路线和返程约定，" + "；".join(f"{s['name']}预计排队 {s['queueMin']} 分钟，最多可等 {s['maxQueueMin']} 分钟" for s in stops) + "。"
    return " ".join(f"第 {d['number']} 天，" + ("当天住处不变，自由活动。" if d.get("freeDay") else
                    " → ".join(s["name"] for s in d["stops"]) +
                    (f"，预计 {d['returnTime']} 到终点。" if d.get("returnTime") else "，返程待安排。")) for d in days)
