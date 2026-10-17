"""Data-quality checks over materialized metric_values.

Two kinds of finding:
- out_of_range: a metric's latest value falls outside a plausible band (e.g. a
  margin > 100%, a negative ratio that should be positive). Catches the kind of
  bad data the pipeline can silently produce (e.g. a YTD/quarterly mixup).
- staleness: the newest metric data is older than a freshness threshold.

Bands are deliberately wide — this flags the absurd, not the merely unusual.
Read-only; surfaced via /v1/admin/quality and the dashboard.
"""
from __future__ import annotations

from src.api import queries

# metric -> (low, high) plausible band for a latest value. Margins/ratios are in
# percent (matching the registry unit fix). Absent metrics are not range-checked.
BANDS: dict[str, tuple[float, float]] = {
    "gross_margin": (-50, 100), "operating_margin": (-100, 100),
    "net_margin": (-200, 100), "ebit_margin": (-100, 100), "ebitda_margin": (-100, 100),
    "fcf_margin": (-200, 100), "effective_tax_rate": (-1, 1),
    "roe": (-500, 500), "roa": (-200, 200), "roic": (-500, 500), "roce": (-500, 500),
    "current_ratio": (0, 100), "quick_ratio": (0, 100), "cash_ratio": (0, 100),
    "debt_to_equity": (-100, 100), "gross_profit_calc": (0, 1e13),
    "piotroski_f_score": (0, 9), "dividend_payout_ratio": (-50, 500),
}

STALE_DAYS = 45  # fundamentals refresh at least quarterly; >45d newest = stale


def range_findings(rows: list[tuple]) -> list[dict]:
    """rows = (symbol, metric, value) latest values -> out-of-range findings."""
    out: list[dict] = []
    for symbol, metric, value in rows:
        band = BANDS.get(metric)
        if band is None or value is None:
            continue
        lo, hi = band
        if value < lo or value > hi:
            out.append({"kind": "out_of_range", "symbol": symbol, "metric": metric,
                        "value": value, "band": [lo, hi]})
    return out


def staleness_finding(latest_dt: str | None, today: str, threshold_days: int = STALE_DAYS) -> dict | None:
    if not latest_dt:
        return {"kind": "staleness", "detail": "no metric data at all"}
    from datetime import date

    try:
        age = (date.fromisoformat(today) - date.fromisoformat(latest_dt[:10])).days
    except ValueError:
        return None
    if age > threshold_days:
        return {"kind": "staleness", "latest_dt": latest_dt, "age_days": age,
                "threshold_days": threshold_days}
    return None


def build_report(client, today: str | None = None) -> dict:
    from datetime import UTC, datetime

    today = today or datetime.now(UTC).date().isoformat()

    def _rows(sql):
        try:
            return client.query(sql).result_rows
        except Exception:  # noqa: BLE001
            return []

    metrics = ", ".join(f"'{m}'" for m in BANDS)
    latest = _rows(
        f"SELECT symbol, metric, argMax(value, {queries.LATEST}) AS v FROM metric_values "
        f"WHERE metric IN ({metrics}) AND symbol != '' AND {queries._latest_grid()} GROUP BY symbol, metric")
    findings = range_findings(latest)

    row = _rows("SELECT toString(max(dt)) FROM metric_values")
    latest_dt = row[0][0] if row and row[0][0] else None
    stale = staleness_finding(latest_dt, today)
    if stale:
        findings.append(stale)

    by_kind: dict[str, int] = {}
    for f in findings:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    return {"checked": len(latest), "finding_count": len(findings),
            "by_kind": by_kind, "findings": findings[:200]}
