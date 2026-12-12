"""Request-scoped LangGraph workflow. All route, time and fare calculations are deterministic."""
from typing import TypedDict
from concurrent.futures import ThreadPoolExecutor

from langgraph.graph import END, START, StateGraph

import providers
import storage
from destination_cache import remember_sights
from destination_pois import place_credits
from conversation import inspect_plan, parse_local, requested_city
from execution import step
from trip_intents import Tasks, day_pace, evaluate_rain, split_tasks
from ferry_access import ferry_access
from places import catalog
from planner import plan_trip, validate
from schemas import Trip
from sight_search import discover_trip_sights
from weather_chat import answer_weather


class State(TypedDict, total=False):
    request: dict
    message: str
    history: list
    prior: dict | None
    directory: dict
    context: dict
    plan: dict | None
    reply: str
    engine: str
    stop: bool
    readOnly: bool
    activeDay: int
    focusDay: int | None
    keepBeforeHour: int | None
    notes: list
    queries: list


def _queries(items, plan, directory):
    answers = []
    for topic, place, text in items:
        labels = {"queue": "排队上限", "cost": "费用明细", "transport": "搭乘方式", "route": "路线",
                  "packing": "随身物品", "risks": "避雷提醒"}
        with step("查看" + labels.get(topic, "行程")) as action:
            answers.append(inspect_plan(plan, topic, text, directory, place))
            action.finish("已读取当前行程。" if plan else "需要先生成行程。", "done" if plan else "notice")
    return answers


def _merge(req, patch):
    if patch.get("date", req["date"]) != req["date"]:
        patch.setdefault("dayRules", [])
    if 1 <= patch.get("days", req["days"]) < req["days"]:
        days = patch["days"]
        patch.setdefault("nightHotels", req["nightHotels"][:days])
        patch["dayRules"] = [rule for rule in patch.get("dayRules", req["dayRules"]) if rule["day"] <= days]
        for field in ("lunch", "replan"):
            if field not in patch and (req.get(field) or {}).get("day", 1) > days:
                patch[field] = None
    return Trip.model_validate({**req, **patch}).as_request()


def _model_change(tasks, req, directory, history, local):
    with step("理解行程要求", "核对本次需要修改的设置。") as action:
        llm = providers.interpret_with_model(tasks.change, req, directory, history)
        if llm is None:
            online = providers.capabilities()["model"]
            mode = "模型暂不可用 · 本地规则" if online else "本地规则"
            action.finish(mode + "解析出 " + str(len(local)) + " 项设置。", "notice" if online else "done")
            return local, mode, ""
        mode = "模型工具调用" if llm.get("selection") == "tool" else "模型结构化理解"
        for item in [llm, *llm.get("queries", [])]:
            if item["action"] == "inspect":
                tasks.inspect(item.get("topic"), item.get("place"), tasks.change)
        patch = {**local, **llm.get("patch", {})} if llm["action"] == "update" else {}
        if llm["action"] == "clarify":
            patch = local
        if "budget" in local:
            patch["budget"] = local["budget"]
        if "scenario" in local:
            patch["scenario"] = local["scenario"]
        if patch.get("scenario") == "rain" and local.get("scenario") != "rain":
            patch.pop("scenario")
        action.finish(f"{mode}，核对了 {len(patch)} 项设置和 {len(tasks.queries) + bool(tasks.weather)} 项查询。")
        return patch, mode, llm.get("reply", "")


