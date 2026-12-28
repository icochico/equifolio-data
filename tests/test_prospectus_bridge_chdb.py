"""The prospectus bridge against a real ClickHouse engine (chdb): what it
writes into financials_std, how a re-run replaces it, how the company's own
XBRL takes over, and that the share count reaches `cover_shares` and market
value. Anthropic's figures, from its 424B4 and the closing 8-K."""
from __future__ import annotations

import re
import types
from datetime import date, datetime

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402
from src.load import compute as C  # noqa: E402
from src.transform import prospectus_financials as pf  # noqa: E402

ACC = "0001628280-26-074944"
IPO = date(2026, 11, 19)
CIK = 2130357
SHARES = 12_519_801_316

#: financials_std as deployed (002_gold, 004_lineage, 020_financials_first_filed).
_DDL = [
    # 042_prospectus_financials.
    "CREATE TABLE prospectus_financials (symbol LowCardinality(String), cik UInt64, "
    "accession String, ipo_date Date, source LowCardinality(String), period_end Date, "
    "months UInt8, period_type LowCardinality(String), field LowCardinality(String), "
    "value Float64, filed Date, first_filed Date, as_of Date, "
    "ingested_at DateTime DEFAULT now()) ENGINE = ReplacingMergeTree(as_of) "
    "ORDER BY (symbol, field, period_type, period_end)",
    "CREATE TABLE financials_std (symbol LowCardinality(String), cik UInt64, "
    "statement LowCardinality(String), period_end Date, period_type LowCardinality(String), "
    "fy UInt16, fp LowCardinality(String), field LowCardinality(String), value Float64, "
    "filed Date, "
    "map_version LowCardinality(String), ingested_at DateTime DEFAULT now(), "
    "tag LowCardinality(String), first_filed Date DEFAULT filed) "
    "ENGINE = ReplacingMergeTree(ingested_at) "
    "ORDER BY (symbol, statement, period_end, period_type, field, filed)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) "
    "ORDER BY (symbol, dt, kind)",
    "CREATE TABLE company_profiles (symbol LowCardinality(String), fiscal_year_end String, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64, filers UInt32, "
    "spread Float64, source String) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE class_shares (symbol String, cik UInt64, shares Float64, total_shares Float64, "
    "as_of Date) ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
]


def _lit(v) -> str:
    """A value as clickhouse-connect binds it client side."""
    if isinstance(v, str):
        return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"
    if isinstance(v, datetime):
        return f"'{v:%Y-%m-%d %H:%M:%S}'"
    if isinstance(v, date):
        return f"'{v.isoformat()}'"
    if isinstance(v, list):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    if isinstance(v, tuple):
        return "(" + ", ".join(_lit(x) for x in v) + ")"
    return repr(v)


class _Client:
    """The few clickhouse-connect calls the bridge and `clickhouse.load` make."""

    def __init__(self, sess):
        self.sess = sess

    def _bind(self, sql: str, parameters: dict | None) -> str:
        p = parameters or {}
        sql = re.sub(r"%\((\w+)\)s", lambda m: _lit(p[m.group(1)]), sql)
        return re.sub(r"\{(\w+):[\w()]+\}", lambda m: _lit(p[m.group(1)]), sql)

    def query(self, sql, parameters=None):
        t = self.sess.query(self._bind(sql, parameters), "ArrowTable")
        return types.SimpleNamespace(result_rows=[tuple(r.values()) for r in t.to_pylist()])

    def command(self, sql, parameters=None):
        return self.sess.query(self._bind(sql, parameters))

    def insert(self, table, rows, column_names, settings=None):
        vals = ",".join("(" + ",".join("NULL" if v is None else _lit(v) for v in r) + ")"
                        for r in rows)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


@pytest.fixture
def ch():
    from chdb import session as chs
    s = chs.Session()
    for ddl in _DDL:
        s.query(ddl)
    s.query("INSERT INTO company_profiles (symbol, fiscal_year_end) VALUES ('ANT', '1231')")
    yield _Client(s)
    s.close()


def _row(source: str, end: date, months: int, field: str, value: float) -> dict:
    ptype = {12: "annual", 3: "quarterly", 0: "instant"}.get(months, f"ytd{months}")
    return {"symbol": "ANT", "cik": CIK, "accession": ACC, "ipo_date": IPO, "source": source,
            "period_end": end, "months": months, "period_type": ptype, "field": field,
            "value": value, "filed": IPO, "first_filed": IPO}


