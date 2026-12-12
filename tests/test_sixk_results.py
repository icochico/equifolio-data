"""Quarterly results from a foreign issuer's 6-K, validated against its 20-F.

Foreign private issuers file one 20-F a year and furnish their quarters as
6-K exhibits without XBRL: Nebius's newest filed figures were its 2025 year,
$530M of revenue against $1.36bn over the latest twelve months.
"""
from datetime import date

import pytest

from src.ingest import sixk_results as S


def _release(q_label: str, rows: dict[str, tuple[float, float]], unit: str = "(In millions of U.S. dollars)") -> str:
    """A minimal results exhibit: a header naming the quarter, the year-ago
    column beside it, and one row per line item."""
    # An income statement has both a revenue and a net income row; fillers go
    # after the rows under test, which stay the first match.
    rows = {**rows, "Revenue ": (1.0, 1.0), "Net income ": (2.0, 2.0)}
    body = "".join(f"<tr><td>{k.strip()}</td><td>{a:,.1f}</td><td>{b:,.1f}</td></tr>" for k, (a, b) in rows.items())
    return (f"<html><body><p>{unit}</p><table><tr><td></td><td>Three months ended {q_label}</td></tr>"
            f"<tr><td></td><td>2026</td><td>2025</td></tr>{body}</table>"
            "<table><tr><td>Total assets</td><td>100</td></tr></table></body></html>")


def test_a_document_with_an_income_statement_is_a_results_document():
    html = _release("June 30,", {"Revenue": (582.3, 105.1), "Net loss": (-170.2, -91.0)})
    assert S.is_results_document(html)
    assert not S.is_results_document("<html><table><tr><td>Board resolution</td></tr></table></html>")


@pytest.mark.parametrize("text,ccy", [
    ("(In millions of U.S. dollars)", "USD"),
    ("In NT$ millions", "TWD"),
    ("(in millions of New Taiwan dollars)", "TWD"),
    ("Amounts in € millions", "EUR"),
    ("(EUR millions)", "EUR"),
    ("RMB in millions", "CNY"),
    ("in millions of Danish kroner (DKK)", "DKK"),
    ("(¥ in billions)", "JPY"),
])
def test_the_currency_is_read_from_the_tables_unit_line(text, ccy):
    assert S.currency_of(text) == ccy


def test_currency_symbols_in_cells_are_numbers():
    assert S.number("NT$ 1,234.5") == 1234.5
    assert S.number("€(12.0)") == -12.0
    assert S.number("RMB 7") == 7.0


def test_candidates_are_every_reading_of_the_quarter_at_each_scale():
    html = _release("June 30,", {"Revenue": (582.3, 105.1)})
    c = S.quarter_candidates(S.tables_of(html), date(2026, 6, 30), "revenue")
    assert 582.3e6 in c and 582.3e3 in c and 105.1e6 not in c  # the year-ago column is its own period


def test_a_header_naming_another_quarter_gives_no_candidates():
    html = _release("March 31,", {"Revenue": (399.0, 55.3)})
    assert S.quarter_candidates(S.tables_of(html), date(2026, 6, 30), "revenue") == set()


M = 1e6
Q1, Q2, Q3, Q4 = date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)


def _nebius_2025():
    """Nebius's 2025 readings as its releases print them: each quarter end's
    candidates hold the three-month figure, the year-to-date one, year-ago
    columns and a later release's restatement (Q1 2025 restated to 50.9)."""
    return {
        Q1: {55.3 * M, 11.4 * M, 50.9 * M},
        Q2: {105.1 * M, 156.0 * M, 24.2 * M, 14.5 * M},
        Q3: {146.1 * M, 302.1 * M, 32.1 * M, 56.3 * M},
        Q4: {227.7 * M, 529.8 * M, 35.2 * M, 91.5 * M},
    }


def test_a_year_is_proven_down_its_year_to_date_columns_from_the_20f():
    # 302.1 (nine months) + 227.7 (Q4) = 529.8, the 20-F; 156.0 + 146.1 =
    # 302.1; 50.9 + 105.1 = 156.0. Q1 as first printed (55.3) was restated.
    assert S.chain_year(_nebius_2025(), 529.8 * M) == {Q1: 50.9 * M, Q2: 105.1 * M, Q3: 146.1 * M, Q4: 227.7 * M}


