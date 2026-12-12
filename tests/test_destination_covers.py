from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import destination_covers as covers


class CoverTests(unittest.TestCase):
    def test_bundled_photographs_have_files_and_attribution(self):
        contents = set()
        for city in ("yuncheng", "xian", "hangzhou", "chengdu"):
            photo = covers.builtin_cover(city)
            path = covers.ASSETS / Path(photo["cover"]).name
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"))
            self.assertTrue(photo["coverAuthor"] and photo["coverLicense"])
            self.assertTrue(photo["coverPage"].startswith("https://commons.wikimedia.org/wiki/File:"))
            contents.add(raw)
        self.assertEqual(len(contents), 4)
        self.assertFalse(covers.builtin_cover("elsewhere")["cover"])

    @patch("destination_covers._api")
    def test_city_article_must_match_coordinates(self, api):
        api.return_value = {"query": {"pages": [{"title": "Paris", "coordinates": [{"lat": 48.86, "lon": 2.35}],
                                                  "pageimage": "Paris skyline.jpg"}]}}
        self.assertEqual(covers._wiki_photos("Paris", [2.35, 48.85], "en", 0), ["Paris skyline.jpg"])
        self.assertEqual(covers._wiki_photos("Paris", [-95.55, 33.66], "en", 0), [])

    @patch("destination_covers._api")
    def test_local_fallback_uses_nearby_landscape_candidates(self, api):
        api.return_value = {"query": {"geosearch": [
            {"title": "File:Town hall.jpg", "lon": 2.34, "lat": 48.85},
            {"title": "File:Other skyline.jpg", "lon": 2.45, "lat": 48.25},
            {"title": "File:Street portrait.jpg", "lon": 2.34, "lat": 48.85},
        ]}}
        self.assertEqual(covers._nearby_files([2.35, 48.85], 0), ["Town hall.jpg"])

    @patch("destination_covers._api")
    def test_accepts_attributed_licensed_landscape_only(self, api):
        url = "https://thumb.wikimedia.org/wikipedia/commons/test.jpg"
        page = "https://commons.wikimedia.org/wiki/File:Test.jpg"
        image = {"thumburl": url, "descriptionurl": page, "width": 1280, "height": 800,
                 "extmetadata": {"Artist": {"value": "<b>A &amp; B</b>"},
                                 "LicenseShortName": {"value": "CC BY 2.0"},
                                 "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/2.0/"}}}
        api.return_value = {"query": {"pages": [{"title": "File:Test.jpg", "imageinfo": [image]}]}}
        self.assertEqual(covers._commons_photo(["Test.jpg"], 0)["coverAuthor"], "A & B")
        image["extmetadata"]["LicenseShortName"]["value"] = "Copyrighted"
        self.assertIsNone(covers._commons_photo(["Test.jpg"], 0))
        image["extmetadata"]["LicenseShortName"]["value"] = "CC BY 2.0"
        image["thumburl"] = "https://elsewhere.invalid/test.jpg"
        self.assertIsNone(covers._commons_photo(["Test.jpg"], 0))

    @patch("destination_covers.build_opener")
    def test_download_is_cached_and_served_by_local_filename(self, opener):
        url = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/A.jpg/1280px-A.jpg"
        photo = {"cover": url, "coverAuthor": "A"}
        jpeg = (covers.ASSETS / "xian-photo.jpg").read_bytes()
        response = BytesIO(jpeg)
        response.headers = Message()
        response.headers["Content-Type"] = "image/jpeg"
        opener.return_value.open.return_value = response
        with TemporaryDirectory() as tmp, patch.object(covers, "PHOTO_DIR", Path(tmp)):
            first = covers._local_photo(photo, time.monotonic() + 5)
            self.assertRegex(first["cover"], r"^/city-photos/[a-f0-9]{64}\.jpg$")
            self.assertEqual((Path(tmp) / Path(first["cover"]).name).read_bytes(), jpeg)
            self.assertEqual(covers._local_photo({**photo, "cover": url + "?campaign=2"}, 0), first)
            self.assertEqual(opener.call_count, 1)

    @patch("destination_covers.build_opener")
    def test_wrong_image_bytes_are_never_stored(self, opener):
        response = BytesIO(b"<html>upstream error</html>")
        response.headers = Message()
        response.headers["Content-Type"] = "image/jpeg"
        opener.return_value.open.return_value = response
        photo = {"cover": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/bad.jpg"}
        with TemporaryDirectory() as tmp, patch.object(covers, "PHOTO_DIR", Path(tmp)):
            self.assertEqual(covers._local_photo(photo, time.monotonic() + 5), photo)
            self.assertEqual(list(Path(tmp).iterdir()), [])
