"""Local progress feed, error handling and request isolation."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import execution
from execution import recording, step, read_steps
from schemas import ChatInput, PlanInput


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(execution, "_runs", {}))

    def test_snapshots_do_not_change_and_end_after_retention(self):
        key = "a" * 32
        with recording(key) as run:
            with step("查天气") as event:
                pending = read_steps(key)
                event.finish("超出预报范围", "notice")
            self.assertEqual(pending[0]["status"], "running")
            self.assertEqual(run.snapshot()[0]["status"], "notice")
            self.assertGreaterEqual(run.snapshot()[0]["elapsedMs"], 0)
        self.assertEqual(read_steps(key), run.snapshot())
        with patch("execution.monotonic", return_value=run.ended + 61):
            self.assertEqual(read_steps(key), [])
            self.assertFalse(execution._runs)
        # Standalone graph tests and background work do not require a recorder.
        with step("不在请求中") as event:
            event.finish("已完成")
        self.assertEqual(len(run.snapshot()), 1)

    def test_bounded_registry_preserves_active_requests(self):
        with patch("execution._MAX_RUNS", 2), recording("a" * 32):
            with step("仍在查询"):
                for char in "bcde":
                    with recording(char * 32), step("新查询"):
                        pass
                self.assertEqual(len(execution._runs), 2)
                self.assertEqual(read_steps("a" * 32)[0]["status"], "running")
                self.assertEqual(read_steps("e" * 32)[0]["status"], "done")


class ExecutionApiTests(unittest.TestCase):
    def setUp(self):
        with patch("dotenv.dotenv_values", return_value={}), patch("dotenv.load_dotenv", return_value=False):
            import app
        self.api = app
        self.enterContext(patch.object(execution, "_runs", {}))
        self.client = self.enterContext(TestClient(app.app))

    def test_progress_is_live_and_concurrent_calls_stay_separate(self):
        first, second = "1" * 32, "2" * 32
        started, release = Event(), Event()

        def invoke(state):
            if state.get("message"):
                with step("查询天气") as event:
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("timeout")
                    event.finish("查到小时预报")
                return {"request": state["request"], "reply": "天气结果", "engine": "天气查询",
                        "focusDay": state["activeDay"], "readOnly": True}
            with step("计算路线"):
                return {"plan": {"status": "ok"}}

        with patch.object(self.api.agent, "invoke", side_effect=invoke), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.client.post, "/api/chat", headers={"X-Run-Id": first},
                                 json={"message": "天气", "activeDay": 2})
            try:
                self.assertTrue(started.wait(5))
                response = self.client.get("/api/runs/" + first)
                self.assertEqual(response.headers["cache-control"], "no-store")
                item = response.json()["steps"][0]
                self.assertEqual(item["status"], "running")
                self.assertEqual(item["title"], "查询天气")
                self.assertEqual(self.client.get("/api/runs/" + second).json()["steps"], [])
                duplicate = self.client.post("/api/plan", headers={"X-Run-Id": first}, json={})
                self.assertEqual(duplicate.status_code, 409)
                self.assertEqual(duplicate.json()["steps"], [])
                other = self.client.post("/api/plan", headers={"X-Run-Id": second}, json={})
                self.assertEqual(other.json()["status"], "ok")
                self.assertEqual([s["title"] for s in other.json()["steps"]], ["计算路线"])
            finally:
                release.set()
            result = future.result(timeout=5).json()
        self.assertEqual(result["focusDay"], 2)
        self.assertEqual(result["steps"], self.client.get("/api/runs/" + first).json()["steps"])
        self.assertEqual(len(result["steps"]), 1)
        self.assertEqual(result["steps"][0]["status"], "done")
        self.assertEqual(result["steps"][0]["detail"], "查到小时预报")
        self.assertEqual(result["steps"][0]["id"], item["id"])
        self.assertGreaterEqual(result["steps"][0]["elapsedMs"], item["elapsedMs"])

    def test_failure_does_not_return_exception_or_provider_payload(self):
        key = "f" * 32

        def fail(_state):
            with step("校验输入", "token=private"):
                pass
            with step("检查路线"):
                raise RuntimeError("private diagnostics")

        with patch.object(self.api.agent, "invoke", side_effect=fail):
            result = self.client.post("/api/plan", headers={"X-Run-Id": key}, json={})
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("private", result.text)
        self.assertEqual(result.json()["steps"][-1]["status"], "error")
        poll = self.client.get("/api/runs/" + key)
        self.assertNotIn("private", poll.text)
        self.assertEqual(poll.json()["steps"], result.json()["steps"])

    def test_direct_calls_work_without_poll_ids(self):
        def invoke(state):
            with step("处理输入"):
                return {"request": state["request"], "reply": "已处理", "engine": "本地规则",
                        "plan": {"status": "ok"}}

        with patch.object(self.api.agent, "invoke", side_effect=invoke):
            for result in (self.api.plan(PlanInput()), self.api.chat(ChatInput(message="你好"))):
                self.assertEqual(result["steps"][0]["title"], "处理输入")
        self.assertEqual(execution._runs, {})

    def test_identifier_format_validation(self):
        for bad in ("a" * 31, "A" * 32, "x" * 32):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.get("/api/runs/" + bad).status_code, 422)
                response = self.client.post("/api/plan", headers={"X-Run-Id": bad}, json={})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["steps"], [])
