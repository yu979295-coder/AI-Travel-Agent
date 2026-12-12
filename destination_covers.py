"""Select attributed Commons photographs from the resolved city's own Wikimedia pages."""
import json
import hashlib
import math
import os
import re
import tempfile
import time
from functools import lru_cache
from html import unescape
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


ASSETS = Path(__file__).resolve().parent / "static" / "assets"
EMPTY = dict.fromkeys(("cover", "coverSource", "coverAuthor", "coverLicense", "coverLicenseUrl", "coverPage"), "")
UA = "ShanHeTravelDemo/1.0 (local educational travel planner; Wikimedia city photography)"
COMMONS = "commons.wikimedia.org"
PHOTO_DIR = ASSETS.parent.parent / "data" / "city-photos"
MAX_THUMB_BYTES = 4 * 1024 * 1024


@lru_cache(maxsize=1)
def _packaged():
    return json.loads((ASSETS / "city-photo-credits.json").read_text(encoding="utf-8"))


def builtin_cover(city_id):
    """Fast, offline lookup of the licensed photos bundled with the sample destinations."""
    return dict(_packaged().get(city_id, EMPTY))


def _api(host, params, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {}
    query = urlencode({**params, "format": "json", "formatversion": "2"})
    request = Request(f"https://{host}/w/api.php?{query}", headers={"User-Agent": UA})
    try:
        with urlopen(request, timeout=min(8, remaining)) as response:
            raw = response.read(2_000_001)
            if len(raw) <= 2_000_000:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
    except (OSError, URLError, HTTPException, ValueError):
        return {}
    return {}


def _nearby(center, lon, lat, radius=30):
    try:
        x, y = map(float, center)
        lon, lat = float(lon), float(lat)
        dx = ((x - lon + 180) % 360 - 180) * math.cos(math.radians((y + lat) / 2))
        return math.hypot(dx, y - lat) * 111.2 <= radius
    except (ValueError, TypeError):
        return False


def _entity_photos(qid, center, deadline):
    if not re.fullmatch(r"Q[1-9][0-9]*", str(qid)):
        return []
    data = _api("www.wikidata.org", {"action": "wbgetentities", "ids": qid, "props": "claims"}, deadline)
    claims = data.get("entities", {}).get(qid, {}).get("claims", {})

    def values(prop):
        return [row["mainsnak"]["datavalue"]["value"] for row in claims.get(prop, [])
                if row.get("rank") != "deprecated" and "datavalue" in row.get("mainsnak", {})]

    if not any(_nearby(center, point.get("longitude"), point.get("latitude"))
               for point in values("P625") if isinstance(point, dict)):
        return []
    return values("P18") + values("P948")


def _photo_name(name):
    if not isinstance(name, str) or not name.lower().endswith((".jpg", ".jpeg", ".webp")):
        return False
    return not re.search(r"\b(?:locator|map|flag|collage|montage|coat of arms|default banner|diagram|portrait)\b|地图|地圖|拼图|拼圖",
                         name.replace("_", " "), re.I)


def _wiki_photos(name, center, lang, deadline):
    titles = [name, name + "市"] if lang == "zh" and not name.endswith("市") else [name]
    data = _api(lang + ".wikipedia.org", {
        "action": "query", "titles": "|".join(titles), "redirects": "1", "converttitles": "1",
        "prop": "pageprops|coordinates|pageimages", "ppprop": "disambiguation|wikibase_item", "piprop": "name",
    }, deadline)
    files, missing_coordinates = [], []
    for page in data.get("query", {}).get("pages", []):
        props = page.get("pageprops", {})
        if "disambiguation" in props or "missing" in page:
            continue
        coords = page.get("coordinates", [])
        if not coords or not _photo_name(page.get("pageimage")):
            missing_coordinates.append(props.get("wikibase_item"))
        elif any(_nearby(center, coord.get("lon"), coord.get("lat")) for coord in coords):
            files.append(page["pageimage"])
    if not files:
        for qid in dict.fromkeys(missing_coordinates):
            files.extend(_entity_photos(qid, center, deadline))
    return files


def _nearby_files(center, deadline):
    lon, lat = center
    try:
        coord = f"{float(lat):.5f}|{float(lon):.5f}"
    except (TypeError, ValueError):
        return []
    data = _api(COMMONS, {"action": "query", "list": "geosearch", "gsnamespace": 6, "gscoord": coord,
                          "gsradius": 3500, "gslimit": 40}, deadline)
    photos = []
    for item in data.get("query", {}).get("geosearch", []):
        name = item.get("title", "").removeprefix("File:")
        if not _photo_name(name) or not _nearby(center, item.get("lon"), item.get("lat"), radius=3.5):
            continue
        if re.search(r"panorama|skyline|cityscape|old town|downtown|waterfront|cathedral|castle|town hall|market square|天际线|全景|古城|老城|夜景|城墙|江畔|古镇|教堂|寺庙", name, re.I):
            photos.append(name)
    return photos


def _plain(html):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", html or "")).split())


def _media_url(url):
    return isinstance(url, str) and url.startswith(("https://upload.wikimedia.org/wikipedia/commons/",
                                                   "https://thumb.wikimedia.org/wikipedia/commons/"))


class _MediaRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _media_url(newurl):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def _local_photo(photo, deadline):
    url = photo["cover"]
    if not _media_url(url):
        return photo
    # Tracking queries on a thumbnail can change without changing the photograph.
    digest = hashlib.sha256(url.partition("?")[0].encode()).hexdigest()
    try:
        PHOTO_DIR.mkdir(exist_ok=True, parents=True)
        for ext in (".jpg", ".webp"):
            if (PHOTO_DIR / (digest + ext)).is_file():
                return {**photo, "cover": "/city-photos/" + digest + ext}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return photo
        request = Request(url, headers={"User-Agent": UA, "Accept": "image/jpeg,image/webp"})
        with build_opener(_MediaRedirect()).open(request, timeout=min(9, remaining)) as response:
            mime = response.headers.get_content_type()
            if mime not in ("image/jpeg", "image/webp"):
                return photo
            content = response.read(MAX_THUMB_BYTES + 1)
        if len(content) > MAX_THUMB_BYTES:
            return photo
        if mime == "image/jpeg" and content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"):
            ext = ".jpg"
        elif mime == "image/webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
            ext = ".webp"
        else:
            return photo
        target = PHOTO_DIR / (digest + ext)
        with tempfile.NamedTemporaryFile(dir=PHOTO_DIR, delete=False) as tmp:
            staging = Path(tmp.name)
            try:
                tmp.write(content)
            except OSError:
                tmp.close()
                staging.unlink(missing_ok=True)
                raise
        try:
            os.replace(staging, target)
        finally:
            staging.unlink(missing_ok=True)
        return {**photo, "cover": "/city-photos/" + target.name}
    except (OSError, HTTPException, ValueError):
        return photo


def _commons_photo(names, deadline):
    files = list(dict.fromkeys(name.replace("_", " ") for name in names if _photo_name(name)))[:8]
    if not files:
        return None
    titles = ["File:" + name for name in files]
    data = _api(COMMONS, {"action": "query", "titles": "|".join(titles), "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1280,
        "iiextmetadatafilter": "Artist|Attribution|LicenseShortName|LicenseUrl", "iiextmetadatalanguage": "en"}, deadline)
    pages = {page.get("title"): page for page in data.get("query", {}).get("pages", [])}
    for title in titles:
        details = pages.get(title, {}).get("imageinfo") or []
        if not details:
            continue
        photo = details[0]
        meta = photo.get("extmetadata", {})
        label = _plain(meta.get("LicenseShortName", {}).get("value"))
        if not re.fullmatch(r"(?:CC BY(?:-SA)? [1-4]\.\d(?: [A-Z]{2})?|CC0(?: 1\.0)?|Public domain)", label, re.I):
            continue
        author = _plain((meta.get("Attribution") or meta.get("Artist") or {}).get("value"))
        if not author or not photo.get("width") or photo["width"] < photo.get("height", 0):
            continue
        url = photo.get("thumburl") or photo.get("url", "")
        page = photo.get("descriptionurl", "")
        if not (_media_url(url) and page.startswith("https://commons.wikimedia.org/wiki/File:")):
            continue
        license_url = meta.get("LicenseUrl", {}).get("value", "").replace("http://", "https://", 1)
        if not license_url.startswith("https://creativecommons.org/"):
            license_url = ""
        return {"cover": url, "coverSource": "Wikimedia Commons", "coverAuthor": author,
                "coverPage": page, "coverLicense": label, "coverLicenseUrl": license_url}
    return None


def find_cover(info):
    """Return a verified city photo, or empty artwork fields when no match is available."""
    bundled = builtin_cover(info.get("id"))
    if bundled["cover"]:
        return bundled
    center = info.get("center")
    if not isinstance(center, (tuple, list)) or len(center) != 2:
        return dict(EMPTY)
    deadline = time.monotonic() + 22
    if info.get("wikidataId"):
        cover = _commons_photo(_entity_photos(info["wikidataId"], center, deadline), deadline)
        if cover:
            return _local_photo(cover, time.monotonic() + 9)
    names = [info.get("name"), info.get("englishName")]
    for name in dict.fromkeys(n for n in names if isinstance(n, str) and n.strip()):
        if len(name) > 120 or "|" in name:
            continue
        lang = "zh" if re.search(r"[\u3400-\u9fff]", name) else "en"
        cover = _commons_photo(_wiki_photos(name.strip(), center, lang, deadline), deadline)
        if cover:
            return _local_photo(cover, time.monotonic() + 9)
    cover = _commons_photo(_nearby_files(center, deadline), deadline)
    return _local_photo(cover, time.monotonic() + 9) if cover else dict(EMPTY)
