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
    annual = {**ANNUAL, "eps_basic": {Y23: 1.25, Y24: -2.28}, "eps_diluted": {Y23: 1.25, Y24: -2.28}}
    t = _table("2023|2024", {
        "Cost of revenues": ["19.6", "43.7"], "Total assets": ["8,755.1", "3,548.6"],
        "Total liabilities": ["5,461.2", "294.9"],
        "Net loss per share:": [], "Basic": ["1.25", "(2.28)"], "Diluted": ["1.25", "(2.28)"],
    })
    learned = S.learn([[t]], annual)
    assert learned["net loss per share|diluted"] == S.Learned("eps_diluted", 1, 1.0)
    assert learned["net loss per share|basic"].field == "eps_basic"


def test_a_per_share_figure_is_not_scaled_by_the_documents_money():
    """Labels learned beside $ millions, read from statements in $ thousands:
    EPS is printed in dollars in both."""
    labels = {"revenues": S.Learned("revenue", 1, None),
              "net loss per share|diluted": S.Learned("eps_diluted", 1, 1.0)}
    t = [["", "Three months ended June 30, 2026"], ["Revenues", "582,300"],
         ["Net loss per share:"], ["Diluted", "(0.68)"]]
    r = S.read([t], date(2026, 6, 30), {"revenue": 582.3e6}, {}, labels)
    assert r.flows["eps_diluted"] == pytest.approx(-0.68)


def test_a_balance_line_seen_in_one_year_only_teaches_nothing():
    """"Accrued expenses" printing 24.5 where the 20-F's current debt is 24.5:
    a true line matches its field in each year end it is printed for."""
    t = _table("2024|2025", {
        "Total assets": ["3,548.6", "12,430.6"], "Total liabilities": ["294.9", "7,836.6"],
        "Total current assets": ["2,533.3", "4,711.4"], "Accrued expenses": ["9.0", "24.5"],
    })
    learned = S.learn([[t]], ANNUAL)
    assert "accrued expenses" not in learned and learned["total assets"].field == "total_assets"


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
    ("Property and equipment, net", "Property and equipment"),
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
    rows = {"Cost of revenues": ["19.6", "43.7"], "Total assets": ["8,755.1", "3,548.6"],
            "Total liabilities": ["5,461.2", "294.9"]}
    t = _table("2023|2024", {**rows, "Odd line": ["87.1", "114.8"]})
    t2 = _table("2023|2024", {**rows, "Odd line": ["159.5", "255.5"]})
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


def test_a_balance_sheet_is_read_only_for_the_quarter_its_header_names(labels):
    """A half-year report filed in October is placed at September by its date;
    its June balances are not September's."""
    t = _table("December 31, 2025|June 30, 2026", {
        "Total assets": ["12,430.6", "27,961.5"], "Total current assets": ["4,711.4", "9,615.6"],
        "Total liabilities": ["7,836.6", "17,621.0"],
    })
    assert S.read([t], date(2026, 6, 30), {}, _prior(Y25), labels).balance
    assert S.read([t], date(2026, 9, 30), {}, _prior(Y25), labels).balance == {}


def _cash_doc(labels, header: str):
    """A balance sheet (which proves the document's scale) and a cash-flow
    statement under `header`."""
    key = {lb.field: k for k, lb in labels.items()}
    bs = _table("December 31, 2025|June 30, 2026", {
        "Total assets": ["12,430.6", "27,961.5"], "Total current assets": ["4,711.4", "9,615.6"],
        "Total liabilities": ["7,836.6", "17,621.0"]})
    cf = [["", *header.split("|")], [key["operating_cash_flow"], "(369.1)", "4,504.1"],
          [key["investing_cash_flow"], "(1,146.3)", "(8,288.8)"], [key["financing_cash_flow"], "818.5", "9,160.4"]]
    return [bs, cf]


