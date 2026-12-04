"""Freely licensed photos of the people who run companies.

Wikidata ties people to companies by their SEC number; Wikimedia Commons holds
the photos, each with a license and an author. Only photos that may be reused
commercially are kept, and each is served with its credit. Matching a photo to
the officer named in a filing is `src/transform/management.py`.

CLI:  python -m src.ingest.officer_photos
"""
from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote

from src.ingest.base import BaseScraper

#: How a person is tied to a company: its chief executive, chair, founder, board
#: member or director, or who employs them.
_TIES = ("?co wdt:P169 ?p", "?co wdt:P488 ?p", "?co wdt:P112 ?p", "?co wdt:P3320 ?p",
         "?co wdt:P1037 ?p", "?p wdt:P108 ?co")
_QUERY = """SELECT DISTINCT ?cik ?name ?img WHERE {{
  ?co wdt:P5531 ?cik . {tie} . ?p wdt:P18 ?img ; rdfs:label ?name .
  FILTER(lang(?name) = "en") FILTER NOT EXISTS {{ ?p wdt:P570 ?died }} }}"""
_AGENT = {"User-Agent": "equity-data-bot/1.0"}
BATCH = 50


def free(license: str) -> bool:
    """Whether the photo may be reused commercially."""
    s = license.lower()
    return s.startswith(("cc by", "cc0", "public domain", "pd", "attribution")) and not re.search(r"\b(?:nc|nd)\b", s)


def file_of(url: str) -> str:
    """"…/Special:FilePath/Tim%20Cook.jpg" -> "Tim Cook.jpg"."""
    return unquote(url.rsplit("/", 1)[-1]).replace("_", " ")


def people(payloads: list[dict]) -> list[tuple[int, str, str]]:
    """(cik, name, file) of each photographed person, once a file."""
    out = {}
    for d in payloads:
        for b in d["results"]["bindings"]:
            cik = b["cik"]["value"]
            if cik.isdigit():
                out[(int(cik), b["name"]["value"], file_of(b["img"]["value"]))] = None
    return list(out)


def photos(payloads: list[dict]) -> dict[str, dict]:
    """Each free photo by its file name."""
    out = {}
    for d in payloads:
        for page in d.get("query", {}).get("pages", {}).values():
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata") or {}
            text = lambda k: " ".join(re.sub(r"<[^>]+>", " ", html.unescape((meta.get(k) or {}).get("value", ""))).split())  # noqa: E731
            if info.get("thumburl") and free(text("LicenseShortName")):
                out[page["title"].removeprefix("File:")] = {
                    "url": info["thumburl"], "page": info.get("descriptionurl", ""),
                    "credit": text("Artist")[:120], "license": text("LicenseShortName")}
    return out


class OfficerPhotosScraper(BaseScraper):
    source = "wikimedia"
    dataset = "officer_photos"

    def _get(self, url: str, params: dict) -> str:  # pragma: no cover - network
        import httpx

        # Wikidata allows one query a minute when it is overloaded.
        for wait in (70, 140, 280, 0):
            r = httpx.get(url, params=params, headers=_AGENT | {"Accept": "application/json"}, timeout=90)
            if r.status_code not in (429, 503) or not wait:
                break
            time.sleep(wait)
        r.raise_for_status()
        return r.text

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        ties = []
        for n, tie in enumerate(_TIES):
            out = bdir / f"people-{n}.json"
            if not out.exists():
                time.sleep(65 if n else 0)
                out.write_text(self._get("https://query.wikidata.org/sparql", {"query": _QUERY.format(tie=tie)}),
                               encoding="utf-8")
            ties.append(json.loads(out.read_text(encoding="utf-8")))
        files = sorted({f for _, _, f in people(ties)})
        for n in range(0, len(files), BATCH):
            out = bdir / f"files-{n // BATCH:04d}.json"
            if not out.exists():
                out.write_text(self._get("https://commons.wikimedia.org/w/api.php", {
                    "action": "query", "format": "json", "prop": "imageinfo", "iiprop": "url|extmetadata",
                    "iiextmetadatafilter": "LicenseShortName|Artist", "iiurlwidth": 250,
                    "titles": "|".join(f"File:{f}" for f in files[n:n + BATCH])}), encoding="utf-8")
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import polars as pl

        def read(pattern: str) -> list[dict]:
            return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(bronze_dir.glob(pattern))]

        found = photos(read("files-*.json"))
        rows = [{"cik": cik, "person": name, **found[f]} for cik, name, f in people(read("people-*.json")) if f in found]
        schema = {"cik": pl.UInt64, "person": pl.Utf8, "url": pl.Utf8, "page": pl.Utf8, "credit": pl.Utf8, "license": pl.Utf8}
        return pl.DataFrame(rows, schema=schema).unique(["cik", "person"], keep="first", maintain_order=True)


def ingest(as_of: str | None = None, data_dir: str | None = None) -> int:  # pragma: no cover - network
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    scraper = OfficerPhotosScraper(data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    print(f"rows -> silver: {ingest()}")
