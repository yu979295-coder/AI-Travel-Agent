import unittest
from concurrent.futures import ThreadPoolExecutor

from planner import PLACES_BY_ID, catalog, minutes, plan_trip


def trip(**kw):
    return {"date": "2026-12-12", "hotel": "nanfeng", "budget": 700,
            "people": 2, "start": "09:00", "end": "19:00", **kw}


def visits(day):
    return [s for s in day["stops"] if s["kind"] == "visit"]


def city_trip(city, **changes):
    directory = catalog(city)
    return trip(city=city, hotel=directory["hotels"][0]["id"], **changes)


class DestinationTests(unittest.TestCase):
    def test_city_scoped_routes_and_concurrent_requests(self):
        city_ids = ["hangzhou", "xian", "yuncheng", "chengdu"] * 2

        def build(city):
            return plan_trip(city_trip(city, days=2, budget=1800))

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(build, city_ids))
        for city, result in zip(city_ids, results):
            with self.subTest(city=city):
                directory = catalog(city)
                allowed = {p["id"] for p in directory["places"]}
                hotel = directory["hotels"][0]["id"]
                self.assertEqual((result["city"], result["cityName"]), (city, directory["cityInfo"]["name"]))
                seen = []
                for day in result["days"]:
                    self.assertEqual((day["origin"], day["destination"]), (hotel, hotel))
                    planned = visits(day)
                    self.assertGreaterEqual(len(planned), 2)
                    self.assertTrue(all(s["id"] in allowed for s in planned))
                    seen.extend(s["id"] for s in planned)
                self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(results[:4], results[4:])

    def test_city_specific_demo_events_and_wrong_place(self):
        directory = catalog("xian")
        points = {p["id"]: p for p in directory["places"]}
        closure = directory["cityInfo"]["closureId"]
        closed = plan_trip(city_trip("xian", must=[closure], scenario="closure"))
        self.assertNotIn(closure, {s["id"] for s in visits(closed["days"][0])})
        self.assertTrue(any(points[closure]["name"] in note for note in closed["warnings"]))
        crowds = plan_trip(city_trip("xian", scenario="crowded"))
        for key in directory["cityInfo"]["crowdedIds"]:
            self.assertTrue(any(points[key]["name"] in note and "55" in note for note in crowds["warnings"]))
        with self.assertRaises(ValueError):
            plan_trip(city_trip("xian", must=["museum"]))

    def test_custom_anchor_and_priors_respect_city(self):
        hangzhou = catalog("hangzhou")
        lon, lat = hangzhou["cityInfo"]["center"]
        hotel = {"id": "custom", "name": "自选住处", "lat": lat, "lon": lon}
        local = plan_trip(trip(city="hangzhou", hotel="custom", customHotel=hotel))
        self.assertEqual(local["days"][0]["stops"][-1]["name"], "自选住处")
        with self.assertRaises(ValueError):
            plan_trip(trip(city="chengdu", hotel="custom", customHotel=hotel))
        legacy = plan_trip(trip())
        legacy.pop("city")
        legacy.pop("cityName")
        same_city = plan_trip(trip(priorPlan=legacy, replan={"day": 1, "time": "09:00", "at": "nanfeng"}))
        self.assertEqual(same_city["city"], "yuncheng")
        for prior in [legacy, local]:
            with self.subTest(prior=prior.get("city", "legacy")):
                req = city_trip("chengdu")
                with self.assertRaisesRegex(ValueError, "目的地"):
                    plan_trip({**req, "priorPlan": prior, "replan": {"day": 1, "time": "09:00", "at": req["hotel"]}})


