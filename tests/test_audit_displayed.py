"""The audit of what the app shows about one company (src/audit/displayed.py)."""

from __future__ import annotations

from datetime import date

import pytest

from src.audit import displayed as d
from src.transform.policy_read import NoAnswer

TEXT = ("NVIDIA CORPORATION. Total revenue $ 115,844 $ 57,006 103 %. At the end of fiscal year 2026, we had "
        "approximately 42,000 employees in 38 countries. Colette Kress will step down as Chief Financial Officer "
        "on January 31, 2027. Gross margin was 74.8 percent of revenue in the quarter.")
DOC = d.Doc("10-Q", "2026-12-09", "2026-10-25", "https://sec/q", TEXT, TEXT, False)


def item(value, label="Revenue", unit="USD", period="2026-10-25", **more):
    return {"id": label, "tab": "Financials", "label": label, "value": value, "unit": unit,
            "period": period, "read": True, **more}


def answer(verdict, quote="", right=None, why="", n=1):
    return {"item": n, "verdict": verdict, "right_value": right, "quote": quote, "why": why}


def yes(state, statement):
    return 0.9


def no(state, statement):
    return 0.1


REV = "Total revenue $ 115,844 $ 57,006 103 %"


def fact(field="revenue", end="2026-10-25", **more):
    return {"field": field, "period_end": end, "period_type": "quarterly", **more}


def official(value, field="revenue"):
    return {"field": field, "period_end": "2026-10-25", "period_type": "quarterly", "value": value,
            "filed": "2026-12-09", "tag": "Revenues"}


def test_a_statement_figure_is_checked_against_the_secs_own():
    i = item(115_844e6, fact=fact())
    assert d.replay([i], [official(115_844e6)])["Revenue"]["verdict"] == "confirmed"
    wrong = d.replay([i], [official(120_000e6)])["Revenue"]
    assert (wrong["verdict"], wrong["value"], wrong["source"]) == (
        "wrong", 120_000e6, "SEC company data, filed 2026-12-09")
    assert d.replay([i], []) == {}


def test_an_outflow_shown_as_an_amount_matches_either_sign():
    i = item(4_422e6, "Capex", fact=fact("capex", unsigned=True))
    assert d.replay([i], [official(-4_422e6, "capex")])["Capex"]["verdict"] == "confirmed"
    signed = item(4_422e6, "Net income", fact=fact("net_income"))
    assert d.replay([signed], [official(-4_422e6, "net_income")])["Net income"]["verdict"] == "wrong"


def test_a_quote_states_a_number_in_any_scale_but_a_percent_only_as_printed():
    assert d.states(REV, 115_844e6, "USD")
    assert not d.states(REV, 116_900e6, "USD")
    assert d.states("we had approximately 42,000 employees", 42_000, "count")
    assert not d.states("74.8 percent", 748, "percent")
    assert d.states("74.8 percent", 74.8, "percent")


def test_a_confirmation_needs_the_filings_own_words_with_the_number():
    i = item(115_844e6)
    v = d.settle(i, answer("confirmed", REV), [DOC], yes)
    assert (v["verdict"], v["source"], v["source_url"]) == ("confirmed", "10-Q, filed 2026-12-09", "https://sec/q")
    # A quote that is not in the filing, or states another number, proves nothing.
    assert d.settle(i, answer("confirmed", "Total revenue was $ 115,844 million"), [DOC], yes)["verdict"] == "not_found"
    assert d.settle(item(99e9), answer("confirmed", REV), [DOC], yes)["verdict"] == "not_found"


def test_wrong_needs_the_number_the_quote_and_the_second_reader():
    i = item(41_000, "Employees", "count")
    q = "we had approximately 42,000 employees in 38 countries"
    v = d.settle(i, answer("wrong", q, "42000", "The annual report says 42,000."), [DOC], yes)
    assert (v["verdict"], v["value"]) == ("wrong", 42_000)
    # The second reader does not agree: nothing is claimed.
    assert d.settle(i, answer("wrong", q, "42000", "x"), [DOC], no)["verdict"] == "not_found"
    # The right value is not in the quote: at most doubtful.
    assert d.settle(i, answer("wrong", q, "45000", "The report disagrees."), [DOC], yes)["verdict"] == "doubtful"
    # No second reader at all: never wrong, never doubtful.
    assert d.settle(i, answer("wrong", q, "42000", "x"), [DOC], None)["verdict"] == "not_found"


def test_the_same_figure_called_wrong_is_confirmed():
    v = d.settle(item(115_844e6), answer("wrong", REV, "115844000000", "x"), [DOC], yes)
    assert v["verdict"] == "confirmed"


