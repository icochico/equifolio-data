"""Results read from the earnings release, checked against what is filed.

The fixture is the tables of Micron's fiscal 2026 fourth-quarter release (8-K
0000723125-26-000018, filed 2026-09-30): its GAAP/non-GAAP summary, income
statement, balance sheet, cash flows and reconciliation. The history is what
Micron had filed before it.
"""

import json
from datetime import date
from pathlib import Path

from src.ingest import flash_results as fr

TABLES = json.loads(
    (Path(__file__).parent / "fixtures" / "mu_fq4_2026_release_tables.json").read_text()
)
END = date(2026, 9, 3)
Q = [date(2025, 8, 28), date(2025, 11, 27), date(2026, 2, 26), date(2026, 5, 28)]


def _hist() -> fr.History:
    m = 1e6
    quarterly = {
        "revenue": [11315, 13643, 23860, 41456],
        "gross_profit": [5054, 7646, 17755, 35056],
        "net_income": [3201, 5240, 13785, 28243],
        "eps_diluted": [2.83 / m, 4.6 / m, 12.07 / m, 24.67 / m],
        "cash_and_equivalents": [9642, 0, 0, 24995],
        "total_assets": [82798, 0, 0, 134112],
        "operating_cash_flow": [5730, 8411, 11903, 25388],
    }
    h = fr.History(shares_diluted=1145e6)
    for f, vals in quarterly.items():
        h.quarterly[f] = {d: v * m for d, v in zip(Q, vals, strict=True) if v}
    h.annual = {
        "revenue": {Q[0]: 37378 * m},
        "net_income": {Q[0]: 8539 * m},
        "gross_profit": {Q[0]: 14873 * m},
        "eps_diluted": {Q[0]: 7.59},
        "operating_cash_flow": {Q[0]: 17525 * m},
    }
    return h


def test_the_quarter_is_the_gaap_figure_the_filed_quarters_add_up_to():
    r = fr.extract(TABLES, END, _hist())
    assert r.fiscal_quarter == 4
    assert r.quarter["revenue"] == 54_229e6 and r.annual["revenue"] == 133_188e6
    # GAAP $37,701M, not the non-GAAP $38,398M printed beside it: only the GAAP
    # figure completes the filed quarters to the year.
    assert r.quarter["net_income"] == 37_701e6 and r.annual["net_income"] == 84_969e6
    assert r.quarter["gross_profit"] == 47_047e6
    # $32.87, not the non-GAAP $33.42 nor the year's $74.33.
    assert r.quarter["eps_diluted"] == 32.87


def test_balance_and_cash_flow_come_out_of_the_same_release():
    r = fr.extract(TABLES, END, _hist())
    assert r.quarter["cash_and_equivalents"] == 38_364e6
    assert r.quarter["total_assets"] == 195_888e6
    # Year to date $89,675M less the three filed quarters.
    assert r.quarter["operating_cash_flow"] == 43_973e6
    assert r.annual["operating_cash_flow"] == 89_675e6


def test_nothing_is_taken_without_a_filed_figure_to_check_it_against():
    h = _hist()
    h.quarterly["revenue"].pop(Q[0])  # no year-ago quarter
    r = fr.extract(TABLES, END, h)
    assert "revenue" not in r.quarter and "revenue" in r.rejected


def test_a_rerun_does_not_refuse_its_own_earlier_answer():
    h = _hist()
    h.quarterly["revenue"][END] = 54_229e6  # written by the first run
    assert fr.extract(TABLES, END, h).quarter["revenue"] == 54_229e6


def test_a_header_names_the_period_and_not_a_neighbour():
    assert fr.names_period("4th Qtr. September 3,2026 May 28,2026", END)
    assert not fr.names_period("September 30, 2026", END)
    assert fr.names_period("Three Months Ended Sept. 30 2026 2025", date(2026, 9, 30))


