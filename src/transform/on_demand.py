"""Everything a model reads about one company, when someone asks for it.

`POST /v1/ai/refresh/{symbol}`, behind the app's "Analyze with AI", runs this;
nothing scheduled does (`src/ai.py`). Each step reads only what no earlier run
has read and stores what it finds, so the next person pays only for what is
new. A step that fails is reported and never stops the others.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from src import ai

log = logging.getLogger(__name__)

#: The market's laws are read once, whoever asks: a second press waits for the
#: first and finds them read.
_laws = threading.Lock()
#: The 6-K page budget is one per process.
_reports = threading.Lock()

#: 8-Ks further back than this are not classified for one company's press.
FILING_DAYS = 90
#: Pictured 6-K pages read in one press; the rest wait for the next.
PAGES = 40


def _laws_and_rules(ch, symbol: str, cik: int) -> int:  # pragma: no cover - network
    from src.transform import policy_job

    with _laws:
        return policy_job.assess(ch, {cik})


def _markets(ch, symbol: str, cik: int) -> int:  # pragma: no cover - network
    from src.transform import segment_markets as sm

    return sm.map_new(ch, cik, sm.anthropic_llm())


def _filings(ch, symbol: str, cik: int) -> int:  # pragma: no cover - network
    from src.transform import eightk_classify

    return eightk_classify.classify(ch, _today(), days=FILING_DAYS, cik=cik)


def _foreign_reports(ch, symbol: str, cik: int) -> int:  # pragma: no cover - network
    """A foreign filer's quarters from the 6-Ks code alone could not read."""
    from src.ingest import earnings_dates, sixk_images, sixk_results
    from src.transform.fx import load_from_clickhouse

    data_dir = os.environ.get("DATA_DIR", "./data")
    n = earnings_dates.refresh_one(ch, cik, _today(), data_dir)
    if (symbol,) not in ch.query(sixk_results.TARGETS_SQL).result_rows:
        return n
    with _reports:
        sixk_images.set_budget(PAGES)
        return n + sixk_results.one(ch, load_from_clickhouse(ch), symbol, cik, data_dir, _today())


def _figures(ch, symbol: str, cik: int) -> int:  # pragma: no cover - network
    """The company's statements as the SEC has them now (no model)."""
    from src.audit import displayed

    return displayed.refresh_figures(ch, symbol, cik)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


Step = Callable[[object, str, int], int]
#: The official figures first: everything after is struck on them. Markets
#: before laws: which laws reach a company depends on what it sells.
STEPS: dict[str, Step] = {
    "figures": _figures,
    "markets": _markets,
    "laws": _laws_and_rules,
    "filings": _filings,
    "foreign_reports": _foreign_reports,
}


def refresh(ch, symbol: str, only: set[str] | None = None, steps: dict[str, Step] | None = None) -> dict:
    """Run the steps for one company: what each read, and the cost in dollars."""
    rows = ch.query(
        "SELECT cik FROM company_profiles FINAL WHERE symbol = {symbol:String} AND cik > 0 LIMIT 1",
        parameters={"symbol": symbol},
    ).result_rows
    out: dict = {"symbol": symbol, "steps": {}, "failed": [], "cost_usd": 0.0}
    if not rows:
        return out
    cik = int(rows[0][0])
    with ai.on_demand() as spent:
        for name, step in (steps or STEPS).items():
            if only and name not in only:
                continue
            try:
                out["steps"][name] = step(ch, symbol, cik)
            except Exception as e:  # noqa: BLE001 - the review goes on with what is on file
                log.warning("on demand: %s of %s: %s: %s", name, symbol, type(e).__name__, e)
                out["failed"].append(name)
        out["cost_usd"] = round(spent.usd, 4)
    log.info("on demand: %s", out)
    return out
