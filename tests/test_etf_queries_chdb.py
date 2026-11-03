"""The fund queries read only the funds they answer for (DATA-P-01).

`latest` (each fund's newest period) was a GROUP BY over every fund in
`etf_holdings`, joined into every fund query, and `etf_exposure` then scanned
the whole table twice more: 0.8 s on an idle pipeline, 12 s behind a burst of
company pages. Filtered to the requested series, a per-fund query reads only
that fund's key range. The answers must not change: each query is run here
beside the SQL it replaced, frozen below, on the same fixture.
"""
import json
import os

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402
from src.load import migrate  # noqa: E402

DDL_055 = os.path.join(os.path.dirname(migrate.__file__), "..", "db", "clickhouse", "ddl",
                       "055_etf_holdings_projections.sql")

# ── The SQL as it was before DATA-P-01, verbatim ─────────────────────────────
_LATEST = ("SELECT fund_series_id, max(period_end) AS pe "
           "FROM etf_holdings GROUP BY fund_series_id")
_NOT_COLLAPSED = "NOT startsWith(h.holding_cusip, 'N/A') AND h.holding_cusip != '000000000'"
_SERIES_OF = "SELECT series_id FROM fund_tickers WHERE ticker = {symbol:String}"
_RANK = "if(length(ticker) <= 4 AND NOT endsWith(ticker, 'X'), 0, 1) * 100 + length(ticker)"


