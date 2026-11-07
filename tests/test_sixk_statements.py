"""Full quarterly statements from a foreign filer's 6-K, with the labels its
20-F taught.

Nebius furnishes its quarters as 6-K exhibits: a release and, since 2026,
complete interim statements. findata read five income lines from them, and
only where four quarters summed to the 20-F; its 20-F restated 2025, so the
Financials tab showed revenue and nothing else.
"""
from datetime import date
from pathlib import Path

import pytest

from src.ingest import sixk_statements as S

FIX = Path(__file__).parent / "fixtures" / "sixk" / "nbis"

#: (accession, filed) per fixture: the 6-K's date places its quarter.
FILED = {
    "0001104659-25-015480": date(2025, 2, 20),
    "0001104659-25-075028": date(2025, 8, 7),
    "0001104659-25-088860": date(2025, 9, 10),
    "0001104659-26-013946": date(2026, 2, 12),
    "0001104659-26-059872": date(2026, 5, 13),
    "0001104659-26-064092": date(2026, 5, 20),
    "0001104659-26-094568": date(2026, 8, 12),
    "0001104659-26-094844": date(2026, 8, 12),
}

#: What NBIS's 20-F filed, in USD, by field and fiscal year end.
Y23, Y24, Y25 = date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31)
ANNUAL = {
    "revenue": {Y23: 9.8e6, Y24: 91.5e6, Y25: 529.8e6},
    "cost_of_revenue": {Y23: 19.6e6, Y24: 43.7e6, Y25: 166.2e6},
    "research_and_development": {Y23: 87.1e6, Y24: 114.8e6, Y25: 177.3e6},
    "selling_general_admin": {Y23: 159.5e6, Y24: 255.5e6, Y25: 380.1e6},
    "operating_income": {Y23: -285.7e6, Y24: -399.6e6, Y25: -611.7e6},
    "pretax_income": {Y23: -297.0e6, Y24: -353.0e6, Y25: 13.8e6},
    "income_tax_expense": {Y23: 2.0e6, Y24: -1.0e6, Y25: 4.0e6},
    "net_income": {Y23: 241.3e6, Y24: -641.4e6, Y25: 82.5e6},
    "eps_basic": {Y23: 0.65, Y24: -2.28, Y25: 0.34},
    "eps_diluted": {Y23: 0.65, Y24: -2.28, Y25: 0.33},
    "cash_and_equivalents": {Y23: 110.7e6, Y24: 2434.7e6, Y25: 3678.1e6},
    "current_assets": {Y23: 3453.5e6, Y24: 2533.3e6, Y25: 4711.4e6},
    "ppe_net": {Y23: 128.2e6, Y24: 846.7e6, Y25: 5553.3e6},
    "intangibles": {Y23: 4.2e6, Y24: 4.9e6, Y25: 19.7e6},
    "total_assets": {Y23: 8755.1e6, Y24: 3548.6e6, Y25: 12430.6e6},
    "current_liabilities": {Y23: 3870.4e6, Y24: 264.0e6, Y25: 1527.8e6},
    "debt_current": {Y23: 6.8e6, Y24: 6.1e6, Y25: 24.5e6},
    "debt_noncurrent": {Y23: 551.2e6, Y25: 4103.2e6},
    "total_liabilities": {Y23: 5461.2e6, Y24: 294.9e6, Y25: 7836.6e6},
    "retained_earnings": {Y23: 3859.4e6, Y24: 3218.0e6, Y25: 3300.5e6},
    "stockholders_equity": {Y23: 3293.9e6, Y24: 3253.7e6, Y25: 4594.0e6},
    "operating_cash_flow": {Y23: 829.8e6, Y24: 245.6e6, Y25: 384.8e6},
    "investing_cash_flow": {Y23: -1212.1e6, Y24: 311.6e6, Y25: -4229.3e6},
    "financing_cash_flow": {Y23: 375.6e6, Y24: 825.5e6, Y25: 5125.5e6},
    "capex": {Y23: 82.9e6, Y24: 807.5e6, Y25: 4066.0e6},
}

