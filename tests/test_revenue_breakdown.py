"""Revenue by segment, product, region and large customer, from filings' XBRL."""
from __future__ import annotations

from datetime import date

import pytest

from src.transform.revenue_breakdown import (
    Filing,
    Row,
    customers,
    facts,
    parts,
    pick_label,
    summary,
    view,
)

Y0, Y1 = date(2025, 1, 27), date(2026, 1, 25)


def _xml(ctxs: list[tuple[str, dict[str, str], str, str]], vals: list[tuple[str, str, str]], decimals="-6") -> str:
    out = ['<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
           'xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
           '<unit id="usd"><measure>iso4217:USD</measure></unit><unit id="pure"><measure>pure</measure></unit>']
    for cid, dims, s, e in ctxs:
        seg = "".join(f'<xbrldi:explicitMember dimension="{a}">{m}</xbrldi:explicitMember>' for a, m in dims.items())
        out.append(f'<context id="{cid}"><entity><identifier>1</identifier>'
                   f'{"<segment>" + seg + "</segment>" if seg else ""}</entity>'
                   f'<period><startDate>{s}</startDate><endDate>{e}</endDate></period></context>')
    for tag, cid, v in vals:
        unit = "pure" if "Percentage" in tag else "usd"
        out.append(f'<us-gaap:{tag} contextRef="{cid}" unitRef="{unit}" decimals="{decimals}">{v}</us-gaap:{tag}>')
    return "".join(out) + "</xbrl>"


def _rows(kind: str, values: dict[str, float], total: float, parent: str = "") -> list[Row]:
    base = {"tag": "Revenues", "start": Y0, "end": Y1, "months": 12, "currency": "USD", "step": 1e6}
    return [Row(kind="total", member="", parent="", scope="", value=total * 1e6, **base)] + [
        Row(kind=kind, member=m, parent=parent, scope="", value=v * 1e6, **base) for m, v in values.items()]


def test_facts_read_each_axis_and_the_total():
    d = ("2025-01-27", "2026-01-25")
    xml = _xml([("t", {}, *d),
                ("p", {"srt:ProductOrServiceAxis": "nvda:GamingMember"}, *d),
                ("g", {"srt:StatementGeographicalAxis": "country:US"}, *d),
                ("s", {"srt:ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember",
                       "us-gaap:StatementBusinessSegmentsAxis": "nvda:GraphicsMember"}, *d),
                ("ps", {"srt:ProductOrServiceAxis": "x:SearchMember",
                        "us-gaap:StatementBusinessSegmentsAxis": "x:ServicesMember"}, *d),
                # Not a breakdown: an acquired business's figures.
                ("a", {"us-gaap:BusinessAcquisitionAxis": "x:TargetMember"}, *d)],
               [("Revenues", c, "1000000") for c in ("t", "p", "g", "s", "ps", "a")]
               + [("CostOfRevenue", "t", "5")])
    got = {(r.kind, r.member, r.parent, r.scope) for r in facts(xml)}
    assert got == {("total", "", "", ""), ("product", "nvda:GamingMember", "", ""),
                   ("geography", "country:US", "", ""),
                   ("segment", "nvda:GraphicsMember", "", "OperatingSegmentsMember"),
                   ("product", "x:SearchMember", "x:ServicesMember", "")}


def test_a_subtotal_tagged_beside_its_parts_is_left_out():
    """NVIDIA fiscal 2026: Data Center is tagged beside Compute and Networking."""
    vals = {"DataCenter": 193737, "Compute": 162361, "Networking": 31376, "Gaming": 16042,
            "ProViz": 3191, "Auto": 2349, "OEM": 619}
    assert set(parts(vals, 215938, 1)) == set(vals) - {"DataCenter"}


def test_a_second_full_split_is_left_out():
    """Amazon tags Product + Service beside its seven lines; both add up to revenue."""
    vals = {"Product": 296266, "Service": 420658, "Online": 269287, "Physical": 22561, "ThirdParty": 172162,
            "Ads": 68635, "Subs": 49619, "AWS": 128725, "Other": 5935}
    assert set(parts(vals, 716924, 1)) == set(vals) - {"Product", "Service"}


def test_parts_that_do_not_add_up_are_not_a_split():
    assert parts({"A": 400, "B": 900}, 1000, 1) is None
    # A stray figure that only happens to bring the rest near the total is not enough.
    assert parts({"A": 400, "B": 350}, 1000, 1) is None