def test_a_quarters_own_cash_flow_column_is_not_its_year_to_date(labels):
    """A release printing the second quarter alone: read as the half year, the
    quarter would become itself less the first."""
    doc = _cash_doc(labels, "Three months ended June 30, 2025|Three months ended June 30, 2026")
    assert S.read(doc, date(2026, 6, 30), {}, _prior(Y25), labels).ytd == {}
    doc = _cash_doc(labels, "Six months ended June 30, 2025|Six months ended June 30, 2026")
    assert S.read(doc, date(2026, 6, 30), {}, _prior(Y25), labels).ytd["operating_cash_flow"] == pytest.approx(4504.1e6)


def test_a_first_quarters_three_months_are_its_year_to_date(labels):
    doc = _cash_doc(labels, "Three months ended March 31, 2025|Three months ended March 31, 2026")
    doc[0] = _table("December 31, 2025|March 31, 2026", {
        "Total assets": ["12,430.6", "22,303.3"], "Total current assets": ["4,711.4", "11,238.3"],
        "Total liabilities": ["7,836.6", "15,061.4"]})
    r = S.read(doc, date(2026, 3, 31), {}, _prior(Y25), labels, first_quarter=True)
    assert r.ytd["operating_cash_flow"] == pytest.approx(4504.1e6)


# ---------------------------------------------------------------- assembling


def _f(v: float, filed: date = date(2026, 1, 1), tag: str = "6-K:a") -> S.Fact:
    return S.Fact(v, tag, filed)


def test_cash_flows_are_turned_from_year_to_date_into_quarters():
    fye = date(2025, 12, 31)
    ytd = {date(2026, 3, 31): {"capex": _f(10.0, date(2026, 5, 13))},
           date(2026, 6, 30): {"capex": _f(25.0, date(2026, 8, 12), "6-K:b")}}
    out = S.assemble({}, ytd, {}, {}, {}, fye)
    assert out[(date(2026, 3, 31), "capex")].value == 10.0
    assert out[(date(2026, 6, 30), "capex")] == S.Fact(15.0, "6-K:b", date(2026, 8, 12))


def test_a_fourth_quarter_is_the_20f_year_less_its_first_nine_months():
    fye = date(2025, 12, 31)
    flows = {date(2025, 3, 31): {"net_income": _f(-113.6)}, date(2025, 6, 30): {"net_income": _f(584.4)},
             date(2025, 9, 30): {"net_income": _f(-119.6)}, date(2025, 12, 31): {"net_income": _f(-249.6)}}
    ytd = {date(2025, 9, 30): {"capex": _f(2000.0)}}
    annual = {"net_income": {fye: 82.5}, "capex": {fye: 4066.0}, "total_assets": {fye: 12430.6}}
    src = {(fye, f): (tag, date(2026, 4, 30)) for f, tag in
           (("net_income", "NetIncomeLoss"), ("capex", "PaymentsToAcquirePropertyPlantAndEquipment"),
            ("total_assets", "Assets"))}
    out = S.assemble(flows, ytd, {}, annual, {}, fye, src)
    assert out[(fye, "net_income")] == S.Fact(pytest.approx(82.5 - 351.2), "6-K:NetIncomeLoss-Q1..Q3",
                                              date(2026, 4, 30))
    assert out[(fye, "capex")].value == pytest.approx(2066.0)
    assert out[(fye, "total_assets")] == S.Fact(12430.6, "6-K:Assets", date(2026, 4, 30))


def test_every_row_is_tagged_as_a_6k_figure():
    """A derived fourth quarter tagged with the 20-F's XBRL tag passes for a
    filing's own quarter: the 6-K job and the metric engine both key on it."""
    fye = date(2025, 12, 31)
    existing = {(date(2025, 3, 31), "revenue"): 50.9, (date(2025, 6, 30), "revenue"): 105.1,
                (date(2025, 9, 30), "revenue"): 146.1}
    out = S.assemble({}, {}, {}, {"revenue": {fye: 529.8}}, existing, fye,
                     {(fye, "revenue"): ("Revenues", date(2026, 4, 30))})
    assert all(f.tag.startswith("6-K:") for f in out.values())


