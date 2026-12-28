"""Who owns one stock: the company behind a ticker, and the stakes in it."""
from __future__ import annotations

import pytest

from src.api.stock_owners import same_company, same_price


@pytest.mark.parametrize(("symbol", "others", "want"), [
    ("GOOGL", ["GOOG", "GOOGL"], ["GOOG", "GOOGL"]),
    ("LEN", ["LEN", "LEN-B"], ["LEN", "LEN-B"]),
    ("UA", ["UA", "UAA"], ["UA", "UAA"]),
    ("RREV", ["RREV", "RREVU"], ["RREV"]),            # units
    ("GIW", ["GIW", "GIWWR"], ["GIW"]),               # rights
    ("AAC", ["AAC", "AAC-U"], ["AAC"]),
    ("NVDA", [], ["NVDA"]),
])
def test_share_classes_are_one_company_and_warrants_are_not(symbol, others, want):
    assert same_company([(o, "") for o in others], symbol) == want


def test_a_price_is_the_tickers_or_split_from_it():
    assert same_price(100, 104) and same_price(100, 10) and same_price(25, 100)
    assert not same_price(77.65, 11.65) and not same_price(0, 5) and not same_price(100, 135) and not same_price(7, 100)


chdb = pytest.importorskip("chdb")

from src.api import stock_owners  # noqa: E402
from tests.test_investors_chdb import _summary, client  # noqa: E402,F401

A, C, OLD, ODD = "02079K305", "02079K107", "38259P508", "999999999"


@pytest.fixture
def stock(client):  # noqa: F811
    q = client.s.query
    q("CREATE TABLE class_shares (symbol String, cik UInt64, class_name String, as_of Date) ENGINE = MergeTree ORDER BY symbol")
    q("INSERT INTO class_shares VALUES ('GOOG', 1652044, 'C', '2026-10-01'), ('GOOGL', 1652044, 'A', '2026-10-01')")
    q("INSERT INTO eod_bars VALUES ('GOOGL','2026-09-30',100,100),('GOOG','2026-09-30',100,100)")
    for end in ("2026-06-30", "2026-09-30"):
        q(f"INSERT INTO investor_securities VALUES ('{end}','{A}','GOOGL',100,5000,1,1,'market'),('{end}','{C}','GOOG',100,5000,1,1,'market'),"
          f"('{end}','{ODD}','GOOGL',7,1,1,1,'market')")
    _summary(client, 1067983, ret=9, value=1e10)   # Warren Buffett: moved from one class to the other
    _summary(client, 1, ret=20)                    # sold it all
    _summary(client, 2, ret=30)                    # never owned it
    _summary(client, 3, ret=40)                    # holds only what is not the stock
    q("ALTER TABLE investor_summary UPDATE prior_period = '2026-06-30' WHERE 1 SETTINGS mutations_sync = 2")
    q("INSERT INTO investor_positions VALUES "
      f"(1067983,'2026-06-30','{A}','GOOGL','ALPHABET',1000000,1e8,'2026-08-14','B'),(1067983,'2026-09-30','{C}','GOOG','ALPHABET',2000000,2e8,'2026-11-14','B'),"
      f"(1,'2026-06-30','{A}','GOOGL','ALPHABET',10,1000,'2026-08-14','M'),(3,'2026-09-30','{ODD}','GOOGL','TYPO',10,70,'2026-11-14','T')")
    return client


def test_who_owns_it_counts_every_class(stock):
    got = stock_owners.owners(stock, "googl")
    assert got["classes"] == ["GOOG", "GOOGL"] and str(got["period"]) == "2026-09-30"
    assert got["large"] == {"managers": 4, "own": 1}
    (buffett,) = got["popular"]
    assert buffett["id"] == "warren-buffett" and buffett["stake"]["weight"] == pytest.approx(2)
    assert buffett["stake"]["action"] == "added" and buffett["stake"]["change_pct"] == pytest.approx(100)
    best = {r["id"]: r for r in got["best"]["1y"]}
    assert [r["rank"] for r in got["best"]["1y"]] == [1, 2, 3, 4] and best["cik-3"]["rank"] == 1
    assert best["cik-1"]["stake"]["action"] == "sold" and best["cik-1"]["stake"]["value"] == 0
    assert best["cik-2"]["stake"] is None and best["cik-3"]["stake"] is None
    assert got["best"]["3y"] == [] and got["officials"] == []


def test_the_short_spans_come_from_the_curve(stock):
    rows = [(1, "2026-06-24", 100), (1, "2026-06-30", 100), (1, "2026-09-30", 130), (1, "2026-12-24", 110),
            (2, "2026-06-24", 100), (2, "2026-06-30", 100), (2, "2026-09-30", 90), (2, "2026-12-24", 150),
            (3, "2026-09-30", 100), (3, "2026-12-24", 900)]        # started in between: not measured
    stock.s.query("INSERT INTO investor_curve VALUES " + ",".join(f"({c},'{d}',{v},NULL)" for c, d, v in rows))
    got = stock_owners.owners(stock, "GOOGL")
    assert [(r["id"], round(r["return"])) for r in got["best"]["1q"]] == [("cik-1", 30), ("cik-2", -10)]
    assert [(r["id"], round(r["return"])) for r in got["best"]["6m"]] == [("cik-2", 50), ("cik-1", 10)]
    assert {k: str(v) for k, v in got["spans"]["1q"].items()} == {"from": "2026-06-30", "to": "2026-09-30"}


def test_a_new_quarters_first_filer_does_not_set_the_date(stock):
    _summary(stock, 9, ret=1, period="2026-12-31")
    got = stock_owners.owners(stock, "GOOGL")
    assert str(got["period"]) == "2026-09-30" and got["large"] == {"managers": 5, "own": 1}


def test_a_stock_nobody_reports(stock):
    assert stock_owners.owners(stock, "ZZZZ")["best"] is None
