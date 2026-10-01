"""Which company each of a venture fund's holding vehicles is invested in.

The Fundrise Innovation Fund holds Anthropic through "SaxeCap Advisors VIII,
LP", "HOF Capital AG Follow On, LLC" and "AI Access 12, LLC", and its N-PORT
says only that: the vehicle's name, its value and "Other-Portfolio Company".
Its shareholder report (N-CSR, N-CSRS) says the rest — the schedule of
investments lists "Anthropic, PBC … Co-Investment Vehicles $112,418" — but not
which vehicles. Their values do: 56,388 + 36,029 + 20,000 = 112,417, to the
rounding of a report in thousands.

So the resolver reads the schedule's vehicle rows, takes the fund's N-PORT
positions for the same date that no schedule row names, and matches each row to
the smallest set of positions whose values add up to it. A match is kept only
when it is the one set that fits.

Vehicles are renamed between filings ("DBH1 LP" in March is "AI Growth GRT,
LLC" in June, at the same $72,479,780). A later position whose value equals a
resolved one's to the dollar inherits its company.

Funds that name the company in the vehicle's own title ("DXYZ SpaceX I LLC
(economic exposure to …)") need none of this: `private_companies` reads it.
"""
from __future__ import annotations

import html
import itertools
import os
import re
from pathlib import Path

from src.transform.private_companies import company_key, company_of

DATASET = "fund_vehicles"
COLUMNS = ("fund_series_id", "holding_cusip", "vehicle", "company", "method", "period_end")

_VEHICLE_TYPE = r"(?:Co-Investment Vehicles?|SPVs?|Special Purpose Vehicles?)"
#: The end of one schedule row: footnote marks, shares (or N/A), security type,
#: value in thousands, percent of net assets. The name is whatever precedes it,
#: back to the previous row's end — found by position rather than by the regex,
#: because a lazy name group backtracks quadratically over a long report.
_ROW_TAIL = re.compile(
    r"\s(?:\(\d+\))+\s(?:(?P<par>N/A|[\d,]+)\s(?P<type>[A-Za-z][^$%\d]{0,60}?)\s)?"
    r"\$?\s?(?P<value>\d{1,3}(?:,\d{3})*)\s(?P<pct>\d+(?:\.\d+)?)\s?%"
)
#: The longest name a row can have; a heading that runs into it is trimmed later.
_NAME_MAX = 160
#: Headings that run into the first row of a section once the layout is gone.
_HEADING = re.compile(r".*\b(?:Net Assets|Continued\)?|Portfolio Companies)\s+", re.S)


def report_text(doc: str) -> str:
    """A shareholder report's HTML as one line of text, with the number
    fragments PDF-to-HTML conversion leaves ("84,16 3", "16. 5 %") rejoined."""
    t = re.sub(r"<[^>]+>", " ", doc)
    t = html.unescape(t).replace("‌", "").replace("\xa0", " ")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(\d) ?\. (\d)", r"\1.\2", t)
    t = re.sub(r"(\d) ,(\d)", r"\1,\2", t)
    # A thousands group split in two: "84,16 3" -> "84,163".
    t = re.sub(r"(?<=,)(\d{1,2}) (\d{1,2})\b", lambda m: m[1] + m[2] if len(m[1] + m[2]) == 3 else m[0], t)
    return t


def schedule_rows(text: str, names: set[str] = frozenset()) -> list[dict]:
    """Every row of the schedule of investments (and the top-ten table) that
    has a value: name, security type, value in dollars.

    `names` are company names known from elsewhere (the fund's N-PORT), which
    help separate a section heading from the first row under it.
    """
    rows = []
    for m in _ROW_TAIL.finditer(text):
        before = text[max(0, m.start() - _NAME_MAX):m.start()]
        # Back to the previous row's "%" or a "$", whichever is nearer.
        cut = max(before.rfind("%"), before.rfind("$"))
        name = _HEADING.sub("", before[cut + 1:]).strip(" ,")
        if not name:
            continue
        rows.append({"name": name, "type": (m["type"] or "").strip(),
                     "value": int(m["value"].replace(",", "")) * 1000})
    # A section's first row carries its heading ("Artificial Intelligence
    # Anthropic, PBC"); trim it to the longest tail that some other row, or the
    # N-PORT, names on its own.
    known = {company_key(r["name"]) for r in rows} | {company_key(n) for n in names}
    for r in rows:
        words = r["name"].split()
        for i in range(1, len(words)):
            if company_key(" ".join(words[i:])) in known:
                r["name"] = " ".join(words[i:])
                break
    return rows