def test_a_derived_fourth_quarter_keeps_normalizes_guards():
    fye = date(2025, 12, 31)
    existing = {(date(2025, 3, 31), "revenue"): 50.9, (date(2025, 6, 30), "revenue"): 105.1,
                (date(2025, 9, 30), "revenue"): 146.1,
                (date(2025, 3, 31), "sbc"): 30.0, (date(2025, 6, 30), "sbc"): 30.0, (date(2025, 9, 30), "sbc"): 30.0}
    ytd = {date(2025, 9, 30): {"capex": _f(5000.0)}}
    annual = {"revenue": {fye: 1529.8}, "sbc": {fye: 80.0}, "capex": {fye: 4066.0}}
    out = S.assemble({}, ytd, {}, annual, existing, fye)
    assert (fye, "revenue") not in out  # 1,227.7 against quarters of ~100
    assert (fye, "sbc") not in out  # -10
    assert (fye, "capex") not in out  # -934


def test_a_fourth_quarter_without_its_first_nine_months_keeps_the_release_figure():
    fye = date(2025, 12, 31)
    flows = {date(2025, 12, 31): {"net_income": -249.6}}
    flows = {date(2025, 12, 31): {"net_income": _f(-249.6, date(2026, 2, 12), "6-K:q4")}}
    out = S.assemble(flows, {}, {}, {"net_income": {fye: 82.5}}, {}, fye)
    assert out[(fye, "net_income")] == S.Fact(-249.6, "6-K:q4", date(2026, 2, 12))


def test_quarters_already_on_file_count_toward_the_year_but_are_not_rewritten():
    fye = date(2025, 12, 31)
    existing = {(date(2025, 3, 31), "revenue"): 50.9, (date(2025, 6, 30), "revenue"): 105.1,
                (date(2025, 9, 30), "revenue"): 146.1}
    out = S.assemble({}, {}, {}, {"revenue": {fye: 529.8}}, existing, fye)
    assert (date(2025, 3, 31), "revenue") not in out
    assert out[(fye, "revenue")].value == pytest.approx(227.7)


def test_a_restatement_comes_from_the_latest_day_and_must_agree():
    """Two documents filed the same day are one statement of the company's
    figures; if they disagree neither is taken, and an older restatement
    gives way to a newer one."""
    old, a, b = (S.Doc("0-old", date(2025, 5, 1), []), S.Doc("0-a", date(2026, 5, 13), []),
                 S.Doc("0-b", date(2026, 5, 13), []))
    readings = [(old, S.Reading(flows={"net_income": 1.0, "sbc": 7.0})),
                (a, S.Reading(flows={"net_income": 2.0})), (b, S.Reading(flows={"net_income": 3.0}))]
    got = S._agreed(S._latest_day(readings, "flows"), "flows", first=False)
    assert "net_income" not in got
    assert got["sbc"] == S.Fact(7.0, "6-K:0-old", date(2025, 5, 1))
    readings[2] = (b, S.Reading(flows={"net_income": 2.0}))
    got = S._agreed(S._latest_day(readings, "flows"), "flows", first=False)
    assert got["net_income"].value == 2.0 and got["net_income"].filed == date(2026, 5, 13)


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
    fact = out[(date(2025, 3, 31), "net_income")]
    assert fact.value == pytest.approx(-113.5e6)
    # Dated by the release that printed the restatement, not the quarter's own.
    assert fact.filed >= date(2026, 5, 13) and fact.tag.startswith("6-K:0001104659-26-")


def test_nebius_gets_its_quarters(docs):
    out = S.prove(docs, ANNUAL, {(q, "revenue"): v for q, v in REVENUE_Q.items()}, Y25)
    assert out[(date(2026, 6, 30), "net_income")] == S.Fact(pytest.approx(-190.4e6), "6-K:0001104659-26-094568",
                                                            date(2026, 8, 12))
    assert out[(date(2026, 3, 31), "total_assets")].value > 12430.6e6
    assert out[(date(2025, 6, 30), "net_income")].value == pytest.approx(584.4e6)
    assert (date(2026, 6, 30), "operating_cash_flow") in out
    assert all(f.tag.startswith("6-K:") for f in out.values())


