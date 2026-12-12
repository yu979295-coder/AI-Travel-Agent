"""Weather chat should answer the question without editing the saved trip."""
from datetime import datetime
import os
import unittest
from unittest.mock import patch

from app import chat
import providers as pv
from schemas import ChatInput
from workflow import understand


NOW = datetime(2026, 12, 12, 9, 20, tzinfo=pv.LOCAL)
TRIP = {"city": "hangzhou", "date": "2026-12-13", "days": 5, "scenario": "rain"}


def hour(day, h, temp, rain, condition="多云"):
    return {"fxTime": f"2026-12-{day}T{h:02d}:00+08:00", "temp": str(temp), "text": condition,
            "pop": str(rain), "windScale": "3", "humidity": "62"}


FORECAST = {"code": "200", "hourly": [
    hour(12, 6, 4, 99, "大雨"), hour(12, 10, 11, 0), hour(12, 13, 16, 75, "小雨"),
    hour(13, 7, 7, 90, "中雨"), hour(13, 15, 17, 5), hour(13, 16, 16, 0),
    hour(14, 14, 21, 20),
]}


class WeatherChatTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"QWEATHER_API_HOST": "example.qweatherapi.com",
                                "QWEATHER_API_KEY": "test", "QWEATHER_TOKEN": ""}).start()
        patch.object(pv, "_clock", return_value=NOW).start()
        patch.object(pv, "_cache", {}).start()
        self.service = patch.object(pv, "_json", return_value=FORECAST).start()
        self.model = patch.object(pv, "interpret_with_model", side_effect=AssertionError("unexpected LLM call")).start()
        patch("weather_chat.search_destinations", side_effect=AssertionError("unexpected geocoding")).start()
        patch("storage.save", side_effect=AssertionError("forecast must not overwrite plan")).start()

    def ask(self, message, *previous, prior=None):
        history = []
        for user in previous:
            history.extend([{"role": "user", "content": user}, {"role": "assistant", "content": "上一条答复"}])
        out = chat(ChatInput(message=message, request=TRIP, history=history, priorPlan=prior))
        self.assertTrue(out["readOnly"])
        self.assertIn("天气查询", out["engine"])
        self.assertIsNone(out["plan"])
        for k, v in TRIP.items():
            self.assertEqual(out["request"][k], v)
        return out["reply"]

    def test_screenshot_question_with_saved_plan_and_simulated_rain(self):
        with patch("storage.load", return_value={"city": "hangzhou", "warnings": ["仅排入一处景点"]}):
            answer = self.ask("今天会下雨吗", prior={"planId": "old"})
        for expected in ("杭州", "12月12日", "75%", "13 时", "带伞", "和风天气"):
            self.assertIn(expected, answer)
        for wrong in ("85%", "99%", "仅排入", "12月13日", "住在哪里"):
            self.assertNotIn(wrong, answer)
        self.assertIn("/v7/weather/24h?", self.service.call_args.args[0])

    def test_natural_phrases_and_shared_cache(self):
        for question in ("今天下不下雨？", "今天有没有雨", "会不会下雨", "我需要带把伞吗",
                         "今天天气怎么样", "今天最高气温是多少", "请帮我看看今天的天气", "今天下大雨吗"):
            with self.subTest(question=question):
                self.assertIn("75%", self.ask(question))
        self.service.assert_called_once()

    def test_followups_inherit_day_and_hours(self):
        self.assertIn("90%", self.ask("那明天呢？", "今天会下雨吗"))
        for follow in ("下午呢", "那下午3点呢", "15:00呢"):
            result = self.ask(follow, "今天会下雨吗", "那明天呢")
            self.assertIn("5%", result)
            self.assertNotIn("90%", result)
        for previous in ("明天下午的天气", "明天下午去玩"):
            result = self.ask("要带伞吗", previous)
            self.assertIn("降水可能性较低", result)
            self.assertIn("12月13日", result)
        self.assertIn("75%", self.ask("要带伞吗", "明天的天气", "总预算 400 元"))
        self.assertIn("90%", self.ask("明天呢", "今天下午的天气"))

    def test_departure_date_and_trip_days(self):
        self.assertIn("12月13日", self.ask("出发那天穿什么"))
        self.assertIn("外套", self.ask("出发当天怎么穿"))
        self.assertIn("12月14日", self.ask("第2天的天气如何"))
        self.assertIn("12月14日", self.ask("12月14号会下雨吗"))
        self.assertIn("其余日期", self.ask("旅行期间天气怎么样"))
        self.assertIn("共 5 天", self.ask("第六天天气"))
        self.assertIn("无效", self.ask("2月31日的气温"))
        self.assertIn("已过去", self.ask("今天早上6点有雨吗"))
        self.assertIn("超出", self.ask("2027年1月1号的天气"))

    def test_rain_timing_uses_condition_not_just_peak_probability(self):
        self.service.return_value = {"code": "200", "hourly": [
            hour(12, 12, 13, 30, "小雨"), hour(12, 13, 12, 75, "中雨"),
            hour(12, 14, 14, 20, "多云"), hour(12, 15, 14, 50, "阵雨"),
        ]}
        for result in (self.ask("今天几点开始下雨"), self.ask("几点停？", "今天会下雨吗")):
            self.assertIn("12～13 时、15 时", result)
            self.assertIn("75%（13 时）", result)
            self.assertIn("可能变化", result)

    def test_another_city_does_not_change_the_trip(self):
        self.assertIn("北京", self.ask("北京今天会下雨吗"))
        self.assertIn("北京", self.ask("那明天呢", "北京今天会下雨吗"))
        self.assertIn("上海", self.ask("那上海呢", "今天会下雨吗"))
        self.assertIn("杭州", self.ask("西湖今天会下雨吗"))

    def test_current_observation_and_stale_fallback(self):
        self.service.return_value = {"code": "200", "now": {"obsTime": "2026-12-12T09:10+08:00",
                                     "temp": "8", "text": "小雨", "humidity": "90", "windScale": "4"}}
        result = self.ask("现在多少度，风大吗？")
        for expected in ("实况", "09:10", "8℃", "4级"):
            self.assertIn(expected, result)
        self.assertNotIn("降水概率", self.ask("现在正在下雨吗"))
        self.assertIn("/v7/weather/now?", self.service.call_args.args[0])
        pv._cache.clear()
        self.service.side_effect = [{"code": "200", "now": {"obsTime": "2026-12-11T09:10+08:00",
                                    "temp": "35", "text": "晴"}}, FORECAST]
        result = self.ask("现在天气")
        self.assertIn("实况暂缺", result)
        self.assertNotIn("35℃", result)

    def test_modern_units_and_local_time(self):
        os.environ["QWEATHER_TOKEN"] = "mock"
        self.service.return_value = {"hours": [{"forecastTime": "2026-12-12T07:00Z",
            "temperature": {"value": 15}, "condition": {"text": "阴"}, "wind": {"scale": 2},
            "humidity": .7, "uvIndex": 4, "precipitation": {"probability": .36}}]}
        result = self.ask("下午湿度和紫外线指数怎么样")
        for expected in ("15 时", "15℃", "36%", "70%", "指数 4"):
            self.assertIn(expected, result)

    def test_incomplete_or_unavailable_data_is_not_a_dry_forecast(self):
        self.service.return_value = {"code": "200", "hourly": [{"fxTime": "2026-12-12T13:00+08:00", "temp": "10"}]}
        self.assertIn("暂无降水概率", self.ask("今天会下雨吗"))
        self.assertIn("暂未覆盖", self.ask("今天晚上要带伞吗"))
        pv._cache.clear()
        self.service.side_effect = pv.Unavailable("连接失败")
        self.assertIn("暂时没查到", self.ask("今天会下雨吗"))
        os.environ["QWEATHER_API_KEY"] = ""
        self.assertIn("尚未配置", self.ask("明天的天气"))

    def test_model_can_request_weather_for_unusual_wording(self):
        self.model.side_effect = None
        self.model.return_value = {"action": "inspect", "topic": "weather", "patch": {}, "selection": "tool"}
        self.assertIn("75%", self.ask("老天爷今天赏脸吗"))

    def test_explicit_replan_and_non_weather_followups_still_work(self):
        self.model.side_effect = None
        self.model.return_value = None
        for message in ("下午下雨了", "下雨了，帮我重排", "下雨了，改去室内"):
            state = understand({"request": {**TRIP, "scenario": "normal"}, "message": message})
            self.assertFalse(state.get("readOnly"))
            self.assertEqual(state["request"]["scenario"], "normal")
            self.assertEqual(state["request"]["dayRules"][0]["day"], 1)
        simulated = understand({"request": {**TRIP, "scenario": "normal"}, "message": "模拟下雨"})
        self.assertEqual(simulated["request"]["scenario"], "rain")
        self.assertFalse(simulated["request"]["dayRules"])
        state = understand({"request": TRIP, "message": "那明天呢",
                            "history": [{"role": "user", "content": "我们两个人"}]})
        self.assertFalse(state.get("readOnly"))
        self.service.assert_not_called()
