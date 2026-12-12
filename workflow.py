"""Request-scoped LangGraph workflow. All route, time and fare calculations are deterministic."""
from typing import TypedDict
from concurrent.futures import ThreadPoolExecutor

from langgraph.graph import END, START, StateGraph

import providers
import storage
from destination_cache import remember_sights
from destination_pois import place_credits
from conversation import inspect_plan, parse_local, question_topic, requested_city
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


def understand(state):
    req = Trip.model_validate(state["request"]).as_request()
    directory = catalog(req["city"], req["extraPlaceIds"])
    req["city"] = directory["cityId"]
    prior = state.get("prior")
    if prior and prior.get("city") == req["city"]:
        # A saved itinerary may contain many more automatic stops than the manual
        # selection limit. Carry its verified records across chat and replanning.
        known = {p["id"] for p in directory["places"]}
        directory["places"].extend(p for p in prior.get("discoveredPlaces", []) if p["id"] not in known)
    message = state.get("message", "").strip()
    history = state.get("history", [])
    mode = "结构化规划"
    hint = ""
    if message:
        weather = answer_weather(message, req, directory, history)
        if weather is not None:
            return {"reply": weather, "request": req, "engine": "天气查询", "stop": True, "readOnly": True}
        dest, notice = requested_city(message, directory)
        if notice:
            return {"reply": notice, "request": req, "engine": "目的地选择", "stop": True}
        if dest and dest != req["city"]:
            shared = {key: req[key] for key in ("date", "days", "start", "end", "people", "budget", "pace", "interests", "maxWalk", "transportPreference")}
            req = Trip(city=dest, **shared).as_request()
            directory = catalog(dest)
            prior, history = None, []
        elif prior and prior.get("city", "yuncheng") != req["city"]:
            prior, history = None, []
        if not directory["places"]:
            return {"reply": f"暂时没有取得{directory['city']}可定位的景点。可以稍后重试，也可以告诉我另一个目的地。",
                    "request": req, "engine": "目的地选择", "stop": True}
        local = parse_local(message, req, directory, prior)
        llm = providers.interpret_with_model(message, req, directory, history)
        if llm is not None:
            mode = "模型工具调用" if llm.get("selection") == "tool" else "模型结构化理解"
        else:
            mode = "模型暂不可用 · 本地规则" if providers.capabilities()["model"] else "本地规则"
        topic = question_topic(message)
        if llm and llm.get("action") == "inspect" and local.get("scenario") != "rain":
            if llm.get("topic") == "weather":
                weather = answer_weather(message, req, directory, history, inferred=True)
                return {"reply": weather, "request": req, "engine": mode + " · 天气查询", "stop": True, "readOnly": True}
            return {"reply": inspect_plan(prior, llm.get("topic"), message, directory, llm.get("place")),
                    "request": req, "engine": mode + " · 查询行程", "stop": True}
        if topic and not local and (not llm or not llm.get("patch")):
            return {"reply": inspect_plan(prior, topic, message, directory), "request": req,
                    "engine": mode + " · 查询行程", "stop": True}
        if llm and llm.get("action") == "clarify" and llm.get("reply") and not local:
            return {"reply": llm["reply"], "request": req, "engine": mode + " · 追问", "stop": True}
        patch = dict(local)
        if llm is not None:
            patch.update(llm["patch"])
            hint = llm.get("reply", "")
        if not patch and req["hotel"] and not any(w in message for w in ("规划", "安排", "生成", "重新算")):
            example = directory["places"][0]["name"]
            return {"reply": hint or f"可以告诉我“总预算 350 元”或“一定要去{example}”。也可以在「从当前位置重排」中标记已游览的景点。",
                    "request": req, "engine": mode, "stop": True}
        if 1 <= patch.get("days", req["days"]) < req["days"]:
            days = patch["days"]
            if "nightHotels" not in patch:
                req["nightHotels"] = req["nightHotels"][:days]
            for field in ("lunch", "replan"):
                if field not in patch and (req.get(field) or {}).get("day", 1) > days:
                    req.pop(field)
        req = Trip.model_validate({**req, **patch}).as_request()
    if not req["hotel"]:
        if not message:
            raise ValueError("请先选择住处或附近地标，再规划出发和返程。")
        anchors = "、".join(h["name"].removesuffix("附近住处") for h in directory["hotels"])
        return {"reply": f"这次去{directory['city']}住在哪里？可以告诉我附近地标，如{anchors}。其他酒店可以在出行设置中定位。",
                "request": req, "engine": mode, "stop": True}
    if req.get("replan"):
        if not prior:
            raise ValueError("请先生成一份行程，再从当前位置重排。")
        req["priorPlan"] = prior
    validate(req, directory)
    return {"request": req, "directory": directory, "engine": mode, "stop": False}


def conditions(state):
    req, directory = state["request"], state["directory"]
    additions = discover_trip_sights(directory, req)
    if additions:
        directory = {**directory, "places": [*directory["places"], *additions]}
    ctx = providers.collect_context(req, directory)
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
    return {"plan": plan_trip(state["request"], state["context"], state["directory"])}


def verify_routes(state):
    req, result = state["request"], state["plan"]
    driving = req.get("transportPreference") == "taxi"
    companion = providers.fetch_selected_routes if driving else providers.fetch_cycling_routes
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(companion, req, state["directory"], result["days"])
        transit, transit_notes = providers.fetch_transit_routes(req, state["directory"], result["days"])
        routes, notes = job.result()
    ctx = dict(state["context"])
    ctx["sources"] = list(ctx["sources"]) + list(notes) + list(transit_notes)
    if routes or transit:
        ctx["routes" if driving else "bikeRoutes"] = routes
        ctx["transitRoutes"] = transit
        result = plan_trip(req, ctx, state["directory"])
        ctx["sources"].append("已用取得的交通数据重新核对行程、费用和返程。各段采用的线路或估算方法记录在时间线中。")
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
        text = "部分条件发生冲突。" + (result["warnings"][0] if result["warnings"] else "请调整行程条件。") + " " + text.replace("已排好", "当前方案")
    req = {k: v for k, v in state["request"].items() if k != "priorPlan"}
    return {"plan": storage.save(result), "reply": text, "request": req}


def make_graph():
    g = StateGraph(State)
    for name, fn in (("understand", understand), ("conditions", conditions), ("schedule", schedule),
                     ("verify_routes", verify_routes), ("finish", finish)):
        g.add_node(name, fn)
    g.add_edge(START, "understand")
    g.add_conditional_edges("understand", lambda s: "stop" if s["stop"] else "go", {"stop": END, "go": "conditions"})
    g.add_edge("conditions", "schedule")
    g.add_edge("schedule", "verify_routes")
    g.add_edge("verify_routes", "finish")
    g.add_edge("finish", END)
    return g.compile()


agent = make_graph()
