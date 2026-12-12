"""Offline browser checks for per-request execution records and per-day chat edits."""
from datetime import date, timedelta
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from ui_custom_sights import Fixtures, ORIGIN, plan


def itinerary(req, number):
    result = plan(req)
    first = date.fromisoformat(req["date"])
    result["planId"] = f"trip-{number}"
    result["days"] = [dict(result["days"][0], date=(first + timedelta(days=n)).isoformat())
                      for n in range(req["days"])]
    return result


def check(page):
    fixtures = Fixtures()
    pending, polls, seen, errors = [], [], set(), []
    page.on("pageerror", lambda error: errors.append(error))
    step = dict(id="1", title="核对天气", elapsedMs=215, status="running", detail="正在查询预报")
    done = dict(step, elapsedMs=1230, status="notice", detail="部分时段未覆盖")

    def route(request):
        path = urlsplit(request.request.url).path
        if path in ("/api/chat", "/api/plan"):
            run_id = request.request.headers["x-run-id"]
            assert re.fullmatch("[0-9a-f]{32}", run_id) and run_id not in seen
            seen.add(run_id)
            pending.append(request)
        elif path.startswith("/api/runs/"):
            polls.append(path.split("/")[-1])
            request.fulfill(json={"steps": [step]})
        else:
            fixtures.route(request)

    page.route("**/*", route)
    page.goto(ORIGIN)
    page.locator("#days").select_option("3")
    page.locator("#hotel").select_option(index=1)
    page.locator("#setup button[type=submit]").click()
    live = page.locator(".route-panel .run-steps.active")
    expect(live).to_contain_text("正在查询预报")
    initial = pending.pop()
    trip = initial.request.post_data_json
    assert polls[-1] == initial.request.headers["x-run-id"]
    initial.fulfill(json=dict(itinerary(trip, 1), steps=[done]))
    summary = page.locator(".route-panel .run-steps summary")
    expect(summary).to_contain_text("1 项提示")
    summary.click()
    expect(page.locator(".route-panel .run-steps li")).to_contain_text("1.2 秒")
    page.locator(".day-tabs button").nth(1).click()
    page.get_by_role("button", name="问旅行助手", exact=True).click()
    send = page.get_by_role("button", name="发送", exact=True)
    page.locator("#chat-msg").fill("只改第三天，轻松一点")
    send.click()
    expect(page.locator(".chat-history .run-steps.active")).to_contain_text("正在查询预报")
    first_chat = pending.pop()
    assert first_chat.request.post_data_json["activeDay"] == 2
    assert polls[-1] == first_chat.request.headers["x-run-id"]
    rules = [dict(day=3, pace="easy", rainStart=13, rainEnd=18)]
    edited = dict(trip, dayRules=rules)
    first_chat.fulfill(json={"request": edited, "plan": itinerary(edited, 2), "reply": "第 3 天已更新",
                             "focusDay": 3, "steps": [dict(done, title="调整第 3 天", status="done")]})
    expect(page.locator(".chat-bubble.bot").last).to_contain_text("第 3 天已更新")
    page.locator(".chat-history .run-steps summary").click()
    expect(page.locator(".chat-history .run-steps li")).to_contain_text("调整第 3 天")
    page.locator("#chat-msg").fill("明天天气怎么样")
    with page.expect_request("**/api/chat"):
        send.click()
    second_chat = pending.pop()
    body = second_chat.request.post_data_json
    assert body["activeDay"] == 3 and body["request"]["dayRules"] == rules
    assert all(set(turn) == {"role", "content"} for turn in body["history"])
    second_chat.fulfill(json={"request": edited, "reply": "明天多云", "readOnly": True, "steps": [done]})
    expect(page.locator(".chat-history .run-steps")).to_have_count(2)
    expect(page.locator(".chat-history .run-steps").first).to_contain_text("调整第 3 天")
    assert page.locator("dialog").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.locator("#chat-msg").fill("第四天晚点出发")
    with page.expect_request("**/api/chat"):
        send.click()
    pending.pop().fulfill(status=422, json={
        "detail": "请指定本次行程中的日期", "steps": [dict(step, title="检查日期", status="error")]
    })
    expect(page.locator("dialog .run-steps.failed")).to_contain_text("检查日期")
    expect(page.locator(".chat-history .run-steps")).to_have_count(2)
    expect(page.locator("#chat-msg")).to_have_value("第四天晚点出发")
    page.get_by_role("button", name="关闭", exact=True).click()
    expect(page.locator(".day-tabs .on")).to_contain_text("第 3 天")
    expect(page.locator(".day-rules")).to_contain_text("13:00–19:00")
    expect(page.locator(".changes")).to_contain_text("轻松逛")
    page.locator("#days").select_option("2")
    page.locator("#days").select_option("3")
    expect(page.locator(".day-rules")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
        browser = pw.chromium.launch(headless=True, executable_path=str(chrome) if chrome.is_file() else None)
        for width in (936, 390):
            with browser.new_page(viewport={"width": width, "height": 829}) as page:
                check(page)
        browser.close()
        print("Agent progress and single-day edits passed at 936 and 390 pixels")