def test_products_inside_a_segment_replace_it():
    """Alphabet splits Google Services by product and reports Cloud and Other Bets whole."""
    rows = _rows("segment", {"Services": 342721, "Cloud": 58705, "Other": 1537}, 402836)
    rows += _rows("product", {"Search": 224532, "YouTube": 40367, "Network": 29792, "Ads": 294691,
                              "Subs": 48030}, 402836, parent="Services")[1:]
    v = view(rows, "product")
    assert [i.member for i in v.items] == ["Search", "Cloud", "Subs", "YouTube", "Network", "Other"]
    assert v.items[0].share == pytest.approx(224532 / 402836)


def test_segments_keep_eliminations_as_a_remainder():
    """Coca-Cola's segments include sales to each other, 1.8% over revenue."""
    v = view(_rows("segment", {"NA": 19586, "EMEA": 11513, "LatAm": 6334, "Pacific": 5638, "Bottling": 5735},
                   47941), "segment")
    assert len(v.items) == 5 and v.remainder == pytest.approx((47941 - 48806) * 1e6)


def test_segments_far_from_revenue_are_not_served():
    assert view(_rows("segment", {"A": 900, "B": 500}, 1000), "segment") is None


def test_one_segment_is_no_split():
    assert view(_rows("segment", {"Only": 1000}, 1000), "segment") is None


def test_eliminations_are_not_a_segment():
    """Disney tags its segment eliminations as one more segment."""
    v = view(_rows("segment", {"Entertainment": 450, "Experiences": 390, "Sports": 180,
                               "SegmentEliminations": -20}, 1000), "segment")
    assert [i.member for i in v.items] == ["Entertainment", "Experiences", "Sports"]
    assert v.remainder == pytest.approx(-20e6)


def test_a_subtotal_is_dropped_where_segments_only_nearly_add_up():
    """Caterpillar: four segments, their subtotal, and corporate items outside."""
    vals = {"Construction": 24800, "Resource": 12185, "Power": 27143, "Financial": 4220, "Subtotal": 68348}
    assert len(view(_rows("segment", vals, 67589), "segment").items) == 4


def test_segments_that_are_places_are_the_geography():
    v = view(_rows("segment", {"x:UnitedStatesMember": 730, "x:CanadaMember": 130,
                               "x:OtherInternationalMember": 140}, 1000), "geography")
    assert len(v.items) == 3
    assert view(_rows("segment", {"x:CloudMember": 500, "x:CanadaMember": 500}, 1000), "geography") is None


def test_products_and_services_do_not_replace_a_segment():
    rows = _rows("segment", {"Engines": 700, "Defense": 300}, 1000)
    rows += _rows("product", {"us-gaap:ProductMember": 200, "us-gaap:ServiceMember": 500}, 1000, "Engines")[1:]
    assert view(rows, "product") is None


def test_one_part_that_is_nearly_everything_is_no_split():
    assert view(_rows("product", {"Sales": 970, "Equity": 30}, 1000), "product") is None


def test_summary_takes_the_newest_filing_and_compares_within_it():
    """NVIDIA moved a company between two lines and recast the year before:
    growth is measured on the recast figures, not on those first filed."""
    def rows(end, start, months, vals):
        base = {"tag": "Revenues", "start": start, "end": end, "months": months, "currency": "USD",
                "step": 1e6, "parent": "", "scope": ""}
        return [Row(kind="total", member="", value=sum(vals.values()) * 1e6, **base)] + [
            Row(kind="product", member=m, value=v * 1e6, **base) for m, v in vals.items()]
    a, b = date(2026, 7, 26), date(2025, 7, 27)
    new = Filing("new", "10-Q", date(2026, 8, 26),
                 rows(a, date(2026, 4, 27), 3, {"x:H": 60, "x:E": 40})
                 + rows(b, date(2025, 4, 28), 3, {"x:H": 30, "x:E": 20}))
    old = Filing("old", "10-Q", date(2025, 8, 27), rows(b, date(2025, 4, 28), 3, {"x:H": 20, "x:E": 30}))
    year = Filing("k", "10-K", date(2026, 2, 25), rows(date(2026, 1, 25), date(2025, 1, 27), 12, {"x:H": 99, "x:E": 101}))
    s = summary([old, year, new], {})
    q = s["quarter"]
    assert q["accession"] == "new" and q["business"] == "product" and q["growth"] == 1.0
    assert [(i["name"], i["growth"]) for i in q["splits"]["product"]["items"]] == [("H", 1.0), ("E", 1.0)]
    assert [x["accession"] for x in s["quarters"]] == ["new", "new"]
    assert s["year"]["revenue"] == 200e6 and s["year_to_date"] is None


def test_the_scope_nearest_revenue_is_used():
    """Caterpillar tags each segment with, without and net of sales to other segments."""
    rows = _rows("segment", {}, 1000)
    base = rows[0]
    for scope, a, b in (("OperatingSegmentsMember", 700, 420), ("ExternalMember", 600, 400)):
        rows += [base._replace(kind="segment", member=m, scope=scope, value=v * 1e6) for m, v in (("A", a), ("B", b))]
    v = view(rows, "segment")
    assert [i.value for i in v.items] == [600e6, 400e6] and v.remainder == 0