def test_an_ambiguous_step_refuses_the_year():
    c = _nebius_2025()
    c[Q4] |= {207.7 * M}
    c[Q3] |= {322.1 * M}  # a second pair summing to the year
    assert S.chain_year(c, 529.8 * M) is None


def test_a_year_with_a_missing_quarter_is_refused():
    c = _nebius_2025()
    del c[Q2]
    assert S.chain_year(c, 529.8 * M) is None


def test_a_year_the_readings_do_not_tie_to_is_refused():
    assert S.chain_year(_nebius_2025(), 600.0 * M) is None


def test_quarter_ends_follow_the_fiscal_year():
    # A March fiscal year (ARM): quarters end in June, September, December, March.
    assert S.quarter_ends(date(2026, 3, 31), 4) == [date(2025, 6, 30), date(2025, 9, 30),
                                                    date(2025, 12, 31), date(2026, 3, 31)]


def test_the_period_a_release_reports_is_the_last_quarter_end_before_it():
    fye = date(2025, 12, 31)
    assert S.reported_period(date(2026, 8, 12), fye) == date(2026, 6, 30)
    assert S.reported_period(date(2026, 2, 12), fye) == date(2025, 12, 31)


def test_the_years_own_column_and_tiny_figures_are_not_a_quarter():
    # Q4's candidates hold the full-year column (529.8); paired with a stray
    # 0.4 (a percentage, an unscaled cell) it "summed" to the year.
    c = _nebius_2025()
    c[Q3] |= {0.4 * M, 0.0}
    assert S.chain_year(c, 529.8 * M) == {Q1: 50.9 * M, Q2: 105.1 * M, Q3: 146.1 * M, Q4: 227.7 * M}


@pytest.mark.parametrize("label,fld", [
    ("Loss from operations", "operating_income"),
    ("Operating profit", "operating_income"),
    ("Operating loss", "operating_income"),
    ("Profit for the period", "net_income"),
    # Bitdeer's fourth-quarter 2025 release: several periods, and a profit.
    ("Profit / (loss) for the periods", "net_income"),
    ("Net profit / (loss)", "net_income"),
    ("Profit attributable to owners of the parent", "net_income"),
    ("Net income attributable to shareholders of the parent", "net_income"),
    ("Total revenue", "revenue"),
])
def test_ifrs_and_loss_wordings_are_read(label, fld):
    html = _release("June 30,", {label: (582.3, 105.1)})
    assert 582.3e6 in S.quarter_candidates(S.tables_of(html), date(2026, 6, 30), fld)


def _rows_release(header: str, rows: dict[str, list[float]]) -> list:
    rows = {**rows, "Net income": [2.0] * len(next(iter(rows.values())))}
    body = "".join(f"<tr><td>{k}</td>" + "".join(f"<td>{v:,.1f}</td>" for v in vs) + "</tr>" for k, vs in rows.items())
    return S.tables_of(f"<table><tr><td></td><td>{header}</td></tr>{body}</table>")


def test_a_first_quarter_is_read_beside_its_proven_year_ago_figure():
    # Nebius Q1 2026: 399.0 beside Q1 2025's proven 50.9 — eight times it,
    # which a "size of a usual quarter" check refused.
    t = _rows_release("Three months ended March 31, 2026 2025", {"Revenue": [399.0, 50.9]})
    assert S.current_quarter([t], date(2026, 3, 31), "revenue", 50.9 * M, 0.0, 1) == 399.0 * M


def test_a_later_quarter_is_confirmed_by_its_year_to_date_column():
    # Q2 2026: 582.3 | 105.1 (proven) | 981.3 (six months) | 156.0; Q1 399.0 proven.
    t = _rows_release("Three months ended June 30, 2026 2025 Six months ended June 30, 2026 2025",
                      {"Revenue": [582.3, 105.1, 981.3, 156.0]})
    assert S.current_quarter([t], date(2026, 6, 30), "revenue", 105.1 * M, 399.0 * M, 2) == 582.3 * M


def test_no_proven_year_ago_figure_means_no_quarter():
    t = _rows_release("Three months ended March 31, 2026 2025", {"Revenue": [399.0, 50.9]})
    assert S.current_quarter([t], date(2026, 3, 31), "revenue", 60.0 * M, 0.0, 1) is None


def test_an_unconfirmed_later_quarter_is_refused():
    t = _rows_release("Three months ended June 30, 2026 2025", {"Revenue": [582.3, 105.1, 700.0]})
    assert S.current_quarter([t], date(2026, 6, 30), "revenue", 105.1 * M, 399.0 * M, 2) is None


