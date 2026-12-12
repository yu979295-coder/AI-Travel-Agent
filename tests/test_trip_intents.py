"""Conversation-to-plan regression tests. No model, weather key or map key needed."""
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import chat, plan
from places import catalog
import providers
from schemas import ChatInput, PlanInput


class TripIntentsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"TRIP_DB_PATH": str(Path(folder.name) / "sample.db"),
                                "QWEATHER_API_HOST": "example.org", "QWEATHER_API_KEY": "test"}, clear=True).start()
        patch.object(providers, "_clock", return_value=datetime(2026, 12, 12, 9, tzinfo=providers.LOCAL)).start()
        patch.object(providers, "_cache", {}).start()
        self.service = patch.object(providers, "_json").start()
        patch("workflow.remember_sights").start()
        patch("conversation.search_destinations", side_effect=AssertionError("unexpected city lookup")).start()
        self.req = dict(city="hangzhou", hotel="hz_longxiang", date="2026-12-13",
                        days=3, budget=2000, must=["hz_westlake"])
        self.forecast(0)
        self.prior = plan(PlanInput(**self.req))

    def forecast(self, pop, hours=range(24), text="多云"):
        providers._cache.clear()
        self.service.reset_mock()
        self.service.return_value = {"code": "200", "hourly": [
            {"fxTime": f"2026-12-{day}T{h:02d}:00+08:00", "text": text if h == 15 else "多云",
             "temp": "16", "pop": str(pop if h == 15 else 0)}
            for day in (12, 13, 14, 15) for h in hours]}

    def ask(self, question, day=1):
        return chat(ChatInput(request=self.req, message=question, activeDay=day,
                              priorPlan={"planId": self.prior["planId"]}))

    def check_focus(self, reply, day):
        self.assertEqual(reply["focusDay"], day)
        after = reply["plan"]
        self.assertEqual(len(after["days"]), self.req["days"])
        for old, new in zip(self.prior["days"], after["days"]):
            if old["number"] != day:
                self.assertEqual(old, new)
        self.assertEqual(after["totalCost"], sum(d["cost"] for d in after["days"]))

    def test_combined_budget_weather_in_either_order(self):
        self.forecast(80)
        for query in ("预算调到800元，明天会下雨吗", "明天会下雨吗？把预算改成800元", "预算改成800元，再告诉我明天的天气"):
            with self.subTest(query=query):
                out = self.ask(query)
                self.assertEqual(out["plan"]["budget"], 800)
                self.assertEqual(out["request"]["scenario"], "normal")
                self.assertIn("800 元", out["reply"])
                self.assertIn("80%", out["reply"])
                self.assertFalse(out["readOnly"])
                titles = [s["title"] for s in out["steps"]]
                self.assertLess(titles.index("查询当地天气"), titles.index("安排每日路线"))
                self.assertIn("复核预算和返程时间", titles)
                self.assertTrue(all(s["status"] != "running" for s in out["steps"]))

    def test_multiple_tasks_keep_dates_and_answer_even_without_lodging(self):
        out = chat(ChatInput(request={"city": "hangzhou", "date": "2026-12-18"},
                             message="两个人总预算900元，明天会下雨吗？"))
        self.assertEqual(out["request"]["date"], "2026-12-18")
        self.assertEqual(out["request"]["budget"], 900)
        self.assertIn("12月13日", out["reply"])
        self.assertIn("住在哪里", out["reply"])
        self.assertIsNone(out["plan"])

    def test_pace_only_applies_to_third_day(self):
        out = self.ask("第三天想轻松一点，其他两天不要动")
        self.check_focus(out, 3)
        req = out["request"]
        self.assertEqual((req["days"], req["pace"]), (3, "normal"))
        self.assertEqual(req["dayRules"], [{"day": 3, "pace": "easy", "avoid": []}])
        self.assertNotIn("priorPlan", req)
        shorter = chat(ChatInput(request=req, message="行程改为两天"))
        self.assertEqual(shorter["request"]["dayRules"], [])

    def test_condition_is_checked_before_replacing_a_required_sight(self):
        for value, condition in ((80, "多云"), (30, "小雨")):
            with self.subTest(value=value):
                self.forecast(value, text=condition)
                out = self.ask("如果明天下雨，就把西湖换成室内景点，否则不动")
                self.check_focus(out, 1)
                self.assertIn("和风天气", out["reply"])
                self.assertNotIn("hz_westlake", out["request"]["must"])
                self.assertEqual(out["request"]["scenario"], "normal")
                stops = out["plan"]["days"][0]["stops"]
                self.assertTrue(any(s["kind"] == "visit" for s in stops))
                self.assertTrue(all(s["indoor"] for s in stops if s["kind"] == "visit"))

    def test_dry_or_unavailable_forecast_never_overwrites_prior(self):
        for hours, reason in ((range(24), "未达到"), ([10, 11], "完整获取"), ([], "完整获取")):
            self.forecast(5, hours)
            with patch("storage.save", side_effect=AssertionError("unexpected overwrite")):
                out = self.ask("如果明天下雨就把西湖换成室内景点，否则不动")
            self.assertTrue(out["readOnly"])
            self.assertIsNone(out["plan"])
            self.assertIn(reason, out["reply"])
            self.assertEqual(out["request"]["must"], ["hz_westlake"])
            self.assertFalse(out["request"]["dayRules"])

    def test_explicit_ordinal_with_condition_is_not_a_city_name(self):
        self.forecast(80)
        out = self.ask("如果第二天下雨，就把下午的户外景点换成室内，没雨就不动")
        self.check_focus(out, 2)
        self.assertEqual(out["request"]["dayRules"], [{"day": 2, "rainStart": 12, "rainEnd": 17, "avoid": []}])

    def test_rain_report_respects_the_selected_day_and_prior_morning(self):
        out = self.ask("下午下雨了，帮我重排", day=1)
        self.check_focus(out, 1)
        self.assertEqual(out["request"]["scenario"], "normal")
        self.assertIn("现场反馈", out["reply"])
        before = [s for s in self.prior["days"][0]["stops"] if s["end"] <= "12:00" and s["kind"] == "visit"]
        self.assertTrue(before)
        for stop in before:
            self.assertIn(stop, out["plan"]["days"][0]["stops"])
        out = self.ask("下午下雨了，帮我重排", day=2)
        self.check_focus(out, 2)
        self.assertEqual(out["request"]["dayRules"][0]["day"], 2)

    def test_model_batch_validates_and_inspects_the_updated_result(self):
        def call(name, **fields):
            return {"type": "function", "function": {"name": name, "arguments": json.dumps(fields)}}
        calls = [call("inspect_itinerary", topic="cost"), call("update_trip", patch={"budget": 880}),
                 call("inspect_itinerary", topic="transport")]
        action = providers._parse_action({"tool_calls": calls}, self.req, catalog("hangzhou"))
        self.assertEqual(action["action"], "update")
        with patch.object(providers, "interpret_with_model", return_value=action):
            out = self.ask("按新限额算一版，也帮我看看开销和返程")
        self.assertEqual(out["plan"]["budget"], 880)
        self.assertIn(f"全程预计 {out['plan']['totalCost']:g} 元", out["reply"])
        self.assertIn("第 1 天", out["reply"])
        for invalid in (call("update_trip", patch={"people": 5}), call("unknown"), call("inspect_itinerary", topic="bad")):
            self.assertIsNone(providers._parse_action({"tool_calls": calls + [invalid]}, self.req, catalog("hangzhou")))

    def test_multiple_read_only_questions(self):
        out = self.ask("今天会下雨吗？怎么回酒店？")
        self.assertTrue(out["readOnly"])
        self.assertIsNone(out["plan"])
        self.assertIn("和风天气", out["reply"])
        self.assertIn("龙翔桥", out["reply"])

    def test_save_model_preferences_and_ask_where_to_stay(self):
        calls = [{"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                 for name, args in (("update_trip", {"patch": {"people": 3, "budget": 900}}),
                                    ("ask_traveler", {"question": providers._QUESTIONS[0]}))]
        action = providers._parse_action({"tool_calls": calls}, {}, catalog("hangzhou"))
        with patch.object(providers, "interpret_with_model", return_value=action):
            out = chat(ChatInput(message="我们是三口之家", request={"city": "hangzhou"}))
        self.assertIsNone(out["plan"])
        self.assertEqual((out["request"]["people"], out["request"]["budget"]), (3, 900))
        self.assertIn("住在哪里", out["reply"])
        self.assertIsNone(providers._parse_action({"tool_calls": calls}, self.req, catalog("hangzhou")))

    def test_empty_day_checks_indoor_candidates_once_before_route_verification(self):
        directory = catalog("hangzhou")
        # This museum is reachable by walking from Longxiangqiao without map keys.
        sample = next(p for p in directory["places"] if p["id"] == "hz_citymuseum")
        additional = dict(sample, id="wv_fixture", name="示例室内展馆", discovered=True)
        schedule = PlanInput(**{**self.req, "days": 1, "must": [], "avoid": [p["id"] for p in directory["places"]]})
        with patch("workflow.discover_trip_sights", side_effect=[[], [additional]]) as search:
            out = plan(schedule)
        self.assertEqual(search.call_count, 2)
        self.assertTrue(search.call_args.kwargs["indoor_only"])
        self.assertEqual(out["visitCount"], 1)
        self.assertEqual(out["discoveredPlaces"][0]["id"], "wv_fixture")
        titles = [s["title"] for s in out["steps"]]
        self.assertLess(titles.index("补查室内备选"), titles.index("核对交通与返程"))
