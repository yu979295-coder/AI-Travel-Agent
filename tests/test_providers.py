"""Contracts for offline fixtures and optional data-service responses; no network needed."""

from datetime import date, datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import providers as pv
from places import catalog as city_catalog


NOW = datetime(2026, 12, 11, 9, 10, tzinfo=pv.LOCAL)
CATALOG = {
    "places": [{"id": "museum", "name": "博物馆", "lat": 35.01, "lon": 111.02}],
    "hotels": [{"id": "home", "name": "住处", "lat": 35, "lon": 111}],
    "transit": [{"id": "station", "name": "车站", "lat": 35.04, "lon": 111.05}],
}
REQ = {"date": "2026-12-11", "days": 2, "hotel": "home"}


class ProvidersTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        patch.object(pv, "_clock", return_value=NOW).start()
        pv._cache.clear()

    def test_no_keys_and_rain_scenario_are_reproducible(self):
        with patch.object(pv, "_json", side_effect=AssertionError("unexpected network")):
            ctx = pv.collect_context(REQ, CATALOG)
            self.assertEqual(ctx["weather"], {})
            self.assertIn("天气未知", ctx["sources"][0])
            rain = pv.collect_context({**REQ, "scenario": "rain"}, CATALOG)
            self.assertIn("演示数据", rain["sources"][0])
            self.assertGreater(rain["weather"][REQ["date"]][14]["rain"], 0.6)
            self.assertLess(rain["weather"][REQ["date"]][9]["rain"], 0.6)
            self.assertEqual(pv.fetch_selected_routes(REQ, CATALOG, [])[0], {})
            self.assertIsNone(pv.interpret_with_model("去博物馆", REQ, CATALOG))

    def test_thirty_day_forecast_queries_once_and_marks_the_rest_unknown(self):
        req = dict(REQ, days=30)
        dates = pv._date_range(req)
        self.assertEqual((len(dates), dates[-1]), (30, date(2027, 1, 9)))
        os.environ.update(QWEATHER_TOKEN="test", QWEATHER_API_HOST="example.qweatherapi.com")
        raw = {"hours": [{"forecastTime": "2026-12-11T10:00+08:00", "precipitation": {"probability": .2}}]}
        with patch.object(pv, "_json", return_value=raw) as service:
            ctx = pv.collect_context(req, CATALOG)
            self.assertEqual(set(ctx["weather"]), {REQ["date"]})
            self.assertIn("2026-12-12 至 2027-01-09", " ".join(ctx["sources"]))
            self.assertIn("hours=240", service.call_args.args[0])
            distant = pv.collect_context(dict(req, date="2027-01-10"), CATALOG)
            self.assertFalse(distant["weather"])
            service.assert_called_once()

    def test_token_forecast_uses_local_hour_and_retains_attribution(self):
        os.environ.update(QWEATHER_TOKEN="test", QWEATHER_API_HOST="example.qweatherapi.com")
        raw = {"hours": [{"forecastTime": "2026-12-11T23:00:00Z", "precipitation": {"probability": 0.7}, "uvIndex": 4}],
               "metadata": {"attributions": ["供方A"]}}
        with patch.object(pv, "_json", return_value=raw) as service:
            ctx = pv.collect_context(REQ, CATALOG)
            self.assertEqual(ctx["weather"], {"2026-12-12": [{"hour": 7, "rain": .7, "uv": 4}]})
            self.assertIn("供方A", " ".join(ctx["sources"]))
            self.assertIn("暂无逐小时覆盖", " ".join(ctx["sources"]))
            self.assertIn("部分有预报", " ".join(ctx["sources"]))
            self.assertIn("/35.00/111.00?", service.call_args.args[0])
            pv.collect_context(REQ, CATALOG)
            self.assertEqual(service.call_count, 1)

    def test_legacy_api_key_matches_city_schema_and_marks_unknown_dates(self):
        os.environ.update(QWEATHER_API_KEY="test", QWEATHER_API_HOST="example.qweatherapi.com")
        raw = {"code": "200", "hourly": [{"fxTime": "2026-12-11T10:00+08:00", "pop": "60"}]}
        with patch.object(pv, "_json", return_value=raw) as service:
            ctx = pv.collect_context(REQ, CATALOG)
            self.assertEqual(ctx["weather"][REQ["date"]][0], {"hour": 10, "rain": .6, "uv": None})
            self.assertIn("/v7/weather/", service.call_args.args[0])
            self.assertIn("location=111.00%2C35.00", service.call_args.args[0])
            self.assertIn("没有紫外线指数", " ".join(ctx["sources"]))
            future = pv.collect_context({**REQ, "date": "2027-03-01"}, CATALOG)
            self.assertEqual(future["weather"], {})
            self.assertEqual(service.call_count, 1)
        pv._cache.clear()
        with patch.object(pv, "_json", side_effect=pv.Unavailable("连接超时")):
            self.assertEqual(pv.collect_context(REQ, CATALOG)["weather"], {})

    def test_invalid_probabilities_are_unknown_and_boundary_values_preserved(self):
        data = {"hours": [
            {"forecastTime": f"2026-12-11T{hour:02d}:00+08:00",
             "precipitation": {"probability": probability}, "uvIndex": uv}
            for hour, probability, uv in [(8, 0, 0), (9, 1, 16), (10, 88, 8), (11, None, 2)]
        ]}
        weather = pv._forecast_data(data, [NOW.date()], modern=True)
        self.assertEqual(weather[REQ["date"]], [
            {"hour": 8, "rain": 0, "uv": 0}, {"hour": 9, "rain": 1, "uv": None}])

    def test_real_bulletins_respect_trip_dates(self):
        records = [{"place": "museum", "startDate": REQ["date"], "endDate": REQ["date"],
                    "source": "场馆公告", "checkedAt": "2026-12-11T08:00+08:00", "closed": True}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.json"
            path.write_text(json.dumps(records), encoding="utf-8")
            os.environ["TRIP_VENUE_EVENTS_FILE"] = str(path)
            ctx = pv.collect_context(REQ, CATALOG)
            self.assertEqual(list(ctx["venuesByDate"]), [REQ["date"]])
            rule = ctx["venuesByDate"][REQ["date"]]["museum"]
            self.assertIs(rule["closed"], True)
            self.assertIn("场馆公告", rule["closedSource"])
            self.assertIn("2026-12-11 08:00", rule["closedSource"])
            self.assertIn("场馆公告", " ".join(ctx["sources"]))

    def test_route_uses_departure_window_and_supports_transit_and_custom(self):
        os.environ["AMAP_API_KEY"] = "test"
        req = {**REQ, "customHotel": {"id": "custom", "name": "临时住处", "lat": 35, "lon": 111}}
        days = [{"date": REQ["date"], "stops": [{"id": "custom", "end": "09:20"}, {"id": "museum", "end": "10:40"}]},
                {"date": "2026-12-12", "stops": [{"id": "museum", "end": "15:20"}, {"id": "station", "end": "16:00"}]}]
        with patch.object(pv, "_drive", return_value=(120, 14000, NOW)):
            routes, sources = pv.fetch_selected_routes(req, CATALOG, days)
        self.assertEqual(routes, {"custom|museum": 2, "museum|station": 30})
        self.assertIn("临近出发的 1 段", " ".join(sources))

    def test_driving_to_a_gps_sight_in_a_curated_city(self):
        os.environ["AMAP_API_KEY"] = "test"
        sight = dict(CATALOG["places"][0], coordSystem="WGS84")
        directory = dict(CATALOG, places=[sight], cityInfo={"countryCode": "CN"})
        req = dict(REQ, extraPlaceIds=[sight["id"]])
        days = [{"date": REQ["date"], "stops": [{"id": "home", "end": "09:20"}, {"id": sight["id"]}]}]
        with patch.object(pv, "_amap", return_value={"locations": "111.027,35.014"}) as convert, \
                patch.object(pv, "_drive", return_value=(120, 1400, NOW)) as drive:
            routes, _ = pv.fetch_selected_routes(req, directory, days)
        self.assertEqual(convert.call_args.args[1]["locations"], "111.020000,35.010000")
        self.assertEqual(drive.call_args.args[1]["lon"], 111.027)
        self.assertEqual(routes["home|museum"], 2)
        self.assertEqual(sight["coordSystem"], "WGS84")

    def test_geocode_rejects_broad_other_city_and_ambiguity(self):
        os.environ["AMAP_API_KEY"] = "test"
        exact = {"adcode": "140802", "level": "兴趣点", "location": "111.0,35.0", "formatted_address": "运城市某街1号"}
        for rows in ([{**exact, "level": "市"}], [{**exact, "adcode": "110101"}], [exact, exact]):
            with patch.object(pv, "_amap", return_value={"geocodes": rows}), self.assertRaises(ValueError):
                pv.geocode_hotel("测试酒店")
        with patch.object(pv, "_amap", return_value={"geocodes": [exact]}):
            self.assertEqual(pv.geocode_hotel("测试酒店")["id"], "custom")

    def test_dynamic_road_times_respect_coordinate_system_and_direction(self):
        os.environ["AMAP_API_KEY"] = "test"
        points = [dict(p, coordSystem=crs) for p, crs in zip(
            CATALOG["hotels"] + CATALOG["places"] + CATALOG["transit"], ["WGS84", "WGS84", "GCJ02"])]
        catalog = {"cityInfo": {"dynamic": True, "countryCode": "CN"}, "places": points, "hotels": [], "transit": []}
        stops = [{"id": i, "end": "12:00"} for i in ["home", "museum", "home", "station"]]
        raw = {"code": "Ok", "sources": [{"distance": 3}, {"distance": 5}],
               "durations": [[0, 125], [240, 0]]}
        with patch.object(pv, "_json", return_value=raw) as query, patch.object(pv, "_drive") as amap:
            routes, _ = pv.fetch_selected_routes(REQ, catalog, [{"stops": stops, "date": REQ["date"]}])
        self.assertEqual(routes, {"home|museum": 3, "museum|home": 4})
        query.assert_called_once()
        amap.assert_not_called()

    def test_geocode_restricts_the_query_and_every_candidate_to_the_selected_city(self):
        os.environ["AMAP_API_KEY"] = "test"
        for city_id, district in (("xian", "610102"), ("hangzhou", "330102"), ("chengdu", "510104")):
            info = city_catalog(city_id)["cityInfo"]
            lon, lat = info["center"]
            row = {"adcode": district, "level": "兴趣点", "location": f"{lon},{lat}",
                   "formatted_address": f"{info['name']}市中心示例住处"}
            other_city = {**row, "adcode": "140802", "formatted_address": "外地同名酒店"}
            wrong_position = {**row, "location": "111.01,35.03"}
            with self.subTest(city=city_id), patch.object(pv, "_amap", return_value={"geocodes": [other_city, wrong_position, row]}) as service:
                resolved = pv.geocode_hotel("市中心示例住处", city=city_id)
                self.assertEqual(resolved["name"], row["formatted_address"])
                self.assertEqual([resolved["lon"], resolved["lat"]], [lon, lat])
                self.assertEqual(service.call_args.args[1]["city"], info["cityCode"])
            with patch.object(pv, "_amap", return_value={"geocodes": [other_city, wrong_position]}):
                with self.assertRaisesRegex(ValueError, info["name"]):
                    pv.geocode_hotel("市中心示例住处", city_id)

    def test_weather_without_lodging_coordinates_uses_destination_center(self):
        os.environ.update(QWEATHER_TOKEN="test", QWEATHER_API_HOST="example.qweatherapi.com")
        raw = {"hours": [{"forecastTime": "2026-12-11T10:00:00+08:00", "precipitation": {"probability": 0.2}}]}
        req = {**REQ, "days": 1, "hotel": ""}
        for city_id in ("hangzhou", "xian", "chengdu"):
            catalog = city_catalog(city_id)
            lon, lat = catalog["cityInfo"]["center"]
            with self.subTest(city=city_id), patch.object(pv, "_json", return_value=raw) as service:
                result = pv.collect_context(req, catalog)
                self.assertIn(f"/{lat:.2f}/{lon:.2f}?", service.call_args.args[0])
                self.assertIn(catalog["city"], result["sources"][0])
                self.assertIn("城市中心", result["sources"][0])

    def test_model_receives_selected_destination_and_rejects_foreign_place_ids(self):
        os.environ.update(OPENAI_API_KEY="test", OPENAI_MODEL="test")
        catalog = city_catalog("chengdu")
        response = {"choices": [{"message": {"content": '{"patch":{"must":["xa_history"]}}'}}]}
        with patch.object(pv, "_json", return_value=response) as service:
            result = pv.interpret_with_model("想去成都博物馆", {"city": "chengdu"}, catalog)
        self.assertEqual(result["patch"], {})
        system, prompt = service.call_args.args[2]["messages"]
        self.assertIn("成都", system["content"])
        self.assertNotIn("运城", system["content"])
        context = json.loads(prompt["content"])
        self.assertEqual(context["destination"], "成都")
        self.assertEqual({p["id"] for p in context["directory"]["places"]}, {p["id"] for p in catalog["places"]})

    def test_model_returns_validated_changes_only(self):
        os.environ.update(OPENAI_API_KEY="test", OPENAI_MODEL="compatible", OPENAI_BASE_URL="https://model.example/v1")
        candidate = {"patch": {"hotel": "home", "arrival": "station", "days": 3, "people": 200, "must": ["not-found"],
                               "replan": {"at": "museum", "time": "13:10", "day": 1, "completed": ["museum"]},
                               "customHotel": {"lat": 99}}, "reply": "好的"}
        data = {"choices": [{"message": {"content": json.dumps(candidate)}}]}
        with patch.object(pv, "_json", return_value=data):
            answer = pv.interpret_with_model("从车站出发，改三天", REQ, CATALOG)
        self.assertEqual(set(answer["patch"]), {"arrival", "days", "replan"})
        self.assertEqual(answer["selection"], "json")
        self.assertEqual(answer["reply"], "")

    def test_native_chat_tools_dispatch_validated_actions(self):
        os.environ.update(OPENAI_API_KEY="test", OPENAI_MODEL="compatible")
        for name, args, expected in [
            ("update_trip", {"patch": {"days": 3, "must": ["museum"]}}, {"action": "update", "patch": {"days": 3, "must": ["museum"]}}),
            ("inspect_itinerary", {"topic": "queue", "place": "museum"}, {"action": "inspect", "topic": "queue", "place": "museum"}),
            ("ask_traveler", {"question": pv._QUESTIONS[0]}, {"action": "clarify", "reply": pv._QUESTIONS[0]}),
        ]:
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
            with patch.object(pv, "_json", return_value={"choices": [{"message": message}]}) as service:
                result = pv.interpret_with_model("调整或查看行程", REQ, CATALOG)
            for key, value in expected.items():
                self.assertEqual(result[key], value)
            self.assertEqual(result["selection"], "tool")
            payload = service.call_args.args[2]
            self.assertEqual({t["function"]["name"] for t in payload["tools"]},
                             {"update_trip", "inspect_itinerary", "ask_traveler"})
            self.assertEqual(payload["tool_choice"], "auto")

    def test_model_schema_and_filter_agree_on_late_days_and_bikes(self):
        catalog = {key: CATALOG[key] for key in ("hotels", "places", "transit")}
        fields = pv._tool_schema(catalog)[0]["function"]["parameters"]["properties"]["patch"]["properties"]
        self.assertEqual(fields["days"]["maximum"], 30)
        self.assertEqual(fields["nightHotels"]["maxItems"], 30)
        self.assertIn("bike", fields["transportPreference"]["enum"])
        for key in ("lunch", "replan"):
            self.assertEqual(fields[key]["anyOf"][0]["properties"]["day"]["maximum"], 30)
        patch = {"days": 30, "nightHotels": ["home"] * 30, "transportPreference": "bike",
                 "replan": {"day": 30, "time": "10:00", "at": "home", "completed": []},
                 "lunch": {"day": 28, "time": "12:00", "place": "museum", "minutes": 55}}
        self.assertEqual(pv._model_patch(patch, REQ, CATALOG), patch)
        self.assertEqual(pv._model_patch({"days": 31, "lunch": dict(patch["lunch"], day=31),
                                          "nightHotels": ["home"] * 31}, REQ, CATALOG), {})

    def test_model_cannot_supply_unknown_tool_or_place_or_factual_reply(self):
        os.environ.update(OPENAI_API_KEY="test", OPENAI_MODEL="compatible")
        for name, args in [("erase_itinerary", {}), ("inspect_itinerary", {"topic": "cost", "place": "not-in-catalog"})]:
            message = {"content": '{"patch": {"budget": 999999}}', "tool_calls": [
                {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
            with patch.object(pv, "_json", return_value={"choices": [{"message": message}]}):
                self.assertIsNone(pv.interpret_with_model("多少钱", REQ, CATALOG))
        question = {"action": "clarify", "question": "今天闭馆了，知道吗？", "reply": "未经验证的事实"}
        obj = pv._parse_action({"content": json.dumps(question, ensure_ascii=False)}, REQ, CATALOG)
        self.assertEqual(obj["reply"], pv._QUESTIONS[-1])

    def test_tool_compatibility_retry_only_for_unsupported_request(self):
        os.environ.update(OPENAI_API_KEY="test", OPENAI_MODEL="compatible")
        args = {"action": "inspect", "topic": "packing", "reply": "未经验证"}
        text_reply = {"choices": [{"message": {"content": json.dumps(args)}}]}
        with patch.object(pv, "_json", side_effect=[pv.Unavailable("服务返回 HTTP 400"), text_reply]) as service:
            result = pv.interpret_with_model("要带什么", REQ, CATALOG)
        self.assertEqual(result, {"action": "inspect", "patch": {}, "reply": "", "topic": "packing", "selection": "json"})
        self.assertIn("tools", service.call_args_list[0].args[2])
        self.assertNotIn("tools", service.call_args_list[1].args[2])
        with patch.object(pv, "_json", side_effect=pv.Unavailable("服务返回 HTTP 401")) as service:
            self.assertIsNone(pv.interpret_with_model("要带什么", REQ, CATALOG))
            self.assertEqual(service.call_count, 1)


if __name__ == "__main__":
    unittest.main()