def _asml_table():
    # ASML's layout: one table across periods, a spacer cell after each figure.
    return [["(Figures in millions of euros)", "Q3 2025", "", "Q4 2025", "", "FY 2024", "", "FY 2025", ""],
            ["Total net sales", "7,516", "", "9,718", "", "28,263", "", "32,667", ""],
            ["Gross profit", "3,880", "", "5,068", "", "14,492", "", "17,258", ""],
            ["Net income", "2,125", "", "2,840", "", "7,572", "", "9,600", ""]]


def test_a_multi_period_table_gives_each_quarter_its_own_column():
    t = _asml_table()
    fye = date(2025, 12, 31)
    q4 = S.quarter_candidates([t], date(2025, 12, 31), "revenue", fye)
    q3 = S.quarter_candidates([t], date(2025, 9, 30), "revenue", fye)
    assert 9718e6 in q4 and 7516e6 not in q4 and 32667e6 not in q4
    assert 7516e6 in q3 and 9718e6 not in q3


def test_a_year_printed_quarter_by_quarter_sums_to_the_20f():
    # ASML prints quarters, not year-to-date columns: 7,742 + 7,692 + 7,516 +
    # 9,718 = 32,668 against the 20-F's 32,667.
    c = {Q1: {7742 * M, 7742e3}, Q2: {7692 * M}, Q3: {7516 * M}, Q4: {9718 * M}}
    assert S.prove_year(c, 32667 * M) == {Q1: 7742 * M, Q2: 7692 * M, Q3: 7516 * M, Q4: 9718 * M}


def test_a_year_proven_by_its_year_to_date_columns_still_is():
    assert S.prove_year(_nebius_2025(), 529.8 * M) == {Q1: 50.9 * M, Q2: 105.1 * M, Q3: 146.1 * M, Q4: 227.7 * M}


def test_the_fiscal_quarter_of_a_date():
    assert S.fiscal_quarter(date(2025, 12, 31), date(2025, 12, 31)) == (4, 2025)
    assert S.fiscal_quarter(date(2025, 6, 30), date(2026, 3, 31)) == (1, 2026)


def test_a_spanning_header_reaches_every_column_under_it():
    # "Three months ended March 31," spans 2026 and 2025: the year-ago column
    # is March 31 2025, which is where a restated quarter is read from.
    html = ("<table><tr><td></td><td colspan=2>Three months ended March 31,</td>"
            "<td colspan=2>Six months ended March 31,</td></tr>"
            "<tr><td></td><td>2026</td><td>2025</td><td>2026</td><td>2025</td></tr>"
            "<tr><td>Revenue</td><td>399.0</td><td>50.9</td><td>700.0</td><td>90.0</td></tr>"
            "<tr><td>Net income</td><td>1</td><td>1</td><td>1</td><td>1</td></tr></table>")
    c = S.quarter_candidates(S.tables_of(html), date(2025, 3, 31), "revenue")
    assert 50.9 in c and 90.0 in c and 399.0 not in c


def test_an_aligned_quarter_is_read_beside_any_proven_column():
    # ASML Q1 2026: "Q4 2025 | Q1 2026"; Q4 2025 (9,718) is proven, which
    # proves the row and the scale; Q1 2026 is its own column.
    t = [["(Figures in millions of euros)", "Q4 2025", "", "Q1 2026", ""],
         ["Total net sales", "9,718", "", "7,742", ""], ["Net income", "2,840", "", "2,757", ""]]
    proven = {date(2025, 12, 31): 9718 * M}
    assert S.aligned_quarter([[t]], date(2026, 3, 31), "revenue", date(2025, 12, 31), proven) == 7742 * M


def test_an_aligned_quarter_with_no_proven_column_is_refused():
    t = [["(Figures in millions of euros)", "Q4 2025", "", "Q1 2026", ""],
         ["Total net sales", "9,718", "", "7,742", ""], ["Net income", "2,840", "", "2,757", ""]]
    proven = {date(2025, 12, 31): 9000 * M}
    assert S.aligned_quarter([[t]], date(2026, 3, 31), "revenue", date(2025, 12, 31), proven) is None


def test_an_empty_table_is_no_error():
    assert S.quarter_candidates([[]], date(2026, 3, 31), "revenue") == set()


