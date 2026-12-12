import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient


class CustomSightWorkflowTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"TRIP_DB_PATH": str(folder / "plans.db")}, clear=True))
        # The application reads its project configuration on first import.
        with patch("dotenv.dotenv_values", return_value={}), patch("dotenv.load_dotenv", return_value=False):
            import app

        self.enterContext(patch("destination_cache.DB", folder / "destinations.db"))
        self.enterContext(patch("providers._json", side_effect=AssertionError("Unexpected network request")))
        self.client = self.enterContext(TestClient(app.app))
        self.trip = {"city": "yuncheng", "hotel": "nanfeng", "date": "2026-12-12", "budget": 800}

    def search(self):
        # Use the full place shape returned by the discovery provider.
        exhibit = {
            "id": "amap_test_exhibit", "name": "河东民俗展馆", "category": "博物馆与展馆",
            "lat": 35.028, "lon": 111.006, "coordSystem": "GCJ02", "indoor": True,
            "minutes": 45, "walkMin": 15, "tags": ["history", "art"],
            "opening": "09:00", "lastEntry": "16:30", "closing": "18:00",
            "fee": 0, "feeKnown": False, "scheduleEstimated": True,
            "source": "https://example.org/places/exhibit", "tip": "门票待核实。",
        }
        other = {**exhibit, "id": "amap_test_gallery", "name": "河东民俗艺术馆", "lon": 111.012,
                 "source": "https://example.org/places/gallery"}
        with patch("app.search_sights", return_value=[exhibit, other]) as search:
            response = self.client.get("/api/destinations/yuncheng/sights/search", params={"q": "河东民俗"})
        self.assertEqual(response.status_code, 200, response.text)
        directory, query = search.call_args.args
        self.assertEqual((directory["cityId"], query), ("yuncheng", "河东民俗"))
        results = {p["name"]: p["id"] for p in response.json()["results"]}
        return results[exhibit["name"]], results[other["name"]]

    def post_ok(self, endpoint, body):
        response = self.client.post(endpoint, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    @staticmethod
    def visits(plan):
        return [s for day in plan["days"] for s in day["stops"] if s["kind"] == "visit"]

    def test_selected_result_survives_chat_and_progress_updates(self):
        selected, unselected = self.search()
        request = {**self.trip, "extraPlaceIds": [selected], "must": [selected]}
        initial = self.post_ok("/api/plan", request)
        visits = self.visits(initial)
        self.assertNotIn(unselected, [s["id"] for s in visits])
        stop = next(s for s in visits if s["id"] == selected)
        self.assertEqual(stop["name"], "河东民俗展馆")

        progress = {"day": 1, "at": selected, "time": stop["end"],
                    "completed": [s["id"] for s in visits if s["end"] <= stop["end"]]}
        replan = self.post_ok("/api/plan", {**request, "priorPlan": {"planId": initial["planId"]}, "replan": progress})
        finished = [s for s in self.visits(replan) if s["id"] == selected]
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0]["completed"])
        self.assertEqual(finished[0]["end"], stop["end"])
        self.assertTrue(any(s["kind"] == "current" and s["id"] == selected for s in replan["days"][0]["stops"]))

        turn = self.post_ok("/api/chat", {"request": request, "priorPlan": {"planId": initial["planId"]},
                                          "message": "取消河东民俗展馆"})
        self.assertEqual(turn["request"]["extraPlaceIds"], [selected])
        self.assertIn(selected, turn["request"]["avoid"])
        self.assertNotIn(selected, turn["request"]["must"])
        self.assertNotIn(selected, [s["id"] for s in self.visits(turn["plan"])])

    def test_search_does_not_extend_other_requests_or_cities(self):
        selected, unselected = self.search()
        response = self.client.get("/api/catalog", params={"city": "yuncheng"})
        self.assertEqual(response.status_code, 200, response.text)
        catalog_ids = {p["id"] for p in response.json()["places"]}
        self.assertTrue({selected, unselected}.isdisjoint(catalog_ids))
        ordinary = self.post_ok("/api/plan", self.trip)
        self.assertTrue({selected, unselected}.isdisjoint(s["id"] for s in self.visits(ordinary)))
        for request in [
            {**self.trip, "must": [selected]},
            {**self.trip, "extraPlaceIds": [selected], "must": [unselected]},
            {**self.trip, "city": "hangzhou", "hotel": "hz_longxiang", "extraPlaceIds": [selected]},
        ]:
            with self.subTest(request=request):
                response = self.client.post("/api/plan", json=request)
                self.assertEqual(response.status_code, 422, response.text)

    def test_extra_place_id_limit_at_request_validation(self):
        from pydantic import ValidationError
        from schemas import Trip

        ids = [f"test_place_{n}" for n in range(21)]
        self.assertEqual(Trip(extraPlaceIds=ids[:20]).extraPlaceIds, ids[:20])
        with self.assertRaises(ValidationError):
            Trip(extraPlaceIds=ids)

    def test_long_trip_uses_more_than_twenty_search_results_and_replans_offline(self):
        from places import catalog
        import destination_pois as poi
        city = catalog("hangzhou")
        hotel = city["hotels"][0]
        req = dict(self.trip, city="hangzhou", hotel=hotel["id"], days=30, budget=6000, maxWalk=45,
                   avoid=[p["id"] for p in city["places"]])
        sights = []
        for i in range(30):
            point = (hotel["lon"] + (i % 6 - 2) * .003, hotel["lat"] + (i // 6 - 2) * .003)
            p = poi._candidate("s", f"示例展馆{i}", point, f"wv_{i}", "https://zh.wikivoyage.org/wiki/杭州", 1)
            sights.append(poi._record(p))
        with patch("sight_search._guide_sights", return_value=sights):
            result = self.post_ok("/api/plan", req)
        self.assertEqual(len(result["discoveredPlaces"]), 30)
        self.assertEqual(len({s["id"] for s in self.visits(result)}), 30)
        self.assertTrue(all(d["visitCount"] == 1 and d["returnConfirmed"] for d in result["days"]))
        self.assertEqual(result["unpricedVisits"], 30)
        self.assertEqual(catalog("hangzhou")["places"], city["places"])
        last = self.visits(result)[-1]
        progress = {"day": 30, "at": last["id"], "time": last["end"], "completed": [last["id"]]}
        with patch("sight_search._guide_sights", return_value=[]):
            updated = self.post_ok("/api/plan", {**req, "priorPlan": {"planId": result["planId"]}, "replan": progress})
        self.assertEqual([s["id"] for s in self.visits(result)], [s["id"] for s in self.visits(updated)])
        self.assertTrue(self.visits(updated)[-1]["completed"])