def understand(state):
    message = state.get("message", "").strip()
    history = state.get("history", [])
    with step("识别出行需求" if message else "核对出行设置") as action:
        req = Trip.model_validate(state["request"]).as_request()
        directory = catalog(req["city"], req["extraPlaceIds"])
        req["city"] = directory["cityId"]
        prior = state.get("prior")
        if prior and prior.get("city") != req["city"]:
            prior, history = None, []
        if prior:
            known = {p["id"] for p in directory["places"]}
            directory["places"].extend(p for p in prior.get("discoveredPlaces", []) if p["id"] not in known)
        tasks = split_tasks(message, history) if message else Tasks()
        labels = []
        if tasks.change:
            labels.append("行程要求")
        if tasks.weather:
            labels.append("天气查询")
        if tasks.rain:
            labels.append("按预报判断是否改线" if tasks.rain == "condition" else "按现场反馈避雨")
        if tasks.queries:
            labels.append("行程查询")
        action.finish("、".join(labels) or f"{req['days']} 天，{req['people']} 人，预算 {req['budget']:g} 元。")

    mode, notes, focus, keep = "结构化规划", [], None, None
    if message:
        dest, notice = requested_city(tasks.change, directory) if tasks.change else (None, "")
        if notice:
            return {"reply": notice, "request": req, "engine": "目的地选择", "stop": True, "readOnly": True}
        switched = bool(dest and dest != req["city"])
        if switched:
            shared = {key: req[key] for key in ("date", "days", "start", "end", "people", "budget", "pace", "interests", "maxWalk", "transportPreference")}
            req = Trip(city=dest, **shared).as_request()
            directory = catalog(dest)
            prior, history = None, []
        if not directory["places"] and not tasks.weather:
            return {"reply": f"暂时没有取得{directory['city']}可定位的景点。可以稍后重试，也可以告诉我另一个目的地。",
                    "request": req, "engine": "目的地选择", "stop": True}
        mode, hint = "本地规则", ""
        patch = parse_local(tasks.change, req, directory, prior) if tasks.change else {}
        scoped = day_pace(tasks.change, patch, req)
        if scoped:
            patch.pop("days", None)
        # A separate question must not cause a well-understood budget or pace
        # change to be lost to a model's choice of a single inspection tool.
        if tasks.change and not scoped and not tasks.rain and not ((tasks.weather or tasks.queries) and patch):
            patch, mode, hint = _model_change(tasks, req, directory, history, patch)
        req = _merge(req, patch)
        if "budget" in patch:
            notes.append(f"全队预算已设为 {req['budget']:g} 元。")
        if tasks.weather:
            with step("查询当地天气", "按目的地当地时间核对天气。") as action:
                answer = answer_weather(tasks.weather, req, directory, history, inferred=True)
                notes.append(answer)
                ok = "来源：和风天气" in answer
                action.finish("已取得和风天气数据。" if ok else "该时段暂时无法核实，详见回复。", "done" if ok else "notice")
            mode += " · 天气查询"
        if tasks.queries:
            mode += " · 查询行程"
        rules = {rule["day"]: dict(rule) for rule in req["dayRules"]}
        if scoped:
            focus, pace = scoped
            rules.setdefault(focus, {"day": focus})["pace"] = pace
            pace_name = {"easy": "轻松", "normal": "标准", "full": "紧凑"}[pace]
            notes.append(f"第 {focus} 天按{pace_name}节奏安排。")
        if tasks.rain:
            condition = tasks.rain == "condition"
            mode += " · 条件判断" if condition else " · 现场避雨"
            with step("查询预报并判断是否改线" if condition else "确定避雨时段") as action:
                decision = evaluate_rain(message, tasks.rain, req, directory, prior, state.get("activeDay", 1))
                action.finish(decision.detail, "done" if decision.day else "notice")
                notes.append(decision.detail)
            if decision.day:
                focus = decision.day
                rule = rules.setdefault(focus, {"day": focus})
                rule.update(rainStart=decision.start, rainEnd=decision.end)
                if decision.avoid:
                    rule["avoid"] = sorted(set(rule.get("avoid", [])) | set(decision.avoid))
                    req["must"] = [p for p in req["must"] if p not in decision.avoid]
                if not condition and prior:
                    keep = decision.start
                if req["scenario"] == "rain":
                    req["scenario"] = "normal"
        if focus:
            req = _merge(req, {"dayRules": list(rules.values())})
        # A read or a condition that did not fire leaves the old plan intact.
        if not focus and not patch and not switched and (tasks.rain or tasks.weather or tasks.queries):
            notes += _queries(tasks.queries, prior, directory)
            return {"reply": "\n".join(notes), "request": req, "engine": mode, "stop": True, "readOnly": True}
        if not patch and not focus and not switched and (hint or (req["hotel"] and not any(
                w in message for w in ("规划", "安排", "生成", "重新算", "重排")))):
            example = directory["places"][0]["name"]
            return {"reply": hint or f"可以告诉我“总预算 350 元”或“一定要去{example}”。也可以在「从当前位置重排」中标记已游览的景点。",
                    "request": req, "engine": mode, "stop": True}
    if not req["hotel"]:
        if not message:
            raise ValueError("请先选择住处或附近地标，再规划出发和返程。")
        anchors = "、".join(h["name"].removesuffix("附近住处") for h in directory["hotels"])
        notes.append(f"这次去{directory['city']}住在哪里？可以告诉我附近地标，如{anchors}。其他酒店可以在出行设置中定位。")
        return {"reply": "\n".join(notes), "request": req, "engine": mode, "stop": True}
    if req.get("replan") and not prior:
        raise ValueError("请先生成一份行程，再从当前位置重排。")
    if prior and (focus or req.get("replan")):
        req["priorPlan"] = prior
    validate(req, directory)
    return {"request": req, "directory": directory, "engine": mode, "stop": False,
            "focusDay": focus, "keepBeforeHour": keep, "notes": notes, "queries": tasks.queries}


