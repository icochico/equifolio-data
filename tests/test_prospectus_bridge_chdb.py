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
