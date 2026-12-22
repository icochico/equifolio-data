"""Map each company's revenue lines onto the shared market list.

The lines are the ones the revenue-breakdown page shows for the latest fiscal
year (`annual_split`): its more telling split, products or segments, with
subtotals, repeats and eliminations already out. A small model is shown them
with the company's business description and answers {line: market}. The answer
is kept only if `mapping_checks` passes, then hand-set overrides
(metrics/config/market_overrides.yaml) are applied on top.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

import yaml

from src.transform.market_map import MARKET_GLOSS, MARKETS, mapping_checks

log = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"
_OVERRIDES = Path(__file__).resolve().parents[2] / "metrics" / "config" / "market_overrides.yaml"
#: The one line of a company whose filing gives no usable split.
WHOLE = "All revenue"
#: Revenue the split leaves unnamed counts as Unsplit past this share.
UNNAMED = 0.02

PROMPT = """You map a company's reported revenue lines onto a fixed list of markets, so that
companies can be compared by the markets they earn in.

Markets (name: what it covers):
{markets}

Company: {company}
Business description: {description}

Revenue lines (share of revenue):
{labels}

Rules:
- Judge a line by what is sold and to whom, using the description. A line that names a place,
  a customer group or a kind of sale ("Americas", "Products", "Royalty") takes the market the
  company's business there is in.