def conditions(state):
    req, directory = state["request"], state["directory"]
    with step("核对候选景点") as action:
        additions = discover_trip_sights(directory, req)
        action.finish(f"已有 {len(directory['places'])} 处可选景点，另补充 {len(additions)} 处。")
    if additions:
        directory = {**directory, "places": [*directory["places"], *additions]}
    ctx = providers.collect_context(req, directory)
    if state.get("focusDay") and req.get("priorPlan"):
        ctx.update(focusDay=state["focusDay"], keepBeforeHour=state.get("keepBeforeHour"))
    for rule in req.get("dayRules", []):
        if "rainStart" in rule:
            ctx["sources"].append(f"行程要求 · 第 {rule['day']} 天 {rule['rainStart']:02d}～{rule['rainEnd']:02d} 时避开露天游览和骑行。")
    ctx.update(ferry_access(req, directory))
    place_names = {p["id"]: p["name"] for p in directory["places"]}
    if set(req.get("avoid", [])) - place_names.keys():
        raise ValueError("移除的景点不在候选目录中。")
    ctx["avoid"] = set(req.get("avoid", []))
    for item in req.get("reports", []):
        place = item["place"]
        if place not in place_names:
            raise ValueError(f"现场反馈中的地点不在{directory['city']}目录中。")
        venue = ctx.setdefault("venuesByDate", {}).setdefault(item["date"], {}).setdefault(place, {})
        kind = item["kind"]
        venue[kind] = item["minutes"] if kind == "queue" else True
        venue[kind + "Source"] = "游客反馈"
        detail = f"排队 {item['minutes']} 分钟" if kind == "queue" else "已关闭" if kind == "closed" else "已约满"
        ctx["sources"].append(f"游客反馈 · {item['date']} {place_names[place]}{detail}。")
    return {"context": ctx, "directory": directory}


def schedule(state):
    focus = state["context"].get("focusDay")
    with step(f"重排第 {focus} 天" if focus else "安排每日路线", "比较景点、开放时段、步行限制与费用。") as action:
        result = plan_trip(state["request"], state["context"], state["directory"])
        scope = "其他日期沿用原行程。" if focus else ""
        action.finish(f"初排共 {result['visitCount']} 处景点，预计 {result['totalCost']:g} 元。{scope}")
    return {"plan": result}