def test_the_feed_says_which_8ks_are_earnings_releases():
    from src.ingest import earnings_flash, realtime

    xml = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        "<title>8-K - MICRON TECHNOLOGY INC (0000723125) (Filer)</title>"
        '<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-09-30 &lt;b&gt;AccNo:&lt;/b&gt; '
        "0000723125-26-000018 &lt;br&gt;Item 2.02: Results of Operations and Financial Condition"
        "&lt;br&gt;Item 9.01: Financial Statements and Exhibits</summary>"
        "<updated>2026-09-30T16:02:22-04:00</updated>"
        "<id>urn:tag:sec.gov,2008:accession-number=0000723125-26-000018</id></entry>"
        "<entry>"
        "<title>8-K - SOME BANK (0001329842) (Filer)</title>"
        '<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-09-30 '
        "&lt;br&gt;Item 2.03: Creation of a "
        "Direct Financial Obligation</summary><updated>2026-09-30T12:00:00-04:00</updated>"
        "<id>urn:tag:sec.gov,2008:accession-number=0001654954-26-008746</id></entry></feed>"
    )
    found = earnings_flash.releases_in(realtime.parse_current_feed(xml))
    assert [f["accession"] for f in found] == ["0000723125-26-000018"]
    assert found[0]["cik"] == "0000723125" and found[0]["filed"] == "2026-09-30"


def test_a_header_may_name_the_fiscal_quarter_instead_of_the_date():
    """Everpure: "Second Quarter of Fiscal | First Two Quarters of Fiscal | 2027 2026"."""
    h = "Second Quarter of Fiscal First Two Quarters of Fiscal 2027 2026 2027 2026"
    assert fr.names_period(h, date(2026, 8, 2), fiscal_quarter=2, fiscal_year=2027)
    assert not fr.names_period(h, date(2026, 8, 2), fiscal_quarter=3, fiscal_year=2027)
    assert not fr.names_period(h, date(2026, 8, 2))


def _crwd() -> tuple[list, date, fr.History]:
    """CrowdStrike's fiscal 2026 fourth-quarter release (8-K 0001535527-26-000007)
    against what it had filed, re-read once its 10-K was in."""
    k = 1e3
    tables = [[["", "Three Months Ended January 31,", "", "Year Ended January 31,", ""],
               ["", "2026", "2025", "2026", "2025"],
               ["Total revenue", "1,305,375", "1,058,538", "4,812,005", "3,953,624"],
               ["Net income (loss) attributable to CrowdStrike", "38,691", "(86,286)",
                "(162,502)", "(15,241)"]]]
    end = date(2026, 1, 31)
    q = [date(2025, 1, 31), date(2025, 4, 30), date(2025, 7, 31), date(2025, 10, 31)]
    h = fr.History(shares_diluted=251e6)
    h.quarterly = {
        "revenue": dict(zip(q, [1_058_538 * k, 1_103_434 * k, 1_168_952 * k, 1_234_244 * k])),
        # Q1 and Q2 as later restated, Q3 as first filed: the 10-K had revised all
        # three, so they no longer add up to its year with the release's quarter.
        "net_income": dict(zip(q, [-86_286 * k, -104_264 * k, -70_153 * k, -33_997 * k])),
    }
    h.annual = {"revenue": {date(2025, 1, 31): 3_953_624 * k, end: 4_812_005 * k},
                "net_income": {date(2025, 1, 31): -15_241 * k, end: -162_502 * k}}
    return tables, end, h


def test_a_fourth_quarter_is_confirmed_by_the_year_its_10k_filed():
    """The filed quarters plus the release's $38.7M do not make the year: the
    10-K revised the first three. The release's year column is the 10-K's
    -$162.5M to the dollar, which proves the row, and so its quarter."""
    tables, end, h = _crwd()
    r = fr.extract(tables, end, h)
    assert r.quarter["net_income"] == 38_691e3
    assert r.annual["net_income"] == -162_502e3


def test_a_fourth_quarter_is_confirmed_when_the_year_ago_quarter_was_restated():
    """What CrowdStrike actually had on file: fiscal 2025's fourth quarter is the
    restated year less restated quarters, -$88.3M, against the -$86.3M the release
    printed, so no figure in the row is the filed year-ago quarter. Both years
    are the 10-Ks' to the dollar; of the two figures left, the one nearer the
    filed year-ago quarter is that column, and the other is the quarter."""
    tables, end, h = _crwd()
    h.quarterly["net_income"][date(2025, 1, 31)] = -88_252e3
    r = fr.extract(tables, end, h)
    assert r.quarter["net_income"] == 38_691e3
    assert r.annual["net_income"] == -162_502e3