#: Revenue the year proof already holds per quarter (sixk_results).
REVENUE_Q = {
    date(2025, 3, 31): 50.9e6, date(2025, 6, 30): 105.1e6, date(2025, 9, 30): 146.1e6,
    date(2025, 12, 31): 227.7e6, date(2026, 3, 31): 399.0e6, date(2026, 6, 30): 582.3e6,
}


@pytest.fixture(scope="module")
def docs():
    out = []
    for p in sorted(FIX.iterdir()):
        acc = p.name.split("_")[0]
        out.append(S.Doc(acc, FILED[acc], S.sk.tables_of(p.read_text())))
    return out


@pytest.fixture(scope="module")
def labels(docs):
    return S.learn([d.tables for d in docs], ANNUAL)


def _prior(y):
    """The 20-F's figures at year end `y`: the anchor for a balance sheet's prior column."""
    return {f: by[y] for f, by in ANNUAL.items() if y in by}


def _doc(docs, acc):
    return next(d for d in docs if d.accession == acc)


# ------------------------------------------------------------------ learning


def test_labels_are_learned_from_columns_that_match_the_20f(labels):
    k = S._key
    assert labels[k("net income / (loss)")].field == "net_income"
    assert labels[k("property and equipment, net")].field == "ppe_net"
    assert labels[k("total assets")].field == "total_assets"
    assert labels[k("net cash provided by / (used in) operating activities")].field == "operating_cash_flow"


def test_an_outflow_printed_negative_is_learned_with_its_sign(labels):
    capex = [lb for lb in labels.values() if lb.field == "capex"]
    assert capex and all(lb.sign == -1 for lb in capex)


def _table(header: str, rows: dict[str, list[str]]) -> list[list[str]]:
    return [["", *header.split("|")]] + [[k, *v] for k, v in rows.items()]


def test_a_column_matching_fewer_than_three_fields_teaches_nothing():
    """One figure equal to a 20-F figure is a coincidence, not a column."""
    t = _table("2024|2025", {"Revenues": ["1.0", "91.5"], "Other": ["7.0", "43.7"], "Misc": ["1", "2"]})
    assert S.learn([[t]], ANNUAL) == {}


def test_a_per_share_line_keeps_its_own_unit():
    t = _table("2023|2024", {
        "Revenues": ["9.8", "91.5"], "Cost of revenues": ["19.6", "43.7"], "Total assets": ["8,755.1", "3,548.6"],
        "Net loss per share:": [], "Basic": ["0.65", "(2.28)"], "Diluted": ["0.65", "(2.28)"],
    })
    learned = S.learn([[t]], ANNUAL)
    assert learned["net loss per share|diluted"] == S.Learned("eps_diluted", 1, pytest.approx(1e-6))
    assert learned["net loss per share|basic"].field == "eps_basic"


def test_only_a_cash_flow_line_is_learned_with_its_sign_flipped():
    """Capex is printed as an outflow; a balance-sheet line never is, so a
    figure matching one only once negated is a coincidence (Nebius's "VAT
    reclaimable" against its current debt)."""
    t = _table("2023|2024", {
        "Total assets": ["8,755.1", "3,548.6"], "Total liabilities": ["5,461.2", "294.9"],
        "Total current assets": ["3,453.5", "2,533.3"], "VAT reclaimable": ["1.0", "(6.1)"],
    })
    learned = S.learn([[t]], ANNUAL)
    assert learned["total assets"].field == "total_assets"
    assert "vat reclaimable" not in learned


@pytest.mark.parametrize("a,b", [
    ("Net cash provided by / (used in) investing activities", "Net cash used in investing activities"),
    ("Income tax expense / (benefit)", "Income tax expense"),
    ("Net income / (loss)", "Net income"),
])
def test_a_label_reworded_between_releases_is_the_same_line(a, b):
    assert S.rows_of([[a, "1.0", "2.0"]])[0].key == S.rows_of([[b, "1.0", "2.0"]])[0].key


def test_two_lines_printing_one_fields_figure_teach_neither():
    """In a real column two different lines can print the same figure
    (Nebius's "Other investing activities" and its stock compensation): the
    figure cannot say which is the field."""
    t = _table("2023|2024", {
        "Total assets": ["8,755.1", "3,548.6"], "Total liabilities": ["5,461.2", "294.9"],
        "Total current assets": ["3,453.5", "2,533.3"],
        "Intangible assets": ["999.0", "846.7"], "Property and equipment": ["777.0", "846.7"],
    })
    learned = S.learn([[t]], ANNUAL)
    assert "intangible assets" not in learned and "property and equipment" not in learned


