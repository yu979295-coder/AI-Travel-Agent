import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import city_search as cities


PARIS = {"id": 2988507, "name": "巴黎", "latitude": 48.85, "longitude": 2.35, "admin1": "法兰西岛",
         "country_code": "FR", "country": "法国", "feature_code": "PPLC", "timezone": "Europe/Paris"}


class CitySearchTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(cities.destination_cache, "DB", Path(folder) / "cache.sqlite3"))

    def test_chinese_aliases_and_same_name_cities_offline(self):
        with patch.object(cities, "_request", side_effect=AssertionError("unexpected remote call")):
            for name, expected in [("厦门", "geo-1790645"), ("廈門市", "geo-1790645"),
                                   ("青岛", "geo-1797929"), ("北京市", "geo-1816670")]:
                city = cities.search_cities(name)[0]
                self.assertEqual(city["id"], expected)
                self.assertEqual(cities.resolve_city_id(expected), city)
                lon, lat = city["center"]
                west, south, east, north = city["bounds"]
                self.assertTrue(west < lon < east and south < lat < north)
            options = cities.search_cities("海口")
            self.assertIn("海南", options[0]["province"])
            self.assertTrue(any("云南" in row["province"] for row in options))

    def test_homonyms_and_disk_cached_id(self):
        texas = dict(PARIS, id=4717560, country="美国", country_code="US", admin1="得克萨斯州")
        with patch.object(cities, "_request", return_value={"results": [
                PARIS, texas, dict(PARIS, id=111, feature_code="ISL"), dict(PARIS, longitude=float("nan"))]}):
            choices = cities.search_cities("Paris")
        self.assertEqual([row["countryCode"] for row in choices], ["FR", "US"])
        with patch.object(cities, "_request", side_effect=AssertionError("unexpected remote call")):
            self.assertEqual(cities.search_cities("  PARIS "), choices)
            self.assertEqual(cities.resolve_city_id("geo-2988507"), choices[0])

    def test_uncached_bookmark_requires_matching_populated_place(self):
        with patch.object(cities, "_request", return_value=PARIS) as api:
            city = cities.resolve_city_id("geo-2988507")
            api.assert_called_once_with("get", id="2988507", language="zh")
            self.assertEqual(city["timeZone"], "Europe/Paris")
        with patch.object(cities, "_request", return_value=PARIS):
            with self.assertRaises(ValueError):
                cities.resolve_city_id("geo-999999")
        with patch.object(cities, "_request", side_effect=AssertionError("unexpected remote call")):
            with self.assertRaises(ValueError):
                cities.resolve_city_id("https://example.com/")

    def test_no_results_outage_and_suffix_lookup(self):
        with patch.object(cities, "_request", return_value={}):
            self.assertEqual(cities.search_cities("Nonexistentcity"), [])
        with patch.object(cities, "_request", side_effect=cities.CitySearchUnavailable("offline")):
            with self.assertRaises(cities.CitySearchUnavailable):
                cities.search_cities("Uncachedcity")
        with patch.object(cities, "_request", side_effect=[{}, {"results": [PARIS]}]) as api:
            self.assertEqual(cities.search_cities("巴黎")[0]["id"], "geo-2988507")
            self.assertEqual(api.call_args_list[1].kwargs["name"], "巴黎市")


if __name__ == "__main__":
    unittest.main()