def test_a_20f_flow_is_converted_back_at_the_years_average_rate():
    """`normalize` translated the 20-F's flows at the year's average rate; the
    fourth quarter's would misstate every annual flow by the two rates' gap."""
    seen = []

    class Fx:
        def to_usd(self, v, ccy, end, start=None):
            seen.append(start)
            return v * 1.1, 1.1

    S._rate(Fx(), "EUR", date(2025, 12, 31), "net_income", year=True)
    S._rate(Fx(), "EUR", date(2025, 12, 31), "net_income")
    S._rate(Fx(), "EUR", date(2025, 12, 31), "total_assets", year=True)
    assert seen == ["2025-01-01", "2025-10-01", None]


def test_an_annual_figure_filed_before_its_year_ends_is_not_used():
    # Bonus Biogroup's findata held deferred revenue of 9.8M "for" the year to
    # September 2026, filed in January 2026; it became a Q4 balance.
    class _Ch:
        def query(self, sql, parameters=None):
            class R:
                result_rows = [
                    ("annual", "deferred_revenue", date(2025, 9, 30), 0.22e6, "DeferredRevenueCurrent", date(2026, 1, 23)),
                    ("annual", "deferred_revenue", date(2026, 9, 30), 9.8e6, "ContractWithCustomerLiabilityCurrent", date(2026, 1, 23)),
                ]
            return R()

    annual, source, _ = S._filed(_Ch(), "BON")
    assert annual == {"deferred_revenue": {date(2025, 9, 30): 0.22e6}}
    assert list(source) == [(date(2025, 9, 30), "deferred_revenue")]


# ------------------------------------------- lines a 6-K reader used to miss
# Audit 2026-11-10: Nebius's 2026 6-Ks gave income, cash flow and most of the
# balance sheet, but no debt, no equity and no per-share figures, so its debt
# stayed at December 2025 ($4.84B against $8.55B at June 2026), its equity at
# $4.59B against $10.34B, and its P/E ran on FY2025 diluted shares.


def test_a_curly_and_a_straight_apostrophe_are_one_label():
    """Nebius printed "Total shareholders’ equity" in 2025 and "Total
    shareholders' equity" in 2026."""
    assert S._key("total shareholders’ equity") == S._key("total shareholders' equity")


def test_a_balance_line_new_this_year_teaches_with_four_significant_digits():
    """Convertible notes first issued in 2025 have one year end to match; a
    figure that long, in a column proven on three other fields, is the line."""
    t = _table("2024|2025", {
        "Total assets": ["3,548.6", "12,430.6"], "Total liabilities": ["294.9", "7,836.6"],
        "Total current assets": ["2,533.3", "4,711.4"], "Debt, non-current": ["—", "4,103.2"],
    })
    learned = S.learn([[t]], {**ANNUAL, "debt_noncurrent": {Y25: 4103.2e6}})
    assert learned["debt, non-current"].field == "debt_noncurrent"


def test_a_balance_line_the_year_before_also_had_needs_two_year_ends():
    """Canadian Solar: "Green bonds and convertible notes" printed the 20-F's
    long-term debt in one year end only; read as the field, every quarter's
    long-term debt fell from $4.6B to $0.4B."""
    t = _table("2024|2025", {
        "Total assets": ["3,548.6", "12,430.6"], "Total liabilities": ["294.9", "7,836.6"],
        "Total current assets": ["2,533.3", "4,711.4"], "Green bonds": ["1,234.5", "4,103.2"],
    })
    annual = {**ANNUAL, "debt_noncurrent": {Y24: 9876.5e6, Y25: 4103.2e6}}
    assert "green bonds" not in S.learn([[t]], annual)


def test_a_first_year_on_file_does_not_make_every_line_new():
    t = _table("2025", {
        "Total assets": ["12,430.6"], "Total liabilities": ["7,836.6"],
        "Total current assets": ["4,711.4"], "Debt, non-current": ["4,103.2"],
    })
    first = {f: {Y25: by[Y25]} for f, by in ANNUAL.items() if Y25 in by}
    assert "debt, non-current" not in S.learn([[t]], {**first, "debt_noncurrent": {Y25: 4103.2e6}})