class _FX:
    def to_usd(self, value, ccy, end, start=None):
        rate = {"USD": 1.0, "EUR": 1.10}[ccy]
        assert start is not None, "a flow is translated at the period's average rate"
        return value * rate, rate


def test_rows_are_usd_at_the_quarter_rate_and_tagged_with_the_6k():
    proven = {date(2026, 3, 31): {"revenue": 8767e6, "net_income": 2757e6}}
    source = {(date(2026, 3, 31), f): ("0001628280-26-025147", date(2026, 4, 15)) for f in ("revenue", "net_income")}
    rows = S.rows(proven, "EUR", source, _FX(), ["ASML"], 937966, date(2025, 12, 31))
    rev = next(r for r in rows if r["field"] == "revenue")
    assert rev["value"] == pytest.approx(8767e6 * 1.10)
    assert rev["tag"] == "6-K:0001628280-26-025147" and rev["filed"] == "2026-04-15"
    assert rev["period_type"] == "quarterly" and rev["fp"] == "Q1" and rev["fy"] == 2026
    assert rev["statement"] == "income" and rev["symbol"] == "ASML"


def test_a_quarter_the_filings_already_carry_is_not_rewritten():
    proven = {date(2025, 3, 31): {"revenue": 1.0}, date(2026, 3, 31): {"revenue": 2.0}}
    source = {(q, "revenue"): ("acc", date(2026, 4, 15)) for q in proven}
    rows = S.rows(proven, "USD", source, _FX(), ["X"], 1, date(2025, 12, 31),
                  already={(date(2025, 3, 31), "revenue")})
    assert [r["period_end"] for r in rows] == ["2026-03-31"]


def test_a_company_is_read_again_only_after_a_new_6k():
    subs = {"form": ["6-K", "20-F", "6-K"], "filingDate": ["2026-10-15", "2026-04-01", "2026-07-15"]}
    assert S.filed_6k_since(subs, date(2026, 10, 14))
    assert not S.filed_6k_since(subs, date(2026, 10, 16))


def test_the_job_is_scheduled_daily_after_the_8k_feed():
    from src import scheduler
    assert scheduler.JOBS["ingest:sixk-results"].hour == 4


def test_segment_rows_never_become_candidates():
    # A segment table (no net income row) and a segment line below the
    # consolidated total, both labelled "Revenue": only the total is read.
    html = ("<table><tr><td></td><td>Three months ended June 30, 2026</td></tr>"
            "<tr><td>Revenue</td><td>582.3</td></tr><tr><td>Net loss</td><td>(10.0)</td></tr>"
            "<tr><td>Revenue</td><td>349.4</td></tr></table>"
            "<table><tr><td>Segment</td><td>Three months ended June 30, 2026</td></tr>"
            "<tr><td>Revenue</td><td>232.9</td></tr></table>")
    c = S.quarter_candidates(S.tables_of(html), date(2026, 6, 30), "revenue")
    assert {round(x / 1e6, 1) for x in c if x > 1e6} == {582.3}


def test_only_columns_that_name_the_quarter_are_read():
    # A two-year table whose header names the quarter only once at the top:
    # no column of its own names it, so nothing is read rather than every cell.
    html = ("<table><tr><td>For the year ended December 31, 2025</td><td>2025</td><td>2024</td></tr>"
            "<tr><td>Revenue</td><td>529.8</td><td>91.5</td></tr><tr><td>Net income</td><td>82.5</td><td>(641.4)</td></tr></table>")
    assert S.quarter_candidates(S.tables_of(html), date(2025, 12, 31), "revenue") == set()


def test_one_figure_printed_twice_is_one_answer():
    # The release in millions, the statements in thousands: 105.1M and
    # 105,100K are the same Q2, not two answers.
    c = _nebius_2025()
    c[Q2] |= {105.1004 * M}
    assert S.chain_year(c, 529.8 * M)[Q2] == pytest.approx(105.1 * M, rel=1e-5)


def test_a_table_with_no_period_headed_columns_gives_nothing():
    html = ("<table><tr><td>Three months ended June 30, 2026 and 2025</td></tr>"
            "<tr><td>Revenue</td><td>582.3</td><td>105.1</td></tr><tr><td>Net loss</td><td>1</td><td>1</td></tr></table>")
    assert S.quarter_candidates(S.tables_of(html), date(2026, 6, 30), "revenue") == set()


