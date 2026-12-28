"""Berkshire's two classes, one share of A being 1,500 of B, priced as one company."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("chdb")

from metrics.engine.executors import EXECUTORS  # noqa: E402
from src import share_classes  # noqa: E402
from src.api import queries  # noqa: E402
from src.load import compute as C  # noqa: E402
from src.transform import market_snapshot as M  # noqa: E402
from src.transform.ratings import features as F  # noqa: E402

A, B = 480_476.0, 1_403_805_594.0
IN_A, IN_B = A + B / 1500, A * 1500 + B
#: An older cover: more A shares, not yet converted.
OLD_A, OLD_B = 540_000.0, 1_330_000_000.0
NI = 21e9  # a quarter
EQUITY = 700e9
END = date.today() - timedelta(days=60)
ENDS = [END - timedelta(days=91 * k) for k in range(8)]
PRICES = {"BRK-A": 882_300.0, "BRK-B": 588.20, "ONE": 50.0}

_DDL = [
    "CREATE TABLE prospectus_financials (symbol String, source String, period_end Date, "
    "period_type String, field String, value Float64, ipo_date Date, as_of Date) "
    "ENGINE=ReplacingMergeTree(as_of) ORDER BY (symbol, field, period_type, period_end)",
    "CREATE TABLE financials_std (symbol LowCardinality(String), cik UInt64, statement String, period_end Date, "
    "period_type String, field String, value Float64, filed Date, first_filed Date DEFAULT filed, "
    "tag String DEFAULT '') ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, period_type, field, filed)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
    "CREATE TABLE class_shares (symbol LowCardinality(String), cik UInt64, class_name String, shares Float64, "
    "total_shares Float64, as_of Date, accession String, filed Date, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)",
]


def _rows(weighted: float | None, eps: float | None) -> list[str]:
    """Eight quarters as filed, alike under both tickers; `weighted` and `eps`
    undimensioned. ONE is a company of one class with the same figures."""
    rows = []
    for sym in ("BRK-A", "BRK-B", "ONE"):
        for k, end in enumerate(ENDS):
            filed = end + timedelta(days=35)
            facts = {"revenue": ("income", 95e9), "net_income": ("income", NI),
                     "stockholders_equity": ("balance", EQUITY), "total_assets": ("balance", 1.2e12),
                     "shares_outstanding": ("dei", A + B if k < 4 else OLD_A + OLD_B)}
            if weighted:
                facts["shares_diluted"] = ("income", weighted)
            if eps:
                facts["eps_diluted"] = ("income", eps)
            rows += [f"('{sym}', 1067983, '{st}', '{end}', 'quarterly', '{f}', {v}, '{filed}')"
                     for f, (st, v) in facts.items()]
    return rows


def _session(weighted=None, eps=None, classes=True):
    from chdb import session as chs

    s = chs.Session()
    for ddl in _DDL:
        s.query(re.sub(r"CREATE TABLE (\w+)", r"DROP TABLE IF EXISTS \1", ddl).split(" (")[0])
        if classes or "class_shares" not in ddl:
            s.query(ddl)
    s.query("INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, field, value, filed) "
            "VALUES " + ", ".join(_rows(weighted, eps)))
    s.query("INSERT INTO price_marks VALUES " + ", ".join(
        f"('{sym}', '{END + timedelta(days=50)}', {p})" for sym, p in PRICES.items()))
    if classes:
        covers = [(ENDS[0], A, B), (ENDS[4], OLD_A, OLD_B)]
        s.query("INSERT INTO class_shares (symbol, cik, shares, total_shares, as_of, filed) VALUES " + ", ".join(
            f"('{sym}', 1067983, {n}, {a + b}, '{e + timedelta(days=28)}', '{e + timedelta(days=35)}')"
            for e, a, b in covers for sym, n in (("BRK-A", a), ("BRK-B", b))))
    ch = SimpleNamespace(query=lambda sql, **k: SimpleNamespace(result_rows=_table(s, sql)),
                         command=lambda sql: s.query(sql))
    C.build_views(ch, C.R.load())
    s.query("CREATE OR REPLACE VIEW prices AS " + C._prices_sql(None, years=0))
    s.query("CREATE OR REPLACE VIEW fundamentals_snapshot AS "
            + share_classes.with_covers(ch, C._fundamentals_snapshot_sql()))
    s.query("CREATE OR REPLACE VIEW cover_shares AS " + share_classes.with_covers(ch, C._cover_shares_sql()))
    return s, ch


def _table(s, sql: str) -> list[list]:
    out = str(s.query(sql, "JSONCompactEachRow")).strip()
    return [json.loads(ln) for ln in out.splitlines()]


def _bound(sql: str, params: dict) -> str:
    def sub(m):
        v = params[m.group(1)]
        return "[" + ",".join(f"'{x}'" for x in v) + "]" if isinstance(v, list) else (
            str(v) if isinstance(v, int) else f"'{v}'")
    return re.sub(r"\{(\w+):[\w()]+\}", sub, sql)


def _metric(s, mid: str) -> dict[str, float]:
    sql = C.without_class_shares(EXECUTORS[mid]())
    return {sym: v for sym, v in _table(s, f"SELECT symbol, {mid} FROM ({sql})")}


#: As the filings may leave it: nothing (every count tagged by class), the
#: Class A equivalents, those as the normalizer rescales them, and Class B's.
SHAPES = [(None, None), (IN_A, NI / IN_A), (IN_A * 1000, None), (IN_B, NI / IN_B)]


@pytest.mark.parametrize("weighted, eps", SHAPES)
def test_both_classes_are_worth_the_whole_company(weighted, eps):
    s, _ = _session(weighted, eps)
    try:
        cap, pe, pb = _metric(s, "market_cap"), _metric(s, "pe_ratio"), _metric(s, "price_to_book")
        assert cap["BRK-B"] == pytest.approx(588.20 * IN_B) == pytest.approx(1.2496e12, rel=1e-3)
        assert cap["BRK-A"] == pytest.approx(cap["BRK-B"])
        for sym in ("BRK-A", "BRK-B"):
            assert pe[sym] == pytest.approx(cap[sym] / (4 * NI)) and pb[sym] == pytest.approx(cap[sym] / EQUITY)
        # A company of one class is counted as filed.
        if not weighted:
            assert cap["ONE"] == pytest.approx(50 * (A + B))
    finally:
        s.close()


@pytest.mark.parametrize("weighted, eps", SHAPES)
def test_per_share_figures_are_on_the_class_of_the_price(weighted, eps):
    s, _ = _session(weighted, eps)
    try:
        wide = {r[0]: r[1:] for r in _table(
            s, "SELECT symbol, stockholders_equity / shares_outstanding, eps_diluted, shares_diluted "
               f"FROM financials_q WHERE period_end = '{END}'")}
        assert wide["BRK-B"][0] == pytest.approx(EQUITY / IN_B)
        assert wide["BRK-A"][0] == pytest.approx(1500 * wide["BRK-B"][0])
        if eps:
            assert wide["BRK-B"][1] == pytest.approx(NI / IN_B) and wide["BRK-A"][1] == pytest.approx(NI / IN_A)
        if weighted:
            assert wide["BRK-B"][2] == pytest.approx(IN_B) and wide["BRK-A"][2] == pytest.approx(IN_A)
            assert wide["ONE"][2] == pytest.approx(weighted)
    finally:
        s.close()


def test_an_older_count_is_weighed_by_the_cover_of_its_time():
    s, _ = _session()
    try:
        got = dict(_table(s, f"SELECT symbol, shares FROM cover_shares WHERE cover_end = '{ENDS[5]}'"))
        assert got["BRK-B"] == pytest.approx(OLD_A * 1500 + OLD_B)
        assert got["BRK-A"] == pytest.approx(OLD_A + OLD_B / 1500)
    finally:
        s.close()


def test_without_the_class_table_the_curated_cover_stands_in():
    s, _ = _session(classes=False)
    try:
        assert _metric(s, "market_cap")["BRK-B"] == pytest.approx(588.20 * IN_B)
    finally:
        s.close()


def test_the_api_serves_each_class_its_own_shares():
    s, ch = _session(IN_A, NI / IN_A)
    try:
        for sym, count in (("BRK-A", IN_A), ("BRK-B", IN_B), ("ONE", None)):
            dei = _table(s, _bound(*queries.statements(sym, "dei", "quarterly")))
            income = {f: v for end, f, v, _ in _table(s, _bound(*queries.statements(sym, "income", "quarterly")))
                      if end == str(END)}
            assert dei[0][2] == pytest.approx(count or A + B)
            assert income["eps_diluted"] == pytest.approx(NI / (count or IN_A))
            assert income["shares_diluted"] == pytest.approx(count or IN_A)
            assert income["net_income"] == NI
            assert _table(s, _bound(*queries.earnings(sym)))[0][1] == pytest.approx(NI / (count or IN_A))
        got = {(r[0], r[1]): r[4] for r in _table(s, _bound(
            *queries.fundamentals(["BRK-B", "ONE"], ["shares_outstanding", "net_income"]))) if r[3] == str(END)}
        assert got == {("BRK-B", "shares_outstanding"): pytest.approx(IN_B), ("BRK-B", "net_income"): NI,
                       ("ONE", "shares_outstanding"): A + B, ("ONE", "net_income"): NI}
        facts = {(r[0], r[4]): r[5] for r in _table(s, _bound(
            share_classes.with_covers(ch, F.fs_facts_sql()),
            {"s": str(END), "f": ["shares_outstanding"]}))}
        assert facts[("BRK-A", "shares_outstanding")] == pytest.approx(IN_A)
    finally:
        s.close()


def test_no_other_company_s_query_changes():
    for sql, _ in (queries.statements("AAPL", "income", "annual"), queries.earnings("AAPL"),
                   queries.fundamentals(["AAPL", "FOX"], ["shares_diluted"])):
        assert "BRK" not in sql and "class_shares" not in sql
    assert not share_classes.converts("FOXA") and share_classes.stated_shares_per("FOXA") == 1


def test_the_day_s_snapshot_is_struck_on_the_same_count():
    assert share_classes.own_value() in M.valuation_sql("2026-12-26")


def test_the_page_audit_reads_a_class_b_figure_against_the_filing_s_class_a():
    from src.audit import displayed as D

    empty = SimpleNamespace(query=lambda *a, **k: SimpleNamespace(result_rows=[]))
    basis = D.share_basis(empty, "BRK-B")
    item = {"id": "e", "value": 9.88, "unit": "per_share",
            "fact": {"field": "eps_diluted", "period_end": "2026-09-30", "period_type": "quarterly"}}
    filed = [{"field": "eps_diluted", "period_end": "2026-09-30", "period_type": "quarterly",
              "value": 14_826.0, "filed": "2026-11-02"}]
    assert D.replay([item], filed, basis)["e"]["verdict"] == "confirmed"


def test_an_up_cs_margin_and_returns_are_the_whole_companys():
    """Quantinuum: the listed class is 45.6M of 265.8M shares, its basic count
    is that class alone, and its net income is Class A's part."""
    s, ch = _session()
    try:
        s.query("INSERT INTO class_shares (symbol, cik, shares, total_shares, as_of, filed) VALUES "
                f"('ONE', 1, 45.56e6, 265.816e6, '{END}', '{END}')")
        rows = [f"('ONE', 1067983, '{st}', '{e}', 'quarterly', '{f}', {v}, '{e + timedelta(days=35)}')"
                for e in ENDS for st, f, v in (("income", "shares_basic", 36.8e6),
                                               ("income", "profit_loss", 3 * NI),
                                               ("balance", "minority_interest", EQUITY))]
        s.query("INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, field, "
                "value, filed) VALUES " + ", ".join(rows))
        reg = C.R.load()
        C.build_views(ch, reg)
        got = {}
        for mid, producer in (("net_margin", None), ("roe", "executor"), ("roa", "executor")):
            producer = producer or C.classify(reg)[mid]["producer"]
            sql = C._metric_select(mid, reg, producer, END.isoformat())
            got[mid] = {r[0]: r[-1] for r in _table(s, f"SELECT * FROM ({sql}) ORDER BY dt")}
        assert got["net_margin"]["ONE"] == pytest.approx(3 * NI / 95e9 * 100, rel=1e-4)
        assert got["net_margin"]["BRK-B"] == pytest.approx(NI / 95e9 * 100, rel=1e-4)
        assert got["roe"]["ONE"] == pytest.approx(12 * NI / (2 * EQUITY) * 100, rel=1e-4)
        assert got["roe"]["BRK-B"] == pytest.approx(4 * NI / EQUITY * 100, rel=1e-4)
        assert got["roa"]["ONE"] == pytest.approx(3 * got["roa"]["BRK-B"], rel=1e-4)
    finally:
        s.close()