def test_a_restated_year_ago_needs_both_years_filed():
    tables, end, h = _crwd()
    h.quarterly["net_income"][date(2025, 1, 31)] = -88_252e3
    h.annual["net_income"].pop(date(2025, 1, 31))
    assert "net_income" not in fr.extract(tables, end, h).quarter


def test_without_the_10k_the_quarter_is_still_refused():
    tables, end, h = _crwd()
    h.annual["net_income"].pop(end)
    assert "net_income" not in fr.extract(tables, end, h).quarter


def _lite() -> tuple[list, date, fr.History]:
    """Lumentum's fiscal 2026 fourth-quarter release (8-K 0001628280-26-055726).
    The latest diluted count on file is the next quarter's 101.7M, after the
    count moved: it implies -$70.4 a share, near neither figure printed."""
    m = 1e6
    tables = [[["", "Three Months Ended", "", "", "Years Ended", ""],
               ["", "June 27, 2026", "March 28, 2026", "June 28, 2025", "June 27, 2026",
                "June 28, 2025"],
               ["Net income (loss)", "(7,161.7)", "123.4", "(36.1)", "(6,935.1)", "(25.9)"],
               ["Diluted", "(84.65)", "1.28", "(0.52)", "(92.96)", "(0.38)"]],
              # The GAAP to non-GAAP reconciliation, whose header names no period.
              [["Loss on debt extinguishment", "7,756.6", "—", "—", "7,756.6", "—"],
               ["Shares used in per share calculation - diluted on GAAP basis",
                "84.6", "96.2", "72.0", "74.6", "69.6"],
               ["Shares used in per share calculation - diluted on non-GAAP basis",
                "101.1", "95.2", "72.0", "90.2", "71.2"]]]
    end = date(2026, 6, 27)
    q = [date(2025, 6, 28), date(2025, 9, 27), date(2025, 12, 27), date(2026, 3, 28)]
    h = fr.History(shares_diluted=101.7 * m)
    h.quarterly = {"net_income": dict(zip(q, [-36.1 * m, 43.1 * m, 60.1 * m, 123.4 * m])),
                   "eps_diluted": {q[0]: -0.52}}
    h.annual = {"net_income": {date(2025, 6, 28): -25.9 * m}}
    return tables, end, h


def test_a_quarters_eps_is_proven_by_the_count_its_release_printed():
    tables, end, h = _lite()
    r = fr.extract(tables, end, h)
    assert r.quarter["net_income"] == -7_161.7e6
    assert r.quarter["eps_diluted"] == -84.65


def test_the_non_gaap_count_proves_nothing():
    tables, end, h = _lite()
    tables[1].pop(1)
    assert "eps_diluted" not in fr.extract(tables, end, h).quarter


def test_a_count_printed_under_a_shares_heading_proves_the_eps():
    """CrowdStrike's 4:1 split came after this release: the latest diluted
    count on file is post-split, 1,044M, and implies $0.04 against the $0.15
    printed. The release's own count sits under a heading, as "Diluted"."""
    tables, end, h = _crwd()
    h.shares_diluted = 1_044.469e6
    h.quarterly["eps_diluted"] = {date(2025, 1, 31): -0.35}
    tables[0] += [
        ["Diluted net income (loss) per share", "0.15", "(0.35)", "(0.65)", "(0.06)"],
        ["Weighted-average shares used in computing net income (loss) per share:"],
        ["Basic", "252,566", "246,933", "250,576", "244,750"],
        ["Diluted", "258,133", "246,933", "250,576", "244,750"],
    ]
    assert fr.extract(tables, end, h).quarter["eps_diluted"] == 0.15


def test_a_misdated_release_quarter_is_deleted_by_its_own_key_only():
    sql = fr.delete_release_rows_sql([("MSI", "income", date(2026, 9, 26)),
                                      ("O'X", "balance", date(2026, 9, 29))])
    assert "startsWith(tag, '8-K:')" in sql and "period_type = 'quarterly'" in sql
    assert "('MSI', 'income', toDate('2026-09-26'))" in sql
    assert "('O\\'X', 'balance', toDate('2026-09-29'))" in sql