def match_vehicles(vehicle_rows: list[dict], positions: list[dict], max_set: int = 4) -> dict[str, str]:
    """{holding_cusip: company} for the positions behind each vehicle row.

    `vehicle_rows` are the schedule's rows for a company held through
    vehicles; `positions` the N-PORT positions no schedule row names. A row
    is matched to the smallest set of unclaimed positions whose values sum to
    it within the report's rounding, and only when exactly one set fits.
    """
    out: dict[str, str] = {}
    free = list(positions)
    for row in sorted(vehicle_rows, key=lambda r: -r["value"]):
        for size in range(1, max_set + 1):
            # Each value in thousands is rounded, so a sum of n can be n/2 out.
            tol = 500 * size + 1000
            fits = [c for c in itertools.combinations(free, size)
                    if abs(sum(p["value"] for p in c) - row["value"]) <= tol]
            if len(fits) == 1:
                for p in fits[0]:
                    out[p["holding_cusip"]] = company_of(row["name"])
                    free.remove(p)
                break
            if fits:
                break  # ambiguous: leave this row unresolved rather than guess
    return out


def resolve(text: str, positions: list[dict]) -> dict[str, str]:
    """Vehicles resolved from one report and the fund's positions on its date."""
    rows = schedule_rows(text, {company_of(p["issuer"], p.get("title", "")) for p in positions})
    vehicles = [r for r in rows if re.fullmatch(_VEHICLE_TYPE, r["type"], re.I)]
    named = {company_key(company_of(r["name"])) for r in rows}
    # A position that is itself a company in the schedule is not a vehicle.
    anonymous = [p for p in positions if company_key(company_of(p["issuer"], p.get("title", ""))) not in named]
    return match_vehicles(vehicles, anonymous)


def carry_forward(resolved: list[dict], later: list[dict]) -> list[dict]:
    """Later positions that are a resolved vehicle under a new name: the same
    fund and, to the dollar, the same value."""
    by_value = {(r["fund_series_id"], round(r["value"])): r["company"] for r in resolved}
    out = []
    for p in later:
        company = by_value.get((p["fund_series_id"], round(p["value"])))
        if company:
            out.append({"fund_series_id": p["fund_series_id"], "holding_cusip": p["holding_cusip"],
                        "vehicle": p["issuer"], "company": company, "method": "same-value",
                        "period_end": p["period_end"]})
    return out


def ingest(ch, as_of: str, data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Resolve the vehicles of every private-markets fund and write them to silver."""
    import polars as pl

    from src.ingest import nport_edgar, sec

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    out_rows: list[dict] = []
    for series, cik, _latest in nport_edgar.private_funds(ch):
        try:
            reports = [f for form in ("N-CSR", "N-CSRS") for f in sec.recent_filings(cik, form, limit=2)]
            if not reports:
                continue
            report = max(reports, key=lambda f: f["report_date"])
            positions = [
                {"holding_cusip": (c.decode() if isinstance(c, bytes) else c).strip("\x00 "), "issuer": i, "title": t, "value": v, "period_end": str(pe),
                 "fund_series_id": series}
                for c, i, t, v, pe in ch.query(
                    "SELECT holding_cusip, issuer, title, value, period_end FROM etf_holdings FINAL "
                    "WHERE fund_series_id = {s:String} AND period_end >= {d:Date} AND asset_cat != 'STIV'",
                    parameters={"s": series, "d": report["report_date"]}).result_rows
            ]
            on_date = [p for p in positions if p["period_end"] == report["report_date"]]
            if not on_date:
                continue
            text = report_text(sec.get_text(sec.doc_url(cik, report["accession"], report["primary_doc"])))
            found = resolve(text, on_date)
            resolved = [{**p, "company": found[p["holding_cusip"]]} for p in on_date if p["holding_cusip"] in found]
            out_rows += [{"fund_series_id": series, "holding_cusip": p["holding_cusip"], "vehicle": p["issuer"],
                          "company": p["company"], "method": "report-value", "period_end": p["period_end"]}
                         for p in resolved]
            later = [p for p in positions if p["period_end"] > report["report_date"] and p["holding_cusip"] not in found]
            out_rows += carry_forward(resolved, later)
            print(f"[fund-vehicles] {series}: {len(resolved)} vehicles from {report['accession']}", flush=True)
        except Exception as exc:  # noqa: BLE001 - one fund is not the run
            print(f"[fund-vehicles] {series} (CIK {cik}): {str(exc)[:120]}", flush=True)
    out = Path(data_dir) / "silver" / DATASET / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    pl.DataFrame(out_rows, schema={c: pl.Utf8 for c in COLUMNS}).write_parquet(tmp)
    os.replace(tmp, out)
    return len(out_rows)
