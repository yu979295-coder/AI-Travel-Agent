"""Extract independent requests and evaluate time-scoped travel constraints."""
from dataclasses import dataclass, field
from datetime import date, timedelta
import re

import providers
from conversation import _ORDINAL, _TIME, _mentions, number, question_topic
from weather_chat import _date_range, _weather_thread, _window


_RAIN = re.compile(r"下(?:大|小|起)?雨|降水|降雨|有雨|雨天|雨太大|雨的话|暴雨|阵雨")
_GATE = re.compile(r"如果|要是|假如|万一|一旦|若|的话|否则|就(?:帮|把|改|换|重|去|安排)|看.{0,5}天气.{0,4}决定")
_REPLAN = re.compile(r"调整.{0,4}(?:路线|行程|安排)|改去|换|重排|重新|室内|避开|避雨|取消|不去|不要去|跳过")
_REPORT = re.compile(r"下(?:起|大|小)?雨了|正在下雨|开始下雨|雨太大|有雨了|突然下雨")
_SIMULATE = re.compile(r"模拟|演示|切换场景")
_JOIN = re.compile(r"[，,。；;！!？?\n]+|然后|顺便|同时|并且|再帮我|再告诉我|"
                   r"(?<=元)(?=明天|今天|后天|现在|天气)|(?<=吗)(?=把|预算|改|再)")
_PACE = re.compile(r"轻松|少走|慢游|悠闲|紧凑|多看|多逛|正常节奏|标准节奏")
_DAY = re.compile(r"第[零一二两三四五六七八九十百千\d]+[天日]|最后一天")


@dataclass
class Tasks:
    change: str = ""
    weather: str = ""
    rain: str = ""  # "condition" (forecast) or "report" (traveller observation)
    queries: list = field(default_factory=list)

    def inspect(self, topic, place, message):
        if topic == "weather":
            self.weather = self.weather or message
        elif topic and not any(item[:2] == (topic, place) for item in self.queries):
            self.queries.append((topic, place, message))


def split_tasks(message, history):
    """Keep question dates out of updates. Never treat a condition as an observation."""
    text = re.sub(r"\s+", "", message)
    tasks = Tasks()
    if _RAIN.search(text) and not _SIMULATE.search(text):
        if _GATE.search(text) and _REPLAN.search(text):
            tasks.rain = "condition"
        elif (_REPORT.search(text) or _REPLAN.search(text)) and not re.search(
                r"吗|怎么样|怎么办|几点|什么时候|何时|几时|会不会|是否|预报|查询|[?？]", text):
            tasks.rain = "report"
    clauses = [part for part in _JOIN.split(text) if part]
    # Keep qualifiers (e.g. a city or time prefix) on a single weather question.
    changes = []
    for part in clauses:
        if tasks.rain and (_RAIN.search(part) or _REPLAN.search(part) or re.search("不动|不变|保持|否则", part)):
            continue
        if _weather_thread(part, history) and not _SIMULATE.search(part):
            tasks.weather = "，".join(filter(None, [tasks.weather, part]))
        elif topic := question_topic(part):
            tasks.inspect(topic, None, part)
        else:
            changes.append(part)
    tasks.change = "，".join(changes)
    if tasks.weather and not tasks.rain and not tasks.queries and not re.search(
            r"预算|元|块钱|人均|合计|[人位]|住|想去|必去|出发时间|玩.{0,4}天|规划|安排|重排|调整|改成|改为|"
            r"优先|步行|公交|打车|地铁|骑行|不去|闭馆|约满|轻松|紧凑|必须|回酒店", tasks.change):
        tasks.weather, tasks.change = message, ""
    if not tasks.rain and not tasks.queries and not tasks.weather and _weather_thread(text, history):
        tasks.weather, tasks.change = message, ""
    if not tasks.rain and not tasks.queries and not tasks.weather:
        tasks.change = message
    return tasks


def day_pace(text, patch, req):
    """Move a local pace preference out of the global trip patch."""
    if not _PACE.search(text) or not _DAY.search(text) or "pace" not in patch:
        return None
    day = _ORDINAL.search(text)
    index = int(number(day[1])) if day else req["days"]
    if not 1 <= index <= req["days"]:
        raise ValueError(f"本次行程只有 {req['days']} 天，请指定要改的那一天。")
    mode = patch.pop("pace")
    return index, mode


