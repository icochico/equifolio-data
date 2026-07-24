"""Aggregate platform stats for the ops dashboard: catalog size, metric coverage,
per-table row counts, and job health. Reads ClickHouse (serving) + Postgres (jobs).
"""
from __future__ import annotations


def _scalar(client, sql: str, default=0):
    try:
        rows = client.query(sql).result_rows
        return rows[0][0] if rows and rows[0][0] is not None else default
    except Exception:  # noqa: BLE001 - a missing table shouldn't break the dashboard
        return default


def build_stats(client, conn) -> dict:
    from src.api import catalog
    from src.db import pg
    from src.load.clickhouse import DATASET_TABLE

    cat = catalog.catalog()
    scores = sum(1 for m in cat.values() if m["category"] == "scores")

    metrics_with_data = _scalar(client, "SELECT count(DISTINCT metric) FROM metric_values")
    symbols = _scalar(client, "SELECT count(DISTINCT symbol) FROM metric_values WHERE symbol != ''")
    mv_rows = _scalar(client, "SELECT count() FROM metric_values")
    latest = _scalar(client, "SELECT toString(max(dt)) FROM metric_values", "")

    top: list[dict] = []
    try:
        for metric, n, syms in client.query(
            "SELECT metric, count() AS n, count(DISTINCT symbol) AS s "
            "FROM metric_values GROUP BY metric ORDER BY s DESC, n DESC LIMIT 30"
        ).result_rows:
            top.append({"metric": metric, "rows": int(n), "symbols": int(syms)})
    except Exception:  # noqa: BLE001
        pass

    tables = {t: _scalar(client, f"SELECT count() FROM {t}", None)
              for t in sorted(set(DATASET_TABLE.values()) | {"metric_values", "shares_outstanding"})}

    return {
        "catalog": {"total": len(cat), "scores": scores},
        "coverage": {
            "metrics_with_data": metrics_with_data,
            "symbols": symbols,
            "metric_values_rows": mv_rows,
            "latest_dt": latest,
            "pct": round(100 * metrics_with_data / max(len(cat), 1), 1),
        },
        "tables": tables,
        "top_metrics": top,
        "jobs": pg.job_status(conn),
    }
