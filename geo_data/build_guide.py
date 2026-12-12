"""Build the lightweight Wikivoyage listing index from local Wikimedia XML dumps.

Usage: python geo_data/build_guide.py ZH-pages-articles.xml.bz2 EN-pages-articles.xml.bz2
"""

import bz2
import gzip
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


LISTING = re.compile(r"{{\s*(see|sleep|listing|景点|景點|观光|觀光|住宿)\s*\|", re.I)
PARAM = re.compile(r"\|\s*([\w -]+)\s*=", re.UNICODE)


def plain(value):
    value = re.sub(r"\[\[(?:[^\[\]|]+\|)?([^\[\]]+)\]\]", r"\1", value)
    value = re.sub(r"<[^>]*>|'{2,}", "", html.unescape(value)).strip()
    if any(c in value for c in "{}[]<>|\n"):
        return ""
    return " ".join(value.split())[:120]


def listings(text):
    for match in LISTING.finditer(text):
        # Skip complete nested price/language/link templates without swallowing the next listing.
        depth = 1
        for delimiter in re.finditer(r"{{|}}", text[match.end():match.end()+10000]):
            depth += 1 if delimiter.group() == "{{" else -1
            if depth == 0:
                break
        else:
            continue
        body = text[match.end()-1:match.end()+delimiter.start()]
        fields = PARAM.split(body)
        params = {key.strip().lower(): val.strip() for key, val in zip(fields[1::2], fields[2::2])}
        role = match[1].lower()
        if role == "listing":
            role = params.get("type", "")
        if role in {"sleep", "住宿"}:
            kind = "h"
        elif role in {"see", "景点", "景點", "观光", "觀光"}:
            kind = "s"
        elif role in {"go", "station", "airport", "transport"}:
            kind = "t"
        else:
            continue
        try:
            latitude = round(float(params["lat"]), 5)
            longitude = round(float(params["long"]), 5)
        except (KeyError, ValueError, OverflowError):
            continue
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180) or latitude == longitude == 0:
            continue
        name = plain(params.get("name", ""))
        if len(name) < 2:
            continue
        alt = plain(params.get("alt", ""))
        # Many Chinese destinations give the local name in their English listing.
        cn = re.search(r"[\u3400-\u9fff][\u3400-\u9fff·（）・]{1,36}", alt)
        yield [kind, name, latitude, longitude, cn[0] if cn else ""]


def pages(path, lang):
    with bz2.open(path) as stream:
        events = ET.iterparse(stream, events=("start", "end"))
        root = next(events)[1]
        for event, page in events:
            if event != "end" or not page.tag.endswith("}page"):
                continue
            title = page.findtext("{*}title", "")
            revision = page.find("{*}revision")
            if page.findtext("{*}ns") == "0" and revision is not None:
                source = re.sub(r"<!--.*?-->", "", revision.findtext("{*}text", ""), flags=re.S)
                for kind, name, lat, lon, alternate in listings(source):
                    yield [lat, lon, kind, name, alternate, lang, title]
            root.remove(page)


if __name__ == "__main__":
    dest = Path(__file__).with_name("wikivoyage-pois.jsonl.gz")
    staging = dest.with_suffix(".tmp")
    with staging.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as out:
        for lang, path in zip(("zh", "en"), sys.argv[1:], strict=True):
            count = 0
            for row in pages(path, lang):
                out.write((json.dumps(row, ensure_ascii=False, separators=(",", ":"))+"\n").encode())
                count += 1
            print(lang, count, flush=True)
    staging.replace(dest)
