import unittest

from planner import catalog, minutes, plan_trip, queue_limits


def short_trip(**changes):
    return {"date": "2026-12-12", "hotel": "nanfeng", "arrival": "wanda",
            "start": "15:00", "end": "15:45", "people": 3, "budget": 250,
            "maxWalk": 1, **changes}


class TransportPlannerTests(unittest.TestCase):
    def test_walk_taxi_and_rain_change_actual_return_time_and_cost(self):
        hotel = next(p for p in catalog()["hotels"] if p["id"] == "nanfeng")
        req = short_trip(hotel="custom", arrival=hotel["id"], maxWalk=30, end="15:29",
                         customHotel={"id": "custom", "name": "住处", "lat": hotel["lat"]+.006, "lon": hotel["lon"]})
        dry = plan_trip(req)["days"][0]
        leg = dry["stops"][-1]["transport"]
        self.assertEqual((leg["mode"], leg["fare"]), ("walk", 0))
        self.assertEqual((dry["walkMin"], dry["maxWalk"]), (leg["minutes"], leg["minutes"]))
        for change, mode in (({"transportPreference": "taxi"}, "taxi"), ({"maxWalk": 3}, "bike"), ({"scenario": "rain"}, "walk")):
            with self.subTest(change=change):
                day = plan_trip({**req, **change})["days"][0]
                row = day["stops"][-1]
                self.assertEqual(row["transport"]["mode"], mode)
                self.assertEqual(row["travelMin"], row["transport"]["minutes"])
                self.assertEqual(day["costBreakdown"]["transport"], row["transport"]["fare"])
                self.assertEqual(row["fare"] > 0, mode != "walk")

    def test_verified_metro_and_unavailable_timetable(self):
        confirmed = {"mode": "transit", "label": "地铁", "minutes": 19, "farePerPerson": 2,
                     "walkMin": 2, "maxWalkMin": 1, "detail": "A站上车，B站下车",
                     "serviceDate": "2026-12-12", "departureMinute": 900}
        req = short_trip(transportPreference="transit")
        def day(route):
            return plan_trip(req, {"transitRoutes": {"wanda|nanfeng": route}})["days"][0]
        result = day(confirmed)
        row = result["stops"][-1]
        self.assertEqual((row["transport"]["mode"], row["travelMin"], row["fare"]), ("transit", 19, 6))
        self.assertEqual((result["returnTime"], result["walkMin"], result["maxWalk"]), ("15:19", 2, 1))
        self.assertEqual(row["transport"]["detail"], confirmed["detail"])
        for change in ({"serviceDate": "2026-12-13"}, {"departureMinute": 500}, {"maxWalkMin": 2}):
            unavailable = day({**confirmed, **change})
            self.assertFalse(unavailable["returnConfirmed"])
            self.assertEqual(unavailable["stops"][-1]["id"], "wanda")
        unknown = day({**confirmed, "farePerPerson": None})["stops"][-1]["transport"]
        self.assertTrue(unknown["fareEstimated"])
        self.assertGreater(unknown["fare"], 0)
        self.assertIn("待核实", unknown["basis"])

    def test_riding_time_budget_and_walk_limits_for_the_whole_party(self):
        req = short_trip(transportPreference="bike", maxWalk=2, end="15:50")
        bus = {"mode": "transit", "label": "公交", "minutes": 18, "farePerPerson": 2}
        bike = {"minutes": 20, "distanceKm": 4.3}
        ctx = {"transitRoutes": {"wanda|nanfeng": bus}, "bikeRoutes": {"wanda|nanfeng": bike}}
        day = plan_trip(req, ctx)["days"][0]
        leg = day["stops"][-1]["transport"]
        self.assertEqual((leg["mode"], day["returnTime"], day["walkMin"], day["maxWalk"]), ("bike", "15:26", 4, 2))
        self.assertEqual((leg["fare"], day["costBreakdown"]["transport"]), (9, 9))
        self.assertTrue(leg["fareEstimated"])
        self.assertIn("高德", leg["basis"])
        self.assertIn("车辆供应", leg["detail"])
        for change in ({"transportPreference": "auto"}, {"budget": 6}, {"maxWalk": 1}):
            day = plan_trip({**req, **change}, ctx)["days"][0]
            self.assertEqual(day["stops"][-1]["transport"]["mode"], "transit")
        estimated = plan_trip(req)["days"][0]["stops"][-1]["transport"]
        self.assertEqual(estimated["mode"], "bike")
        self.assertIn("路线待核实", estimated["basis"])

    def test_no_bike_for_rain_during_ride_long_distance_or_rejected_route(self):
        req = short_trip(transportPreference="bike", maxWalk=2, start="15:35", end="16:45")
        bike = {"minutes": 34, "distanceKm": 5.2}
        rain = {req["date"]: [{"hour": 15, "rain": .1}, {"hour": 16, "rain": .9}]}
        cases = [
            (req, {"weather": rain, "bikeRoutes": {"wanda|nanfeng": bike}}),
            (req, {"bikeRoutes": {"wanda|nanfeng": None}}),
            (req, {"bikeRoutes": {"wanda|nanfeng": {**bike, "distanceKm": 16}}}),
            ({**req, "arrival": "guandi"}, {}),
        ]
        for request, ctx in cases:
            with self.subTest(request=request, ctx=ctx):
                plan = plan_trip(request, ctx)
                self.assertFalse(plan["days"][0]["returnConfirmed"])
                self.assertIn("返程待安排", "".join(plan["warnings"]))

    def test_ferry_waits_for_first_service_and_preserves_last_reachable_location(self):
        req = short_trip(end="16:00", transportPreference="taxi")
        ferry = {"mode": "ferry", "requiresFerry": True, "label": "步行＋轮渡＋打车", "minutes": 20,
                 "farePerPerson": 4, "taxiFare": 9, "walkMin": 1,
                 "earliestDeparture": "15:15", "latestDeparture": "15:50", "sourceUrl": "https://example.com/ferry"}
        ctx = {"localTransitRoutes": {"wanda|nanfeng": ferry},
               "transitRoutes": {"wanda|nanfeng": {**ferry, "requiresFerry": False, "minutes": 1}}}
        day = plan_trip(req, ctx)["days"][0]
        row = day["stops"][-1]
        self.assertEqual((day["returnTime"], row["fare"], row["transport"]["mode"]), ("15:35", 21, "ferry"))
        self.assertEqual(row["transport"]["sourceUrl"], ferry["sourceUrl"])
        self.assertIn("15:15", row["transport"]["detail"])
        for failed in ({**req, "start": "15:51", "end": "16:20", "days": 2}, req):
            invalid = {**ferry, "walkMin": 2} if failed == req else ferry
            plan = plan_trip(failed, {"localTransitRoutes": {"wanda|nanfeng": invalid}})
            day = plan["days"][0]
            self.assertEqual((plan["status"], day["returnConfirmed"], day["returnTime"]), ("infeasible", False, None))
            self.assertEqual(day["stops"][-1]["id"], "wanda")
            self.assertEqual(len(plan["days"]), 1)

    def test_pedestrian_only_transfer_cannot_be_substituted_with_driving(self):
        for mode in ("auto", "bike", "taxi"):
            req = short_trip(maxWalk=2, transportPreference=mode)
            ctx = {"pedestrianPairs": {"wanda|nanfeng"}, "bikeRoutes": {"wanda|nanfeng": {"minutes": 15, "distanceKm": 3}}}
            result = plan_trip(req, ctx)
            self.assertEqual(result["status"], "infeasible")
            self.assertIsNone(result["days"][0]["returnTime"])

    def test_provider_ferry_after_last_sailing_is_not_replaced_by_estimated_cycling(self):
        route = {"mode": "mixed", "containsFerry": True, "minutes": 20, "latestDeparture": "14:59"}
        req = short_trip(maxWalk=2, transportPreference="bike")
        result = plan_trip(req, {"transitRoutes": {"wanda|nanfeng": route}})
        self.assertFalse(result["days"][0]["returnConfirmed"])

    def test_queue_limit_leaves_time_to_catch_ferry_or_queried_transit(self):
        req = short_trip(arrival="", start="13:10", end="19:00", maxWalk=30, must=["museum"],
                         transportPreference="transit")
        avoid = {p["id"] for p in catalog()["places"]} - {"museum"}
        for source, expected in [({"mode": "ferry", "requiresFerry": True, "latestDeparture": "15:25"}, 925),
                                 ({"mode": "transit", "departureMinute": 897}, 927)]:
            with self.subTest(source=source):
                route = {**source, "minutes": 20, "farePerPerson": 2}
                day = plan_trip(req, {"avoid": avoid, "transitRoutes": {"museum|nanfeng": route}})["days"][0]
                home = day["stops"][-1]
                visit = day["stops"][-2]
                self.assertEqual(home["transport"]["latestDepartureMin"], expected)
                self.assertEqual(visit["id"], "museum")
                duration = minutes(visit["end"]) - minutes(visit["start"])
                limit = expected - minutes(visit["arrive"]) - duration
                self.assertEqual(visit["maxQueueMin"], limit)
                home["restBefore"] = 10
                queue_limits(day["stops"], minutes(req["end"]), None)
                self.assertEqual(visit["maxQueueMin"], limit - 10)

    def test_all_transfers_reconcile_with_full_plan_and_replan(self):
        req = short_trip(arrival="", start="09:00", end="19:00", maxWalk=30, budget=1000, must=["museum"])
        plan = plan_trip(req)
        day = plan["days"][0]
        self.assertTrue(day["returnConfirmed"])
        for prev, row in zip(day["stops"], day["stops"][1:]):
            leg = row["transport"]
            self.assertEqual((leg["fromId"], leg["minutes"], leg["fare"]), (prev["id"], row["travelMin"], row["fare"]))
        done = next(s for s in day["stops"] if s["kind"] == "visit")
        replanned = plan_trip({**req, "transportPreference": "taxi", "priorPlan": plan,
                              "replan": {"day": 1, "at": done["id"], "time": done["end"], "completed": [done["id"]]}})
        retained = next(s for s in replanned["days"][0]["stops"] if s["kind"] == "visit" and s.get("completed"))
        self.assertEqual(retained["transport"], done["transport"])


if __name__ == "__main__":
    unittest.main()
