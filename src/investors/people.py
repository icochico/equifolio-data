"""Faces and popularity for the roster, from Wikipedia: a freely licensed photo
with its credit, and how often the article was read in the last 90 days.

CLI:  python -m src.investors.people
"""
from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

from src.ingest.officer_photos import photos
from src.investors.roster import roster

#: Between articles, so as not to be asked to slow down.
PAUSE = 1.0
_AGENT = {"User-Agent": "equity-data-bot/1.0"}
_WIKI = "https://en.wikipedia.org/w/api.php"
_COMMONS = "https://commons.wikimedia.org/w/api.php"
_VIEWS = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
          "{title}/daily/{a:%Y%m%d}/{b:%Y%m%d}")


def resolve(payload: dict) -> dict[str, tuple[str, str]]:
    """Asked title -> (the article's own title, its lead picture's file). Pure."""
    q = payload.get("query", {})
    step = {m["from"]: m["to"] for k in ("normalized", "redirects") for m in q.get(k, [])}
    file = {p["title"]: p.get("pageimage", "") for p in q.get("pages", {}).values() if "missing" not in p}
    out = {}
    for asked in {*step, *file}:
        t = asked
        while t in step:
            t = step[t]
        if t in file:
            out[asked] = (t, file[t].replace("_", " "))
    return out


def _views(c, url: str) -> int | None:
    """Readers over the days asked for; None when Wikimedia would not say. It
    asks for patience with a 429, and gets it."""
    for attempt in range(4):
        r = c.get(url)
        if r.status_code == 200:
            return sum(d["views"] for d in r.json()["items"])
        if r.status_code != 429:
            return None
        time.sleep(min(60, int(r.headers.get("retry-after") or 0) or 10 * (attempt + 1)))
    return None


def run(ch) -> int:
    import httpx

    people = [p for p in roster() if p.get("wiki")]
    b = date.today() - timedelta(days=1)
    a, now, rows = b - timedelta(days=89), datetime.now(UTC).replace(tzinfo=None, microsecond=0), []
    with httpx.Client(headers=_AGENT, timeout=60) as c:
        found: dict[str, tuple[str, str]] = {}
        free: dict[str, dict] = {}
        titles = [p["wiki"] for p in people]
        for i in range(0, len(titles), 40):
            found |= resolve(c.get(_WIKI, params={
                "action": "query", "prop": "pageimages", "piprop": "name", "pilimit": 50, "redirects": 1, "format": "json",
                "titles": "|".join(titles[i:i + 40])}).raise_for_status().json())
        files = sorted({f for _, f in found.values() if f})
        for i in range(0, len(files), 40):
            free |= photos([c.get(_COMMONS, params={
                "action": "query", "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": 330, "format": "json",
                "titles": "|".join(f"File:{f}" for f in files[i:i + 40])}).raise_for_status().json()])
        for p in people:
            title, file = found.get(p["wiki"], ("", ""))
            if not title:
                print(f"[people] no article: {p['wiki']}", flush=True)
                continue
            views = _views(c, _VIEWS.format(title=quote(title.replace(" ", "_"), safe=""), a=a, b=b))
            if views is None:
                # Not counted is not zero: last week's number stands.
                print(f"[people] no count: {title}", flush=True)
                continue
            # An organisation's picture is a logo or a building: no face to show.
            photo = free.get(file, {}) if p["kind"] in ("investor", "official") else {}
            rows.append([p["slug"], photo.get("url", ""), photo.get("page", ""), photo.get("credit", ""),
                         photo.get("license", ""), views, now])
            time.sleep(PAUSE)
    if rows:
        ch.insert("investor_people", rows)
    return len(rows)


def main() -> int:  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    print("people", run(_ch_client()))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
