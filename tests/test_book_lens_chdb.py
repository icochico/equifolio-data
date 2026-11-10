"""The book lens built from filed rows (financials_std) in ClickHouse (chdb)."""
from __future__ import annotations

import json
from datetime import date, timedelta

import polars as pl
import pytest

chdb = pytest.importorskip("chdb")

from src.transform import book_lens as B  # noqa: E402

AS_OF = date(2026, 10, 14)
QS = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]


def _rows(sym, ni_q, equity=12e9, preferred=1e9, goodwill=1e9, aoci=None, to_common=None):
    out = []
    for pe in ["2025-06-30"] + QS:
        filed = (date.fromisoformat(pe) + timedelta(days=40)).isoformat()
        bal = {"stockholders_equity": equity, "preferred_stock": preferred, "goodwill": goodwill}
        if aoci is not None:
            bal["aoci"] = aoci
        for f, v in bal.items():
            out.append(f"('{sym}','balance','{pe}','quarterly','{f}',{v},'{filed}')")
        if pe in QS:
            out.append(f"('{sym}','income','{pe}','quarterly','net_income',{ni_q},'{filed}')")
            if to_common is not None:
                out.append(f"('{sym}','income','{pe}','quarterly','net_income_to_common',{to_common},'{filed}')")
    return out


@pytest.fixture(scope="module")
def lens():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS booklens")
    s.query("CREATE DATABASE booklens ENGINE = Atomic")
    s.query("USE booklens")
    s.query("CREATE TABLE financials_std (symbol String, statement String, period_end Date, period_type String, "
            "field String, value Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end)")
    s.query("CREATE TABLE company_profiles (symbol String, sic String, cik UInt32 DEFAULT 0, "
            "fetched_at DateTime DEFAULT now()) "
            "ENGINE=MergeTree ORDER BY symbol")
    rows, profiles = [], []
    for i in range(31):
        rows += _rows(f"B{i:02d}", (0.1 + 0.01 * i) * 1e9)
        profiles.append(f"('B{i:02d}','6022')")
    rows += _rows("PREF", 0.3e9, to_common=0.25e9)
    rows += _rows("LIFE", 0.3e9, aoci=-2e9)
    rows += _rows("NONFIN", 0.3e9)
    # TeraWulf files under 6199 (Finance Services) and mines bitcoin.
    rows += _rows("WULF", 0.3e9)
    profiles += ["('PREF','6022')", "('LIFE','6311')", "('NONFIN','3674')"]
    s.query("INSERT INTO financials_std VALUES " + ",".join(rows))
    s.query("INSERT INTO company_profiles (symbol, sic) VALUES " + ",".join(profiles))
    s.query("INSERT INTO company_profiles (symbol, sic, cik) VALUES ('WULF','6199',1083301)")
    got = [json.loads(l) for l in str(s.query(B.panel_sql(AS_OF.isoformat()), "JSONEachRow")).splitlines() if l]
    sic = B.sic_by_symbol([tuple(json.loads(line).values())
                           for line in str(s.query(B.sic_sql(), "JSONEachRow")).splitlines() if line])
    # 1e9 shares on the traded basis for every bank; ADSB-like basis via market_cap/price.
    syms = [f"B{i:02d}" for i in range(31)] + ["PREF", "LIFE", "NONFIN", "WULF"]
    val = pl.DataFrame({"symbol": syms, "price": [15.0 + i * 0.5 for i in range(len(syms))],
                        "market_cap": [(15.0 + i * 0.5) * 1e9 for i in range(len(syms))]})
    out = B.assemble(got, sic, val, AS_OF)
    return {r["symbol"]: r for r in out.iter_rows(named=True)}


def test_tbvps_takes_preferred_and_goodwill_out(lens):
    assert lens["B00"]["tbvps_common"] == pytest.approx(10.0)


def test_rote_is_on_trailing_income_and_says_its_basis(lens):
    assert lens["B00"]["rote"] == pytest.approx(0.4e9 / 10e9)
    assert lens["B00"]["rote_basis"] == "net_income"
    assert lens["PREF"]["rote_basis"] == "to_common"
    assert lens["PREF"]["rote"] == pytest.approx(1.0e9 / 10e9)


def test_a_listed_non_lender_in_a_bank_sic_gets_no_lens(lens):
    """sic_overrides.yaml: TeraWulf is valued like any other company, not on book."""
    assert "WULF" not in lens


def test_a_fitted_bank_carries_its_justified_multiple(lens):
    assert lens["B05"]["book_lens_cohort"] == "bank" and lens["B05"]["justified_ptb"] > 0
    assert lens["B05"]["book_lens_resid_sd"] >= 0


def test_life_is_on_book_excluding_aoci(lens):
    # 10e9 TCE less -2e9 AOCI: unrealised losses added back -> 12e9.
    assert lens["LIFE"]["book_lens_cohort"] == "life"
    assert lens["LIFE"]["tbvps_common"] == pytest.approx(12.0)
    assert lens["LIFE"]["justified_ptb"] is None  # one life insurer: not fitted


def test_a_non_financial_has_no_lens(lens):
    assert "NONFIN" not in lens