def test_a_departed_officer_is_doubtful_with_the_reason():
    i = item("Chief Financial Officer", "Colette Kress", "text", "")
    q = "Colette Kress will step down as Chief Financial Officer"
    v = d.settle(i, answer("doubtful", q, why="She is leaving the office."), [DOC], yes)
    assert (v["verdict"], v["reason"], v["quote"]) == ("doubtful", "She is leaving the office.", q)


def test_a_text_shown_with_its_quote_stands_on_that_quote():
    i = item("It employs 42,000 people.", "Who", "text", "", quote="approximately 42,000 employees in 38 countries")
    assert d.own_quote(i, [DOC], yes)["verdict"] == "confirmed"
    assert d.own_quote(i, [DOC], no)["verdict"] == "doubtful"
    assert d.own_quote(i, [DOC], None) is None
    assert d.own_quote({**i, "quote": "nothing the filing says at all"}, [DOC], yes)["verdict"] == "doubtful"


def test_a_broken_13f_report_is_not_a_trade():
    positions = {(1374170, "2026-06-30"): 1625, (1374170, "2026-09-30"): 1,
                 (1812095, "2026-06-30"): 3439, (1812095, "2026-09-30"): 6,
                 (315066, "2026-06-30"): 4100, (315066, "2026-09-30"): 4050,
                 (7, "2026-06-30"): 12, (7, "2026-09-30"): 1}

    def named(cik):
        return item(-1e8, str(cik), "shares", holder={"cik": cik, "period": "2026-09-30", "prior": "2026-06-30"})

    got = d.movers([named(c) for c in (1374170, 1812095, 315066, 7)], positions)
    assert [got[k]["verdict"] for k in ("1374170", "1812095", "315066", "7")] == [
        "doubtful", "doubtful", "confirmed", "confirmed"]
    assert "1,625 companies one quarter and 1 the next" in got["1374170"]["reason"]


def test_two_official_readings_that_disagree_are_not_shown_as_right():
    i = item(115_844e6)
    ok, bad = d.verdict(i, "confirmed", source="SEC"), d.verdict(i, "wrong", value=1.0, source="SEC")
    assert d.combine(i, ok, d.verdict(i, "wrong", value=2.0))["verdict"] == "doubtful"
    assert d.combine(i, ok, d.verdict(i, "not_found"))["verdict"] == "confirmed"
    assert d.combine(i, bad, d.verdict(i, "confirmed"))["verdict"] == "confirmed"
    assert d.combine(i, bad, d.verdict(i, "not_found"))["value"] == 1.0
    assert d.combine(i, None, None)["verdict"] == "unchecked"


def test_items_are_asked_in_batches_and_an_unanswered_batch_is_unchecked():
    items = [{**item(115_844e6), "id": str(n)} for n in range(d.BATCH + 5)]
    asked = []

    def ask(given, question, schema):
        asked.append(question)
        assert REV in given
        if f"items {d.BATCH + 1} to" in question:
            raise NoAnswer("refusal")
        return {"answers": [answer("confirmed", REV, n=n) for n in range(1, d.BATCH + 1)]}

    got = {v["id"]: v["verdict"] for v in d.audit("NVIDIA", items, None, {}, [DOC], ask, yes)}
    assert [got[str(n)] for n in (0, d.BATCH - 1, d.BATCH, d.BATCH + 4)] == [
        "confirmed", "confirmed", "unchecked", "unchecked"]
    assert len(asked) == 3  # the failed batch is asked twice


@pytest.mark.parametrize("doc, period, expected", [
    (DOC, "2026-10-25", "not_found"),
    (DOC._replace(cut=True), "2026-10-25", "unchecked"),
    (DOC, "2027-01-31", "unchecked"),
])
def test_missing_means_missing_only_when_the_filing_was_read_whole(doc, period, expected):
    i = item(5e9, period=period)
    got = d.audit("N", [i], None, {}, [doc], lambda *a: {"answers": [answer("not_found")]}, yes)
    assert got[0]["verdict"] == expected


def test_with_no_reader_everything_is_unchecked_but_code_still_checks():
    items = [item(115_844e6, fact=fact()), item("x", "CEO", "text")]
    got = d.audit("N", items, [official(115_844e6)], {}, [], None, None)
    assert [v["verdict"] for v in got] == ["confirmed", "unchecked"]


def test_only_a_recent_missing_or_different_figure_is_outdated():
    old = {**official(1.0), "period_end": "2015-10-25"}
    served = {("revenue", "2026-10-25", "quarterly"): 115_844e6}
    today = date(2026, 12, 24)
    assert d.outdated(served, [official(115_844e6), old], today) == 0
    assert d.outdated(served, [official(120_000e6)], today) == 1
    assert d.outdated({}, [official(115_844e6)], today) == 1