def _old_etf_holdings(symbol, limit=50):
    return (
        f"WITH latest AS ({_LATEST}) "
        "SELECT h.holding_ticker, h.issuer, h.holding_cusip, h.shares, h.value, "
        "       h.pct, h.period_end, h.fund_name, h.asset_cat, h.title, "
        "       h.fair_value_level, h.restricted, h.country, v.company "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN latest AS l "
        "  ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        "LEFT JOIN (SELECT fund_series_id, holding_cusip, argMax(company, ingested_at) AS company "
        "           FROM fund_vehicles GROUP BY fund_series_id, holding_cusip) AS v "
        "  ON v.fund_series_id = h.fund_series_id AND v.holding_cusip = h.holding_cusip "
        f"WHERE h.fund_series_id IN ({_SERIES_OF}) "
        f"  AND h.asset_cat != 'STIV' AND {_NOT_COLLAPSED} "
        "ORDER BY h.value DESC LIMIT {lim:UInt32}"
    ), {"symbol": symbol.upper(), "lim": limit}


def _old_fund_previous_holdings(symbol):
    return (
        f"WITH latest AS ({_LATEST}), "
        "prev AS (SELECT p.fund_series_id, max(p.period_end) AS pe FROM etf_holdings AS p "
        "         INNER JOIN latest AS l ON l.fund_series_id = p.fund_series_id "
        f"         WHERE p.fund_series_id IN ({_SERIES_OF}) AND p.period_end < l.pe "
        "         GROUP BY p.fund_series_id) "
        "SELECT h.holding_cusip, h.issuer, h.title, h.value, h.shares, h.period_end, v.company "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN prev AS q ON q.fund_series_id = h.fund_series_id AND q.pe = h.period_end "
        "LEFT JOIN (SELECT fund_series_id, holding_cusip, argMax(company, ingested_at) AS company "
        "           FROM fund_vehicles GROUP BY fund_series_id, holding_cusip) AS v "
        "  ON v.fund_series_id = h.fund_series_id AND v.holding_cusip = h.holding_cusip "
        f"WHERE h.asset_cat != 'STIV' AND {_NOT_COLLAPSED}"
    ), {"symbol": symbol.upper()}


def _old_fund_cash(symbol):
    return (
        f"WITH latest AS ({_LATEST}) "
        "SELECT sumIf(h.pct, h.asset_cat = 'STIV') "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN latest AS l "
        "  ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        f"WHERE h.fund_series_id IN ({_SERIES_OF})"
    ), {"symbol": symbol.upper()}


def _old_etf_exposure(symbol, limit=50):
    return (
        f"WITH latest AS ({_LATEST}), "
        "target AS ("
        "    SELECT h.fund_series_id AS sid, h.period_end AS pe, any(h.fund_name) AS fund_name, "
        "           max(h.shares) AS shares, max(h.value) AS value, max(h.pct) AS pct "
        "    FROM etf_holdings AS h "
        "    INNER JOIN latest AS l "
        "      ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        "    WHERE h.holding_ticker = {symbol:String} "
        "    GROUP BY sid, pe "
        "    ORDER BY value DESC LIMIT {lim:UInt32}) "
        "SELECT c.fund_ticker, t.fund_name, t.shares, t.value, t.pct, t.pe, "
        "       r.rank, r.holdings, a.net_assets "
        "FROM target AS t "
        "INNER JOIN ("
        f"    SELECT series_id, argMin(ticker, {_RANK}) AS fund_ticker "
        "    FROM fund_tickers WHERE series_id IN (SELECT sid FROM target) "
        "    GROUP BY series_id) AS c ON c.series_id = t.sid "
        "LEFT JOIN ("
        "    SELECT h.fund_series_id AS sid, "
        "           uniqExactIf(h.holding_cusip, h.pct > p.pct) + 1 AS rank, "
        "           uniqExact(h.holding_cusip) AS holdings "
        "    FROM etf_holdings AS h "
        "    INNER JOIN target AS p ON p.sid = h.fund_series_id AND p.pe = h.period_end "
        f"    WHERE h.asset_cat != 'STIV' AND {_NOT_COLLAPSED} "
        "    GROUP BY sid) AS r ON r.sid = t.sid "
        "LEFT JOIN ("
        "    SELECT fund_series_id, period_end, any(net_assets) AS net_assets "
        "    FROM fund_filings FINAL WHERE fund_series_id IN (SELECT sid FROM target) "
        "    GROUP BY fund_series_id, period_end) AS a "
        "  ON a.fund_series_id = t.sid AND a.period_end = t.pe "
        "ORDER BY t.value DESC"
    ), {"symbol": symbol.upper(), "lim": limit}


# ── Fixture ──────────────────────────────────────────────────────────────────
#: Filler funds that hold neither the stock nor the fund asked about: the bulk
#: of the real table, which an unfiltered query reads and a filtered one skips.
FILLER_FUNDS, FILLER_PERIODS, FILLER_LINES = 300, 3, 200


def _line(sid, name, pe, ticker, cusip, issuer, shares, value, pct, cat="EC", title=""):
    return (f"('{sid}','{name}','{pe}','{ticker}','{cusip}','{issuer}',{shares},{value},{pct},"
            f"'{cat}','{title}','1',0,'US')")


@pytest.fixture(scope="module")
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS etfq")
    s.query("CREATE DATABASE etfq ENGINE = Atomic")
    s.query("USE etfq")
    # The production DDL (008, 027), with small granules so key pruning shows
    # at fixture scale.
    s.query("CREATE TABLE etf_holdings (fund_series_id LowCardinality(String), fund_name String, "
            "period_end Date, holding_ticker LowCardinality(String), holding_cusip FixedString(9), "
            "issuer String, shares Float64, value Float64, pct Float64, "
            "asset_cat LowCardinality(String), title String, fair_value_level LowCardinality(String), "
            "restricted UInt8, country LowCardinality(String), ingested_at DateTime DEFAULT now()) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (fund_series_id, period_end, holding_cusip) "
            "SETTINGS index_granularity = 128")
    # DDL 055 twice: every migration pass re-runs it.
    for _ in range(2):
        for stmt in migrate.statements(DDL_055):
            s.query(stmt)
    s.query("CREATE TABLE fund_tickers (ticker LowCardinality(String), series_id LowCardinality(String), "
            "class_id LowCardinality(String), cik UInt64, ingested_at DateTime DEFAULT now()) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (ticker, series_id, class_id)")
    s.query("CREATE TABLE fund_vehicles (fund_series_id LowCardinality(String), holding_cusip FixedString(9), "
            "vehicle String, company String, method LowCardinality(String), period_end Date, "
            "ingested_at DateTime DEFAULT now()) ENGINE = ReplacingMergeTree(ingested_at) "
            "ORDER BY (fund_series_id, holding_cusip)")
    s.query("CREATE TABLE fund_filings (fund_series_id LowCardinality(String), period_end Date, "
            "net_assets Nullable(Float64), ingested_at DateTime DEFAULT now()) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (fund_series_id, period_end)")

    ins = "INSERT INTO etf_holdings (fund_series_id, fund_name, period_end, holding_ticker, " \
          "holding_cusip, issuer, shares, value, pct, asset_cat, title, fair_value_level, " \
          "restricted, country) VALUES "
    s.query(ins + ",".join([
        # S1 (IVV): two periods; the latest has cash, a placeholder and a vehicle.
        _line("S1", "iShares Core", "2026-03-31", "AAPL", "037833100", "Apple", 90, 900, 6.0),
        _line("S1", "iShares Core", "2026-03-31", "MSFT", "594918104", "Microsoft", 80, 1000, 7.0),
        _line("S1", "iShares Core", "2026-03-31", "", "VEH000001", "Vehicle LLC", 1, 50, 0.4, "EP", "(Series A)"),
        _line("S1", "iShares Core", "2026-06-30", "AAPL", "037833100", "Apple", 100, 1200, 7.5),
        _line("S1", "iShares Core", "2026-06-30", "MSFT", "594918104", "Microsoft", 80, 1100, 7.0),
        _line("S1", "iShares Core", "2026-06-30", "NVDA", "67066G104", "NVIDIA", 60, 1100, 7.0),
        _line("S1", "iShares Core", "2026-06-30", "", "VEH000001", "Vehicle LLC", 1, 70, 0.5, "EP", "(Series A)"),
        _line("S1", "iShares Core", "2026-06-30", "", "N/A000001", "Pooled", 1, 5000, 9.0),
        _line("S1", "iShares Core", "2026-06-30", "", "CASH00001", "MMF", 1, 300, 2.5, "STIV"),
        _line("S1", "iShares Core", "2026-06-30", "", "CASH00002", "MMF 2", 1, 100, 0.75, "STIV"),
        # S2 (VTI / VITSX): files on another cycle.
        _line("S2", "Vanguard Total", "2026-05-31", "AAPL", "037833100", "Apple", 300, 3000, 6.0),
        _line("S2", "Vanguard Total", "2026-05-31", "MSFT", "594918104", "Microsoft", 310, 3100, 6.2),
        _line("S2", "Vanguard Total", "2026-05-31", "", "000000000", "Unknown", 1, 9000, 12.0),
        # S3 (QQQ): held AAPL only in an older period; its latest does not.
        _line("S3", "Invesco QQQ", "2026-03-31", "AAPL", "037833100", "Apple", 50, 500, 9.0),
        _line("S3", "Invesco QQQ", "2026-06-30", "MSFT", "594918104", "Microsoft", 55, 600, 9.5),
    ]))
    # Unmerged parts: the same S2 AAPL line loaded twice.
    s.query(ins + _line("S2", "Vanguard Total", "2026-05-31", "AAPL", "037833100", "Apple", 300, 3000, 6.0))
    s.query(
        "INSERT INTO etf_holdings (fund_series_id, fund_name, period_end, holding_ticker, "
        "holding_cusip, issuer, shares, value, pct, asset_cat, title, fair_value_level, restricted, country) "
        f"SELECT concat('F', toString(intDiv(number, {FILLER_PERIODS * FILLER_LINES}))), 'Filler', "
        f"addMonths(toDate('2026-01-31'), toInt32(intDiv(number, {FILLER_LINES}) % {FILLER_PERIODS})), "
        f"concat('T', toString(number % {FILLER_LINES})), "
        f"toFixedString(leftPad(toString(number % {FILLER_LINES}), 9, '0'), 9), 'Filler Co', "
        "1, number % 997, 0.1, 'EC', '', '1', 0, 'US' "
        f"FROM numbers({FILLER_FUNDS * FILLER_PERIODS * FILLER_LINES})")
    s.query("INSERT INTO fund_tickers (ticker, series_id, class_id, cik) VALUES "
            "('IVV','S1','C1',1),('VTI','S2','C2',2),('VITSX','S2','C3',2),('QQQ','S3','C4',3)")
    s.query("INSERT INTO fund_tickers (ticker, series_id, class_id, cik) "
            f"SELECT concat('FL', toString(number)), concat('F', toString(number)), 'C', 9 "
            f"FROM numbers({FILLER_FUNDS})")
    s.query("INSERT INTO fund_vehicles (fund_series_id, holding_cusip, vehicle, company, method, period_end) "
            "VALUES ('S1','VEH000001','Vehicle LLC','Acme Robotics','report-value','2026-06-30'),"
            "('F7','VEH000001','Other LLC','Not S1','report-value','2026-06-30')")
    s.query("INSERT INTO fund_filings (fund_series_id, period_end, net_assets) VALUES "
            "('S1','2026-06-30',16000),('S1','2026-03-31',15000),('S2','2026-05-31',50000),"
            "('S3','2026-06-30',6300)")
    return s


def _bind(sql, params):
    for k, v in params.items():
        sql = sql.replace("{" + k + ":String}", f"'{v}'").replace("{" + k + ":UInt32}", str(v))
    return sql


def _run(s, sql, params):
    res = s.query(_bind(sql, params), "JSONEachRow")
    return [json.loads(ln) for ln in str(res).splitlines() if ln.strip()], res.storage_rows_read()


CASES = [
    ("etf_holdings", "IVV"), ("etf_holdings", "VITSX"), ("etf_holdings", "QQQ"),
    ("etf_holdings", "NOPE"),
    ("fund_previous_holdings", "IVV"), ("fund_previous_holdings", "QQQ"),
    ("fund_previous_holdings", "VTI"),
    ("fund_cash", "IVV"), ("fund_cash", "VTI"),
    ("etf_exposure", "AAPL"), ("etf_exposure", "MSFT"), ("etf_exposure", "NVDA"),
    ("etf_exposure", "NOPE"),
]
OLD = {"etf_holdings": _old_etf_holdings, "fund_previous_holdings": _old_fund_previous_holdings,
       "fund_cash": _old_fund_cash, "etf_exposure": _old_etf_exposure}


def _canon(rows):
    return sorted(json.dumps(r, sort_keys=True) for r in rows)


@pytest.mark.parametrize("name,symbol", CASES)
def test_the_answer_is_the_one_the_unfiltered_sql_gave(s, name, symbol):
    new, _ = _run(s, *getattr(queries, name)(symbol))
    old, _ = _run(s, *OLD[name](symbol))
    if name == "fund_previous_holdings":   # no ORDER BY: compare as sets
        assert _canon(new) == _canon(old)
    else:
        assert new == old


def test_the_fixture_exercises_what_the_queries_handle(s):
    """Guards the comparison above against passing on empty answers."""
    held, _ = _run(s, *queries.etf_holdings("IVV"))
    assert [r["holding_ticker"] for r in held] == ["AAPL", "MSFT", "NVDA", ""]
    assert held[-1]["company"] == "Acme Robotics"
    exp, _ = _run(s, *queries.etf_exposure("AAPL"))
    assert [(r["fund_ticker"], r["rank"], r["holdings"]) for r in exp] == [("VTI", 2, 2), ("IVV", 1, 4)]
    cash, _ = _run(s, *queries.fund_cash("IVV"))
    assert list(cash[0].values()) == [3.25]
    prev, _ = _run(s, *queries.fund_previous_holdings("IVV"))
    assert {r["h.holding_cusip"] for r in prev} == {"037833100", "594918104", "VEH000001"}


@pytest.mark.parametrize("name,symbol", [("etf_holdings", "IVV"), ("fund_cash", "IVV"),
                                         ("fund_previous_holdings", "IVV")])
def test_a_fund_query_reads_only_that_funds_rows(s, name, symbol):
    """The table here holds 180,000 filler lines; IVV's own are ten."""
    # ClickHouse 26 already pushes the series filter through the join into
    # `latest` for some shapes (the old etf_holdings read 36 rows here) but
    # not others (the old fund_previous_holdings read the whole table); the
    # filter is now written where the key can use it, not left to the planner.
    _, new = _run(s, *getattr(queries, name)(symbol))
    table = FILLER_FUNDS * FILLER_PERIODS * FILLER_LINES
    assert new < table / 20, f"read {new} rows for one fund"


def test_exposure_finds_the_funds_by_ticker_not_by_scan(s):
    """`holding_ticker` is not in the sort key. Unfiltered, the exposure query
    read the table about nine times over (DATA-P-01); narrowed to the funds
    that hold the stock, it still read the ticker column of every line. With
    the `by_ticker` and `fund_latest` projections (DDL 055) it reads neither.
    The projections speed up the frozen SQL too, so the bound is absolute."""
    _, new = _run(s, *queries.etf_exposure("AAPL"))
    table = FILLER_FUNDS * FILLER_PERIODS * FILLER_LINES
    assert new < table / 20, f"read {new} rows to find AAPL's funds"