def test_nebius_june_2026_debt_and_equity_are_read(docs):
    out = S.prove(docs, ANNUAL, {(q, "revenue"): v for q, v in REVENUE_Q.items()}, Y25)
    q2 = date(2026, 6, 30)
    assert out[(q2, "debt_noncurrent")].value == pytest.approx(8499.0e6)
    assert out[(q2, "stockholders_equity")].value == pytest.approx(10340.5e6)
    assert out[(date(2026, 3, 31), "debt_noncurrent")].value > 4103.2e6


_NI_LABELS = {"revenues": S.Learned("revenue", 1, None),
              "net income": S.Learned("net_income", 1, None)}
_SHARES_Q2 = [["Weighted average number of shares"],
              ["Basic", "280,381,615"], ["Diluted", "280,381,615"]]


def test_per_share_lines_are_proven_by_net_income_over_shares():
    """No 6-K prints an annual per-share column a 20-F year can match, so the
    quarter's EPS and weighted shares are proven by arithmetic: basic EPS
    times basic shares is the quarter's net income."""
    labels = _NI_LABELS
    t = [["", "Three months ended June 30, 2026"], ["Revenues", "582.3"],
         ["Net income / (loss)", "(190.4)"],
         ["Net income per share"], ["Basic", "(0.68)"], ["Diluted", "(0.68)"], *_SHARES_Q2]
    r = S.read([t], date(2026, 6, 30), {"revenue": 582.3e6}, {}, labels)
    assert r.flows["eps_basic"] == pytest.approx(-0.68)
    assert r.flows["eps_diluted"] == pytest.approx(-0.68)
    assert r.flows["shares_basic"] == pytest.approx(280381615)
    assert r.flows["shares_diluted"] == pytest.approx(280381615)


def test_per_share_lines_that_do_not_multiply_to_net_income_are_not_read():
    labels = _NI_LABELS
    t = [["", "Three months ended June 30, 2026"], ["Revenues", "582.3"],
         ["Net income / (loss)", "(190.4)"],
         ["Net income per share"], ["Basic", "(8.12)"], ["Diluted", "(8.12)"], *_SHARES_Q2]
    r = S.read([t], date(2026, 6, 30), {"revenue": 582.3e6}, {}, labels)
    assert not {"eps_basic", "eps_diluted", "shares_basic", "shares_diluted"} & set(r.flows)


def test_a_per_ads_figure_is_not_read_as_per_share():
    labels = _NI_LABELS
    t = [["", "Three months ended June 30, 2026"], ["Revenues", "582.3"], ["Net income", "190.4"],
         ["Net income per ADS"], ["Basic", "0.68"],
         ["Weighted average number of ADSs"], ["Basic", "280,381,615"]]
    r = S.read([t], date(2026, 6, 30), {"revenue": 582.3e6}, {}, labels)
    assert "eps_basic" not in r.flows


def test_diluted_shares_carry_a_convertibles_add_back():
    """Nebius's six months to June 2026: diluted EPS 1.53 on 302.6M shares is
    $463.7M, net income $430.8M plus $33.4M of convertible-note interest added
    back. Basic proves the pair; diluted is its counterpart line."""
    labels = _NI_LABELS
    t = [["", "Three months ended March 31, 2026"], ["Revenues", "399.0"], ["Net income", "621.2"],
         ["Net income per share"], ["Basic", "2.38"], ["Diluted", "2.03"],
         ["Weighted average number of shares"],
         ["Basic", "261,000,000"], ["Diluted", "306,000,000"]]
    r = S.read([t], date(2026, 3, 31), {"revenue": 399.0e6}, {}, labels)
    assert r.flows["eps_diluted"] == pytest.approx(2.03)
    assert r.flows["shares_diluted"] == pytest.approx(306e6)


def test_nebius_gets_its_2026_per_share_figures(docs):
    out = S.prove(docs, ANNUAL, {(q, "revenue"): v for q, v in REVENUE_Q.items()}, Y25)
    q2 = date(2026, 6, 30)
    assert out[(q2, "eps_diluted")].value == pytest.approx(-0.68)
    assert out[(q2, "shares_diluted")].value == pytest.approx(280381615)
    assert out[(q2, "shares_basic")].value == pytest.approx(280381615)


