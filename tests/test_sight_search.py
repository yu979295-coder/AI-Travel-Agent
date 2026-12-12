import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import destination_pois as poi
import providers
from city_search import resolve_city_id
from places import catalog
from schemas import Trip
from sight_search import SightSearchUnavailable, discover_trip_sights, search_sights


class SightSearchTests(unittest.TestCase):
    @patch.dict("os.environ", {"AMAP_API_KEY": "test-trip"})
    @patch("sight_search._guide_sights", return_value=[])
    @patch.object(providers, "_amap")
    def test_expansion_scopes_pois_to_city_and_reuses_queries(self, amap, guide):
        directory = catalog("hangzhou")
        req = Trip(city="hangzhou", hotel=directory["hotels"][0]["id"], days=4).as_request()
        self.assertEqual(discover_trip_sights(directory, dict(req, days=3)), [])
        amap.assert_not_called()
        guide.assert_not_called()
        def place(pid, name, location, city="杭州市"):
            return {"name": name, "id": pid, "cityname": city, "typecode": "110101", "location": location}
        amap.return_value = {"pois": [
            place("A", "溪边公园", "120.169,30.258"),
            place("B", "溪边公园-观景台", "120.169,30.258"),
            place("C", "河岸公园-收银台", "120.177,30.253"),
            place("D", "异地公园", "120.181,30.255", "绍兴市"),
            place("E", "浙江省博物馆", "120.154,30.251"),
            place("F", "湖光美术馆", "120.172,30.261"),
        ]}
        providers._cache.clear()
        self.addCleanup(providers._cache.clear)
        first = discover_trip_sights(directory, req)
        self.assertEqual({p["id"] for p in first}, {"amap_A", "amap_F"})
        self.assertTrue(all(p["discovered"] and not p["feeKnown"] for p in first))
        calls = amap.call_count
        self.assertEqual(discover_trip_sights(directory, req), first)
        self.assertEqual(amap.call_count, calls)
        self.assertEqual(amap.call_args.args[0], "/v5/place/around")
        self.assertEqual(amap.call_args.args[1]["city_limit"], "true")

    @patch.dict("os.environ", {"AMAP_API_KEY": ""})
    @patch.object(providers, "_json", side_effect=AssertionError("expected offline guide coverage"))
    def test_searches_beyond_twenty_sights_and_preserves_ids(self, _request):
        info = resolve_city_id("geo-1790645")
        directory = {"cityInfo": info, **poi.discover_pois(info)}
        self.assertEqual(len(directory["places"]), 20)
        self.assertNotIn("菽庄花园", [p["name"] for p in directory["places"]])
        matches = search_sights(directory, "厦门菽庄花园")
        self.assertEqual([p["name"] for p in matches], ["菽庄花园"])
        garden = matches[0]
        self.assertTrue(garden["source"].startswith("https://zh.wikivoyage.org/"))
        self.assertEqual(garden["coordSystem"], "WGS84")
        self.assertFalse(garden["feeKnown"])
        self.assertTrue(garden["scheduleEstimated"])
        self.assertEqual(search_sights(directory, "Shuzhuang Garden")[0]["id"], garden["id"])
        h = catalog("hangzhou")
        self.assertFalse(any(p["name"] == "灵隐寺" for p in h["places"]))
        self.assertEqual(search_sights(h, "灵隐寺")[0]["name"], "灵隐寺")
        self.assertEqual(search_sights(h, "雷峰塔")[0]["id"], "hz_leifeng")
        self.assertTrue(all("灵隐寺" != p["name"] for p in search_sights(catalog("xian"), "灵隐寺")))
        self.assertEqual([p["id"] for p in search_sights(catalog("yuncheng"), "运城博物馆")], ["museum"])
        self.assertEqual(search_sights(catalog("yuncheng"), "永乐宫")[0]["name"], "永乐宫")
        self.assertEqual(search_sights(catalog("yuncheng"), "三门峡博物馆"), [])
        self.assertEqual(search_sights(catalog("xian"), "Shaanxi History Museum")[0]["id"], "xa_history")

    @patch.dict("os.environ", {"AMAP_API_KEY": "test"})
    @patch.object(providers, "_amap")
    def test_amap_rejects_auxiliary_unrelated_and_wrong_city_and_keeps_homonyms(self, amap):
        def row(pid, **fields):
            return {"name": "云水公园", "location": "120.16,30.25", "cityname": "杭州市", "id": pid,
                    "typecode": "110101", "type": "风景名胜;公园广场;公园", "adname": "上城区", **fields}
        amap.return_value = {"pois": [row("abc", address="测试路6号"), row("abc", address="测试路6号"),
                                     row("xyz", location="120.18,30.27", address="测试路18号"),
                                     row("away", location="104.0,30.0"), row("other-city", cityname="绍兴市"),
                                     row("parking", name="云水公园停车场"), row("gate", name="云水公园-东门"),
                                     row("hotel", name="云水公园酒店", type="住宿服务", typecode="100100"),
                                     row("unrelated", name="喷水广场"), row("broken", location="nan,nan")]}
        hun = catalog("hangzhou")
        matches = search_sights(hun, "云水公园")
        endpoint, params, token = amap.call_args.args
        self.assertEqual((endpoint, params["keywords"], params["region"], params["city_limit"], token),
                         ("/v5/place/text", "云水公园", "330100", "true", "test"))
        self.assertEqual([r["id"] for r in matches], ["amap_abc", "amap_xyz"])
        self.assertEqual(matches[0]["address"], "杭州市上城区测试路6号")
        self.assertEqual(matches[0]["coordSystem"], "GCJ02")
        self.assertEqual(matches[0]["source"], "https://www.amap.com/place/abc")
        self.assertFalse(matches[0]["feeKnown"])

    @patch.dict("os.environ", {"AMAP_API_KEY": "test"})
    @patch.object(providers, "_amap", side_effect=providers.Unavailable("timeout"))
    def test_falls_back_to_local_guide_and_distinguishes_unavailable(self, _amap):
        directory = catalog("hangzhou")
        self.assertEqual(search_sights(directory, "杭州灵隐寺")[0]["name"], "灵隐寺")
        with self.assertRaises(SightSearchUnavailable):
            search_sights(directory, "离线目录无此地点")
        with patch.dict("os.environ", {"AMAP_API_KEY": ""}):
            self.assertEqual(search_sights(directory, "离线目录无此地点"), [])
        for name in (" ", "!!", "寺"*81, None):
            with self.assertRaises(ValueError):
                search_sights(directory, name)

    @patch.object(poi, "_guide_candidates", return_value=[])
    @patch.object(providers, "_cached", side_effect=lambda key, ttl, query: query())
    @patch.object(providers, "_json")
    def test_bounded_international_lookup_with_localized_names(self, request, _cache, _guide):
        paris = {"cityInfo": {"id":"geo-2988507", "name":"巴黎", "englishName":"Paris", "countryCode":"FR",
                              "center":[2.35,48.85], "bounds":[2.21,48.80,2.42,48.91]}, "places":[]}
        def feature(ident, town="Paris", country="fr", coords=None, category="tourism"):
            return {"geometry":{"type":"Point", "coordinates":coords or [2.34, 48.86]},
                    "properties":{"osm_type":"way", "osm_id":ident, "category":category, "type":"museum",
                                  "display_name":"Rue de Rivoli, Paris", "name":"Musée Exemple",
                                  "namedetails":{"name":"Musée Exemple", "name:zh":"示例博物馆"},
                                  "address":{"city":town, "country_code":country}}}
        request.return_value = {"features":[feature(11), feature(12, town="Boulogne"),
                                            feature(13, country="be"), feature(14, coords=[3.86,45]),
                                            feature(15, category="shop")]}
        matches = search_sights(paris, "Musee Exemple")
        query = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(query["q"], ["Musee Exemple, 巴黎"])
        self.assertEqual(query["bounded"], ["1"])
        self.assertEqual(query["countrycodes"], ["fr"])
        self.assertIn("viewbox", query)
        self.assertEqual([(p["id"], p["name"], p["coordSystem"]) for p in matches],
                         [("osm_way_11", "示例博物馆", "WGS84")])
        self.assertIn("Paris", matches[0]["address"])


if __name__ == "__main__":
    unittest.main()