def test_a_52_53_week_year_is_not_given_month_end_quarters():
    # CRDO-style year end on 1 Aug: the quarters fall on Saturdays the
    # filings name; month-end dates would not match the annual row's.
    assert S.quarter_ends(date(2026, 8, 1)) is None


def test_a_29_february_year_end_does_not_crash():
    assert S.reported_period(date(2026, 5, 12), date(2024, 2, 29)) == date(2026, 2, 28)


def test_a_value_is_stamped_with_the_earliest_document_that_printed_it():
    # Q1 2025 restated to 50.9 is printed first in the Q1 2026 release, a year
    # after the quarter: its row must carry that release's date, not the
    # quarter's own 6-K.
    origin = {50.9 * M: ("acc-2026", date(2026, 5, 13)), 55.3 * M: ("acc-2025", date(2025, 5, 20))}
    assert S.origin_of(50.9 * M, origin) == ("acc-2026", date(2026, 5, 13))
    assert S.origin_of(50.9004 * M, origin) == ("acc-2026", date(2026, 5, 13))


def test_classified_accessions_are_not_fetched_again(tmp_path, monkeypatch):
    # Shell or HSBC file a buyback 6-K most days: each must be classified once,
    # not re-downloaded with every daily run.
    calls = []
    subs = {"filings": {"recent": {"form": ["6-K", "6-K"], "filingDate": ["2026-10-15", "2026-10-01"],
                                   "accessionNumber": ["0001-26-000002", "0001-26-000001"]}}}
    index = {"directory": {"item": [{"name": "buyback.htm"}]}}

    def fake_json(url):
        calls.append(url)
        return subs if "submissions" in url else index

    def fake_html(url):
        calls.append(url)
        return "<html><table><tr><td>Shares repurchased</td></tr></table></html>"

    monkeypatch.setattr(S, "_json", fake_json)
    monkeypatch.setattr(S, "_html", fake_html)
    assert S.results_documents(1, date(2026, 9, 1), str(tmp_path)) == []
    first = len(calls)
    calls.clear()
    assert S.results_documents(1, date(2026, 9, 1), str(tmp_path)) == []
    assert calls == ["https://data.sec.gov/submissions/CIK0000000001.json"], calls
    assert first > len(calls)


def test_a_run_takes_the_newest_6ks_first_and_stops_when_its_budget_is_spent(monkeypatch, capsys):
    # The job shares the scheduler's slow lane with load:all and compute: on 29
    # October 2026 it ran ten hours and the morning's load ran at 17:33. Spent,
    # it stops. Newest first, so a budget is never spent on the same
    # alphabetical prefix every day while later filers age out of the window.
    import types

    clock = iter([0.0, 10.0, 20.0, 9999.0, 9999.0])
    monkeypatch.setattr(S.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(S, "_ciks", lambda: {"AAA": 1, "BBB": 2, "CCC": 3, "DDD": 4})
    filed = {1: "2026-10-28", 2: "2026-10-20", 3: "2026-10-30", 4: "2026-10-29"}
    monkeypatch.setattr(S, "_json", lambda url: {"filings": {"recent": {
        "form": ["6-K"], "filingDate": [filed[int(url.split("CIK")[1][:10])]]}}})
    seen = []
    monkeypatch.setattr(S, "ingest", lambda ch, fx, sym, cik, d, a: seen.append(sym) or 1)
    monkeypatch.setattr(S, "_statements", lambda ch, fx, sym, cik, d, a: 0)
    rows = [("AAA",), ("BBB",), ("CCC",), ("DDD",)]
    ch = types.SimpleNamespace(query=lambda sql: types.SimpleNamespace(result_rows=rows))
    assert S.run(ch, None, "2026-10-30", "/tmp", budget_s=60) == 2
    assert seen == ["CCC", "DDD"]  # BBB's 6-K is older than the three-day window
    assert "1 left" in capsys.readouterr().out


def test_a_run_reads_each_companys_statements_even_where_no_year_proved(monkeypatch):
    """Nebius's 20-F restated 2025, so its year proof writes nothing; its 6-Ks
    still carry its statements (sixk_statements)."""
    import types

    monkeypatch.setattr(S, "_ciks", lambda: {"NBIS": 1})
    monkeypatch.setattr(S, "ingest", lambda ch, fx, sym, cik, d, a: 0)
    read = []
    monkeypatch.setattr(S, "_statements", lambda ch, fx, sym, cik, d, a: read.append(sym) or 40)
    ch = types.SimpleNamespace(query=lambda sql: types.SimpleNamespace(result_rows=[("NBIS",)]))
    assert S.run(ch, None, "2026-10-30", "/tmp", days=None) == 40
    assert read == ["NBIS"]


def _sum_year_reference(cands, annual, rel_tol=0.0015):
    """sum_year as first written: every half-year key against every (Q3, Q4)."""
    if len(cands) != 4 or any(not c for c in cands.values()):
        return None
    q1, q2, q3, q4 = sorted(cands)
    tol = max(rel_tol * abs(annual), 1e-6)
    first = {}
    for a in cands[q1]:
        for b in cands[q2]:
            first.setdefault(round(a + b, 2), set()).add((a, b))
    found = set()
    for c in cands[q3]:
        for d in cands[q4]:
            for key, pairs in first.items():
                if abs(key + c + d - annual) <= tol:
                    for a, b in pairs:
                        if all(abs(v) >= S.MIN_PART * abs(annual) for v in (a, b, c, d)):
                            found.add((a, b, c, d))
    found = S._distinct(sorted(found), tol)
    return dict(zip((q1, q2, q3, q4), found[0], strict=True)) if len(found) == 1 else None


def test_sum_year_answers_as_before():
    import random

    rng = random.Random(7)
    qs = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]
    for _ in range(300):
        true = [rng.choice([1, 10, 100]) * rng.uniform(50, 150) for _ in qs]
        noise = [{round(rng.uniform(-200, 400), 1) for _ in range(rng.randint(1, 12))} for _ in qs]
        cands = {q: n | {round(v, 1)} for q, n, v in zip(qs, noise, true, strict=True)}
        annual = round(sum(round(v, 1) for v in true), 1)
        assert S.sum_year(cands, annual) == _sum_year_reference(cands, annual)