def test_lines_always_equal_to_each_other_both_teach():
    t = _table("2023|2024", {
        "Total assets": ["8,755.1", "3,548.6"], "Total liabilities and equity": ["8,755.1", "3,548.6"],
        "Total liabilities": ["5,461.2", "294.9"], "Total current assets": ["3,453.5", "2,533.3"],
    })
    learned = S.learn([[t]], ANNUAL)
    assert learned["total assets"].field == learned["total liabilities and equity"].field == "total_assets"


def test_a_figure_shorter_than_three_digits_teaches_nothing():
    t = _table("2023|2024", {
        "Total assets": ["8,755.1", "3,548.6"], "Total liabilities": ["5,461.2", "294.9"],
        "Total current assets": ["3,453.5", "2,533.3"], "Some small line": ["1.0", "6.1"],
    })
    assert "some small line" not in S.learn([[t]], ANNUAL)


def test_a_row_of_percentages_is_not_a_line():
    assert S.rows_of([["As a percentage of revenues", "12.3", "%", "15.0", "%"]]) == []


def test_a_label_that_matches_two_fields_is_not_learned():
    t = _table("2024|2025", {
        "Revenues": ["1.0", "91.5"], "Cost of revenues": ["1.0", "43.7"],
        "Total assets": ["1.0", "3,548.6"], "Odd line": ["1.0", "114.8"],
    })
    t2 = _table("2024|2025", {
        "Revenues": ["1.0", "91.5"], "Cost of revenues": ["1.0", "43.7"],
        "Total assets": ["1.0", "3,548.6"], "Odd line": ["1.0", "255.5"],
    })
    learned = S.learn([[t], [t2]], ANNUAL)
    assert "odd line" not in learned
    assert learned["cost of revenues"].field == "cost_of_revenue"


# ------------------------------------------------------------------- reading


def test_the_interim_statements_are_read_for_their_quarter(docs, labels):
    q = date(2026, 6, 30)
    r = S.read(_doc(docs, "0001104659-26-094844").tables, q, {"revenue": REVENUE_Q[q]}, _prior(Y25), labels)
    assert r.flows["net_income"] == pytest.approx(-190.4e6)
    assert r.flows["pretax_income"] == pytest.approx(-176.7e6)
    assert r.balance["total_assets"] == pytest.approx(27961.5e6)
    assert r.balance["ppe_net"] == pytest.approx(13045.2e6)
    assert r.balance["cash_and_equivalents"] == pytest.approx(8042.1e6)
    assert r.ytd["operating_cash_flow"] == pytest.approx(4504.1e6)
    assert r.ytd["capex"] == pytest.approx(8130.3e6)


def test_the_release_is_read_like_the_statements(docs, labels):
    q = date(2026, 6, 30)
    r = S.read(_doc(docs, "0001104659-26-094568").tables, q, {"revenue": REVENUE_Q[q]}, _prior(Y25), labels)
    assert r.flows["net_income"] == pytest.approx(-190.4e6)
    assert r.balance["total_assets"] == pytest.approx(27961.5e6)


def test_no_income_figure_is_read_where_revenue_does_not_anchor_the_column(docs, labels):
    q = date(2026, 6, 30)
    r = S.read(_doc(docs, "0001104659-26-094844").tables, q, {"revenue": 123.4e6}, _prior(Y25), labels)
    assert r.flows == {}


def test_a_balance_whose_prior_column_does_not_match_the_20f_is_not_read(labels):
    t = _table("December 31, 2025|June 30, 2026", {
        "Total assets": ["9,999.0", "27,961.5"], "Total current assets": ["1.0", "9,615.6"],
        "Total liabilities": ["2.0", "17,621.0"],
    })
    r = S.read([t], date(2026, 6, 30), {}, _prior(Y25), labels)
    assert r.balance == {}


# ---------------------------------------------------------------- assembling


