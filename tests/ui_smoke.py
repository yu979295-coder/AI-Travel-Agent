"""Run against the local server: python tests/ui_smoke.py [screenshot-directory]."""
from pathlib import Path
import os
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright


def main():
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "shanhe-ui"
    target.mkdir(parents=True, exist_ok=True)
    errors = []
    with sync_playwright() as p:
        chrome = Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
        opts = {"executable_path": str(chrome)} if chrome.is_file() else {}
        browser = p.chromium.launch(headless=True, **opts)
        page = browser.new_page(viewport={"width": 1440, "height": 950}, accept_downloads=True)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8787/", wait_until="networkidle")
        expect(page.get_by_role("button", name="体验示例行程")).to_be_enabled()
        expect(page.locator("#hotel")).to_have_value("")
        assert page.locator(".geo-map").evaluate("el => el.viewBox.baseVal.height === 300")
        assert page.locator(".geo-map").evaluate("""el => [...el.querySelectorAll('[role=button]')].every(marker => {
            const box = marker.getBoundingClientRect(), svg = el.getBoundingClientRect();
            return box.top >= svg.top && box.bottom <= svg.bottom;
        })""")
        page.screenshot(path=target / "desktop.png")

        page.get_by_role("button", name="问旅行助手", exact=True).click()
        page.locator("#chat-msg").fill("两个人，合计 300 元，想去博物馆")
        page.get_by_role("button", name="发送", exact=True).click()
        expect(page.locator(".chat-bubble.bot").last).to_contain_text("住在哪里")
        page.locator("#chat-msg").fill("住南风广场附近")
        with page.expect_response(lambda r: r.url.endswith("/api/chat")) as got:
            page.get_by_role("button", name="发送", exact=True).click()
        chat = got.value.json()
        assert chat["plan"]["days"][0]["stops"][-1]["id"] == "nanfeng", chat
        assert chat["request"]["budget"] == 300
        expect(page.locator(".chat-bubble.bot").last).to_contain_text("元")
        page.get_by_role("button", name="关闭", exact=True).click()
        page.locator("#days").select_option("2")
        page.locator("#scenario").select_option("closure")
        with page.expect_response(lambda r: r.url.endswith("/api/plan")) as got:
            page.get_by_role("button", name="重新生成行程").click()
        itinerary = got.value.json()
        assert len(itinerary["days"]) == 2
        assert all(s["id"] != "museum" for d in itinerary["days"] for s in d["stops"] if s["kind"] == "visit")
        page.get_by_role("button", name="路线地图").click()
        page.get_by_role("button", name="第 2 天", exact=False).click()
        page.get_by_role("button", name="旅途锦囊").click()
        expect(page.get_by_role("heading", name="避雷与提醒")).to_be_visible()
        with page.expect_download() as dl:
            page.get_by_role("button", name="离线卡片").click()
        dl.value.save_as(target / "offline.html")
        html = (target / "offline.html").read_text(encoding="utf-8")
        assert "第 2 天" in html and "数据来源" in html
        page.get_by_role("button", name="第 1 天", exact=False).click()
        first = next(s for s in itinerary["days"][0]["stops"] if s["kind"] == "visit")
        page.get_by_role("button", name="从当前位置重排").click()
        page.locator("#re-time").fill(first["end"])
        page.locator("#re-at").select_option(first["id"])
        page.locator("dialog").get_by_role("button", name=first["name"], exact=True).click()
        page.locator("#re-scenario").select_option("rain")
        with page.expect_response(lambda r: r.url.endswith("/api/plan")) as got:
            page.get_by_role("button", name="重排剩余路线").click()
        updated = got.value.json()
        assert "days" in updated, updated
        assert any(s.get("completed") and s["id"] == first["id"] for s in updated["days"][0]["stops"])
        expect(page.locator("dialog")).not_to_be_visible()
        page.locator("#route-panel").screenshot(path=target / "timeline.png")

        mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        mobile.on("pageerror", lambda e: errors.append(str(e)))
        mobile.goto("http://127.0.0.1:8787/", wait_until="networkidle")
        mobile.screenshot(path=target / "mobile.png")
        assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        mobile.get_by_role("button", name="体验示例行程").click()
        expect(mobile.locator(".timeline-row").first).to_be_visible()
        assert not errors, errors
        browser.close()
    print("PASS: lodging clarification, conversation, multi-day closure, map, offline card, mid-trip rain, mobile layout.")
    print("Screenshots:", target)


if __name__ == "__main__":
    main()
