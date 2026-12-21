"""Map each company's revenue labels onto the shared market list.

The newest annual filing's product (or segment) split is shown to a small
model with the company's business description; it answers {label: market}.
The answer is kept only if `mapping_checks` passes, then hand-set overrides
(metrics/config/market_overrides.yaml) are applied on top.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from src.transform.market_map import MARKETS, choose_split, mapping_checks

log = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"
_OVERRIDES = Path(__file__).resolve().parents[2] / "metrics" / "config" / "market_overrides.yaml"

PROMPT = """You map a company's reported revenue lines onto a fixed list of markets.

Markets: {markets}
"Unsplit" means a line that spans several markets and cannot be placed in one.

Company: {company}
Business description: {description}

Revenue lines:
{labels}

Answer with only a JSON object mapping every revenue line, spelled exactly as
given, to one market from the list."""


def propose(company: str, description: str, labels: list[str], markets: list[str],
            llm: Callable[[str], str]) -> dict[str, str]:
    """{label: market} as the model answers; {} when the answer is not JSON."""
    prompt = PROMPT.format(markets=", ".join(markets), company=company,
                           description=description[:3000],
                           labels="\n".join(f"- {x}" for x in labels))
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
            model=MODEL, max_tokens=2000, temperature=0,
            messages=[{"role": "user", "content": prompt}])
        return next((b.text for b in resp.content if b.type == "text"), "")

    return call


def load_overrides(path: Path | None = None) -> dict[int, dict[str, str]]:
    raw = yaml.safe_load((path or _OVERRIDES).read_text()) or {}
    return {int(c): {str(k): str(v) for k, v in m.items()} for c, m in raw.items()}


def _split(ch, cik: int) -> tuple[str, list[dict], float] | None:
    """The chosen split of the newest annual filing's latest period, and its total."""
    got = latest_split(ch, cik)
    return got[:3] if got is not None else None


def latest_split(ch, cik: int) -> tuple[str, list[dict], float, date] | None:
    """As `_split`, with the period's end: what the compare-overlap endpoint
    reads, so it uses exactly the labels the mapping job maps."""
    head = ch.query(
        "SELECT accession, period_end FROM revenue_breakdown FINAL "
        "WHERE cik = %(cik)s AND months = 12 ORDER BY filed DESC, period_end DESC LIMIT 1",
        parameters={"cik": cik}).result_rows
    if not head:
        return None
    accession, period_end = head[0]
    rows = [{"kind": k, "label": label, "value": float(v)} for k, label, v in ch.query(
        "SELECT kind, label, value FROM revenue_breakdown FINAL WHERE cik = %(cik)s "
        "AND accession = %(acc)s AND period_end = %(pe)s AND months = 12",
        parameters={"cik": cik, "acc": accession, "pe": period_end}).result_rows]
    chosen = choose_split(rows)
    if chosen is None:
        return None
    kind, split = chosen
    totals = [r["value"] for r in rows if r["kind"] == "total"]
    total = totals[0] if totals else sum(r["value"] for r in split)
    if isinstance(period_end, str):
        period_end = date.fromisoformat(period_end)
    return kind, split, total, period_end


def map_company(ch, cik: int, llm: Callable[[str], str],
                overrides_path: Path | None = None) -> str:
    """"mapped", "no_segment_data" or "failed" (nothing written)."""
    got = _split(ch, cik)
    if got is None:
        return "no_segment_data"
    kind, split, total = got
    labels = [r["label"] for r in split]
    info = ch.query(
        "SELECT symbol, description FROM company_narrative FINAL WHERE cik = %(cik)s "
        "ORDER BY filed DESC LIMIT 1", parameters={"cik": cik}).result_rows
    symbol, description = info[0] if info else (str(cik), "")
    mapping = propose(symbol, description, labels, MARKETS, llm)
    if not mapping_checks(split, mapping, total):
        log.warning("segment-markets: cik %s: proposal failed the checks, nothing written", cik)
        return "failed"
    source = {label: "llm" for label in labels}
    for label, market in load_overrides(overrides_path).get(cik, {}).items():
        if label in mapping and market in MARKETS:
            mapping[label] = market
            source[label] = "override"
    ts = datetime.now(UTC).replace(tzinfo=None)
    ch.insert("segment_markets",
              [[cik, label, kind, mapping[label], source[label], ts] for label in labels],
              column_names=["cik", "label", "kind", "market", "source", "computed_at"])
    return "mapped"


def map_changed(ch, llm: Callable[[str], str], max_consecutive_failures: int = 20) -> int:
    """Map every company whose split labels have no row yet; how many were mapped.

    One company's error (an API error, a rate limit) is logged and counted as
    failed; the run stops after `max_consecutive_failures` failures in a row."""
    done: dict[int, set[str]] = {}
    for cik, label in ch.query("SELECT cik, label FROM segment_markets FINAL").result_rows:
        done.setdefault(int(cik), set()).add(label)
    counts = {"mapped": 0, "failed": 0, "no_segment_data": 0}
    streak = 0
    for (cik,) in ch.query(
            "SELECT DISTINCT cik FROM revenue_breakdown WHERE months = 12").result_rows:
        cik = int(cik)
        try:
            got = _split(ch, cik)
            if got is not None and all(r["label"] in done.get(cik, ()) for r in got[1]):
                continue
            outcome = map_company(ch, cik, llm)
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
