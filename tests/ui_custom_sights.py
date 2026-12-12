"""Run standalone with Playwright. Local UI files and deterministic API fixtures only."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "http://workbench.test"
CITIES = {"hangzhou": "杭州", "xian": "西安"}
BASE = dict(id="hz_museum", name="城市博物馆", category="博物馆", lat=30.24, lon=120.16)
BASE_PLACES = [BASE, *(dict(BASE, id=f"base_{i}", name=f"目录景点 {i}") for i in range(1, 20))]
WEST = dict(id="osm_way_11", name="湖畔公园", category="公园", lat=30.25, lon=120.15,
            coordSystem="WGS84", address="西湖区西路 1 号", source="https://www.openstreetmap.org/way/11")
EAST = dict(WEST, id="osm_way_12", lat=30.28, lon=120.19, address="上城区东路 9 号",
            source="https://www.openstreetmap.org/way/12")
XIAN = dict(id="wv_xa", name="古城公园", category="公园", lat=34.26, lon=108.93, coordSystem="WGS84",
            address="", source="https://zh.wikivoyage.org/wiki/西安")


def catalog(city):
    def info(ident):
        return dict(id=ident, name=CITIES[ident], headline=CITIES[ident],
                    cover=f"/static/assets/{ident}.webp")

    hotel = dict(id="hotel_" + city, name=CITIES[city] + "住处", lat=30.26, lon=120.16)
    return dict(city=CITIES[city], cityId=city, cityInfo=info(city), hotels=[hotel],
                places=BASE_PLACES if city == "hangzhou" else [], destinations=[info(ident) for ident in CITIES])


def plan(request):
    places = {p["id"]:p for p in (*BASE_PLACES, WEST, EAST, XIAN)}
    home = dict(catalog(request["city"])["hotels"][0], kind="hotel", start="09:00", end="09:00")
    stops = [home, *(dict(places[i], kind="visit", start="09:10", end="10:00") for i in request["must"]),
             dict(home, start="11:00", end="11:00")]
    return dict(planId="fixture-plan", status="ok", totalCost=0, city=request["city"],
                days=[dict(date=request["date"], cost=0, returnTime="11:00", stops=stops)])


class Fixtures:
    def __init__(self):
        self.plans = []
        self.chats = []
        self.searches = []
        self.pending = []

    def route(self, route):
        url = urlsplit(route.request.url)
        params = parse_qs(url.query)
        if url.path == "/":
            route.fulfill(path=STATIC / "index.html")
        elif url.path.startswith("/static/"):
            route.fulfill(path=STATIC / url.path.removeprefix("/static/"))
        elif url.path == "/api/catalog":
            route.fulfill(json=catalog(params.get("city", ["hangzhou"])[0]))
        elif url.path.endswith("/sights/search"):
            city, keyword = url.path.split("/")[3], params["q"][0]
            self.searches.append((city, keyword))
            if keyword == "延迟":
                self.pending.append(route)
            elif keyword == "断网":
                route.abort("failed")
            else:
                rows = {"公园":[WEST, EAST], "博物馆":[BASE]} if city == "hangzhou" else {"公园":[XIAN]}
                route.fulfill(json={"results":rows.get(keyword, [])})
        elif url.path == "/api/plan":
            request = route.request.post_data_json
            self.plans.append(request)
            route.fulfill(json=plan(request))
        elif url.path == "/api/chat":
            chat = route.request.post_data_json
            self.chats.append(chat)
            route.fulfill(json=dict(request=dict(chat["request"], budget=800), reply="总预算已改为 800 元。"))
        else:
            route.abort()


def run(page, fixtures):
    page.goto(ORIGIN, wait_until="networkidle")
    page.locator(".settings-more summary").click()
    search = page.get_by_role("searchbox", name="想去的景点")
    submit = page.get_by_role("button", name="搜索景点", exact=True)
    results = page.get_by_role("list", name="景点搜索结果")
    status = page.locator(".sight-status")
    chips = page.locator(".sight-field .chips")
    generate = page.locator("#setup button[type=submit]")

    def query(word):
        search.fill(word)
        search.press("Enter")

    search.fill("  ")
    expect(submit).to_be_disabled()
    search.fill("公园")
    assert not fixtures.searches
    submit.click()
    expect(results.get_by_role("button")).to_have_count(2)
    west = results.get_by_role("button").filter(has_text=WEST["address"])
    east = results.get_by_role("button").filter(has_text=EAST["address"])
    expect(east).to_contain_text("OpenStreetMap")
    east.click()
    expect(east).to_be_disabled()
    expect(west).to_be_enabled()
    selected = chips.get_by_role("button", name="湖畔公园", exact=True)
    expect(selected).to_have_count(1)
    expect(selected).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".map-selection")).to_contain_text("湖畔公园")
    expect(page.locator(".map-selection a")).to_have_attribute("href", EAST["source"])
    page.get_by_role("button", name="移出必去").click()
    expect(selected).to_have_count(0)
    expect(east).to_be_enabled()
    east.click()
    west.click()
    expect(chips.get_by_role("button", name=f"湖畔公园 · {EAST['address']}")).to_have_attribute("aria-pressed", "true")
    chips.get_by_role("button", name=f"湖畔公园 · {WEST['address']}").click()
    expect(selected).to_have_count(1)
    query("不存在")
    expect(status).to_contain_text("没有找到")
    query("断网")
    expect(status).to_contain_text("重试")
    expect(selected).to_have_attribute("aria-pressed", "true")
    query("博物馆")
    results.get_by_role("button", name="城市博物馆", exact=False).click()
    expect(chips.get_by_role("button", name="城市博物馆", exact=True)).to_have_count(1)
    page.get_by_label("每天锁定午餐地点与时间").check()
    expect(page.locator("#lunch-at option", has_text="湖畔公园")).to_have_attribute("value", EAST["id"])
    page.get_by_label("每天锁定午餐地点与时间").uncheck()
    page.locator("#hotel").select_option("hotel_hangzhou")
    with page.expect_response(lambda r:r.url.endswith("/api/plan")):
        generate.click()
    first = fixtures.plans[-1]
    assert set(first["must"]) == {BASE["id"], EAST["id"]}
    assert first["extraPlaceIds"] == [EAST["id"]]
    expect(page.locator(".timeline-row").filter(has_text="湖畔公园")).to_have_count(1)
    page.get_by_role("button", name="路线地图").click()
    expect(page.locator(".geo-map").get_by_role("button", name="湖畔公园")).to_have_count(1)

    # A removed stop stays available as a historical location for this generated plan.
    selected.click()
    expect(selected).to_have_count(0)
    page.get_by_role("button", name="问旅行助手", exact=True).click()
    page.locator("#chat-msg").fill("总预算 800 元")
    page.get_by_role("button", name="发送", exact=True).click()
    expect(page.locator(".chat-bubble.bot").last).to_contain_text("800 元")
    chat = fixtures.chats[-1]
    assert chat["priorPlan"] == {"planId":"fixture-plan"}
    assert chat["request"]["must"] == [BASE["id"]] and chat["request"]["extraPlaceIds"] == [EAST["id"]]
    page.get_by_role("button", name="关闭", exact=True).click()
    expect(selected).to_have_count(0)
    page.get_by_role("button", name="从当前位置重排").click()
    page.locator("#re-at").select_option(EAST["id"])
    page.locator("#re-time").fill("12:00")
    page.get_by_role("button", name="重排剩余路线").click()
    expect(page.locator("dialog")).not_to_be_visible()
    replan = fixtures.plans[-1]
    assert replan["replan"]["at"] == EAST["id"] and replan["extraPlaceIds"] == [EAST["id"]]
    assert replan["must"] == [BASE["id"]]
    # An ordinary new trip starts without IDs retained solely for the old route.
    page.locator("#days").select_option("2")
    with page.expect_response(lambda r:r.url.endswith("/api/plan")):
        generate.click()
    assert fixtures.plans[-1]["extraPlaceIds"] == [] and "priorPlan" not in fixtures.plans[-1]

    # A later search in the same city wins even when the first request finishes last.
    with page.expect_request(lambda r:"/sights/search" in r.url):
        query("延迟")
    query("博物馆")
    expect(results).to_contain_text("城市博物馆")
    fixtures.pending.pop().fulfill(json={"results":[WEST]})
    expect(results).not_to_contain_text("湖畔公园")
    with page.expect_request(lambda r:"/sights/search" in r.url):
        query("延迟")
    page.get_by_role("button", name="西安", exact=True).click()
    expect(page.locator(".hero")).to_have_attribute("data-city", "xian")
    fixtures.pending.pop().fulfill(json={"results":[WEST]})
    expect(search).to_have_value("")
    expect(results).to_have_count(0)
    expect(generate).to_be_disabled()
    expect(search).to_be_enabled()
    query("公园")
    expect(results).to_contain_text("维基导游")
    expect(results).to_contain_text("34.2600")
    expect(results).not_to_contain_text("湖畔公园")
    results.get_by_role("button").click()
    expect(generate).to_be_enabled()
    assert fixtures.searches[-1] == ("xian", "公园")
    page.locator("#hotel").select_option("hotel_xian")
    with page.expect_response(lambda r:r.url.endswith("/api/plan")):
        generate.click()
    assert fixtures.plans[-1]["must"] == fixtures.plans[-1]["extraPlaceIds"] == [XIAN["id"]]
    page.set_viewport_size({"width":390, "height":844})
    expect(search).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")

    page.get_by_role("button", name="杭州", exact=True).click()
    expect(chips.get_by_role("button")).to_have_count(20)
    for button in chips.get_by_role("button").all():
        button.click()
    query("公园")
    east.click()
    expect(page.locator(".toast")).to_contain_text("20 个必去景点")
    expect(east).to_be_enabled()
    expect(selected).to_have_count(0)
    page.locator("#hotel").select_option("hotel_hangzhou")
    with page.expect_response(lambda r:r.url.endswith("/api/plan")):
        generate.click()
    assert len(fixtures.plans[-1]["must"]) == 20 and fixtures.plans[-1]["extraPlaceIds"] == []


if __name__ == "__main__":
    errors = []
    with sync_playwright() as playwright:
        chrome = Path(os.getenv("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
        options = {"executable_path":str(chrome)} if chrome.is_file() else {}
        browser = playwright.chromium.launch(headless=True, **options)
        page = browser.new_page()
        fixtures = Fixtures()
        page.route(ORIGIN + "/**", fixtures.route)
        page.on("pageerror", lambda error:errors.append(str(error)))
        run(page, fixtures)
        assert not errors, errors
        browser.close()
    print("PASS: city sight search, selection, request IDs, maps, chat, replan and mobile layout.")