ANT = [
    _row("424B4", date(2023, 12, 31), 12, "revenue", 41e6),
    _row("424B4", date(2024, 12, 31), 12, "revenue", 386e6),
    _row("424B4", date(2025, 12, 31), 12, "revenue", 4_585e6),
    _row("424B4", date(2025, 12, 31), 12, "net_income", -41_965e6),
    _row("424B4", date(2026, 9, 30), 9, "revenue", 33_242e6),
    _row("424B4", date(2025, 12, 31), 0, "total_assets", 24_661e6),
    _row("424B4", date(2026, 9, 30), 0, "total_assets", 154_320e6),
    _row("424B4", date(2026, 9, 30), 0, "stockholders_equity", -149_873e6),
    _row("424B4 quarterly", date(2025, 12, 31), 3, "revenue", 2_040e6),
    _row("424B4 quarterly", date(2026, 3, 31), 3, "revenue", 4_731e6),
    _row("424B4 quarterly", date(2026, 6, 30), 3, "revenue", 11_555e6),
    _row("424B4 quarterly", date(2026, 9, 30), 3, "revenue", 16_956e6),
    _row("424B4 as adjusted + 8-K option", IPO, 0, "total_assets", 267_049e6),
    _row("424B4 capitalization + 8-K option", IPO, 0, "shares_outstanding", SHARES),
]


def _one(ch, sql: str) -> list[tuple]:
    return ch.query(sql).result_rows


def _statement(ch, statement: str, period: str) -> dict[tuple[str, str], float]:
    sql, params = queries.statements("ANT", statement, period)
    return {(str(pe), f): v for pe, f, v, _ in ch.query(sql, params).result_rows}


def _xbrl(ch, end: str, ptype: str, field: str, value: float, filed: str,
          statement: str = "income"):
    ch.command("INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, "
               "fy, fp, "
               "field, value, filed, map_version, tag, first_filed) VALUES "
               f"('ANT', {CIK}, '{statement}', '{end}', '{ptype}', {end[:4]}, 'FY', '{field}', "
               f"{value}, "
               f"'{filed}', '', 'Revenues', '{filed}')")


def test_statements_serve_the_years_the_prospectus_gives(ch, tmp_path):
    assert pf.bridge(ch, str(tmp_path), ANT, ["ANT"]) > 0
    got = _statement(ch, "income", "annual")
    assert {k: v for k, v in got.items() if k[1] == "revenue"} == {
        ("2025-12-31", "revenue"): 4_585e6, ("2024-12-31", "revenue"): 386e6,
        ("2023-12-31", "revenue"): 41e6}
    assert _statement(ch, "income", "quarterly")[("2026-09-30", "revenue")] == 16_956e6
    assert _statement(ch, "balance", "quarterly")[("2026-09-30", "total_assets")] == 154_320e6
    assert _statement(ch, "balance", "annual")[("2025-12-31", "total_assets")] == 24_661e6
    # Neither the as-adjusted balance nor a year to date is a period.
    assert _one(ch, "SELECT count() FROM financials_std "
                    "WHERE value IN (267049e6, 33242e6)") == [(0,)]