def _needs_alternative(state):
    """Only spend a second search on a day with no visits or no indoor option."""
    ctx, req = state["context"], state["request"]
    focus = ctx.get("focusDay")
    shelter = {rule["day"] for rule in req["dayRules"] if "rainStart" in rule}
    for day in state["plan"]["days"]:
        if focus and day["number"] != focus:
            continue
        visits = [s for s in day["stops"] if s["kind"] == "visit"]
        if day["number"] in shelter and not any(s.get("indoor") for s in visits):
            return True
        if not visits and not day.get("freeDay"):
            return True
    return False


def indoor_alternative(state):
    req, ctx, directory = state["request"], state["context"], state["directory"]
    with step("补查室内备选", "可选地点不足，查找住处附近的展馆等室内景点。") as action:
        found = discover_trip_sights(directory, req, indoor_only=True)
        if not found:
            action.finish("附近没有查到更多可用室内景点，保留现有安排。", "notice")
            return {}
        expanded = {**directory, "places": [*directory["places"], *found]}
        expanded_context = {**ctx, **ferry_access(req, expanded)}
        alternative = plan_trip(req, expanded_context, expanded)

        def quality(plan):
            ids = {s["id"] for d in plan["days"] for s in d["stops"] if s["kind"] == "visit"}
            return (plan["status"] != "infeasible", len(ids.intersection(req["must"])),
                    sum(d["visitCount"] > 0 for d in plan["days"]), len(ids))
        if quality(alternative) <= quality(state["plan"]):
            action.finish(f"比较 {len(found)} 处室内候选后，原排程更合适。")
            return {}
        action.finish(f"从 {len(found)} 处新增室内候选中重新排程，接下来核对交通。")
        return {"directory": expanded, "context": expanded_context, "plan": alternative}


def verify_routes(state):
    req, result = state["request"], state["plan"]
    driving = req.get("transportPreference") == "taxi"
    companion = providers.fetch_selected_routes if driving else providers.fetch_cycling_routes
    days = result["days"]
    focus = state["context"].get("focusDay")
    query = req
    if focus:
        days = [days[focus - 1]]
        locked = {s["id"] for day in result["days"] if day["number"] != focus
                  for s in day["stops"] if s["kind"] == "visit"}
        query = dict(req, must=[p for p in req["must"] if p not in locked])
        progress = req.get("replan")
        query["replan"] = dict(progress, day=1) if progress and progress["day"] == focus else None
    with step("核对交通与返程", "比较车程、步行与换乘信息。") as action, ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(companion, query, state["directory"], days)
        transit, transit_notes = providers.fetch_transit_routes(query, state["directory"], days)
        routes, notes = job.result()
        road = "驾车" if driving else "骑行"
        action.finish(f"取得 {len(transit)} 组公共交通、{len(routes)} 组{road}查询结果。各段来源见时间线。"
                      if transit or routes else "没有取得额外线路数据，按现有资料与距离估算。",
                      "done" if transit or routes else "notice")
    ctx = dict(state["context"])
    ctx["sources"] = list(ctx["sources"]) + list(notes) + list(transit_notes)
    with step("复核预算和返程时间") as action:
        if routes or transit:
            ctx["routes" if driving else "bikeRoutes"] = routes
            ctx["transitRoutes"] = transit
            result = plan_trip(req, ctx, state["directory"])
            ctx["sources"].append("已用取得的交通数据重新核对行程、费用和返程。各段采用的线路或估算方法记录在时间线中。")
        unresolved = sum(not d.get("freeDay") and (not d.get("returnTime") or d["returnTime"] > req["end"])
                         for d in result["days"])
        action.finish(f"预计 {result['totalCost']:g} 元，预算 {req['budget']:g} 元。"
                      + (f"{unresolved} 天返程仍需调整。" if unresolved else "已核对各日返程时限。"),
                      "notice" if unresolved or result["status"] != "ok" else "done")
    directory = state["directory"]
    discovered = [p for p in directory["places"] if p.get("discovered")]
    if discovered:
        used = {s["id"] for day in result["days"] for s in day["stops"]}
        selected = [p for p in discovered if p["id"] in used]
        # A later manual search for the same ID should still be treated as a user selection.
        remember_sights(directory["cityId"], [{k: v for k, v in p.items() if k != "discovered"} for p in selected])
        result["discoveredPlaces"] = selected
        result["discoveryCount"] = len(discovered)
        ctx["sources"].extend(place_credits(selected))
        ctx["sources"].append(f"按住处和天数补充 {len(discovered)} 个候选景点，实际排入 {len(selected)} 个。"
                              "补充景点的开放时间和游览时长为估算，票价与预约请另行核实。")
    result["sources"] = list(dict.fromkeys([*directory.get("sources", []), *ctx["sources"], result["note"]]))
    return {"plan": result}


