"""Read the stored accuracy audit (`audit_findings`) for the admin API."""
from __future__ import annotations

import json


def _runs(client, run_date: str | None) -> tuple[str | None, str | None]:
    """The run asked for (else the latest) and the one before it."""
    dates = [str(r[0]) for r in client.query(
        "SELECT DISTINCT run_date FROM audit_findings ORDER BY run_date DESC").result_rows]
    if run_date:
        dates = [d for d in dates if d <= run_date]
    return (dates[0] if dates else None, dates[1] if len(dates) > 1 else None)


def latest(client, run_date: str | None = None) -> dict:
    current, previous = _runs(client, run_date)
    if current is None:
        return {"run_date": None, "previous_run_date": None, "checks": []}
    counts = {d: {c: (n, s) for c, n, s in client.query(
        "SELECT check_id, count(), uniqExact(symbol) FROM audit_findings "
        "WHERE run_date = {d:Date} GROUP BY check_id", parameters={"d": d}).result_rows}
        for d in (current, previous) if d}
    now, before = counts[current], counts.get(previous, {})
    checks = [{"check": c, "findings": n, "symbols": s,
               "previous": before.get(c, (None, None))[0]}
              for c, (n, s) in sorted(now.items(), key=lambda kv: -kv[1][0])]
    checks += [{"check": c, "findings": 0, "symbols": 0, "previous": n}
               for c, (n, _) in before.items() if c not in now]
    return {"run_date": current, "previous_run_date": previous, "checks": checks}


def findings(client, check: str, *, limit: int = 50, run_date: str | None = None) -> dict:
    current, _ = _runs(client, run_date)
    rows = []
    if current:
        rows = client.query(
            "SELECT symbol, field, period_end, detail FROM audit_findings "
            "WHERE run_date = {d:Date} AND check_id = {c:String} "
            "ORDER BY symbol, field, period_end LIMIT {n:UInt32}",
            parameters={"d": current, "c": check, "n": limit}).result_rows
    return {"run_date": current, "check": check,
            "findings": [{"symbol": s, "field": f, "period_end": pe, **json.loads(d)}
                         for s, f, pe, d in rows]}