def test_sum_year_on_a_release_with_many_figures_is_quick():
    """On 6 November 2026 the 04:30 run held the scheduler for ten hours:
    every half-year key was tried against every (Q3, Q4) pair."""
    import random
    import time

    rng = random.Random(1)
    qs = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]
    cands = {q: {round(rng.uniform(0, 5_000), 1) for _ in range(250)} for q in qs}
    t = time.monotonic()
    S.sum_year(cands, 9_000.0)
    assert time.monotonic() - t < 5


def _pair_reference(a, b, target, rel_tol):
    tol = max(rel_tol * abs(target), 1e-6)

    def part(v):
        return abs(v) >= S.MIN_PART * abs(target) and abs(v - target) > tol

    hits = S._distinct([(x, y) for x in a for y in b
                        if part(x) and part(y) and abs(x + y - target) <= tol], tol)
    return hits[0] if len(hits) == 1 else None


def test_pair_answers_as_before():
    import random

    rng = random.Random(3)
    for _ in range(500):
        x, y = rng.uniform(10, 500), rng.uniform(10, 500)
        a = {round(rng.uniform(-50, 600), 1) for _ in range(rng.randint(1, 15))} | {round(x, 1)}
        b = {round(rng.uniform(-50, 600), 1) for _ in range(rng.randint(1, 15))} | {round(y, 1)}
        target = round(round(x, 1) + round(y, 1), 1)
        assert S._pair(a, b, target, 0.0015) == _pair_reference(a, b, target, 0.0015)


def test_pair_on_a_release_with_many_figures_is_quick():
    import random
    import time

    rng = random.Random(2)
    a = {round(rng.uniform(0, 5_000), 1) for _ in range(3_000)}
    b = {round(rng.uniform(0, 5_000), 1) for _ in range(3_000)}
    t = time.monotonic()
    S._pair(a, b, 5_000.0, 0.0015)
    assert time.monotonic() - t < 5


def _quarter_doc(acc: str, filed: date, heading: str, revenue: float | None) -> dict:
    rev = f"<tr><td>Revenue</td><td>{revenue:,.1f}</td><td>1.0</td></tr>" if revenue is not None else ""
    html = ("<html><body><p>(In millions of U.S. dollars)</p><table>"
            f"<tr><td></td><td>Three months ended {heading}</td></tr><tr><td></td><td>2025</td><td>2024</td></tr>"
            f"{rev}<tr><td>Net income</td><td>2.0</td><td>2.0</td></tr></table></body></html>")
    return {"accession": acc, "filed": filed, "html": html}