def test_undisclosed_countries_are_the_rest():
    v = view(_rows("geography", {"country:US": 600, "country:DE": 100}, 1000), "geography")
    assert v.remainder == pytest.approx(300e6)


def test_customers_are_shares_of_all_revenue_only():
    d = ("2025-01-27", "2026-01-25")
    rev = {"us-gaap:ConcentrationRiskByBenchmarkAxis": "us-gaap:SalesRevenueNetMember",
           "us-gaap:ConcentrationRiskByTypeAxis": "us-gaap:CustomerConcentrationRiskMember"}
    one = {"srt:MajorCustomersAxis": "x:CustomerOneMember"}
    seg = {"us-gaap:StatementBusinessSegmentsAxis": "x:BigSegmentMember"}
    said = {"us-gaap:StatementBusinessSegmentsAxis": "x:BigMember"}
    small = {"us-gaap:StatementBusinessSegmentsAxis": "x:SmallMember"}
    xml = _xml([("t", {}, *d), ("b", seg, *d), ("sm", small, *d),
                ("c1", {**rev, **one, **said}, *d),
                ("c2", {**rev, "srt:MajorCustomersAxis": "x:CustomerTwoMember"}, *d),
                # 40% of a tenth of the company is not 40% of it.
                ("c3", {**rev, "srt:MajorCustomersAxis": "x:CustomerThreeMember", **small}, *d),
                # A region's share, tagged as a customer.
                ("c4", {**rev, "srt:MajorCustomersAxis": "x:UsEndCustomersMember",
                        "srt:StatementGeographicalAxis": "country:TW"}, *d),
                # Receivables, not revenue.
                ("c5", {**rev, **one, "us-gaap:ConcentrationRiskByBenchmarkAxis": "us-gaap:AccountsReceivableMember"}, *d)],
               [("Revenues", "t", "1000000000"), ("Revenues", "b", "900000000"), ("Revenues", "sm", "100000000"),
                ("ConcentrationRiskPercentage1", "c1", "0.22"), ("ConcentrationRiskPercentage1", "c2", "0.14"),
                ("ConcentrationRiskPercentage1", "c3", "0.40"), ("ConcentrationRiskPercentage1", "c4", "0.76"),
                ("ConcentrationRiskPercentage1", "c5", "0.30")])
    assert customers(facts(xml)) == [("x:CustomerOneMember", 0.22), ("x:CustomerTwoMember", 0.14)]


def test_labels():
    assert pick_label("nvda:OEMAndOtherMember", {}) == "OEM And Other"
    assert pick_label("x:AMember", {"x:AMember": "AI Clouds, Industrial, & Enterprise [Member]"}) == \
        "AI Clouds, Industrial, & Enterprise"
    assert pick_label("country:US", {"country:US": "UNITED STATES"}) == "United States"
    assert pick_label("country:TW", {}) == "Taiwan"


def test_trim_keeps_what_the_reader_needs():
    from src.ingest.revenue_breakdown import rows_of, trim

    d = ("2025-01-27", "2026-01-25")
    xml = _xml([("t", {}, *d), ("p", {"srt:ProductOrServiceAxis": "x:AMember"}, *d),
                ("unused", {"srt:ProductOrServiceAxis": "x:BMember"}, *d)],
               [("Revenues", "t", "5000000"), ("Revenues", "p", "3000000"), ("Assets", "unused", "9")])
    body = trim(xml.encode(), {"x:AMember": "R&D <tools> [Member]", "x:BMember": "No"})
    assert facts(body) == facts(xml)
    assert b"unused" not in body and b"BMember" not in body
    got = rows_of(body, {"cik": 1, "accession": "a", "form": "10-K", "filed": "2026-02-25"})
    assert [(r["kind"], r["label"], r["value"]) for r in got] == [
        ("total", "", 5e6), ("product", "R&D <tools> [Member]", 3e6)]


def test_labels_prefer_the_plain_one():
    from src.ingest.revenue_breakdown import read_labels

    xml = b"""<linkbase xmlns="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink">
    <labelLink><loc xlink:href="x-2026.xsd#x_AMember" xlink:label="l1"/>
    <label xlink:label="t1" xlink:role="http://www.xbrl.org/2003/role/documentation">Long text</label>
    <label xlink:label="t1" xlink:role="http://www.xbrl.org/2003/role/terseLabel">A</label>
    <label xlink:label="t1" xlink:role="http://www.xbrl.org/2003/role/label">A products [Member]</label>
    <labelArc xlink:from="l1" xlink:to="t1"/></labelLink></linkbase>"""
    assert read_labels(xml) == {"x:AMember": "A products [Member]"}