def finish(state):
    result = state["plan"]
    result["engine"] = state["engine"]
    result["trace"] = ["先核对天气、场馆状态与排队，再计算各站和返程。"] + result["trace"]
    route = result["days"][-1]
    end = route["stops"][-1]["name"]
    text = f"已排好 {len(result['days'])} 天、{result['visitCount']} 个景点，全队预计 {result['totalCost']:g} 元。"
    if result.get("discoveredPlaces"):
        text += f" 其中 {len(result['discoveredPlaces'])} 个景点来自住处周边和本城补搜。"
    if route.get("freeDay"):
        text += f"最后一天在{end}自由活动，自理开销另计。"
    else:
        text += f"最后一天预计 {route['returnTime']} 抵达{end}。" if route.get("returnTime") else "最后一天的返程仍待安排。"
    if result["unpricedVisits"]:
        text += f" 另有 {result['unpricedVisits']} 处门票待核实，未计入总额。"
    if result["status"] != "ok":
        conflict = next((w for w in result["warnings"] if "天：" not in w), "")
        text = text.replace("已排好", "当前方案") + (f"\n{conflict}" if conflict else "")
    req = {k: v for k, v in state["request"].items() if k != "priorPlan"}
    focus = state.get("focusDay")
    if focus and state["context"].get("focusDay"):
        day = result["days"][focus - 1]
        names = [s["name"] for s in day["stops"] if s["kind"] == "visit"]
        detail = (" → ".join(names) + "。" if names else "未找到符合条件的景点。") + f"当天预计 {day['cost']:g} 元。"
        detail += f"预计 {day['returnTime']} 返回。" if day.get("returnTime") else "请核对当天的返程安排。"
        if day.get("freeDay"):
            detail = "没有符合条件的景点，已留作自由活动。"
        other = "其他日期保持不变。" if len(result["days"]) > 1 else ""
        text = f"第 {focus} 天调整后，{detail}{other}全程预计 {result['totalCost']:g} 元。"
        if result["unpricedVisits"]:
            text += f"另有 {result['unpricedVisits']} 处门票待核实。"
        if result["status"] == "infeasible":
            text += "仍有时间或费用冲突，请查看行程提醒。"
    answers = _queries(state.get("queries", []), result, state["directory"])
    with step("保存行程") as action:
        saved = storage.save(result)
        action.finish("本次方案已保存到本机。")
    return {"plan": saved, "reply": "\n".join([*state.get("notes", []), text, *answers]), "request": req}


def make_graph():
    g = StateGraph(State)
    for name, fn in (("understand", understand), ("conditions", conditions), ("schedule", schedule),
                     ("indoor_alternative", indoor_alternative),
                     ("verify_routes", verify_routes), ("finish", finish)):
        g.add_node(name, fn)
    g.add_edge(START, "understand")
    g.add_conditional_edges("understand", lambda s: "stop" if s["stop"] else "go", {"stop": END, "go": "conditions"})
    g.add_edge("conditions", "schedule")
    g.add_conditional_edges("schedule", _needs_alternative, {True: "indoor_alternative", False: "verify_routes"})
    g.add_edge("indoor_alternative", "verify_routes")
    g.add_edge("verify_routes", "finish")
    g.add_edge("finish", END)
    return g.compile()


agent = make_graph()