def test_a_document_filed_before_a_quarter_ends_does_not_report_it(monkeypatch):
    # Endeavour Silver's Q4 2025 revenue was read from its May 2025 release
    # and Ericsson's quarters a year after the release that printed them.
    monkeypatch.setattr(S, "_local_annual", lambda ch, symbol, fx, ccy: {"revenue": {Q4: 400 * M}})
    docs = [
        _quarter_doc("q1", date(2025, 5, 10), "March 31,", 100.0),
        _quarter_doc("early", date(2025, 5, 12), "December 31,", 100.0),
        _quarter_doc("q2", date(2025, 8, 10), "June 30,", 100.0),
        _quarter_doc("q3", date(2025, 11, 10), "September 30,", 100.0),
        _quarter_doc("q4", date(2026, 2, 20), "December 31,", None),
    ]
    proven, _ = S._prove(None, None, "X", docs, [S.tables_of(d["html"]) for d in docs], "USD")
    assert "revenue" not in proven.get(Q4, {})


def test_every_currency_the_releases_name_is_tried_most_named_first():
    # POSCO's releases name KRW and USD eight times each; which was tried
    # depended on the process's string hashing, and USD proves nothing.
    assert S.currencies(["USD", "KRW"] * 8) == ["KRW", "USD"]
    assert S.currencies(["EUR", "USD", "EUR", "GBP"]) == ["EUR", "GBP", "USD"]
    assert S.currencies([]) == ["USD"]


def test_a_year_proven_two_ways_at_two_roundings_is_one_answer():
    """Bitdeer prints each quarter in millions to one decimal and again in
    thousands: its year-to-date columns proved Q1 2025 as 70,128 and its
    quarters alone as 70.1, and the year was refused as two answers."""
    M = 1e6
    q = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]
    cands = {q[0]: {70.1 * M, 70.128 * M}, q[1]: {155.6 * M, 155.582 * M, 225.71 * M},
             q[2]: {169.7 * M, 169.708 * M, 395.418 * M}, q[3]: {224.8 * M, 620.3 * M}}
    got = S.prove_year(cands, 620.253 * M)
    truth = {q[0]: 70.128 * M, q[1]: 155.582 * M, q[2]: 169.708 * M, q[3]: 224.8 * M}
    # The finer printing of every quarter: one answer at two roundings keeps
    # the thousands.
    assert got == truth


def test_the_two_identities_agreeing_but_for_rounding_are_one_answer(monkeypatch):
    M = 1e6
    q = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]
    a = {q[0]: 70.1 * M, q[1]: 155.582 * M, q[2]: 169.7 * M, q[3]: 224.8 * M}
    b = {q[0]: 70.128 * M, q[1]: 155.6 * M, q[2]: 169.708 * M, q[3]: 224.8 * M}
    monkeypatch.setattr(S, "chain_year", lambda c, y: a)
    monkeypatch.setattr(S, "sum_year", lambda c, y: b)
    assert S.prove_year({}, 620.253 * M) == {q[0]: 70.128 * M, q[1]: 155.582 * M,
                                             q[2]: 169.708 * M, q[3]: 224.8 * M}
    far = {**b, q[0]: 80 * M}
    monkeypatch.setattr(S, "sum_year", lambda c, y: far)
    assert S.prove_year({}, 620.253 * M) is None


def _bitdeer_q3():
    # Bitdeer's third quarter of 2026, in thousands, under US GAAP: its 2025
    # quarters were proven under IFRS, and the year-ago net loss restated from
    # $266.7M to $30.1M proves nothing.
    return _rows_release("Three months ended September 30, 2026 2025 Nine months ended September 30, 2026 2025",
                         {"Total revenues": [320_750, 169_710, 738_460, 395_420],
                          "Total cost of revenues": [-309_896, -129_998, -775_181, -386_533],
                          "Net (loss) income": [-125_503, -30_104, -377_308, 12_274]})


def test_a_restated_quarter_is_read_in_the_column_of_its_proven_revenue():
    t = _bitdeer_q3()
    assert S.pinned_quarter([t], date(2026, 9, 30), "net_income", 320.75 * M) == -125_503_000


def test_no_column_holding_the_proven_revenue_means_no_quarter():
    t = _bitdeer_q3()
    assert S.pinned_quarter([t], date(2026, 9, 30), "net_income", 300.0 * M) is None


