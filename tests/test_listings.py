"""When a company listed by IPO, from its own filing history."""
from __future__ import annotations

from datetime import date

from src.transform.listings import ipo_of, newly_listed


def sub(filings, sic="3760", former=()):
    forms, dates, accs = zip(*filings) if filings else ((), (), ())
    return {"sic": sic, "formerNames": [{"name": n} for n in former],
            "filings": {"recent": {"form": list(forms), "filingDate": list(dates),
                                   "accessionNumber": list(accs),
                                   "primaryDocument": ["doc.htm"] * len(forms)}}}


def test_the_first_prospectus_before_any_report_is_the_ipo():
    s = sub([("10-Q", "2026-08-04", "a3"), ("424B4", "2026-06-12", "a2"), ("S-1", "2026-04-01", "a1"),
             ("424B4", "2026-09-01", "a4")])
    assert ipo_of(s) == {"ipo_date": date(2026, 6, 12), "accession": "a2", "primary_doc": "doc.htm"}


def test_a_prospectus_after_a_report_raises_money_and_is_no_listing():
    assert ipo_of(sub([("10-K", "2024-03-01", "a1"), ("424B4", "2025-06-12", "a2")])) is None


def test_a_blank_check_and_its_merger_partner_are_not_listings():
    assert ipo_of(sub([("424B4", "2025-06-12", "a1")], sic="6770")) is None
    assert ipo_of(sub([("424B4", "2021-06-12", "a1")], former=["Atlas Crest Acquisition Corp"])) is None


def test_an_ipo_off_the_recent_page_is_read_from_the_overflow():
    """CoreWeave's 424B4 had fallen off the latest 1,000 filings."""
    main = sub([("10-Q", "2025-05-15", "a3")])
    older = {"form": ["424B4", "S-1"], "filingDate": ["2025-03-31", "2025-03-03"],
             "accessionNumber": ["a2", "a1"], "primaryDocument": ["p.htm", "s.htm"]}
    assert ipo_of(main) is None
    assert ipo_of(main, [older])["ipo_date"] == date(2025, 3, 31)


def test_newly_listed_means_less_than_a_year_before_the_day_asked():
    ipo = date(2026, 6, 12)
    assert newly_listed(ipo, date(2026, 10, 21))
    assert newly_listed(ipo, date(2027, 6, 11))
    assert not newly_listed(ipo, date(2027, 6, 12))
    assert not newly_listed(ipo, date(2026, 6, 11))
    assert not newly_listed(None, date(2026, 10, 21))


def test_a_registrant_in_registration_needs_its_live_history():
    """Anthropic: its S-1/As were in the 16 November bulk archive, its 424B4
    of 19 November was not, and it had filed no 10-Q to put it in the
    statements. Its live submissions say whether it has listed since."""
    from src.transform.listings import in_registration

    today = date(2026, 11, 19)
    assert in_registration(sub([("S-1/A", "2026-11-10", "a2"), ("S-1", "2026-09-01", "a1")]), today)
    assert in_registration(sub([("F-1", "2026-10-01", "a1")]), today)
    # Already reporting: a later prospectus raises money, it does not list.
    assert not in_registration(sub([("10-Q", "2026-08-04", "a2"), ("S-1", "2026-06-01", "a1")]), today)
    # A registration abandoned long ago, a blank check, a fund: nothing to look up.
    assert not in_registration(sub([("S-1", "2024-01-10", "a1")]), today)
    assert not in_registration(sub([("S-1", "2026-10-01", "a1")], sic="6770"), today)
    assert not in_registration(sub([("N-CSR", "2026-10-01", "a1")]), today)


def test_symbols_without_filed_statements_are_candidates_too():
    from src.transform.listings import unfiled

    universe = [{"ticker": "ANT", "cik": 2130357}, {"ticker": "NVDA", "cik": 1045810},
                {"ticker": "BRK-A", "cik": 1067983}, {"ticker": "BRK-B", "cik": 1067983},
                {"ticker": "", "cik": 5}, {"ticker": "ZZZ", "cik": 0}]
    assert unfiled(universe, filed={1045810, 1067983}) == {2130357: "ANT"}
