"""Browser regression for destination switching. Start the server before running."""
import argparse
import hashlib
import os
from pathlib import Path
import re

from playwright.sync_api import expect, sync_playwright


CITIES = {
    "yuncheng": ("运城", "山西"),
    "xian": ("西安", "陕西"),
    "chengdu": ("成都", "四川"),
    "hangzhou": ("杭州", "浙江"),
}


def check_destination(page, city_id, catalog):
    city_name, province = CITIES[city_id]
    hero = page.locator(".hero")
    expect(hero).to_have_attribute("data-city", city_id)
    expect(page.get_by_role("button", name=city_name, exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#hero-title")).to_contain_text(city_name)
    expect(page.locator(".hero-loc")).to_contain_text(province)
    expect(page).to_have_title(re.compile(city_name))
    expect(page.locator("#hotel")).to_have_value("")
    expect(page.get_by_role("heading", name=city_name + "目的地地图")).to_be_visible()
    expect(page.get_by_role("button", name="离线卡片")).to_have_count(0)
    actual_hotels = set(page.locator("#hotel option").evaluate_all("options => options.map(o => o.value)"))
    assert actual_hotels == {"", "custom"} | {h["id"] for h in catalog["hotels"]}
    cover = catalog["cityInfo"]["cover"]
    assert cover in hero.evaluate("el => getComputedStyle(el).backgroundImage")
    thumbnail = page.get_by_role("button", name=city_name, exact=True).locator("img")
    assert thumbnail.evaluate("img => img.decode().then(() => img.naturalWidth > 0)")
    response = page.request.get(cover)
    assert response.ok and response.headers["content-type"].startswith("image/")
    return hashlib.sha256(response.body()).digest()


def generate_and_export(page, city_id, catalog):
    city_name = CITIES[city_id][0]
    with page.expect_response(lambda r: r.url.endswith("/api/plan")) as sent:
        page.get_by_role("button", name="体验示例行程").click()
    response = sent.value
    assert response.ok, response.text()
    plan = response.json()
    assert plan["city"] == city_id
    visits = [s for d in plan["days"] for s in d["stops"] if s["kind"] == "visit"]
    local_places = {p["id"] for p in catalog["places"]}
    assert len(visits) >= 2 and all(s["id"] in local_places for s in visits)
    expect(page.get_by_role("heading", name=city_name + "旅行路线")).to_be_visible()
    expect(page.locator(".timeline-row").first).to_be_visible()
    with page.expect_download() as event:
        page.get_by_role("button", name="离线卡片").click()
    download = event.value
    assert download.suggested_filename.startswith(city_name)
    html = download.path().read_text(encoding="utf-8")
    assert f"<title>{city_name}旅行行程卡</title>" in html
    assert all(s["name"] in html for s in visits)
    assert all(name not in html for code, (name, _) in CITIES.items() if code != city_id)


def check_search_and_round_trip(page, query, ident, country):
    page.get_by_role("searchbox", name="旅行目的地").fill(query)
    page.get_by_role("button", name="搜索城市").click()
    choice = page.locator(".city-result").filter(has_text=country).first
    expect(choice).to_be_visible(timeout=30000)
    choice.click()
    expect(page.locator(".hero")).to_have_attribute("data-city", ident, timeout=45000)
    expect(page.locator("#hotel")).to_have_value("")
    directory = page.request.get("/api/catalog", params={"city": ident}).json()
    home = directory["hotels"][0]["id"]
    page.locator("#hotel").select_option(home)
    with page.expect_response(lambda r: r.url.endswith("/api/plan"), timeout=60000) as response:
        page.locator("#setup button[type=submit]").click()
    assert response.value.ok, response.value.text()
    plan = response.value.json()
    visits = [s for s in plan["days"][0]["stops"] if s["kind"] == "visit"]
    assert plan["city"] == ident and len(visits) >= 2
    day = plan["days"][0]
    assert day["stops"][0]["id"] == day["stops"][-1]["id"] == home
    assert all(s["id"] in {p["id"] for p in directory["places"]} for s in visits)
    assert day["returnTime"] <= "19:00" and plan["unpricedVisits"] == len(visits)
    credit = page.locator(".photo-credit a").first
    expect(credit).to_have_attribute("href", re.compile(r"https://commons.wikimedia.org/wiki/File:"), timeout=45000)
    assert "url(" in page.locator(".hero").evaluate("el => getComputedStyle(el).backgroundImage")
    print(query, plan["city"], len(visits), day["returnTime"], [s for s in plan["sources"] if s.startswith("交通 ·")])
    return credit.get_attribute("href")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--url", default=os.getenv("TRIP_TEST_URL", "http://127.0.0.1:8787"))
    args.add_argument("--screenshots", type=Path, help="optionally save the destination covers")
    options = args.parse_args()
    if options.screenshots:
        options.screenshots.mkdir(parents=True, exist_ok=True)
    errors, covers = [], {}
    with sync_playwright() as p:
        chrome = Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
        config = {"executable_path": str(chrome)} if chrome.is_file() else {}
        browser = p.chromium.launch(headless=True, **config)
        context = browser.new_context(base_url=options.url, viewport={"width": 1366, "height": 900},
                                      accept_downloads=True)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("/", wait_until="networkidle")
        for city_id, (name, _) in CITIES.items():
            catalog = page.request.get("/api/catalog", params={"city": city_id}).json()
            if city_id == "hangzhou":
                page.get_by_role("button", name="问旅行助手", exact=True).click()
                page.locator("#chat-msg").fill("我改去杭州")
                with page.expect_response(lambda r: r.url.endswith("/api/chat")) as sent:
                    page.get_by_role("button", name="发送", exact=True).click()
                reply = sent.value.json()
                assert reply["request"]["city"] == city_id and not reply["request"].get("hotel")
                assert not reply.get("plan")
                expect(page.locator(".chat-bubble.bot").last).to_contain_text("住")
                page.get_by_role("button", name="关闭", exact=True).click()
            else:
                page.get_by_role("button", name=name, exact=True).click()
            covers[city_id] = check_destination(page, city_id, catalog)
            if options.screenshots:
                page.locator(".hero").screenshot(path=options.screenshots / f"{city_id}.png")
            generate_and_export(page, city_id, catalog)
        assert len(set(covers.values())) == len(covers), "Destination cover files contain duplicates"
        page.get_by_role("button", name="运城", exact=True).click()
        expect(page.get_by_role("heading", name="运城目的地地图")).to_be_visible()
        expect(page.locator("#hotel")).to_have_value("")
        expect(page.get_by_role("button", name="从当前位置重排")).to_have_count(0)
        xiamen = check_search_and_round_trip(page, "厦门", "geo-1790645", "福建")
        paris = check_search_and_round_trip(page, "Paris", "geo-2988507", "法国")
        assert xiamen != paris
        page.reload()
        expect(page.locator(".hero")).to_have_attribute("data-city", "geo-2988507")
        assert not errors, errors
        browser.close()
    print("PASS: featured and searched destinations, credited photos, local sights and round trips.")


if __name__ == "__main__":
    main()
