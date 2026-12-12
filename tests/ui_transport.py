"""Exercise transport preferences, per-leg rendering, mobile layout and offline export."""
import argparse
from datetime import date, timedelta
from pathlib import Path
import os
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def serve_local_ui(route):
    """Serve the app and packaged city catalogs without any external services."""
    from places import catalog, destinations

    url = urlsplit(route.request.url)
    if url.path == "/":
        route.fulfill(path=ROOT / "static/index.html")
    elif url.path.startswith("/static/"):
        route.fulfill(path=ROOT / url.path.lstrip("/"))
    elif url.path == "/api/catalog":
        city = parse_qs(url.query).get("city", ["yuncheng"])[0]
        assert city in {"yuncheng", "hangzhou"}
        route.fulfill(json={**catalog(city), "destinations":destinations()})
    else:
        route.abort()


def check_leg_display(page):
    rows = page.locator(".timeline-row")
    expect(rows.first).to_be_visible()
    legs = page.locator(".travel-leg")
    assert legs.count() > 0
    for leg in legs.all():
        expect(leg.locator(".leg-origin")).to_contain_text("出发")
        expect(leg.locator(".leg-meta")).to_contain_text("分钟")
        expect(leg.locator(".leg-meta")).to_contain_text("交通")
    expect(page.locator(".day-transport")).to_contain_text("全队交通")


def check_live(page):
    page.locator("#hotel").select_option(index=1)
    with page.expect_response(lambda r: r.url.endswith("/api/plan"), timeout=60000) as event:
        page.get_by_role("button", name="生成我的行程").click()
    response = event.value
    assert response.ok, response.text()
    assert response.request.post_data_json["transportPreference"] == "taxi"
    plan = response.json()
    stops = plan["days"][0]["stops"]
    moving = [s for s in stops if s.get("travelMin", 0) > 0]
    assert moving and all(s.get("transport") for s in moving)
    check_leg_display(page)
    actual = page.locator(".travel-leg .leg-meta strong").all_text_contents()
    assert actual == [s["transport"]["label"] for s in moving]
    assert stops[-1].get("isReturn")
    if stops[-1]["travelMin"]:
        expect(page.locator(".timeline-row").last.locator(".travel-leg")).to_be_visible()


