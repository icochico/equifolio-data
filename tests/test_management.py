"""Officers, forecasts and cash returned, read from a company's filings."""
from __future__ import annotations

from datetime import date

from src.transform import management as m

TODAY = date(2026, 12, 3)


def f(name, title, first="2025-06-23", last="2026-09-18", sold=0.0):
    return m.Filer(name, title, date.fromisoformat(first), date.fromisoformat(last), sold)


def test_the_team_is_the_current_holders_chief_executive_first():
    got = m.team([
        f("Robertson Donald F Jr", "Principal Accounting Officer", last="2026-03-20"),
        f("GAWEL SCOTT", "Principal Accounting Officer", first="2026-06-10"),
        f("Puri Ajay K", "EVP, Worldwide Field Ops", last="2026-06-23"),
        f("Parker Nicholas P.", "EVP, Worldwide Field Ops", first="2026-09-11", last="2026-10-13"),
        f("Kress Colette", "EVP & Chief Financial Officer"),
        f("HUANG JEN HSUN", "President and CEO", sold=5.0),
        f("STEVENS MARK A", "Director"), f("Old Timer", "EVP, Sales", last="2025-06-30"),
        f("BONFIELD ANDREW R J", "CFO Emeritus", first="2026-05-01"),
    ], TODAY)
    assert [x.name for x in got] == ["HUANG JEN HSUN", "Kress Colette", "Parker Nicholas P.", "GAWEL SCOTT"]
    assert got[0].sold == 5.0


def test_a_division_chief_is_not_the_ceo_and_shared_titles_stay():
    assert m.office("CEO Microsoft Commercial") == "" and m.office("Chairman & CEO") == "ceo"
    got = m.team([f("Nadella Satya", "Chief Executive Officer"), f("Althoff Judson", "CEO Microsoft Commercial"),
                  f("A B", "Group President"), f("C D", "Group President")], TODAY)
    assert len(got) == 4 and got[0].name == "Nadella Satya"


def test_a_new_title_is_the_one_held():
    got = m.team([f("COOK TIMOTHY D", "CEO", last="2026-08-01"),
                  f("COOK TIMOTHY D", "Executive Chair", first="2026-10-05", last="2026-10-05"),
                  f("Ternus John", "CEO", first="2026-10-05", last="2026-10-05")], TODAY)
    assert [(x.name, x.title) for x in got] == [("Ternus John", "CEO"), ("COOK TIMOTHY D", "Executive Chair")]


def test_titles_read_plainly():
    assert m.plain_title("EVP, General Counsel and Sec") == "Executive Vice President, General Counsel and Secretary"
    assert m.plain_title("President and CEO") == "President and CEO"
    assert m.plain_title("See Remarks") == "Officer"


def test_a_photo_needs_the_same_surname_and_first_name():
    p = [m.Photo(n, n, "", "", "CC BY 4.0") for n in ("Jensen Huang", "Tim Cook", "Rob Walton", "Jim Walton")]
    assert m.photo_of("HUANG JEN HSUN", p).person == "Jensen Huang"
    assert m.photo_of("COOK TIMOTHY D", p).person == "Tim Cook"
    assert m.photo_of("WALTON S ROBSON", p).person == "Rob Walton"
    assert m.photo_of("WALTON JAMES C", p).person == "Jim Walton"
    assert m.photo_of("Cook Martha", p) is None and m.photo_of("Walton Alice", p) is None


def test_a_quarter_is_held_against_its_last_forecast():
    d = date.fromisoformat
    ends = ["2026-01-25", "2026-04-26", "2026-07-26"]
    guided = [("quarter", 2026, i, d(e), 98.0, 102.0, d(e)) for i, e in enumerate(ends)]
    guided.append(("quarter", 2026, 0, d(ends[0]), 50.0, 60.0, d("2025-10-01")))
    got = m.forecasts(guided, [("quarterly", d(e), 110.0) for e in ends], TODAY)
    assert got["scope"] == "quarter" and [r["low"] for r in got["rows"]] == [98.0] * 3
    # A segment's forecast is not the company's.
    assert m.forecasts([(*g[:4], 10.0, 11.0, g[6]) for g in guided], [("quarterly", d(e), 110.0) for e in ends], TODAY) is None
    assert m.forecasts(guided, [("quarterly", d(e), 110.0) for e in ends], date(2030, 1, 1)) is None


def test_the_trailing_year_of_cash():
    d = date.fromisoformat
    rows = [("quarterly", d(e), k, v) for e in ("2025-10-26", "2026-01-25", "2026-04-26", "2026-07-26")
            for k, v in (("operating_cash_flow", 30.0), ("capex", 2.0), ("buybacks", 10.0))]
    rows.append(("annual", d("2026-01-25"), "operating_cash_flow", 99.0))
    assert m.cash(rows) == {"period_end": d("2026-07-26"), "free_cash_flow": 112.0, "buybacks": 40.0, "dividends": 0}
    assert m.cash(rows[-1:])["free_cash_flow"] == 99.0 and m.cash([]) is None


def test_only_photos_free_to_reuse_are_kept():
    from src.ingest import officer_photos as o

    assert o.free("CC BY-SA 4.0") and o.free("Public domain") and not o.free("CC BY-NC 2.0") and not o.free("Fair use")
    assert o.file_of("http://commons.wikimedia.org/wiki/Special:FilePath/Tim%20Cook%20%28cropped%29.jpg") == "Tim Cook (cropped).jpg"
    page = {"title": "File:A.jpg", "imageinfo": [{"thumburl": "t", "descriptionurl": "d", "extmetadata": {
        "LicenseShortName": {"value": "CC BY 4.0"}, "Artist": {"value": '<a href="x">Jane &amp; Co</a>'}}}]}
    assert o.photos([{"query": {"pages": {"1": page}}}]) == {
        "A.jpg": {"url": "t", "page": "d", "credit": "Jane & Co", "license": "CC BY 4.0"}}


def test_compound_surnames_read_forward():
    from src.transform.person_name import forward_name

    assert forward_name("De Lange Bob") == "Bob De Lange"
    assert forward_name("Umpleby III Donald J") == "Donald J Umpleby III"
    assert forward_name("Van Der Berg Anna") == "Anna Van Der Berg"


def test_a_quarter_without_capex_is_not_a_quarter_that_spent_nothing():
    """Valero's free cash flow was served as its whole operating cash flow."""
    d = date.fromisoformat
    ends = ("2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30")
    q = [("quarterly", d(e), "operating_cash_flow", 30.0) for e in ends] + [("quarterly", d(ends[0]), "capex", 2.0)]
    year = [("annual", d("2025-12-31"), "operating_cash_flow", 100.0), ("annual", d("2025-12-31"), "capex", 9.0)]
    got = m.cash(q + year)
    assert (got["period_end"], got["free_cash_flow"]) == (d("2025-12-31"), 91.0)
    assert m.cash(q) is None
