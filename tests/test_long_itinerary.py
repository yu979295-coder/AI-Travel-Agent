from datetime import date, timedelta
import os
from unittest import TestCase
from unittest.mock import patch

import providers
from places import catalog
from planner import plan_trip


class LongItineraryTests(TestCase):
    def test_month_crossing_and_change_of_lodging_on_last_night(self):
        base = catalog("yuncheng")
        avoid = [p["id"] for p in base["places"] if p["id"] != "museum"]
        trip = {"city": "yuncheng", "hotel": "nanfeng", "date": "2026-12-20", "days": 30,
                "budget": 3000, "must": ["museum"], "maxWalk": 120, "nightHotels": ["nanfeng"] * 28 + ["wanda"]}
        ctx = {"avoid": avoid}
        result = plan_trip(trip, ctx)
        days = result["days"]
        self.assertEqual([d["date"] for d in days],
                         [(date(2026, 12, 20) + timedelta(days=n)).isoformat() for n in range(30)])
        self.assertEqual(sum(d["visitCount"] for d in days), 1)
        self.assertEqual(days[28]["destination"], "wanda")
        self.assertEqual((days[29]["origin"], days[29]["destination"]), ("wanda", "nanfeng"))
        free = [d for d in days if d.get("freeDay")]
        self.assertTrue(free)
        for day in free:
            self.assertIsNone(day["returnTime"])
            self.assertEqual((day["cost"], day["travelMin"]), (0, 0))
            self.assertEqual(day["origin"], day["destination"])
        self.assertEqual(sum(d["cost"] for d in days), result["totalCost"])
        updated = plan_trip({**trip, "priorPlan": result,
                             "replan": {"day": 30, "at": "wanda", "time": "09:10", "completed": []}}, ctx)
        self.assertEqual([d["cost"] for d in updated["days"][:29]], [d["cost"] for d in days[:29]])
        self.assertTrue(updated["days"][29]["returnConfirmed"])

    def test_locked_meal_on_day_thirty_is_preserved(self):
        trip = {"date": "2026-12-20", "days": 30, "hotel": "nanfeng", "budget": 600,
                "lunch": {"day": 30, "place": "nanfeng", "time": "12:00", "minutes": 45}}
        ctx = {"avoid": [p["id"] for p in catalog()["places"]]}
        days = plan_trip(trip, ctx)["days"]
        self.assertTrue(all(d.get("freeDay") for d in days[:-1]))
        self.assertFalse(days[-1].get("freeDay"))
        self.assertEqual([s["start"] for s in days[-1]["stops"] if s["kind"] == "lunch"], ["12:00"])


class CyclingDirectionsTests(TestCase):
    def test_queries_both_directions_for_an_unreachable_required_sight(self):
        city = catalog("yuncheng")
        days = [{"origin": "nanfeng", "destination": "nanfeng", "stops": [{"id": "nanfeng"}]}]
        request = {"hotel": "nanfeng", "must": ["museum"], "transportPreference": "bike"}
        data = {"route": {"paths": [{"cost": {"duration": "780"}, "distance": "2900"}]}}
        providers._cache.clear()
        with patch.dict(os.environ, {"AMAP_API_KEY": "test"}), patch.object(providers, "_amap", return_value=data) as query:
            routes, _ = providers.fetch_cycling_routes(request, city, days)
            providers.fetch_cycling_routes(request, city, days)
        self.assertIn("museum|nanfeng", routes)
        self.assertEqual(routes["nanfeng|museum"], {"distanceKm": 2.9, "minutes": 13})
        self.assertEqual(query.call_count, len(routes))
        self.assertTrue(all(call.args[0] == "/v5/direction/bicycling" for call in query.call_args_list))

    def test_crossings_and_empty_paths_do_not_validate_a_bike_leg(self):
        raw = {"route": {"paths": [{"distance": "2426", "duration": "1363", "steps": []}]}}
        self.assertEqual(providers._cycling_path(raw), {"minutes": 23, "distanceKm": 2.426})
        crossing = {"distance": "3000", "cost": {"duration": "860"}, "steps": [{"navi": {"walk_type": "30"}}]}
        self.assertIsNone(providers._cycling_path({"route": {"paths": [crossing]}}))
        self.assertIsNone(providers._cycling_path({"count": "0", "route": []}))
        with self.assertRaises(providers.Unavailable):
            providers._cycling_path({})