def test_cash_flows_are_turned_from_year_to_date_into_quarters():
    fye = date(2025, 12, 31)
    ytd = {date(2026, 3, 31): {"capex": 10.0}, date(2026, 6, 30): {"capex": 25.0}}
    out = S.assemble({}, ytd, {}, {}, {}, fye)
    assert out[(date(2026, 3, 31), "capex")] == 10.0
    assert out[(date(2026, 6, 30), "capex")] == 15.0


def test_a_fourth_quarter_is_the_20f_year_less_its_first_nine_months():
    fye = date(2025, 12, 31)
    flows = {date(2025, 3, 31): {"net_income": -113.6}, date(2025, 6, 30): {"net_income": 584.4},
             date(2025, 9, 30): {"net_income": -119.6}, date(2025, 12, 31): {"net_income": -249.6}}
    ytd = {date(2025, 9, 30): {"capex": 2000.0}}
    annual = {"net_income": {fye: 82.5}, "capex": {fye: 4066.0}, "total_assets": {fye: 12430.6}}
    out = S.assemble(flows, ytd, {}, annual, {}, fye)
    assert out[(fye, "net_income")] == pytest.approx(82.5 - 351.2)
    assert out[(fye, "capex")] == pytest.approx(2066.0)
    assert out[(fye, "total_assets")] == 12430.6


def test_a_fourth_quarter_without_its_first_nine_months_keeps_the_release_figure():
    fye = date(2025, 12, 31)
    flows = {date(2025, 12, 31): {"net_income": -249.6}}
    out = S.assemble(flows, {}, {}, {"net_income": {fye: 82.5}}, {}, fye)
    assert out[(fye, "net_income")] == -249.6


def test_quarters_already_on_file_count_toward_the_year_but_are_not_rewritten():
    fye = date(2025, 12, 31)
    existing = {(date(2025, 3, 31), "revenue"): 50.9, (date(2025, 6, 30), "revenue"): 105.1,
                (date(2025, 9, 30), "revenue"): 146.1}
    out = S.assemble({}, {}, {}, {"revenue": {fye: 529.8}}, existing, fye)
    assert (date(2025, 3, 31), "revenue") not in out
    assert out[(fye, "revenue")] == pytest.approx(227.7)


# ---------------------------------------------------------------- end to end


def test_a_cash_flow_column_needs_three_cash_flow_lines(labels):
    """A statement of equity also has a "Share-based compensation" row under a
    header naming the quarter; it is not the cash-flow statement."""
    sbc = next(key for key, lb in labels.items() if lb.field == "operating_cash_flow")
    t = [["", "Six months ended June 30, 2025", "Six months ended June 30, 2026"],
         [sbc, "1.0", "4.5"], ["Total assets", "12,430.6", "27,961.5"],
         ["Total current assets", "4,711.4", "9,615.6"], ["Total liabilities", "7,836.6", "17,621.0"]]
    r = S.read([t], date(2026, 6, 30), {}, _prior(Y25), labels)
    assert r.balance and r.ytd == {}


def test_a_quarter_its_own_release_cannot_anchor_is_read_from_a_later_year_ago_column(docs):
    """Nebius printed its first 2025 quarter's revenue as $55.3M and restated
    it to $50.9M a year later; the restated column is the proven one."""
    known = {(q, "revenue"): v for q, v in REVENUE_Q.items()}
    # The fixtures hold no first-quarter 2025 release: only the 2026 year-ago
    # columns can give the quarter.
    assert not any(S.sk.reported_period(d.filed, Y25) == date(2025, 3, 31) for d in docs)
    out = S.prove(docs, ANNUAL, known, Y25)
    assert out[(date(2025, 3, 31), "net_income")] == pytest.approx(-113.5e6)


def test_nebius_gets_its_quarters(docs):
    out = S.prove(docs, ANNUAL, {(q, "revenue"): v for q, v in REVENUE_Q.items()}, Y25)
    assert out[(date(2026, 6, 30), "net_income")] == pytest.approx(-190.4e6)
    assert out[(date(2026, 3, 31), "total_assets")] > 12430.6e6
    assert out[(date(2025, 6, 30), "net_income")] == pytest.approx(584.4e6)
    assert (date(2026, 6, 30), "operating_cash_flow") in out