def test_a_table_for_another_period_pins_nothing():
    t = _bitdeer_q3()
    assert S.pinned_quarter([t], date(2026, 6, 30), "net_income", 320.75 * M) is None


def test_a_line_the_statement_does_not_print_pins_nothing():
    assert S.pinned_quarter([_bitdeer_q3()], date(2026, 9, 30), "gross_profit", 320.75 * M) is None


def test_a_cost_printed_in_brackets_is_a_cost():
    assert S.pinned_quarter([_bitdeer_q3()], date(2026, 9, 30), "cost_of_revenue", 320.75 * M) == 309_896_000


def test_a_pinned_cost_that_does_not_leave_the_gross_profit_is_dropped():
    # North American Construction's release prints cost of sales before
    # depreciation and gross profit after it: 319.2 - 220.4 is not 42.8.
    q = {"revenue": 319_219_000, "gross_profit": 42_813_000, "cost_of_revenue": 220_397_000}
    assert S.unbalanced_pins(q, {"cost_of_revenue"}) == {"cost_of_revenue"}


def test_a_pinned_cost_that_leaves_the_gross_profit_stands():
    q = {"revenue": 100.0 * M, "gross_profit": 40.0 * M, "cost_of_revenue": 60.0 * M}
    assert S.unbalanced_pins(q, {"cost_of_revenue", "gross_profit"}) == set()


def test_an_unbalanced_quarter_drops_only_what_was_pinned():
    q = {"revenue": 100.0 * M, "gross_profit": 40.0 * M, "cost_of_revenue": 70.0 * M}
    assert S.unbalanced_pins(q, set()) == set()
    assert S.unbalanced_pins(q, {"gross_profit"}) == {"gross_profit"}


def test_a_pinned_cost_with_nothing_to_balance_against_stands():
    assert S.unbalanced_pins({"revenue": 320.75 * M, "cost_of_revenue": 309.9 * M}, {"cost_of_revenue"}) == set()


def test_a_6ks_results_documents_are_read_for_guidance_as_one_release():
    from datetime import date as _d

    from src.ingest.sixk_results import guidance_filings

    docs = [
        {"accession": "a-1", "filed": _d(2026, 7, 15), "html": "<p>Q2 sales €9.3 billion</p>"},
        {"accession": "a-2", "filed": _d(2026, 10, 14), "html": "<p>ASML expects Q4 2026</p>"},
        {"accession": "a-2", "filed": _d(2026, 10, 14), "html": "<td>total net sales €14.2 billion</td>"},
        {"accession": "c-1", "filed": _d(2026, 11, 5), "html": "<p>(in millions of Canadian dollars)</p>"},
    ]
    got = guidance_filings(docs, "ASML", 937966, "1231")
    assert [f["accession"] for f in got] == ["c-1", "a-2", "a-1"]
    a2 = got[1]
    assert "ASML expects Q4 2026" in a2["text"] and "€14.2 billion" in a2["text"]
    assert (a2["dollar"], a2["filed"], a2["fye"]) == ("USD", "2026-10-14", "1231")
    assert got[0]["dollar"] == "CAD"


def test_a_loss_first_label_is_net_income_and_operating_income():
    """Endava since it turned loss-making: "(loss) / profit for the period"."""
    from src.ingest.sixk_results import _matches
    assert _matches("net_income", "(loss) / profit for the period")
    assert _matches("operating_income", "operating (loss) / profit")
    assert not _matches("net_income", "(loss) / profit for the period before tax")


def test_a_year_row_under_a_merged_label_lines_up_with_its_columns():
    """Endava's label cell spans the period and year rows, so the year row
    is short on the left; read from column 0 it put 2024 over 2025."""
    from src.ingest.sixk_results import _column_headers
    t = [["STATEMENT", "STATEMENT", "Nine Months Ended March 31", "Nine Months Ended March 31",
          "Three Months Ended March 31", "Three Months Ended March 31"],
         ["2025", "2024", "2025", "2024"],
         ["£'000", "£'000", "£'000", "£'000"],
         ["Revenue", "Revenue", "585,479", "546,338", "194,838", "174,365"]]
    heads = _column_headers(t)
    assert heads[2:] == ["Nine Months Ended March 31 2025 £'000", "Nine Months Ended March 31 2024 £'000",
                         "Three Months Ended March 31 2025 £'000", "Three Months Ended March 31 2024 £'000"]
