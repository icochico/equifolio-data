"""Material events from Form 8-K."""
from __future__ import annotations

from datetime import date

from src.api import queries
from src.ingest.eightk import filing_url, header_url, index_url, parse_header, recent_days

_HEADER = """<pre>&lt;ACCEPTANCE-DATETIME&gt;20260902070351
CONFORMED SUBMISSION TYPE:\t8-K
CONFORMED PERIOD OF REPORT:\t20260901
ITEM INFORMATION:\t\tResults of Operations and Financial Condition
ITEM INFORMATION:\t\tFinancial Statements and Exhibits
COMPANY CONFORMED NAME:\t\t\tLOWES COMPANIES INC</pre>"""


def test_the_header_names_the_items_in_the_secs_own_words():
    """No paraphrasing: the wording is the SEC's, which is what makes this
    usable without an editorial layer."""
    info = parse_header(_HEADER)
    assert info["items"] == ["Results of Operations and Financial Condition",
                            "Financial Statements and Exhibits"]
    assert info["company"] == "LOWES COMPANIES INC"


def test_the_event_date_can_precede_the_filing():
    """A company reports on the 2nd what happened on the 1st."""
    info = parse_header(_HEADER)
    assert info["period"] == "2026-09-01"
    assert info["accepted_at"] == "2026-09-02 07:03:51"


def test_a_repeated_item_line_is_one_item():
    """A filing repeats an item line per exhibit; the event happened once."""
    doubled = _HEADER.replace(
        "ITEM INFORMATION:\t\tFinancial Statements and Exhibits",
        "ITEM INFORMATION:\t\tResults of Operations and Financial Condition")
    assert parse_header(doubled)["items"] == ["Results of Operations and Financial Condition"]


def test_a_header_with_no_items_yields_none():
    assert parse_header("<pre>CONFORMED SUBMISSION TYPE:\t8-K</pre>")["items"] == []


def test_missing_fields_are_empty_not_invented():
    info = parse_header("<pre>ITEM INFORMATION:\t\tOther Events</pre>")
    assert info["items"] == ["Other Events"]
    assert info["period"] == "" and info["accepted_at"] == "" and info["company"] == ""


def test_weekends_are_not_requested():
    """There is no daily index on a Saturday — asking is a guaranteed 404."""
    days = recent_days(4, date(2026, 9, 7))          # a Monday
    assert days == [date(2026, 9, 7), date(2026, 9, 4),
                    date(2026, 9, 3), date(2026, 9, 2)]
    assert all(d.weekday() < 5 for d in days)


def test_urls_are_built_from_the_accession():
    assert index_url(2026, 3, date(2026, 9, 2)).endswith("QTR3/form.20260902.idx")
    assert header_url("1600641", "0001600641-26-000040").endswith(
        "data/1600641/000160064126000040/0001600641-26-000040-index-headers.html")
    # The filing page, for the card to link a reader to the source.
    assert filing_url("1600641", "0001600641-26-000040").endswith("-index.htm")


def test_events_are_newest_first():
    sql, params = queries.events("low", limit=5)
    assert "ORDER BY filed DESC" in sql
    assert params == {"symbol": "LOW", "lim": 5}


def test_an_8k_is_filed_under_every_ticker_of_its_cik(tmp_path):
    """Keeping one ticker per CIK kept whichever came last: Alphabet's 8-Ks
    landed on GOOGN and CleanSpark's on its warrant, CLSKW."""
    from src.ingest.eightk import EightKScraper

    bronze = tmp_path / "b"
    bronze.mkdir()
    (bronze / "0001652044-26-000001.html").write_text("1652044\t20260810\n" + _HEADER)
    sc = EightKScraper([date(2026, 8, 10)], cik_to_symbol={"1652044": ["GOOGL", "GOOG", "GOOGN"]},
                       data_dir=tmp_path)
    df = sc.parse(bronze)
    assert sorted(df["symbol"].to_list()) == ["GOOG", "GOOGL", "GOOGN"]


def test_a_header_already_on_disk_is_not_fetched_again(monkeypatch, tmp_path):
    from src.ingest import eightk

    rows = [{"form": "8-K", "cik": "1", "accession": a, "date": "20261222"} for a in ("a-1", "a-2")]
    monkeypatch.setattr(eightk, "fetch_daily_index", lambda day: rows)
    asked = []
    monkeypatch.setattr(eightk.sec, "get_text", lambda url: asked.append(url) or "HEADER")
    first = eightk.EightKScraper([date(2026, 12, 22)], data_dir=tmp_path)
    first.fetch("2026-12-23")
    assert len(asked) == 2
    d = eightk.EightKScraper([date(2026, 12, 22)], data_dir=tmp_path).fetch("2026-12-24")
    assert len(asked) == 2
    assert sorted(f.name for f in d.glob("*.html")) == ["a-1.html", "a-2.html"]
    assert (d / "a-1.html").read_text() == "1\t20261222\nHEADER"
