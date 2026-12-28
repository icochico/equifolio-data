"""Metric lineage: trace a served value back to the filing it came from.

For a (symbol, metric) this answers: what is the value, what formula produced it,
which standardized facts fed that formula, and for each fact — the number, the
source us-gaap tag, the period it covers, and the date it was filed with the SEC.

That is the "auditable" half of the product: a customer can reconcile any number
against the underlying EDGAR filing instead of trusting a black box.

`build_explanation` is pure (takes already-fetched rows); the route supplies them.
"""
from __future__ import annotations

import functools
import glob
import os

import yaml

_REG_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "registry")


@functools.lru_cache(maxsize=1)
def _registry() -> dict[str, dict]:
    """metric id -> raw registry entry (formula, inputs, unit, tier, definition)."""
    out: dict[str, dict] = {}
    for path in sorted(glob.glob(os.path.join(_REG_DIR, "*.yaml"))):
        if os.path.basename(path) == "facts.yaml":
            continue
        for d in yaml.safe_load(open(path)) or []:
            if isinstance(d, dict) and "id" in d:
                out[d["id"]] = d
    return out


def fact_inputs(metric: str) -> list[str]:
    """Standardized fact names a metric consumes, following metric->metric refs one
    level (e.g. free_cash_flow -> operating_cash_flow, capex)."""
    reg = _registry()
    entry = reg.get(metric)
    if not entry:
        return []
    facts: list[str] = []
    for i in entry.get("inputs") or []:
        if "fact" in i:
            facts.append(i["fact"])
        elif "metric" in i:
            for sub in reg.get(i["metric"], {}).get("inputs") or []:
                if "fact" in sub:
                    facts.append(sub["fact"])
    seen: set[str] = set()
    return [f for f in facts if not (f in seen or seen.add(f))]


#: What an Up-C's figures read beside the metric's own facts: the whole
#: company's income and the partners' part of its equity (executors.UP_C_SQL).
UP_C_FACTS = {
    "net_margin": ("profit_loss",),
    "roa": ("profit_loss",),
    "roe": ("profit_loss", "minority_interest", "redeemable_noncontrolling_interest"),
    "price_to_book": ("minority_interest", "redeemable_noncontrolling_interest"),
}


def build_explanation(symbol: str, metric: str, value_row, fact_rows) -> dict:
    """Assemble the lineage payload.

    value_row: (dt, value, period_type) or None.
    fact_rows: [(field, value, period_end, filed, tag[, cik])] — the facts behind it.
    """
    entry = _registry().get(metric, {})

    def _url(cik, tag=None) -> str:
        # A prospectus's figure (prospectus_financials.bridge) links to the
        # prospectus itself: the 10-K and 10-Q list below does not hold it.
        if cik and tag and tag.startswith("prospectus:"):
            acc = tag.split(":")[1].replace("-", "")
            return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"
        # The filer's CIK, which a successor or a second listing of the
        # issuer cannot be confused with; the ticker where none is recorded.
        who = int(cik) if cik else symbol.upper()
        return (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                f"&CIK={who}&type=10-&dateb=&owner=include&count=10")

    sources = [
        {"fact": f, "value": v, "period_end": str(pe), "filed": str(fd),
         "source_tag": tag or None, "filing_url": _url(rest[0] if rest else None, tag)}
        for f, v, pe, fd, tag, *rest in fact_rows
    ]
    filed_dates = [s["filed"] for s in sources if s["filed"]]
    return {
        "symbol": symbol.upper(),
        "metric": metric,
        "name": entry.get("name", metric),
        "value": (value_row[1] if value_row else None),
        "as_of": (str(value_row[0]) if value_row else None),
        "period_type": (value_row[2] if value_row else None),
        # A trailing-year value stored on the quarterly grid says which year.
        "window": (f"trailing twelve months to {value_row[0]}"
                   if value_row and entry.get("window") == "ttm" else None),
        "unit": entry.get("unit"),
        "tier": entry.get("tier"),
        "definition": entry.get("definition"),
        "formula": entry.get("formula"),
        "inputs": fact_inputs(metric),
        "sources": sources,
        # the newest filing any input came from = when this value became knowable
        "as_reported_filed": (max(filed_dates) if filed_dates else None),
    }
