"""The market snapshot's volatility needs returns, not the ratings' facts."""
from __future__ import annotations

from datetime import date

import pytest

pl = pytest.importorskip("polars")

from src.transform.ratings import features as F  # noqa: E402
from src.transform.ratings import prices as P  # noqa: E402


def test_the_returns_store_reads_only_what_returns_need(monkeypatch):
    """load_store read every ratio from metric_values, all financials_std
    fields, guidance, profiles and ADR ratios, and the snapshot then used only
    the share counts and prices behind store.returns()."""
    seen: list[str] = []

    def frame(ch, sql, params=None):
        seen.append(sql)
        if "FROM financials_std" in sql:
            assert params["f"] == F.SHARE_FIELDS
            return pl.DataFrame({"symbol": ["A"], "source": ["fs"], "period_type": ["quarterly"],
                                 "dt": [date(2026, 6, 30)], "metric": ["shares_outstanding"],
                                 "val": [10.0], "known": [date(2026, 8, 1)]})
        return pl.DataFrame({"symbol": ["A"], "dt": [date(2026, 1, 2)], "ratio": [2.0]})

    class Ch:
        def query(self, sql, parameters=None):
            seen.append(sql)
            return type("R", (), {"result_rows": []})()

    monkeypatch.setattr(F, "_frame", frame)
    monkeypatch.setattr(P, "load_monthly", lambda ch, since: pl.DataFrame(schema=P.MONTHLY_SCHEMA))
    monkeypatch.setattr(P, "load_jumps", lambda ch, since: (pl.DataFrame(schema=P.JUMPS_SCHEMA),
                                                           pl.DataFrame(schema=P.IEX_MONTHS_SCHEMA)))
    store = F.load_returns_store(Ch(), date(2025, 10, 1))
    for table in ("metric_values", "company_guidance", "company_profiles", "adr_ratios"):
        assert not any(table in s for s in seen), table
    assert store.facts["metric"].to_list() == ["shares_outstanding"]
    assert store.facts.schema["value"] == pl.Float64
    store.returns()
