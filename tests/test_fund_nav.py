"""A closed-end fund's NAV per share, as the fund reports it."""
from src.ingest import fund_nav
from src.ingest.fund_vehicles import report_text


def test_nav_and_shares_from_a_reports_financial_highlights():
    """Destiny Tech100's June 2026 semi-annual report, as converted text."""
    text = report_text("Net Asset Value, End of Period $ 34.30 $ 19.93 $ 6.44 Market Value, End of Period $ 25.76 "
                       "… Shares outstanding, end of period 47,657,338 21,976,305")
    assert fund_nav.from_report(text, "2026-06-30") == {
        "as_of": "2026-06-30", "nav_per_share": 34.30, "shares_outstanding": 47_657_338.0}


def test_a_figure_split_by_pdf_conversion_is_rejoined():
    """The Fundrise Innovation Fund's annual report: "$ 18.9 7"."""
    text = report_text("Net Asset Value, End of Period $ 18.9 7 $ 11.40 $ 10.20")
    assert fund_nav.from_report(text, "2026-03-31")["nav_per_share"] == 18.97


def test_a_report_without_the_figure_gives_nothing():
    assert fund_nav.from_report("Statement of Assets and Liabilities", "2026-03-31") is None


def test_every_dated_xbrl_nav_is_kept_with_its_form():
    facts = {"facts": {"us-gaap": {"NetAssetValuePerShare": {"units": {"USD/shares": [
        {"end": "2026-06-30", "val": 34.3, "form": "N-CSRS"},
        {"end": "2026-05-26", "val": 24.56, "form": "N-2ASR"},
    ]}}}}}
    got = fund_nav.from_facts(facts)
    assert [(r["as_of"], r["nav_per_share"], r["source"]) for r in got] == [
        ("2026-06-30", 34.3, "xbrl:N-CSRS"), ("2026-05-26", 24.56, "xbrl:N-2ASR")]


def test_the_newest_reported_nav_is_shown_when_no_nport_is_newer():
    from src.api.routes.data import fund_nav_view

    navs = [("2026-09-08", 38.12, None, "xbrl:N-2ASR", None), ("2026-03-31", 18.97, None, "report", 701.5e6)]
    got = fund_nav_view(navs, ("2026-06-30", 777.0e6))
    assert got == {"per_share": 38.12, "as_of": "2026-09-08", "method": "reported", "source": "xbrl:N-2ASR"}


def test_a_later_nport_moves_the_nav_by_its_net_assets_over_the_reported_shares():
    """Robinhood Ventures Fund I reported $24.05 and 27,247,215 shares at March
    31; its June N-PORT filed $681.8M of net assets."""
    from src.api.routes.data import fund_nav_view

    got = fund_nav_view([("2026-03-31", 24.05, 27_247_215.0, "report", 655.3e6)], ("2026-06-30", 681_768_890.13))
    assert got["method"] == "estimated" and got["as_of"] == "2026-06-30"
    assert round(got["per_share"], 2) == 25.02
    assert got["reported_per_share"] == 24.05 and got["reported_as_of"] == "2026-03-31"


def test_without_a_share_count_the_shares_come_from_net_assets_over_nav():
    from src.api.routes.data import fund_nav_view

    got = fund_nav_view([("2026-03-31", 20.0, None, "report", 200e6)], ("2026-06-30", 220e6))
    assert got["per_share"] == 22.0