@dataclass
class RainDecision:
    detail: str
    day: int | None = None
    start: int = 0
    end: int = 23
    avoid: list = field(default_factory=list)


def evaluate_rain(message, kind, req, directory, prior, active):
    """Apply a rain constraint only to the requested day, never to the whole trip."""
    text = re.sub(r"\s+", "", message)
    zone = providers.weather_zone(directory)
    if not zone:
        return RainDecision("暂时无法确认当地时区，未调整行程。")
    now = providers._clock().astimezone(zone)
    first = date.fromisoformat(req["date"])
    progress = req.get("replan") or {}
    target = progress.get("day") or active or 1
    hits = _mentions(text, directory["places"])
    removed = list(dict.fromkeys(pid for _, pid, _ in hits)) if re.search(r"换|改|不去|跳过|取消", text) else []
    # “现在下雨了” is an onsite report about the selected day of the itinerary.
    span = _date_range(re.sub("现在|此刻|目前|正在|实时", "", text), now.date(), req)
    if span:
        if span[1] != 1:
            return RainDecision("请指定一天和时段，例如“如果第二天下午下雨，就改去室内”。")
        target = (span[0] - first).days + 1
    elif removed and prior:
        target = next((d["number"] for d in prior["days"] if any(
            s["kind"] == "visit" and s["id"] in removed for s in d["stops"])), target)
    if not 1 <= target <= req["days"]:
        return RainDecision(f"这个日期不在本次 {req['days']} 天的行程内，出发日保持不变。请指定第几天。")
    day = first + timedelta(days=target - 1)
    if prior and removed:
        selected = next((d for d in prior["days"] if d["date"] == day.isoformat()), None)
        if not selected or not any(s["id"] in removed and s["kind"] == "visit" for s in selected["stops"]):
            return RainDecision(f"第 {target} 天没有安排要替换的景点，已保留原行程。")
    start, end = int(req["start"][:2]), int(req["end"][:2])
    period = _window(text)
    if period:
        start, end = max(start, period[0]), min(end, period[1])
        if kind == "report" and _TIME.search(text):
            end = int(req["end"][:2])
    if progress.get("day") == target:
        start = max(start, int(progress["time"][:2]))
    if day == now.date():
        start = max(start, now.hour)
    if start > end:
        return RainDecision(f"第 {target} 天所问的时段已过或不在游玩时间内，未调整行程。")
    label = f"第 {target} 天（{day:%m月%d日}）{start:02d}～{end:02d} 时"
    if kind == "report":
        if prior and not progress:
            selected = next((d for d in prior["days"] if d["date"] == day.isoformat()), None)
            if selected and (selected.get("freeDay") or (
                    selected.get("returnTime") and selected["returnTime"] <= f"{start:02d}:00")):
                return RainDecision(f"{label}没有剩余的计划游览，已保留原行程。")
        return RainDecision(f"根据你的现场反馈，{label}避开露天游览和骑行。", target, start, end, removed)
    # Always request actual forecast data, even if the open plan was a demo.
    weather, _ = providers._weather(dict(req, scenario="normal"), directory, [day], detailed=True)
    rows = [r for r in weather.get(day.isoformat(), []) if start <= r["hour"] <= end]
    relevant = [r for r in rows if r.get("rain") is not None]
    peak = max((r["rain"] for r in relevant), default=None)
    evidence = f"逐小时降水概率最高 {peak:.0%}" if peak is not None else "缺少降水概率"
    rainy = any("雨" in (r.get("text") or "") for r in rows)
    if rainy or (peak is not None and peak >= .65):
        reason = "预报有雨" if rainy else "达到 65% 避雨阈值"
        return RainDecision(f"和风天气显示{label}{reason}，{evidence}，将避开露天游览和骑行。",
                            target, start, end, removed)
    if len({r["hour"] for r in relevant}) < end - start + 1:
        return RainDecision(f"{label}的逐小时预报暂时无法完整获取，不能判断会不会下雨，已保留原行程。")
    return RainDecision(f"和风天气显示{label}{evidence}，未达到避雨条件，已保留原行程。")
