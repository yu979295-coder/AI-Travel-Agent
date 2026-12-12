import os
import unittest
from unittest.mock import patch

import providers


def bus_segment(kind="地铁线路", name="地铁一号线(西站--东站)"):
    return {"bus": {"buslines": [{"type": kind, "name": name,
            "departure_stop": {"name": "西站"}, "arrival_stop": {"name": "东站"}}]}}


def response(segments, **fields):
    option = {"duration": "1800", "cost": "4.5", "walking_distance": "350",
              "segments": segments, **fields}
    return {"route": {"transits": [option]}}


class TransitTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"AMAP_API_KEY": "unit-test"}).start()
        providers._cache.clear()
        points = [{"id": "origin", "lon": 118.1, "lat": 24.5, "coordSystem": "WGS84"},
                  {"id": "dest", "lon": 118.12, "lat": 24.51, "coordSystem": "GCJ02"}]
        self.catalog = {"cityInfo": {"name": "厦门市", "countryCode": "CN", "dynamic": True},
                        "places": points, "hotels": [], "transit": []}
        self.days = [{"date": "2026-12-12", "stops": [{"id": "origin", "end": "10:30"}, {"id": "dest"}]}]

    def test_converts_only_wgs84_and_reports_mixed_route(self):
        foot = {"walking": {"duration": "300", "distance": "350"}}
        ferry = bus_segment("轮渡", "港口线")
        def amap(path, params, _):
            if path.endswith("/convert"):
                self.assertEqual(params, {"locations": "118.100000,24.500000", "coordsys": "gps"})
                return {"locations": "118.106,24.498"}
            self.assertEqual(path, "/v3/direction/transit/integrated")
            self.assertEqual((params["origin"], params["destination"], params["city"]),
                             ("118.106000,24.498000", "118.120000,24.510000", "厦门市"))
            self.assertEqual((params["date"], params["time"]), ("2026-12-12", "10:30"))
            return response([foot, bus_segment(), ferry])
        with patch.object(providers, "_amap", side_effect=amap) as query:
            routes, notes = providers.fetch_transit_routes({}, self.catalog, self.days)
            providers.fetch_transit_routes({}, self.catalog, self.days)
        leg = routes["origin|dest"]
        self.assertEqual(query.call_count, 2)
        self.assertIn("1 段", notes[0])
        self.assertEqual((leg["label"], leg["mode"], leg["minutes"], leg["farePerPerson"]),
                         ("地铁＋轮渡", "mixed", 30, 4.5))
        self.assertEqual((leg["walkMin"], leg["maxWalkMin"], leg["departureMinute"]), (5, 5, 630))
        self.assertTrue(leg["containsFerry"])
        self.assertIn("西站上船", leg["detail"])
        self.assertIn("地铁一号线", leg["detail"])

    def test_placeholder_railway_and_final_walking_only_segment(self):
        rail = {"id": [], "name": [], "via_stops": [], "alters": []}
        last_walk = {"duration": "136", "distance": "133"}
        segments = [{**bus_segment(), "railway": rail, "taxi": []},
                    {"walking": last_walk, "bus": {"buslines": []}, "railway": rail}]
        option = response(segments, walking_distance="133")["route"]["transits"][0]
        result = providers._transit_option(option)
        self.assertEqual((result["label"], result["walkMin"]), ("地铁", 3))

    def test_rejected_options_missing_credentials_and_foreign_city(self):
        self.catalog["places"][0]["coordSystem"] = "GCJ02"
        for payload in [
            response([{"walking": {"distance": 200}}]),
            response([bus_segment()], emergency={"linetype": "1", "eventTagDesc": "停运"}),
            response([bus_segment()], walking_distance=5000),
            response([bus_segment(), {"railway": {"trip": "K1"}}]),
            response([{"bus": {"buslines": [{"name": "待确认"}]}}]),
            response([{"walking": {"distance": 560, "duration": 480}},
                      {"walking": {"distance": 560, "duration": 480}}, bus_segment()], walking_distance=1120),
        ]:
            providers._cache.clear()
            with self.subTest(raw=payload), patch.object(providers, "_amap", return_value=payload):
                self.assertEqual(providers.fetch_transit_routes({"maxWalk": 15}, self.catalog, self.days)[0], {})
        with patch.object(providers, "_amap") as query:
            self.catalog["cityInfo"]["countryCode"] = "FR"
            self.assertEqual(providers.fetch_transit_routes({}, self.catalog, self.days)[0], {})
            self.catalog["cityInfo"]["countryCode"] = "CN"
            os.environ["AMAP_API_KEY"] = ""
            self.assertEqual(providers.fetch_transit_routes({}, self.catalog, self.days)[0], {})
            query.assert_not_called()

    def test_repeated_route_changes_time_filter_and_missing_fare(self):
        self.catalog["places"][0]["coordSystem"] = "GCJ02"
        self.days.append({"date": "2026-12-13", "stops": [{"id": "origin", "end": "09:15"}, {"id": "dest"}]})
        with patch.object(providers, "_amap", return_value=response([bus_segment()], cost=[])) as amap:
            routes, _ = providers.fetch_transit_routes({}, self.catalog, self.days)
            self.assertNotIn("date", amap.call_args.args[1])
            self.assertNotIn("time", amap.call_args.args[1])
        leg = routes["origin|dest"]
        self.assertIsNone(leg["farePerPerson"])
        self.assertIsNone(leg["departureMinute"])
        self.assertEqual(leg["maxWalkMin"], 5)

    def test_daily_return_has_priority_and_quota_stops_after_key_rejection(self):
        self.catalog["places"][0]["coordSystem"] = "GCJ02"
        self.days[0]["stops"] = [{"id": "origin", "end": "10:30"}, {"id": "dest", "end": "16:10"},
                                 {"id": "origin", "isReturn": True}]
        with patch.object(providers, "_amap", side_effect=providers.Unavailable("拒绝（10003）")) as query:
            routes, notes = providers.fetch_transit_routes({}, self.catalog, self.days)
            query.assert_called_once()
        self.assertEqual(routes, {})
        self.assertIn("10003", notes[0])
        self.assertEqual(query.call_args.args[1]["origin"], "118.120000,24.510000")
