from datetime import date
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
import os

from app import chat, plan, validation_message
from schemas import ChatInput, PlanInput, Trip
from pydantic import ValidationError
from conversation import inspect_plan, parse_local, requested_city
from places import catalog


class ConversationTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"TRIP_DB_PATH": str(Path(tmp.name) / "test.db"), "OPENAI_MODEL": "",
                                     "AMAP_API_KEY": "", "QWEATHER_API_HOST": "", "TRIP_VENUE_EVENTS_FILE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = {"hotel": "nanfeng", "date": "2026-12-12", "budget": 500, "people": 2}

    def test_missing_hotel_preserves_preferences_across_clarification(self):
        first = chat(ChatInput(message="两个人，人均一百五十元，连续走最多半小时，想去博物馆"))
        self.assertIsNone(first["plan"])
        self.assertEqual(first["request"]["budget"], 300)
        self.assertEqual(first["request"]["maxWalk"], 30)
        next_turn = chat(ChatInput(message="住南风广场附近", request=first["request"]))
        self.assertIn("museum", next_turn["request"]["must"])
        self.assertEqual(next_turn["plan"]["days"][0]["stops"][-1]["id"], "nanfeng")

    def test_report_and_skip_have_different_effects(self):
        initial = plan(PlanInput(**self.base, must=["museum"]))
        turn = chat(ChatInput(request=self.base, priorPlan=initial, message="博物馆已约满，另外我不想去盐湖"))
        ids = {s["id"] for s in turn["plan"]["days"][0]["stops"] if s["kind"] == "visit"}
        self.assertTrue({"museum", "salt_lake"}.isdisjoint(ids))
        self.assertIn("游客反馈", " ".join(turn["plan"]["sources"]))
        self.assertEqual(turn["request"]["avoid"], ["salt_lake"])

    def test_saved_progress_uses_original_snapshot(self):
        initial = plan(PlanInput(**self.base))
        visit = next(s for s in initial["days"][0]["stops"] if s["kind"] == "visit")
        result = plan(PlanInput(**self.base, priorPlan={"planId": initial["planId"], "days": []},
                                replan={"time": visit["end"], "day": 1, "at": visit["id"], "completed": [visit["id"]]}))
        done = next(s for s in result["days"][0]["stops"] if s["id"] == visit["id"] and s["kind"] == "visit")
        self.assertTrue(done["completed"])
        self.assertEqual(done["cost"], visit["cost"])

    def test_queue_question_reads_calculated_limit_without_new_plan(self):
        initial = plan(PlanInput(**self.base, must=["museum"]))
        stop = next(s for s in initial["days"][0]["stops"] if s["id"] == "museum" and s["kind"] == "visit")
        followup = chat(ChatInput(request=self.base, priorPlan=initial, message="博物馆最多排多久？"))
        self.assertIsNone(followup["plan"])
        self.assertIn(f"最多可等 {stop['maxQueueMin']} 分钟", followup["reply"])

    def test_transport_preference_and_question_use_same_stored_itinerary(self):
        initial = chat(ChatInput(request=self.base, message="我们这次打车优先"))
        self.assertEqual(initial["request"]["transportPreference"], "taxi")
        followup = chat(ChatInput(request=initial["request"], priorPlan=initial["plan"], message="怎么回酒店？"))
        self.assertIsNone(followup["plan"])
        last = initial["plan"]["days"][-1]["stops"][-1]
        self.assertIn(last["transport"]["label"], followup["reply"])
        self.assertIn(f"{last['travelMin']} 分钟", followup["reply"])
        switched = chat(ChatInput(request=initial["request"], message="改去杭州"))
        self.assertEqual(switched["request"]["transportPreference"], "taxi")

    def test_explicit_transport_preferences_in_local_requests(self):
        directory = catalog()
        for message, value in [("不想打车，优先坐地铁", "transit"), ("我想以步行为主", "walk"),
                               ("交通方式改为自动", "auto"), ("优先骑自行车", "bike"), ("共享单车为主", "bike"),
                               ("不要默认打车，可以坐公交或者骑行", "transit")]:
            self.assertEqual(parse_local(message, self.base, directory, None)["transportPreference"], value)
        for message in ("公交需要换乘吗？", "住在地铁站附近", "不要打车"):
            self.assertNotIn("transportPreference", parse_local(message, self.base, directory, None))
        old = dict(self.base, transportPreference="taxi")
        self.assertEqual(parse_local("不要默认打车", old, directory, None)["transportPreference"], "auto")

    def test_long_trips_in_chat_and_day_scoped_updates(self):
        directory = catalog()
        for message, count in (("杭州二十七日游", 27), ("杭州三十天", 30), ("杭州15天", 15)):
            self.assertEqual(requested_city(message, directory), ("hangzhou", ""))
            self.assertEqual(parse_local(message, self.base, directory, None)["days"], count)
        req = dict(self.base, days=30)
        prior = {"days": [{"stops": []} for _ in range(30)]}
        prior["days"][29]["stops"] = [{"kind": "visit", "id": "museum", "end": "12:45"}]
        update = parse_local("第三十天现在下午一点在博物馆，前面都逛完了", req, directory, prior)
        self.assertEqual(update, {"replan": {"day": 30, "time": "13:00", "at": "museum", "completed": ["museum"]}})
        changes = parse_local("第二十九天博物馆闭馆，第三十天中午十二点在南风广场午餐", req, directory, prior)
        self.assertEqual(changes["reports"][0]["date"], "2027-01-09")
        self.assertEqual(changes["lunch"]["day"], 30)
        self.assertNotIn("days", changes)

    def test_late_free_day_in_route_and_transport_questions(self):
        days = [{"number": n, "stops": [], "freeDay": True} for n in range(1, 31)]
        for topic in ("route", "transport"):
            reply = inspect_plan({"days": days}, topic, "第三十天怎么回酒店？", catalog())
            self.assertIn("住处不变，自由活动", reply)
            self.assertNotIn("第 29 天", reply)

    def test_shortening_trip_keeps_valid_nights_and_discards_late_appointments(self):
        req = dict(self.base, days=30, nightHotels=["nanfeng"] * 29,
                   lunch={"day": 13, "time": "12:00", "place": "nanfeng"},
                   replan={"day": 27, "time": "10:00", "at": "nanfeng"})
        result = chat(ChatInput(request=req, message="缩短到两天"))
        self.assertEqual(result["request"]["days"], 2)
        self.assertEqual(result["request"]["nightHotels"], ["nanfeng", "nanfeng"])
        self.assertNotIn("lunch", result["request"])
        self.assertNotIn("replan", result["request"])
        self.assertEqual(len(result["plan"]["days"]), 2)

    def test_schema_accepts_last_calendar_day_and_all_thirty_nights(self):
        last = Trip(**dict(self.base, date="9999-12-02", days=30, nightHotels=["nanfeng"] * 30,
                           lunch={"day": 30, "time": "12:00", "place": "nanfeng"},
                           replan={"day": 30, "time": "13:00", "at": "nanfeng"}, transportPreference="bike"))
        self.assertEqual(last.days, 30)
        self.assertEqual(Trip(date="9999-12-31").days, 1)
        for changes in ({"date": "9999-12-03", "days": 30}, {"days": 4, "nightHotels": ["nanfeng"] * 5},
                        {"days": 10, "lunch": {"day": 11, "time": "12:00", "place": "nanfeng"}}):
            with self.assertRaises(ValidationError):
                Trip(**changes)
        for days in (0, 31):
            with self.assertRaises(ValidationError) as error:
                Trip(days=days)
            self.assertIn("1～30", validation_message(error.exception))

    @patch("providers.interpret_with_model", return_value={"action":"inspect","topic":"cost","place":None,"patch":{},"reply":""})
    def test_model_chosen_cost_tool_reads_saved_evidence(self, _):
        initial = plan(PlanInput(**self.base))
        followup = chat(ChatInput(request=self.base, priorPlan=initial, message="我们的钱都用在哪儿了？"))
        self.assertIsNone(followup["plan"])
        self.assertIn(f"全程预计 {initial['totalCost']} 元", followup["reply"])
        self.assertIn("查询行程", followup["engine"])

    def test_switch_city_asks_for_local_hotel_and_discards_old_trip(self):
        initial = plan(PlanInput(**self.base))
        old = {**self.base, "must": ["museum"], "avoid": ["salt_lake"], "lunch": {"place": "nanfeng", "time": "12:00"},
               "reports": [{"place":"museum", "date":self.base["date"], "kind":"closed"}]}
        first = chat(ChatInput(message="之前去过西安，这次改去杭州玩两天，想去西湖", request=old, priorPlan=initial))
        req = first["request"]
        self.assertEqual((req["city"], req["hotel"], req["days"], req["people"], req["budget"]), ("hangzhou", "", 2, 2, 500))
        self.assertEqual(req["must"], ["hz_westlake"])
        self.assertFalse(req["avoid"] or req["reports"] or req.get("lunch"))
        self.assertIsNone(first["plan"])
        self.assertIn("龙翔桥", first["reply"])
        followup = chat(ChatInput(message="住杭州龙翔桥附近", request=req))
        self.assertEqual(followup["plan"]["city"], "hangzhou")
        self.assertTrue(all(day["stops"][-1]["id"] == "hz_longxiang" for day in followup["plan"]["days"]))

    def test_landmark_is_not_assumed_to_be_a_hotel(self):
        reply = chat(ChatInput(message="去西安，想去大雁塔"))
        self.assertIsNone(reply["plan"])
        self.assertEqual(reply["request"]["hotel"], "")
        self.assertIn("xa_goose", reply["request"]["must"])
        self.assertIn("住在哪里", reply["reply"])

    def test_city_only_and_other_origin(self):
        result = chat(ChatInput(message="从杭州去成都旅行，住春熙路附近", request=self.base))
        self.assertEqual(result["plan"]["city"], "chengdu")
        self.assertEqual(result["request"]["hotel"], "cd_chunxi")
        result = chat(ChatInput(message="不想去杭州，还是在成都玩", request=result["request"]))
        self.assertEqual(result["request"]["city"], "chengdu")

    def test_new_city_asks_for_local_lodging_and_unknown_city_keeps_old_trip(self):
        result = chat(ChatInput(message="改去厦门", request=self.base))
        self.assertIsNone(result["plan"])
        self.assertEqual(result["request"]["city"], "geo-1790645")
        self.assertFalse(result["request"]["hotel"])
        self.assertIn("住在哪里", result["reply"])
        with patch("conversation.search_destinations", return_value=[]):
            result = chat(ChatInput(message="我想去不存在的城市", request=self.base))
        self.assertIsNone(result["plan"])
        self.assertEqual(result["request"]["city"], "yuncheng")
        self.assertIn("没有查到", result["reply"])

    @patch("conversation.local_today", return_value=date(2026, 12, 11))
    def test_dates_and_return_time(self, _):
        update = parse_local("下周二去玩两天，下午五点半前回酒店", self.base, catalog(), None)
        self.assertEqual(update["date"], "2026-12-15")
        self.assertEqual(update["end"], "17:30")
        self.assertEqual(update["days"], 2)