class PlannerTests(unittest.TestCase):
    def test_round_trip_invariants(self):
        bus = {"mode": "transit", "minutes": 30, "farePerPerson": 2, "walkMin": 4, "maxWalkMin": 2}
        result = plan_trip(trip(days=3, budget=1200, must=["museum"], maxWalk=20),
                           {"transitRoutes": {"nanfeng|liuyuan": bus, "liuyuan|nanfeng": bus}})
        self.assertEqual(result["status"], "ok")
        seen = []
        for day in result["days"]:
            rows = day["stops"]
            self.assertEqual((rows[0]["id"],rows[-1]["id"]), ("nanfeng","nanfeng"))
            self.assertLessEqual(rows[-1]["end"], "19:00")
            self.assertGreaterEqual(day["bufferMin"], 10)
            for prev, cur in zip(rows,rows[1:]):
                self.assertLessEqual(minutes(prev["end"]) + cur["travelMin"], minutes(cur["start"]))
            for s in visits(day):
                self.assertLessEqual(s["walkMin"],20)
                self.assertLessEqual(s["start"], PLACES_BY_ID[s["id"]]["lastEntry"])
                self.assertLessEqual(s["end"], PLACES_BY_ID[s["id"]]["closing"])
                seen.append(s["id"])
            self.assertEqual(sum(day["costBreakdown"].values()),day["cost"])
        self.assertEqual(len(seen),len(set(seen)))
        self.assertIn("museum",seen)
        self.assertLessEqual(result["totalCost"], 1200)

    def test_fixed_meal_and_stations(self):
        q=trip(days=2, arrival="yunchengbei",departure="yunchengezhan",
               nightHotels=["wanda"],lunch={"time":"12:00","place":"nanfeng","minutes":50})
        bus = {"mode": "transit", "minutes": 30, "farePerPerson": 3, "walkMin": 6}
        result=plan_trip(q, {"transitRoutes": {"yunchengbei|nanfeng": bus}})
        first,second=result["days"]
        self.assertEqual(first["stops"][0]["id"],"yunchengbei")
        self.assertEqual(first["stops"][-1]["id"],"wanda")
        self.assertEqual(second["stops"][0]["id"],"wanda")
        self.assertEqual(second["stops"][-1]["id"],"yunchengezhan")
        for day in result["days"]:
            meal=next(s for s in day["stops"] if s["kind"]=="lunch")
            self.assertEqual((meal["id"],meal["start"],meal["end"]),("nanfeng","12:00","12:50"))
            self.assertEqual(meal["mealCost"],60)

    def test_weather_applied_before_first_plan(self):
        q = trip(start="13:10",must=["salt_lake"])
        wet = {"weather":{q["date"]:[{"hour":h,"rain":.95,"uv":2} for h in range(13,21)]}}
        result=plan_trip(q,wet)
        self.assertEqual(result["status"],"partial")
        self.assertTrue(all(s["indoor"] for s in visits(result["days"][0])))
        self.assertIn("折叠伞","".join(result["tips"]))
        self.assertIn("运城盐湖","".join(result["warnings"]))
        self.assertIn("缺少", "".join(plan_trip(q, {})["tips"]))

    def test_venues_date_scoping_and_queue(self):
        q=trip(days=2,must=["museum"],budget=1200)
        ctx={"venuesByDate":{q["date"]:{"museum":{"closed":True}},
                             "2026-12-13":{"museum":{"queue":48}}}}
        result=plan_trip(q,ctx)
        self.assertNotIn("museum",[s["id"] for s in visits(result["days"][0])])
        s=next(s for s in visits(result["days"][1]) if s["id"]=="museum")
        self.assertEqual(s["queueMin"],48)
        full=plan_trip(trip(must=["museum"]),{"venues":{"museum":{"full":True}}})
        self.assertEqual(full["status"],"partial")
        self.assertIn("预约已满","".join(full["warnings"]))

    def test_fares_are_for_whole_party(self):
        q=trip(start="15:00",end="15:50", arrival="wanda",maxWalk=1,transportPreference="taxi")
        solo=plan_trip({**q,"people":1})["totalCost"]
        four=plan_trip({**q,"people":4})["totalCost"]
        six=plan_trip({**q,"people":6})["totalCost"]
        self.assertGreater(solo,0)
        self.assertEqual(solo,four)
        self.assertEqual(six,2*solo)

    def test_hard_limit_is_reported(self):
        tiny=plan_trip(trip(budget=1))
        self.assertEqual(tiny["status"],"infeasible")
        self.assertFalse(visits(tiny["days"][0]))
        locked=plan_trip(trip(lunch={"time":"08:00","place":"nanfeng","minutes":30}))
        self.assertEqual(locked["status"],"infeasible")
        self.assertIn("固定午餐","".join(locked["warnings"]))

    def test_midday_replan_preserves_completed_and_spending(self):
        q=trip(days=2,budget=1000)
        old=plan_trip(q)
        mid=old["days"][1]
        meal=next(s for s in mid["stops"] if s["kind"]=="lunch")
        done=[s["id"] for s in visits(mid) if s["end"] <= meal["end"]]
        new=plan_trip({**q,"priorPlan":old,"scenario":"rain",
                       "replan":{"day":2,"time":meal["end"],"at":meal["id"],"completed":done}})
        self.assertEqual(old["days"][0]["cost"],new["days"][0]["cost"])
        self.assertEqual([s["id"] for s in old["days"][0]["stops"]],
                         [s["id"] for s in new["days"][0]["stops"]])
        old_spend=sum(s["cost"] for s in mid["stops"] if s["end"]<=meal["end"])
        new_spend=sum(s["cost"] for s in new["days"][1]["stops"] if s.get("completed"))
        self.assertEqual(old_spend,new_spend)
        self.assertEqual(sum(d["cost"] for d in new["days"]), new["totalCost"])
        ids=[s["id"] for d in new["days"] for s in visits(d)]
        self.assertEqual(len(ids),len(set(ids)))

    def test_custom_hotel_is_request_scoped(self):
        q=trip(hotel="custom",customHotel={"id":"custom","name":"我的住处","lat":35.02,"lon":111.02})
        p=plan_trip(q)
        self.assertEqual(p["days"][0]["stops"][-1]["name"],"我的住处")
        self.assertNotIn("custom",[v["id"] for v in catalog()["hotels"]])
        with self.assertRaises(ValueError):
            plan_trip(trip(hotel="custom"))

    def test_shorter_route_from_provider_is_used_at_revalidation(self):
        q=trip(start="14:00",end="15:00",arrival="wanda",maxWalk=1,transportPreference="taxi")
        p=plan_trip(q,{"routes":{"wanda|nanfeng":24}})
        final=p["days"][0]["stops"][-1]
        self.assertEqual(final["travelMin"],29)
        self.assertEqual(final["end"],"14:29")

    def test_must_can_use_more_than_daily_share_before_closure(self):
        q=trip(days=2,people=1,budget=255,must=["guandi"],transportPreference="taxi")
        ctx={"venuesByDate":{"2026-12-13":{"guandi":{"closed":True}}}}
        result=plan_trip(q,ctx)
        self.assertIn("guandi",[s["id"] for s in visits(result["days"][0])])
        self.assertLessEqual(result["totalCost"],255)

    def test_queue_limit_honors_lunch_deadline(self):
        q=trip(must=["museum"],lunch={"time":"11:00","place":"museum","minutes":60})
        result=plan_trip(q)
        morning=[s for s in visits(result["days"][0]) if s["start"]<"11:00"]
        for s in morning:
            self.assertGreaterEqual(s["maxQueueMin"],s["queueMin"])
            self.assertLessEqual(minutes(s["start"])-s["queueMin"]+s["maxQueueMin"]
                                 +minutes(s["end"])-minutes(s["start"]),minutes("11:00"))

    def test_malformed_prior_is_reported(self):
        q=trip()
        old=plan_trip(q)
        del old["days"][0]["stops"][0]["fare"]
        with self.assertRaisesRegex(ValueError,"费用"):
            plan_trip({**q,"priorPlan":old,"replan":{"day":1,"time":"15:00","at":"nanfeng"}})

    def test_avoid_blocks_every_day_including_conflicting_must(self):
        req = trip(days=3, budget=1200, must=["museum"])
        result = plan_trip(req, {"avoid": {"museum", "nanguan"}})
        visited = {s["id"] for day in result["days"] for s in visits(day)}
        self.assertFalse(visited.intersection({"museum", "nanguan"}))
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any("运城博物馆" in w and "按用户要求跳过" in w for w in result["warnings"]))

    def test_feedback_override_keeps_date_and_field_source(self):
        req = trip(days=3, budget=1600, must=["museum"], scenario="crowded")
        ctx = {"venuesByDate": {
            "2026-12-12":{"museum":{"closed":True,"closedSource":"场馆公告"}},
            "2026-12-13":{"museum":{"queue":25,"source":"游客反馈"}},
        }}
        result = plan_trip(req, ctx)
        first, second, third = result["days"]
        self.assertTrue(any("场馆公告" in w for w in first["warnings"]))
        museum = next(s for s in visits(second) if s["id"]=="museum")
        self.assertEqual((museum["queueMin"], museum["queueBasis"]), (25, "游客反馈"))
        self.assertFalse(any("运城博物馆" in w and "55 分钟" in w for w in second["warnings"]))
        self.assertFalse(any("游客反馈" in w or "场馆公告" in w for w in third["warnings"]))


if __name__ == "__main__":
    unittest.main()