def check_specific_modes_and_legacy(page):
    # Exercise rendering independently of a live city's timetable or paid provider keys.
    stops = [
        {"id":"home","name":"住宿地标","kind":"hotel","start":"09:00","end":"09:00"},
        {"id":"park","name":"测试公园","kind":"visit","start":"09:24","end":"10:00","travelMin":24,"fare":8,
         "transport":{"mode":"transit","label":"地铁","minutes":24,"fare":8,"detail":"示例线，从甲站到乙站。",
                      "basis":"测试线路资料","sourceUrl":"https://example.com/transit"}},
        {"id":"bridge","name":"测试桥","kind":"visit","start":"10:04","end":"10:08","travelMin":4,"fare":6,
         "transport":{"mode":"taxi","label":"打车","minutes":4,"fare":6}},
        {"id":"museum","name":"测试博物馆","kind":"visit","start":"10:16","end":"11:00","travelMin":16,
         "fare":12,"routeBasis":"历史记录距离估算"},
    ]
    plan = {"days":[{"stops":stops,"date":"2026-12-12","returnTime":None,"returnConfirmed":False,"cost":20}],
            "totalCost":20,"status":"partial","warnings":["返程待安排"]}
    page.route("**/api/plan", lambda route:route.fulfill(json=plan))
    page.get_by_role("button", name="体验示例行程").click()
    check_leg_display(page)
    expect(page.locator(".plan-summary")).to_contain_text("返程待安排")
    expect(page.locator(".travel-leg").first).to_contain_text("地铁")
    expect(page.locator(".travel-leg").first).to_contain_text("从甲站到乙站")
    expect(page.locator(".travel-leg[data-mode=taxi]")).to_contain_text("打车")
    page.locator(".travel-leg .leg-source summary").first.click()
    expect(page.get_by_role("link",name="线路来源")).to_have_attribute("href", "https://example.com/transit")
    expect(page.locator(".travel-leg").last).to_contain_text("交通方式未记录")
    with page.expect_download() as event:
        page.get_by_role("button", name="离线卡片").click()
    html = event.value.path().read_text(encoding="utf-8")
    for expected in ("地铁", "全队交通约 ¥8", "打车", "测试线路资料", "交通方式未记录", "历史记录距离估算", "返程待安排"):
        assert expected in html
    assert "预计抵达 null" not in html
    page.set_viewport_size({"width":390, "height":844})
    expect(page.locator(".travel-leg").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def check_month(page):
    page.route("**/*", serve_local_ui)
    page.goto("/", wait_until="networkidle")
    preference = page.locator("#transport-preference")
    expect(preference).to_have_value("auto")
    expect(page.locator(".transport-hint")).to_contain_text("仅在选择「打车优先」时考虑打车")
    preference.select_option("transit")
    expect(page.locator(".transport-hint")).to_contain_text("公交")
    preference.select_option("bike")
    page.locator("#days").select_option("30")
    expect(page.locator("#days option")).to_have_count(30)
    page.locator("#hotel").select_option(index=1)
    home = page.locator("#hotel").input_value()
    page.locator(".settings-more summary").click()
    night = page.locator("#night-number")
    expect(night.locator("option")).to_have_count(29)
    night.select_option("29")
    expect(page.locator("#night-29")).to_have_value("")
    page.locator("#night-29").select_option(index=2)
    alternate = page.locator("#night-29").input_value()
    night.select_option("1")
    expect(page.locator("#night-1")).to_have_value("")
    expect(page.locator("label").filter(has_text="晚住处")).to_have_count(1)
    night.select_option("29")
    expect(page.locator("#night-29")).to_have_value(alternate)
    page.locator("#days").select_option("3")
    expect(night).to_have_value("2")
    page.locator("#days").select_option("30")
    page.locator(".settings-more summary").click()

    requests = []

    def month_route(route):
        req = route.request.post_data_json
        requests.append(req)
        days = []
        for i in range(30):
            day = (date.fromisoformat(req["date"]) + timedelta(days=i)).isoformat()
            origin, end = (alternate if i == 29 else home), (alternate if i == 28 else home)
            anchor = dict(id=origin, name="当晚住处", kind="hotel", start="09:00", end="09:00")
            free = origin == end
            stops = [anchor] if free else [anchor, dict(
                anchor, id=end, name="次日住处", start="09:15", end="09:15", travelMin=15, fare=4,
                transport=dict(mode="bike",label="骑行",minutes=15,fare=4))]
            days.append(dict(date=day, freeDay=free, origin=origin, destination=end, stops=stops,
                             returnTime=None if free else "09:15", returnConfirmed=True, cost=0 if free else 4))
        route.fulfill(json=dict(planId="month-plan", status="ok", days=days, totalCost=8))

    page.route("**/api/plan", month_route)
    page.get_by_role("button",name="生成我的行程").click()
    picker = page.get_by_role("combobox", name="查看哪一天")
    expect(picker.locator("option")).to_have_count(30)
    assert requests[0]["days"] == 30 and requests[0]["transportPreference"] == "bike"
    assert requests[0]["nightHotels"] == [home] * 28 + [alternate]
    expect(page.locator(".free-day")).to_contain_text("餐饮和自选活动另计")
    expect(page.locator(".plan-summary")).to_contain_text("自由活动")
    expect(page.get_by_role("button", name="上一天")).to_be_disabled()
    picker.select_option("28")
    page.get_by_role("button", name="下一天").click()
    expect(picker).to_have_value("29")
    expect(page.get_by_role("button", name="下一天")).to_be_disabled()
    expect(page.locator(".day-transport")).to_contain_text("骑行 · 约 15 分钟 · 全队交通约 ¥4")
    expect(page.locator(".travel-leg[data-mode=bike]")).to_have_count(1)
    page.get_by_role("button", name="从当前位置重排").click()
    expect(page.locator("#re-day")).to_have_value("30")
    expect(page.locator("#re-at")).to_have_value(alternate)
    page.get_by_role("button", name="重排剩余路线").click()
    expect(page.locator("dialog")).not_to_be_visible()
    assert requests[-1]["replan"]["day"] == 30
    assert requests[-1]["priorPlan"] == {"planId":"month-plan"}
    expect(picker).to_have_value("29")
    with page.expect_download() as download:
        page.get_by_role("button", name="离线卡片").click()
    html = download.value.path().read_text(encoding="utf-8")
    assert "第 30 天" in html and "自由活动" in html and "骑行" in html
    assert "餐饮和自选活动另计" in html and "返程待安排" not in html
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--url", default=os.getenv("TRIP_TEST_URL", "http://127.0.0.1:8787"))
    args.add_argument("--ui-only", action="store_true", help="use packaged files and fixtures without a server")
    options = args.parse_args()
    errors = []
    with sync_playwright() as p:
        chrome = Path(os.getenv("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
        config = {"executable_path":str(chrome)} if chrome.is_file() else {}
        browser = p.chromium.launch(headless=True, **config)
        origin = "http://workbench.test" if options.ui_only else options.url
        sys.path.insert(0, str(ROOT))
        page = browser.new_page(base_url=origin, accept_downloads=True)
        page.on("pageerror", lambda error:errors.append(str(error)))
        if options.ui_only:
            page.route("**/*", serve_local_ui)
        page.goto("/", wait_until="networkidle")
        pref = page.get_by_label("景点之间怎么走？")
        pref.select_option("taxi")
        page.get_by_role("button",name="杭州",exact=True).click()
        expect(page.locator(".hero")).to_have_attribute("data-city","hangzhou")
        expect(pref).to_have_value("taxi")
        if not options.ui_only:
            check_live(page)
        check_specific_modes_and_legacy(page)
        expect(pref).to_have_value("taxi")
        for width in (1366, 360):
            screen = browser.new_page(base_url="http://workbench.test", viewport={"width":width, "height":844},
                                      is_mobile=width<720, has_touch=width<720, accept_downloads=True)
            screen.on("pageerror", lambda error:errors.append(str(error)))
            check_month(screen)
            screen.close()
        assert not errors, errors
        browser.close()
    print("PASS: transport modes, 30-day settings, night 29, day 30 replan, free days and offline cards on desktop and mobile.")


if __name__ == "__main__":
    main()
