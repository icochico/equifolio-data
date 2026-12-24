"""What keeps the policy tables current.

Two halves. `run` (`ingest:policy`, daily) is free: it collects from the
official record and moves every known measure to the stage it is at today.
`assess` is the half that asks a model, and runs only when someone presses
"Analyze with AI" (`on_demand`): it screens and reads whatever no press has
read yet, then the company's own report against it. Both are stored for
everyone, written as they are done, so a failure loses nothing.

    python -m src.transform.policy_job                # the daily run
    python -m src.transform.policy_job NVDA AMAT      # assess these companies now
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime

from src.ingest import policy
from src.ingest.policy import Doc
from src.transform import policy_impact as pi
from src.transform import policy_read as pr

log = logging.getLogger(__name__)

EVENT = (
    "id",
    "source",
    "title",
    "url",
    "published",
    "stage",
    "stage_date",
    "effective_date",
    "delay_days",
    "text_key",
    "text_url",
    "read_key",
    "tries",
    "status",
    "mechanism",
    "direction",
    "novelty",
    "countries",
    "markets",
    "summary",
    "quote",
    "note",
    "model",
    "updated_at",
)
IMPACT = (
    "cik",
    "event_id",
    "country",
    "share",
    "band",
    "stated_pct",
    "excluded",
    "quote",
    "reason",
    "filing",
    "filing_url",
    "period_end",
    "basis",
    "model",
    "updated_at",
)
_READING = {
    "mechanism": "",
    "direction": "",
    "novelty": "",
    "countries": [],
    "markets": [],
    "summary": "",
    "quote": "",
    "note": "",
    "model": "",
}

#: Texts read in one press, newest first: the ceiling on what it can cost.
MAX_READS = 150
#: Measures put to the model for one company.
MAX_EVENTS = 12
WORKERS = 6
#: Failures in a row that end a stage: the API is down or the account is out.
MAX_FAILURES = 8
#: Texts that yield no answer this often are given up.
MAX_TRIES = 3
#: How long a lapsed bill is still asked after.
LAPSED_DAYS = 60


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def events(ch) -> dict[str, dict]:
    rows = ch.query(f"SELECT {', '.join(EVENT)} FROM policy_events FINAL").result_rows
    return {r[0]: dict(zip(EVENT, r, strict=True)) for r in rows}


def _save(ch, table: str, columns: tuple, rows: list[dict]) -> None:
    if rows:
        ts = _now()
        ch.insert(
            table,
            [[{**r, "updated_at": ts}[c] for c in columns] for r in rows],
            column_names=list(columns),
        )


def _later(a: date | None, b: date | None) -> date | None:
    return max((d for d in (a, b) if d), default=None)


def merge(known: dict[str, dict], docs: list[Doc]) -> tuple[list[dict], list[Doc]]:
    """(rows to rewrite because the record moved on, documents to screen).

    A measure takes the stage of today. One with a new text keeps its reading
    until the new text has been read: a bill changes its text on the way to
    signature, and must not drop out meanwhile."""
    moved, fresh = [], []
    for d in docs:
        k = known.get(d.id)
        if k is None:
            if d.stage in policy.OPEN_STAGES:
                fresh.append(d)
            continue
        now = {**k, "stage": d.stage, "stage_date": d.stage_date}
        # A provision can start after the rule that holds it takes effect.
        now["effective_date"] = _later(d.effective, k["effective_date"])
        if d.stage == k["stage"] == "lapsed":
            now["stage_date"] = k["stage_date"]
        if d.text_key != k["text_key"] and k["status"] != "skipped":
            now |= {"text_key": d.text_key, "text_url": d.text_url, "tries": 0}
            if k["status"] == "rejected":
                now["status"] = "queued"
        if now != k:
            moved.append(now)
    return moved, fresh


def _due(k: dict) -> bool:
    """Whether its text is still to be read."""
    return k["status"] == "queued" or (
        k["status"] == "live"
        and k["read_key"] != k["text_key"]
        and k["stage"] in policy.OPEN_STAGES
    )


def _row(d: Doc, status: str, **reading) -> dict:
    return {
        "id": d.id,
        "source": d.source,
        "title": d.title,
        "url": d.url,
        "published": d.published,
        "stage": d.stage,
        "stage_date": d.stage_date,
        "effective_date": d.effective,
        "text_key": d.text_key,
        "text_url": d.text_url,
        "delay_days": 0,
        "read_key": "",
        "tries": 0,
        "status": status,
        **_READING,
        **reading,
    }


def _doc(row: dict) -> Doc:
    return Doc(
        row["id"],
        row["source"],
        row["title"],
        row["url"],
        row["published"],
        row["stage"],
        row["stage_date"],
        row["effective_date"],
        row["text_key"],
        row["text_url"],
        row["note"],
    )


def _each(items: list, one: Callable, save: Callable[[object], None], what: str) -> int:
    """Run `one` over items a few at a time, saving each result as it comes;
    stops after `MAX_FAILURES` in a row. How many were saved."""
    done = streak = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for i in range(0, len(items), WORKERS):
            jobs = [(x, pool.submit(one, x)) for x in items[i : i + WORKERS]]
            for x, job in jobs:
                try:
                    save(job.result())
                    done, streak = done + 1, 0
                except Exception as e:  # noqa: BLE001 - left for the next run
                    # No answer for one text says nothing about the service.
                    streak += not isinstance(e, pr.NoAnswer)
                    log.warning("policy: %s %s: %s: %s", what, x, type(e).__name__, e)
            if streak >= MAX_FAILURES:
                raise RuntimeError(f"policy: {what}: {streak} failures in a row, stopped")
    return done


def collect_events(
    ch, today: date, collect: Callable[[date, date, list[str]], list[Doc]]
) -> int:
    """The official record: new measures, and where each known one stands. No model."""
    known = events(ch)
    last = max((k["updated_at"].date() for k in known.values()), default=None)
    # Every bill still in play is asked after, however long since it moved.
    still = [
        i
        for i, k in known.items()
        if k["source"] == "congress"
        and (
            k["stage"] in ("passed_both", "presented")
            # A signature can reach the record after the bill seemed dead.
            or (k["stage"] == "lapsed" and (today - k["stage_date"]).days <= LAPSED_DAYS)
        )
        and k["status"] != "skipped"
    ]
    docs = collect(today, policy.window(today, last), still)
    # Looked up again: a press may have read some while the record was fetched.
    moved, fresh = merge(events(ch), docs)
    _save(ch, "policy_events", EVENT, moved)
    _save(ch, "policy_events", EVENT, [_row(d, "new", note=d.abstract[:300]) for d in fresh])
    return len(moved) + len(fresh)


def read_events(ch, ask: pr.Ask, judge: pr.Judge, text_of: Callable[[Doc], str]) -> int:
    """Screen and read every measure no press has read yet."""
    unread = [k for k in events(ch).values() if k["status"] == "new"]
    for i in range(0, len(unread), pr.BATCH):
        part = unread[i : i + pr.BATCH]
        keep = pr.screen([_doc(k) for k in part], ask)
        _save(
            ch,
            "policy_events",
            EVENT,
            [{**k, "status": "queued" if k["id"] in keep else "skipped"} for k in part],
        )

    queue = sorted(
        filter(_due, events(ch).values()),
        key=lambda k: (k["tries"], -k["stage_date"].toordinal()),
    )

    def one(row: dict) -> dict:
        d = _doc(row)
        try:
            got = pr.read(d, text_of(d), ask, judge)
        except pr.NoAnswer as e:
            log.warning("policy: reading %s: no answer: %s", row["id"], e)
            row = {**row, "tries": row["tries"] + 1}
            if row["tries"] < MAX_TRIES:
                return row
            got = {"status": "rejected", "note": f"no answer after {MAX_TRIES} tries"}
        if row["status"] == "live" and got["status"] == "rejected":
            # The earlier text's reading passed its checks: keep it.
            return {**row, "read_key": row["text_key"], "tries": 0}
        for k in ("material", "effect"):
            got.pop(k, None)
        starts_on, delay = got.pop("starts_on", None), got.pop("starts_after_days", 0)
        return {
            **row,
            **got,
            "effective_date": _later(row["effective_date"], starts_on),
            "delay_days": delay,
            "read_key": row["text_key"],
            "tries": 0,
            "model": pr.MODEL,
        }

    return _each(
        queue[:MAX_READS], one, lambda r: _save(ch, "policy_events", EVENT, [r]), "reading"
    )


# ── companies ────────────────────────────────────────────────────────────────

_REVENUE = """
SELECT cik, accession, filed, toString(kind), member, label, value, period_end, toInt32(months)
FROM revenue_breakdown FINAL
WHERE filed >= today() - 450 AND kind IN ('total', 'geography')
AND cik IN {ciks:Array(UInt64)}"""
_COMPANY = """
SELECT p.cik, argMax(p.symbol, m.mcap), argMax(p.name, m.mcap)
FROM company_profiles AS p FINAL INNER JOIN snap_market_cap AS m ON m.symbol = p.symbol
WHERE p.cik > 0 GROUP BY p.cik"""


def candidates(ch, today: date, only: set[int]) -> list[dict]:
    """Those of the companies `only` an open measure may reach, each with the
    measures to put to the model."""
    live = [e for e in events(ch).values() if pi.is_open(e, today)]
    if not live:
        return []
    exposed = pi.exposures(ch.query(_REVENUE, parameters={"ciks": sorted(only)}).result_rows)
    markets: dict[int, set[str]] = {}
    for cik, market in ch.query(
        "SELECT DISTINCT cik, market FROM segment_markets FINAL"
    ).result_rows:
        markets.setdefault(int(cik), set()).add(market)
    newest = {
        int(c): a
        for c, a in ch.query(
            "SELECT cik, argMax(accession, (filed, accession)) FROM revenue_breakdown "
            "WHERE filed >= today() - 450 GROUP BY cik"
        ).result_rows
    }
    out = []
    for cik, symbol, name in ch.query(_COMPANY).result_rows:
        x = exposed.get(int(cik))
        if x is None:
            continue
        hit = [(e, *m) for e in live if (m := pi.matching(e, x, markets.get(int(cik), set())))]
        # Tariffs, taxes and measures on every industry alike ride along but do
        # not by themselves have half the market read.
        if not any(
            e["direction"] == "restricts" and e["markets"] and e["mechanism"] in pi.TAKES_SALES
            for e, _, _ in hit
        ):
            continue
        # Measures that take sales first, then the nearest to law, then the newest.
        order = ("enacted", "final_rule", "presented", "passed_both", "proposed_rule")
        hit.sort(
            key=lambda h: (
                h[0]["direction"] != "restricts",
                h[0]["mechanism"] not in pi.TAKES_SALES,
                order.index(h[0]["stage"]),
                -h[0]["stage_date"].toordinal(),
            )
        )
        hit = hit[:MAX_EVENTS]
        out.append(
            {
                "cik": int(cik),
                "symbol": symbol,
                "name": name,
                "events": hit,
                "exposure": x,
                "basis": pi.basis([e for e, _, _ in hit], newest.get(int(cik), "")),
            }
        )
    return out


def reports(cik: int) -> list[dict]:  # pragma: no cover - network
    """The latest periodic report, and the annual one behind a quarter."""
    from src.ingest import sec
    from src.ingest.company_narrative import strip_html

    recent = sec.submissions(str(cik))["filings"]["recent"]
    found: list[dict] = []
    for form, acc, doc, filed in zip(
        recent["form"],
        recent["accessionNumber"],
        recent["primaryDocument"],
        recent["filingDate"],
        strict=True,
    ):
        annual = form in ("10-K", "20-F", "40-F")
        if (annual or (form == "10-Q" and not found)) and doc:
            url = sec.doc_url(str(cik), acc, doc)
            found.append(
                {
                    "accession": acc,
                    "url": url,
                    "form": form,
                    "filed": filed,
                    "text": strip_html(sec.get_text(url)),
                }
            )
        if annual:
            break
    return found


def update_impacts(
    ch,
    ask: pr.Ask,
    today: date,
    reports_of: Callable[[int], list[dict]],
    only: set[int],
) -> int:
    # The latest reading only, the one that is served.
    seen = {
        int(cik): basis
        for cik, basis in ch.query(
            "SELECT cik, argMax(basis, updated_at) FROM policy_impacts GROUP BY cik"
        ).result_rows
    }
    due = [c for c in candidates(ch, today, only) if c["basis"] != seen.get(c["cik"])]

    def one(c: dict) -> list[dict]:
        files = reports_of(c["cik"])
        if not files:
            raise pr.NoAnswer("no periodic report")
        try:
            got = pi.assess(c["name"], c["events"], "\n\n".join(f["text"] for f in files), ask)
        except pr.NoAnswer as e:
            # Written down as unknown: asked again when something changes.
            log.warning("policy: assessing %s: no answer: %s", c["symbol"], e)
            got = pi.assess(c["name"], c["events"], "", ask)
        rows = []
        for e, country, share in c["events"]:
            a = got[e["id"]]
            src = next(
                (f for f in files if a["quote"] and pr.quoted(a["quote"], f["text"])), files[0]
            )
            rows.append(
                {
                    "cik": c["cik"],
                    "event_id": e["id"],
                    "country": country,
                    "share": share,
                    **a,
                    "filing": src["form"],
                    "filing_url": src["url"],
                    "period_end": c["exposure"].period_end,
                    "basis": c["basis"],
                    "model": pr.MODEL,
                }
            )
        return rows

    return _each(
        due,
        one,
        lambda rows: _save(ch, "policy_impacts", IMPACT, rows),
        "assessing",
    )


def update_country_risk(ch) -> int:  # pragma: no cover - network
    import io

    import pandas as pd

    from src.news.gdelt import COUNTRY_NAMES

    rows = policy.country_risk(pd.read_stata(io.BytesIO(policy.fetch(policy.GPR))), COUNTRY_NAMES)
    ts = _now().replace(microsecond=0)
    ch.insert(
        "country_risk",
        [[*r, ts] for r in rows],
        column_names=["country", "month", "value", "percentile", "updated_at"],
    )
    return len(rows)


def collect(today: date, since: date, still: list[str]) -> list[Doc]:  # pragma: no cover - network
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(policy.bills, today, since, policy.fetch, still)
        b = pool.submit(policy.rules, since)
        return a.result() + b.result()


def run(ch) -> int:  # pragma: no cover - network
    """The daily, free half."""
    try:
        update_country_risk(ch)
    except Exception as e:  # noqa: BLE001 - context only; the laws do not wait for it
        log.warning("policy: country risk: %s: %s", type(e).__name__, e)
    return collect_events(ch, datetime.now(UTC).date(), collect)


def assess(ch, ciks: set[int]) -> int:  # pragma: no cover - network
    """The half that costs money: read what is new, then these companies."""
    ask, judge = pr.claude(), pr.jev()
    if judge is None:
        raise RuntimeError("no second reader: nobody asked, or TYPESAFE_API_KEY is not set")
    n, failed = 0, None
    try:
        n = read_events(ch, ask, judge, policy.text_of)
    except Exception as e:  # noqa: BLE001 - companies are still read against what is known
        log.error("policy: measures: %s: %s", type(e).__name__, e)
        failed = e
    n += update_impacts(ch, ask, datetime.now(UTC).date(), reports, ciks)
    if failed:
        raise failed
    return n


if __name__ == "__main__":  # pragma: no cover
    from src.ai import on_demand
    from src.cli import _ch_client

    logging.basicConfig(level=logging.INFO)
    client = _ch_client()
    if sys.argv[1:]:
        ciks = {
            int(c)
            for (c,) in client.query(
                "SELECT DISTINCT cik FROM company_profiles WHERE symbol IN {s:Array(String)}",
                parameters={"s": [a.upper() for a in sys.argv[1:]]},
            ).result_rows
        }
        with on_demand() as spent:
            print(assess(client, ciks), f"${spent.usd:.2f}")
    else:
        print(run(client))
