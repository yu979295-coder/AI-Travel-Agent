import unittest
from unittest.mock import patch

import destination_pois as poi


def xiamen():
    return {"id": "geonames-1790645", "name": "厦门", "countryCode": "CN",
            "center": [118.0894, 24.4798], "bounds": [117.85, 24.3, 118.35, 24.64]}


class DestinationPoiTests(unittest.TestCase):
    @patch.dict("os.environ", {"AMAP_API_KEY": ""})
    @patch.object(poi, "_osm_candidates", side_effect=AssertionError("expected offline guide coverage"))
    def test_arbitrary_cities_get_distinct_real_sights_without_network(self, _osm):
        first = poi.discover_pois(xiamen())
        second = poi.discover_pois({"id":"geonames-2988507", "name":"巴黎", "countryCode":"FR",
                                    "center":[2.35,48.85]})
        self.assertGreaterEqual(len(first["places"]), 6)
        self.assertGreaterEqual(len(second["places"]), 6)
        self.assertTrue(any("白鹭洲" in p["name"] or "南普陀" in p["name"] for p in first["places"]))
        self.assertTrue(all("wikivoyage.org/wiki/" in p["source"] for p in second["places"]))
        self.assertFalse({p["id"] for p in first["places"]} & {p["id"] for p in second["places"]})
        self.assertTrue(first["hotels"][0]["approximate"])
        self.assertIn("CC BY-SA", first["note"])
        self.assertTrue(all(not p["feeKnown"] and p["scheduleEstimated"] for p in first["places"]))

    @patch.dict("os.environ", {"AMAP_API_KEY": "test"})
    @patch.object(poi, "_guide_candidates", return_value=[])
    @patch.object(poi, "_osm_candidates", return_value=[])
    @patch.object(poi, "_wikipedia_candidates", return_value=[])
    @patch("providers._amap")
    def test_live_pois_are_scoped_deduplicated_and_have_native_crs(self, amap, wiki, osm, guide):
        def reply(_, params, key):
            self.assertEqual(params["region"], "厦门")
            self.assertEqual(params["city_limit"], "true")
            if params["types"].startswith("110000"):
                return {"pois": [
                    {"name":"厦门博物馆", "location":"118.09,24.48", "id":"a"},
                    {"name":"厦门博物馆", "location":"118.0903,24.4802", "id":"b"},
                    {"name":"公园停车场", "location":"118.1,24.49", "id":"c"},
                    {"name":"远方景点", "location":"118.6,24.49", "id":"d"},
                    {"name":"无坐标场馆", "location":"inf,nan", "id":"e"}]}
            return {"pois":[]}
        amap.side_effect = reply
        result = poi.discover_pois(xiamen())
        self.assertEqual([p["name"] for p in result["places"]], ["厦门博物馆"])
        self.assertEqual(result["places"][0]["coordSystem"], "GCJ02")

    @patch.dict("os.environ", {"AMAP_API_KEY":"test"})
    @patch.object(poi, "_amap_candidates", side_effect=AssertionError("Amap only covers domestic cities"))
    @patch.object(poi, "_guide_candidates", return_value=[])
    @patch.object(poi, "_osm_candidates", return_value=[])
    @patch.object(poi, "_wikipedia_candidates", return_value=[])
    def test_sparse_data_never_fabricates_spots_or_transfer_points(self, _wiki, _osm, _guide, _amap):
        result = poi.discover_pois({"id":"test", "name":"示例", "countryCode":"DK", "center":[12,56]})
        self.assertEqual(result["places"], [])
        self.assertEqual(result["transit"], [])
        self.assertTrue(result["hotels"][0]["approximate"])

    @patch("providers._json")
    def test_osm_respects_private_access_and_validates_coords(self, request):
        request.return_value = {"elements":[
            {"type":"way", "id":11, "center":{"lon":118.09,"lat":24.48},
             "tags":{"name":"自然博物馆", "tourism":"museum", "wikidata":"Q1"}},
            {"type":"node", "id":12, "lon":118.09,"lat":24.48,
             "tags":{"name":"私人园林", "tourism":"museum", "access":"private"}},
            {"type":"node", "id":13, "lon":120.1,"lat":24.48, "tags":{"name":"异地", "tourism":"museum"}}]}
        rows = poi._osm_candidates(xiamen())
        self.assertEqual([(p["id"],p["coordSystem"]) for p in rows], [("osm_way_11","WGS84")])

    @patch("providers._json")
    def test_wikipedia_fallback_excludes_unrelated_and_disambiguation_articles(self, request):
        position = [{"lat":24.48,"lon":118.09}]
        request.return_value = {"query":{"pages":[
            {"title":name,"pageid":i,"coordinates":position,"pageprops":props} for i,name,props in (
                (1,"本地博物馆",{}),(2,"博物馆地铁站",{}),(3,"黄姓村落",{}),(4,"湖滨公园",{"disambiguation":""}),
                (5,"海沧湾公园站",{}),(6,"寺西村",{}))]}}
        self.assertEqual([p["name"] for p in poi._wikipedia_candidates(xiamen())],["本地博物馆"])


if __name__ == "__main__":
    unittest.main()
