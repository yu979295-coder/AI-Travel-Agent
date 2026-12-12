import unittest
from unittest.mock import patch

from ferry_access import ferry_access
from places import catalog
from planner import plan_trip
from schemas import Trip


def xiamen_directory():
    template = catalog()
    organ = {**template["places"][0], "id": "organ", "name": "风琴博物馆", "lon": 118.06331, "lat": 24.45013}
    island = {**template["places"][1], "id": "island", "name": "鼓浪屿", "lon": 118.063, "lat": 24.4495}
    city_id = "geo-1790645"
    return {**template, "cityId": city_id, "city": "厦门", "places": [organ, island], "transit": [],
            "hotels": [{"id": "mainland", "name": "市区住处", "lon": 118.11, "lat": 24.48},
                       {"id": "dock", "name": "码头附近住处", "lon": 118.071, "lat": 24.483}],
            "cityInfo": {**template["cityInfo"], "id": city_id, "name": "厦门", "closureId": "organ",
                         "crowdedIds": ["island"], "bounds": [118.0, 24.3, 118.3, 24.6]}}


class FerryAccessTest(unittest.TestCase):
    def test_xiamen_round_trip_and_late_departure(self):
        city = xiamen_directory()
        hotel = city["hotels"][0]["id"]
        organ = next(p["id"] for p in city["places"] if "风琴博物馆" in p["name"])
        island = next(p["id"] for p in city["places"] if p["name"] == "鼓浪屿")
        req = Trip(city=city["cityId"], hotel=hotel, must=[organ], date="2026-12-12",
                   maxWalk=45, transportPreference="taxi", budget=800).as_request()
        connections = ferry_access(req, city)
        self.assertIn(organ + "|" + island, connections["pedestrianPairs"])
        self.assertNotIn(hotel + "|" + island, connections["pedestrianPairs"])
        with patch("planner.catalog", return_value=city):
            day = plan_trip(req, connections)["days"][0]
            ferries = [s["transport"] for s in day["stops"] if (s.get("transport") or {}).get("mode") == "ferry"]
            self.assertTrue(day["returnConfirmed"])
            self.assertIn(organ, [s["id"] for s in day["stops"] if s["kind"] == "visit"])
            self.assertEqual(len(ferries), 2)
            self.assertTrue(all("三丘田" in leg["detail"] for leg in ferries))
            late = plan_trip({**req, "arrival": island, "start": "18:30", "end": "19:30", "must": []}, connections)
        self.assertFalse(late["days"][0]["returnConfirmed"])
        self.assertIsNone(late["days"][0]["returnTime"])

    def test_default_walks_to_nearby_dock_and_needs_verified_access_to_distant_dock(self):
        city = xiamen_directory()
        req = Trip(city=city["cityId"], date="2026-12-12", hotel="dock", arrival="organ",
                   start="15:00", end="16:45", maxWalk=15).as_request()
        ctx = ferry_access(req, city)
        with patch("planner.catalog", return_value=city):
            leg = plan_trip(req, ctx)["days"][0]["stops"][-1]["transport"]
            self.assertEqual((leg["mode"], leg["label"]), ("ferry", "轮渡＋步行"))
            far = {**req, "hotel": "mainland"}
            key = "organ|mainland"
            bike = {"bikeRoutes": {key: {"minutes": 12, "distanceKm": 3}}}
            for pref in ("auto", "transit", "bike"):
                day = plan_trip({**far, "transportPreference": pref}, {**ctx, **bike})["days"][0]
                self.assertFalse(day["returnConfirmed"])
                self.assertEqual(day["stops"][-1]["id"], "organ")
            bus = {"mode": "mixed", "label": "轮渡＋公交", "containsFerry": True,
                   "minutes": 50, "walkMin": 5, "farePerPerson": 2, "serviceDate": req["date"]}
            for route, expected in ((bus, True), ({**bus, "containsFerry": False}, False),
                                    ({**bus, "serviceDate": "2026-12-20"}, False)):
                day = plan_trip(far, {**ctx, "transitRoutes": {key: route}})["days"][0]
                self.assertEqual(day["returnConfirmed"], expected)
                if expected:
                    self.assertEqual(day["stops"][-1]["transport"]["label"], "轮渡＋公交")

    def test_mainland_cities_keep_ordinary_routing(self):
        self.assertEqual(ferry_access({}, catalog("hangzhou")), {})