def test_the_silver_part_is_one_file_per_company(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    parts = sorted(p.relative_to(tmp_path).as_posix()
                   for p in tmp_path.rglob("*.parquet"))
    assert parts == ["silver/financials_std/dt=prospectus-ANT/data.parquet"]


def test_a_later_xbrl_filing_wins(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    # The 10-K for 2026 repeats 2025 as a comparative, restated.
    _xbrl(ch, "2025-12-31", "annual", "revenue", 4_600e6, "2027-02-25")
    assert _statement(ch, "income", "annual")[("2025-12-31", "revenue")] == 4_600e6


def test_a_figure_xbrl_already_carries_is_not_bridged_and_its_bridge_row_goes(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    _xbrl(ch, "2025-12-31", "annual", "revenue", 4_600e6, "2027-02-25")
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    rows = _one(ch, "SELECT value, tag FROM financials_std FINAL WHERE period_end = '2025-12-31' "
                    "AND period_type = 'annual' AND field = 'revenue'")
    assert rows == [(4_600e6, "Revenues")]


def test_a_rerun_replaces_the_rows_and_does_not_stack_them(ch, tmp_path):
    first = pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    n = _one(ch, "SELECT count() FROM financials_std")
    assert pf.bridge(ch, str(tmp_path), ANT, ["ANT"]) == 0     # nothing changed, nothing written
    assert _one(ch, "SELECT count() FROM financials_std") == n
    changed = [{**r, "value": 4_590e6} if r["field"] == "revenue" and r["months"] == 12
               and r["period_end"] == date(2025, 12, 31) else r for r in ANT]
    assert pf.bridge(ch, str(tmp_path), changed, ["ANT"]) == first
    assert _one(ch, "SELECT count() FROM financials_std FINAL") == n
    assert _statement(ch, "income", "annual")[("2025-12-31", "revenue")] == 4_590e6


def test_a_field_no_longer_bridged_is_removed(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    _xbrl(ch, "2024-12-31", "annual", "revenue", 386e6, "2027-02-25")
    fewer = [r for r in ANT if r["field"] != "net_income"]
    pf.bridge(ch, str(tmp_path), fewer, ["ANT"])
    assert _one(ch, "SELECT count() FROM financials_std WHERE field = 'net_income'") == [(0,)]
    # The company's own row is not the bridge's to remove.
    assert _one(ch, "SELECT count() FROM financials_std WHERE tag = 'Revenues'") == [(1,)]


def test_a_company_with_nothing_left_to_bridge_loses_its_rows(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    pf.bridge(ch, str(tmp_path), [], ["ANT"])
    assert _one(ch, "SELECT count() FROM financials_std") == [(0,)]
    assert not list(tmp_path.rglob("*.parquet"))


def test_a_company_not_rebuilt_this_run_keeps_its_rows(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    n = _one(ch, "SELECT count() FROM financials_std")
    pf.bridge(ch, str(tmp_path), [], [])
    assert _one(ch, "SELECT count() FROM financials_std") == n


def test_the_validator_does_not_check_the_prospectus_against_itself(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    assert pf._filed_overlaps(ch, "ANT") == {}
    _xbrl(ch, "2025-12-31", "annual", "revenue", 4_600e6, "2027-02-25")
    assert pf._filed_overlaps(ch, "ANT") == {(date(2025, 12, 31), 12, "revenue"): 4_600e6}


def test_cover_shares_reads_the_bridged_count(ch, tmp_path):
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    ch.command(f"CREATE VIEW cover_shares AS {C._COVER_SHARES_SQL}")
    assert _one(ch, "SELECT symbol, known, shares, cover_end FROM cover_shares") == [
        ("ANT", IPO, float(SHARES), IPO)]


def test_market_value_is_struck_on_the_bridged_count(ch, tmp_path):
    from executors import EXECUTORS  # compute put metrics/engine on sys.path
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    ch.command("INSERT INTO price_marks VALUES ('ANT','2026-11-18',100,10,0,'sec_13f'),"
               "('ANT','2026-12-01',150,10,0,'sec_13f')")
    ch.command(f"CREATE VIEW prices AS {C._prices_sql(None, years=0)}")
    ch.command(f"CREATE VIEW fundamentals_snapshot AS {C._fundamentals_snapshot_sql()}")
    ch.command(f"CREATE VIEW cover_shares AS {C._COVER_SHARES_SQL}")
    got = dict(_one(ch, f"SELECT toString(dt), market_cap FROM ({EXECUTORS['market_cap']()}) "
                        "WHERE market_cap IS NOT NULL"))
    # Not before the listing: the count is known from the IPO.
    assert got == {"2026-12-01": 150.0 * SHARES}


def test_a_listing_with_only_bridged_rows_is_still_unfiled(ch, tmp_path):
    # listings looks a company with filed statements up in the weekly bulk
    # archive alone, and one without them live. Anthropic's 424B4 was not in
    # the archive of 16 November: counted as filed by its bridged rows, it
    # would drop out of listings until the next archive.
    from src.transform.listings import FILED_CIKS_SQL
    pf.bridge(ch, str(tmp_path), ANT, ["ANT"])
    assert _one(ch, FILED_CIKS_SQL) == []
    _xbrl(ch, "2026-12-31", "annual", "revenue", 50e9, "2027-02-25")
    assert _one(ch, FILED_CIKS_SQL) == [(CIK, "ANT")]


#: ANT's balance on 30 September 2026 (the F-pages) and as adjusted for the
#: offering and the full exercise of the option (424B4 + closing 8-K), $bn.
SEPT = {"cash_and_equivalents": 95.562, "short_term_investments": 36.283,
        "current_assets": 141.020, "current_liabilities": 11.671, "total_assets": 154.320,
        "total_liabilities": 146.683, "debt_noncurrent": 130.502, "stockholders_equity": -149.873}
ADJUSTED = {"cash_and_equivalents": 208.317, "short_term_investments": 36.283,
            "total_assets": 267.049, "total_liabilities": 125.913, "debt_noncurrent": 109.742,
            "stockholders_equity": 141.100}
#: $1.4T on the accounting count.
PRICE = 111.82


def _valued(ch, tmp_path, adjusted: bool = True):
    """ANT bridged with its September balance and four quarters, its
    as-adjusted balance in prospectus_financials, marked at PRICE."""
    rows = [_row("424B4", date(2026, 9, 30), 0, f, v * 1e9) for f, v in SEPT.items()]
    rows += [_row("424B4 quarterly", date(y, m, d), 3, "revenue", v * 1e9)
             for (y, m, d), v in (((2025, 12, 31), 2.040), ((2026, 3, 31), 4.731),
                                  ((2026, 6, 30), 11.555), ((2026, 9, 30), 16.956))]
    rows.append(_row("424B4 capitalization + 8-K option", IPO, 0, "shares_outstanding", SHARES))
    if adjusted:
        rows += [_row("424B4 as adjusted + 8-K option", IPO, 0, f, v * 1e9)
                 for f, v in ADJUSTED.items()]
    pf.bridge(ch, str(tmp_path), rows, ["ANT"])
    if adjusted:
        ch.command("INSERT INTO prospectus_financials (symbol, cik, accession, ipo_date, source, "
                   "period_end, months, period_type, field, value, filed, first_filed, as_of) "
                   "VALUES " + ",".join(
                       f"('ANT', {CIK}, '{ACC}', '{IPO}', '424B4 as adjusted + 8-K option', "
                       f"'{IPO}', 0, 'instant', '{f}', {v * 1e9}, '{IPO}', '{IPO}', '2026-12-02')"
                       for f, v in ADJUSTED.items()))
    ch.command(f"INSERT INTO price_marks VALUES ('ANT','2026-12-01',{PRICE},10,0,'sec_13f')")
    ch.command(f"CREATE VIEW prices AS {C._prices_sql(None, years=0)}")
    ch.command(f"CREATE VIEW fundamentals_snapshot AS {C._fundamentals_snapshot_sql()}")
    ch.command(f"CREATE VIEW cover_shares AS {C._COVER_SHARES_SQL}")


def _metric(ch, mid: str) -> float | None:
    from executors import EXECUTORS  # compute put metrics/engine on sys.path
    got = _one(ch, f"SELECT {mid} FROM ({EXECUTORS[mid]()}) WHERE dt = '2026-12-01'")
    return got[0][0] if got else None


def test_enterprise_value_is_on_the_balance_after_the_offering(ch, tmp_path):
    _valued(ch, tmp_path)
    assert _metric(ch, "market_cap") == pytest.approx(1_400.0e9, rel=1e-4)
    # 1,400.0 + 109.742 - 208.317 - 36.283, not the September balance's 1,398.7.
    assert _metric(ch, "enterprise_value") == pytest.approx(1_265.142e9, rel=1e-4)
    assert _metric(ch, "price_to_book") == pytest.approx(9.92, abs=0.005)
    assert _metric(ch, "price_to_sales") == pytest.approx(1_400.0 / 35.282, rel=1e-3)


def test_without_an_as_adjusted_balance_the_september_one_stands(ch, tmp_path):
    _valued(ch, tmp_path, adjusted=False)
    assert _metric(ch, "enterprise_value") == pytest.approx(1_398.657e9, rel=1e-4)
    assert _metric(ch, "price_to_book") is None


def test_the_as_adjusted_balance_is_a_snapshot_row_only(ch, tmp_path):
    _valued(ch, tmp_path)
    snap = _one(ch, "SELECT toString(period_end), toString(filed), toString(count_end), "
                    "cash_and_equivalents, stockholders_equity, total_assets, working_capital, "
                    "net_debt, ttm_revenue FROM fundamentals_snapshot WHERE symbol = 'ANT' "
                    "AND period_end >= '2026-09-30' ORDER BY period_end")
    sept, ipo = snap
    # September as filed: its own balance, its own working capital.
    assert sept[:3] == ("2026-09-30", "2026-11-19", "2026-09-30")
    assert sept[3:6] == pytest.approx((95.562e9, -149.873e9, 154.320e9))
    assert sept[6] == pytest.approx((141.020 - 11.671) * 1e9)
    # The listing: the balance after the offering, the same quarters and
    # working capital (the prospectus states no current lines as adjusted).
    assert ipo[:3] == ("2026-11-19", "2026-11-19", "2026-09-30")
    assert ipo[3:6] == pytest.approx((208.317e9, 141.100e9, 267.049e9))
    assert ipo[6] == pytest.approx(sept[6])
    assert ipo[7] == pytest.approx((109.742 - 208.317 - 36.283) * 1e9)
    assert ipo[8] == sept[8] == pytest.approx(35.282e9)
    # financials_std and the statements keep September as filed.
    bal = _statement(ch, "balance", "quarterly")
    assert bal[("2026-09-30", "cash_and_equivalents")] == pytest.approx(95.562e9)
    assert bal[("2026-09-30", "current_assets")] == pytest.approx(141.020e9)
    assert ("2026-11-19", "cash_and_equivalents") not in bal
    assert _one(ch, "SELECT count() FROM financials_std WHERE period_end = '2026-11-19' "
                    "AND field != 'shares_outstanding'") == [(0,)]


def test_a_filing_after_the_listing_takes_over(ch, tmp_path):
    _valued(ch, tmp_path)
    for f, v in (("revenue", 18.0), ("total_assets", 280.0), ("stockholders_equity", 150.0),
                 ("cash_and_equivalents", 200.0)):
        stmt = "income" if f == "revenue" else "balance"
        _xbrl(ch, "2026-12-31", "quarterly", f, v * 1e9, "2027-02-25", statement=stmt)
    ch.command(f"INSERT INTO price_marks VALUES ('ANT','2027-03-01',{PRICE},10,0,'sec_13f')")
    from executors import EXECUTORS
    got = dict(_one(ch, f"SELECT toString(dt), price_to_book FROM "
                        f"({EXECUTORS['price_to_book']()}) WHERE price_to_book IS NOT NULL"))
    assert got["2026-12-01"] == pytest.approx(1_400.0 / 141.1, rel=1e-3)
    assert got["2027-03-01"] == pytest.approx(1_400.0 / 150.0, rel=1e-3)


def test_a_listing_never_bridged_gets_no_as_adjusted_row(ch, tmp_path):
    # A backfilled IPO's prospectus rows are not bridged (bridge_listings),
    # so its filed history is valued as filed.
    ch.command("INSERT INTO prospectus_financials (symbol, cik, accession, ipo_date, source, "
               "period_end, months, period_type, field, value, filed, first_filed, as_of) VALUES "
               "('OLD', 1, 'a', '2019-05-10', '424B4 as adjusted', '2019-05-10', 0, 'instant', "
               "'cash_and_equivalents', 9e9, '2019-05-10', '2019-05-10', '2026-12-02')")
    ch.command("INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, "
               "fy, fp, field, value, filed, map_version, tag, first_filed) VALUES "
               "('OLD', 1, 'income', '2019-03-31', 'quarterly', 2019, 'Q1', 'revenue', 1e9, "
               "'2019-04-20', '', 'Revenues', '2019-04-20'),"
               "('OLD', 1, 'balance', '2019-03-31', 'quarterly', 2019, 'Q1', "
               "'cash_and_equivalents', 1e9, '2019-04-20', '', 'Cash', '2019-04-20')")
    got = _one(ch, f"SELECT toString(period_end), cash_and_equivalents FROM "
                   f"({C._fundamentals_snapshot_sql()}) WHERE symbol = 'OLD'")
    assert got == [("2019-03-31", 1e9)]


def test_a_scoped_snapshot_holds_the_same_rows(ch, tmp_path):
    _valued(ch, tmp_path)
    cols = "toString(period_end), cash_and_equivalents, net_debt, stockholders_equity"
    full = _one(ch, f"SELECT {cols} FROM ({C._fundamentals_snapshot_sql()}) "
                    "WHERE symbol = 'ANT' ORDER BY period_end")
    scoped = _one(ch, f"SELECT {cols} FROM ({C._fundamentals_snapshot_sql(['ANT', 'X'])}) "
                      "ORDER BY period_end")
    assert scoped == full and full[-1][0] == "2026-11-19"