_BS_LABELS = {"total assets": S.Learned("total_assets", 1, None),
              "total liabilities": S.Learned("total_liabilities", 1, None),
              "total current assets": S.Learned("current_assets", 1, None)}


def _bs(equity_rows: dict[str, list[str]]) -> list[list[str]]:
    return _table("December 31, 2025|June 30, 2026", {
        "Total assets": ["12,430.6", "27,961.5"], "Total current assets": ["4,711.4", "9,615.6"],
        "Total liabilities": ["7,836.6", "17,621.0"], **equity_rows})


def test_equity_is_the_line_that_is_assets_less_liabilities_and_the_20f_equity():
    t = _bs({"Total equity attributable to Nebius Group N.V.": ["4,594.0", "10,339.5"],
             "Total shareholders' equity": ["4,594.0", "10,340.5"]})
    r = S.read([t], date(2026, 6, 30), {}, _prior(Y25), _BS_LABELS)
    assert r.balance["stockholders_equity"] == pytest.approx(10340.5e6)


def test_equity_with_a_minority_the_20f_leaves_out_is_not_read():
    """Total equity with a material minority is not the parent's equity the
    20-F files: its year-end figure does not match."""
    t = _bs({"Total equity": ["4,894.0", "10,340.5"]})
    r = S.read([t], date(2026, 6, 30), {}, _prior(Y25), _BS_LABELS)
    assert "stockholders_equity" not in r.balance


def test_a_field_one_document_disputes_is_not_taken_from_another():
    """POET's statements printed payables of $2.9M at September 2025 and a
    second table read as a balance printed another figure; its MD&A printed
    -$2.9M. With the statements disputed, the MD&A alone is not the answer."""
    a = S.Doc("a", date(2025, 11, 10), [])
    b = S.Doc("b", date(2025, 11, 10), [])
    ra = S.Reading(disputed={"balance": {"payables"}})
    rb = S.Reading(balance={"payables": -2.9e6})
    assert S._agreed([(a, ra), (b, rb)], "balance", first=True) == {}
    assert S._agreed([(b, rb)], "balance", first=True)["payables"].value == -2.9e6


def test_a_year_ago_column_reads_its_cash_flows_at_the_scale_its_document_proved():
    """Bitdeer's 2024 third quarter was on file rounded to millions ($62.0M).
    Read as the year-ago column of its 2025 release, only the summary table,
    in millions, matched it, and the cash-flow statement, in thousands, was
    read at that scale: nine months' financing of $321.5 billion, and a
    fourth quarter of -$320.6 billion. The release's own quarter proved
    thousands; a table prints every column at one scale."""
    summary = [["", "Three Months Ended September 30, 2025", "Three Months Ended September 30, 2024"],
               ["Total revenue", "169.7", "62.0"]]
    cash = [["", "Nine Months Ended September 30, 2025", "Nine Months Ended September 30, 2024"],
            ["Net cash generated from financing activities", "914,549", "321,492"],
            ["Net cash used in investing activities", "(59,023)", "(122,660)"],
            ["Net cash used in operating activities", "(500,111)", "(304,551)"]]
    def key(label):
        return S.rows_of([[label, "1"]])[0].key

    labels = {key("Total revenue"): S.Learned("revenue", 1, None),
              key("Net cash generated from financing activities"): S.Learned("financing_cash_flow", 1, None),
              key("Net cash used in investing activities"): S.Learned("investing_cash_flow", 1, None),
              key("Net cash used in operating activities"): S.Learned("operating_cash_flow", 1, None)}
    q24 = date(2024, 9, 30)
    alone = S.read([summary, cash], q24, {"revenue": 62.0e6}, {}, labels)
    assert alone.scale == 1e6, "the summary table proves millions for the year-ago quarter"
    got = S.read([summary, cash], q24, {"revenue": 62.0e6}, {}, labels, cash_scale=1e3)
    assert got.ytd["financing_cash_flow"] == pytest.approx(321.492e6)
    assert got.ytd["investing_cash_flow"] == pytest.approx(-122.66e6)