def test_a_split_changes_the_filed_per_share_figure_not_its_rightness():
    # NVIDIA filed $0.76 for its May 2021 quarter; after a 10-for-1 split the site shows $0.076.
    split = d.Basis(splits=(("2027-01-10", 10.0),))
    eps = item(0.076, "EPS", "per_share", fact=fact("eps_diluted"))
    assert d.replay([eps], [official(0.76, "eps_diluted")], split)["EPS"]["verdict"] == "confirmed"
    count = item(24_500e6, "Shares", "shares", fact=fact("shares_diluted"))
    assert d.replay([count], [official(2_450e6, "shares_diluted")], split)["Shares"]["verdict"] == "confirmed"
    # Not restated: the right value is the one on today's shares.
    stale = d.replay([item(0.76, "EPS", "per_share", fact=fact("eps_diluted"))], [official(0.76, "eps_diluted")], split)["EPS"]
    assert (stale["verdict"], stale["value"]) == ("wrong", pytest.approx(0.076))
    # A split before the filing is already in it.
    assert d.replay([eps], [official(0.076, "eps_diluted")], d.Basis(splits=(("2026-06-10", 10.0),)))["EPS"]["verdict"] == "confirmed"


def test_a_figure_restated_for_the_site_is_not_looked_up_in_the_filing():
    asked = []

    def ask(given, q, schema):
        asked.append(given.split("Every item the site shows")[1])
        return {"answers": []}

    items = [item(1e9, "Revenue"), item(2.5, "EPS", "per_share"), item(74.8, "Gross margin", "percent")]
    for basis, seen in ((d.Basis(), {"Revenue", "EPS", "Gross margin"}), (d.Basis(currency="EUR"), {"Gross margin"}),
                        (d.Basis(ads=5.0), {"Revenue", "Gross margin"}),
                        (d.Basis(splits=(("2026-12-20", 4.0),)), {"Revenue", "Gross margin"})):
        asked.clear()
        d.audit("NVIDIA", items, [], {}, [DOC], ask, yes, basis)
        assert {i["label"] for i in items if i["label"] in asked[0]} == seen, basis


def test_the_reporting_currency_is_the_newest_balance_sheets():
    def cf(**units):
        return {"facts": {"ifrs-full": {"Assets": {"units": {u: [{"end": e}] for u, e in units.items()}}}}}

    assert d.home_currency(cf(USD="2019-12-31", EUR="2025-12-31")) == "EUR"
    assert d.home_currency(cf(USD="2025-12-31", TWD="2025-12-31")) == "USD"
    assert d.home_currency({}) == "USD"


def test_capital_spending_may_count_the_software_a_company_builds():
    rows = [official(-162.756e6, "capex"), official(25.934e6, "capitalized_software")]
    capex = {"label": "Capex", "fact": fact("capex", unsigned=True)}
    assert d.replay([item(188.69e6, **capex)], rows)["Capex"]["verdict"] == "confirmed"
    assert d.replay([item(162.756e6, **capex)], rows)["Capex"]["verdict"] == "confirmed"
    assert d.replay([item(500e6, **capex)], rows) == {}


def test_two_filed_figures_for_one_quarter_are_a_doubt_not_a_correction():
    # Micron's September 2026 quarter: $405M in its release, $379M by its annual report.
    basis = d.Basis(released={("sbc", "2026-10-25", "quarterly"): 405e6})
    got = d.replay([item(405e6, "SBC", fact=fact("sbc"))], [official(379e6, "sbc")], basis)["SBC"]
    assert (got["verdict"], got["value"]) == ("doubtful", None)


def _quarterly(risks: str) -> str:
    return ("Table of Contents Item 1. Financial Statements 3 Item 1A. Risk Factors 40 "
            "Item 2. Unregistered Sales of Equity Securities 41 "
            + "Compute revenue was $105,970 million. " * 400
            + "see Part II, Item 1A, “Risk Factors” of this report. "
            + "Item 1A. Risk Factors " + risks + " Item 2. Unregistered Sales of Equity Securities and Use of Proceeds "
            + "We repurchased 12 million shares.")


def test_a_quarterly_report_loses_only_its_risk_factors():
    """NVIDIA's 10-Q of 9 December 2026: the contents entry was taken for the
    section, which then ran to the end, and the model was shown 35,522 of
    266,627 characters. Thirteen right figures came back "not found"."""
    shown = d.without_risks("10-Q", _quarterly("Demand may fall. " * 1000))
    assert "$105,970" in shown and "repurchased 12 million" in shown
    assert "Demand may fall" not in shown


def test_a_report_whose_risk_section_has_no_end_is_left_whole():
    text = "Item 1A. Risk Factors " + "Demand may fall. " * 1000 + "Compute revenue was $105,970 million."
    assert d.without_risks("10-Q", text) == text