def test_latest_reports_skip_other_forms():
    from src.ingest.revenue_breakdown import latest_reports

    sub = {"cik": "7", "filings": {"recent": {
        "form": ["8-K", "10-Q", "10-Q/A", "10-K"], "filingDate": ["4", "3", "2", "1"],
        "accessionNumber": ["d", "c", "b", "a"], "primaryDocument": ["", "q.htm", "", "k.htm"]}}}
    assert [r["accession"] for r in latest_reports(sub, 5)] == ["c", "a"]


def _q(end, start, months, vals, kind="product"):
    base = {"tag": "Revenues", "start": start, "end": end, "months": months, "currency": "USD",
            "step": 1e6, "parent": "", "scope": ""}
    return [Row(kind="total", member="", value=sum(vals.values()) * 1e6, **base)] + [
        Row(kind=kind, member=m, value=v * 1e6, **base) for m, v in vals.items()]


def test_the_fourth_quarter_is_the_year_less_nine_months():
    e, t = date(2026, 1, 25), date(2025, 10, 26)
    e0, t0 = date(2025, 1, 26), date(2024, 10, 27)
    s0, s1 = date(2025, 1, 27), date(2024, 1, 29)
    k = Filing("k", "10-K", date(2026, 2, 25), _q(e, s0, 12, {"x:A": 100, "x:B": 60}) + _q(e0, s1, 12, {"x:A": 50, "x:B": 40}))
    q = Filing("q", "10-Q", date(2025, 11, 19), _q(t, s0, 9, {"x:A": 70, "x:B": 40}) + _q(t0, s1, 9, {"x:A": 35, "x:B": 30}))
    s = summary([k, q], {})
    got = s["quarter"]
    assert (got["period_end"], got["revenue"], got["growth"]) == (e, 50e6, 1.0)
    assert [(i["name"], i["revenue"]) for i in got["splits"]["product"]["items"]] == [("A", 30e6), ("B", 20e6)]


def test_a_redrawn_split_has_no_fourth_quarter():
    e, t, s0 = date(2026, 1, 25), date(2025, 10, 26), date(2025, 1, 27)
    k = Filing("k", "10-K", date(2026, 2, 25), _q(e, s0, 12, {"x:A": 100, "x:New": 60}))
    q = Filing("q", "10-Q", date(2025, 11, 19), _q(t, s0, 9, {"x:A": 70, "x:Old": 40}))
    got = summary([k, q], {})["quarter"]
    assert got["revenue"] == 50e6 and got["splits"] == {}


def test_regions_are_not_the_business_when_products_are_known():
    """Apple's segments are regions."""
    e, s0 = date(2026, 9, 26), date(2025, 9, 28)
    rows = _q(e, s0, 12, {"x:IPhone": 70, "x:Mac": 30}) + _q(
        e, s0, 12, {"x:AmericasSegmentMember": 40, "x:EuropeSegmentMember": 30, "x:GreaterChinaSegmentMember": 30},
        kind="segment")[1:]
    assert summary([Filing("k", "10-K", date(2026, 11, 1), rows)], {})["year"]["business"] == "product"


def test_labels_drop_the_word_segment():
    assert pick_label("x:AMember", {"x:AMember": "Defense, Reportable Segment [Member]"}) == "Defense"
    assert pick_label("x:AMember", {"x:AMember": "Americas Segment"}) == "Americas"


def test_growth_is_on_the_same_line_a_year_ago():
    """RTX's Products read +42,118%: "Products" is also a line inside each
    segment, and the last of those was taken for the year before."""
    from datetime import date

    def year(start, end, products, services, inside):
        base = {"scope": "", "tag": "Revenues", "start": start, "end": end, "months": 12, "currency": "USD", "step": 1e6}
        total = products + services
        return [Row(kind="total", member="", parent="", value=total * 1e6, **base),
                Row(kind="product", member="srt:ProductMember", parent="", value=products * 1e6, **base),
                Row(kind="product", member="us-gaap:ServiceMember", parent="", value=services * 1e6, **base),
                Row(kind="product", member="srt:ProductMember", parent="x:Pratt", value=inside * 1e6, **base)]
    rows = (year(date(2025, 1, 1), date(2025, 12, 31), 64171, 24000, 160)
            + year(date(2024, 1, 1), date(2024, 12, 31), 59612, 21000, 152))
    from src.transform.revenue_breakdown import Filing
    got = summary([Filing("a", "10-K", date(2026, 2, 1), rows)], {})["year"]["splits"]["product"]["items"]
    assert {i["member"]: round(i["growth"], 3) for i in got} == {
        "srt:ProductMember": 0.076, "us-gaap:ServiceMember": 0.143}