- Use "Unsplit" for a line that adds together sizeable businesses in different markets (a chip
  maker's one segment selling data center, phone and broadband chips). When about three quarters
  or more of a line is in one market, use that market.
- Use "Other" only for a line that fits no listed market.

Answer with only a JSON object mapping every revenue line, spelled exactly as given (without
its share), to one market name from the list."""


class Split(NamedTuple):
    """One fiscal year's revenue by line. `kind` is product, segment, or whole
    (no usable split: one line, `WHOLE`)."""
    kind: str
    lines: list[tuple[str, float]]
    total: float
    period_end: date
    currency: str


def annual_split(year: dict | None) -> Split | None:
    """The split to map, from `revenue_breakdown.summary`'s latest `year`."""
    if not year or not year["revenue"] or year["revenue"] <= 0:
        return None
    total, kind = float(year["revenue"]), year["business"]
    if kind is None:
        return Split("whole", [(WHOLE, total)], total, year["period_end"], year["currency"])
    lines: dict[str, float] = {}
    for i in year["splits"][kind]["items"]:
        lines[i["name"]] = lines.get(i["name"], 0.0) + float(i["revenue"])
    return Split(kind, list(lines.items()), total, year["period_end"], year["currency"])


def propose(company: str, description: str, lines: list[tuple[str, float]],
            llm: Callable[[str], str]) -> dict[str, str]:
    """{line: market} as the model answers; {} when the answer is not JSON."""
    total = sum(v for _, v in lines) or 1.0
    prompt = PROMPT.format(markets="\n".join(f"- {m}: {g}" for m, g in MARKET_GLOSS.items()),
                           company=company, description=description[:6000],
                           labels="\n".join(f"- {x} ({v / total:.0%})" for x, v in lines))
    text = re.sub(r"^```(?:json)?|```$", "", llm(prompt).strip(), flags=re.M).strip()
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def anthropic_llm() -> Callable[[str], str]:  # pragma: no cover - network
    from src.ingest import sixk_images

    api = sixk_images.client()
    if api is None:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")

    def call(prompt: str) -> str:
        resp = api.messages.create(
            model=MODEL, max_tokens=8000,
            messages=[{"role": "user", "content": prompt}])
        return next((b.text for b in resp.content if b.type == "text"), "")

    return call


def load_overrides(path: Path | None = None) -> dict[int, dict[str, str]]:
    raw = yaml.safe_load((path or _OVERRIDES).read_text()) or {}
    return {int(c): {str(k): str(v) for k, v in m.items()} for c, m in raw.items()}


def read_years(rows: list[tuple]) -> dict[int, dict]:
    """{cik: the latest fiscal year of `revenue_breakdown.summary`} from rows
    of `queries.overlap_annual_breakdown`."""
    from src.transform.revenue_breakdown import Filing, Row, summary

    filings: dict[int, dict[str, Filing]] = {}
    labels: dict[int, dict[str, str]] = {}
    for cik, acc, form, filed, label, *fields in rows:
        row = Row(*fields)
        by_acc = filings.setdefault(int(cik), {})
        by_acc.setdefault(acc, Filing(acc, form, filed, [])).rows.append(row)
        if label:
            labels.setdefault(int(cik), {}).setdefault(row.member, label)
    out = {cik: summary(list(f.values()), labels.get(cik, {}))["year"]
           for cik, f in filings.items()}
    return {cik: y for cik, y in out.items() if y}


def _split(ch, cik: int) -> Split | None:
    from src.api import queries

    sql, params = queries.overlap_annual_breakdown([cik])
    return annual_split(read_years(ch.query(sql, parameters=params).result_rows).get(cik))


def map_company(ch, cik: int, llm: Callable[[str], str],
                overrides_path: Path | None = None, split: Split | None = None) -> str:
    """"mapped", "no_segment_data" or "failed" (nothing written)."""
    split = split or _split(ch, cik)
    if split is None:
        return "no_segment_data"
    labels = [x for x, _ in split.lines]
    info = ch.query(
        "SELECT symbol, description FROM company_narrative FINAL WHERE cik = %(cik)s "
        "ORDER BY filed DESC LIMIT 1", parameters={"cik": cik}).result_rows
    symbol, description = info[0] if info else (str(cik), "")
    # A second try: the model now and then misspells a line or a market.
    for _ in range(2):
        mapping = propose(symbol, description, split.lines, llm)
        if mapping_checks(labels, mapping):
            break
    else:
        log.warning("segment-markets: cik %s: proposal failed the checks, nothing written", cik)
        return "failed"
    source = {label: "llm" for label in labels}
    for label, market in load_overrides(overrides_path).get(cik, {}).items():
        if label in source and market in MARKETS:
            mapping[label] = market
            source[label] = "override"
    ts = datetime.now(UTC).replace(tzinfo=None)
    ch.insert("segment_markets",
              [[cik, label, split.kind, mapping[label], source[label], ts] for label in labels],
              column_names=["cik", "label", "kind", "market", "source", "computed_at"])
    return "mapped"


def map_changed(ch, llm: Callable[[str], str], max_consecutive_failures: int = 20) -> int:
    """Map every company whose split labels have no row yet; how many were mapped.

    One company's error (an API error, a rate limit) is logged and counted as
    failed; the run stops after `max_consecutive_failures` failures in a row."""
    done: dict[int, set[tuple[str, str]]] = {}
    for cik, kind, label in ch.query(
            "SELECT cik, kind, label FROM segment_markets FINAL").result_rows:
        done.setdefault(int(cik), set()).add((kind, label))
    counts = {"mapped": 0, "failed": 0, "no_segment_data": 0}
    streak = 0
    for (cik,) in ch.query(
            "SELECT DISTINCT cik FROM revenue_breakdown WHERE months = 12 "
            "AND filed >= today() - 800").result_rows:
        cik = int(cik)
        try:
            split = _split(ch, cik)
            if split is not None and all(
                    (split.kind, x) in done.get(cik, ()) for x, _ in split.lines):
                continue
            outcome = map_company(ch, cik, llm, split=split) if split else "no_segment_data"
        except Exception as e:
            log.warning("segment-markets: cik %s: %s: %s", cik, type(e).__name__, e)
            outcome = "failed"
        counts[outcome] += 1
        streak = streak + 1 if outcome == "failed" else 0
        if streak >= max_consecutive_failures:
            log.error("segment-markets: stopped after %d consecutive failures", streak)
            break
    log.info("segment-markets: mapped %d, failed %d, no segment data %d",
             counts["mapped"], counts["failed"], counts["no_segment_data"])
    return counts["mapped"]
