"""What a chart needs from findata: one point's provenance, and its timeline."""
from src.api import queries
from src.api.routes.data import chart_events_from


def test_a_point_is_traced_to_exactly_its_period():
    sql, p = queries.fact_provenance("nvda", ["gross_profit", "revenue"],
                                     period_end="2026-07-26", period_type="quarterly")
    assert "period_end = {period_end:Date}" in sql and "period_type = {ptype:String}" in sql
    assert p["period_end"] == "2026-07-26" and p["symbol"] == "NVDA"
    sql, p = queries.fact_provenance("nvda", ["revenue"], as_of="2026-07-26")
    assert "period_end <= {as_of:Date}" in sql and p["ptype"] == "quarterly"


def test_the_value_on_a_date_is_read_on_that_date():
    sql, p = queries.metric_value_at("amd", "gross_margin", "2026-06-27", "quarterly")
    assert "dt = {dt:Date}" in sql and "period_type = {pt:String}" in sql
    assert p == {"symbol": "AMD", "metric": "gross_margin", "dt": "2026-06-27", "pt": "quarterly"}


EARNINGS = [("2026-07-26", "Q2 FY2027", "2026-08-26 20:20:00", "amc", "8-K", "acc-q2", 0),
            ("2026-04-26", "Q1 FY2027", "2026-05-20 20:21:00", "amc", "8-K", "acc-q1", 0)]
GUIDANCE = [("revenue", "gaap", "quarter", 2027, 3, "2026-10-25", "usd", 105.84e9, 110.16e9,
             None, None, "2026-08-26", "acc-q2", "https://sec/q2", "Revenue is expected"),
            ("revenue", "gaap", "quarter", 2027, 3, "2026-10-25", "usd", 107e9, 111e9,
             105.84e9, 110.16e9, "2026-09-15", "acc-update", "https://sec/upd", "raised")]
DILUTION = [("2026-09-02", "convertible", 0.97, "Snowflake Announces Proposed Private "
             "Placement of $3.5 Billion", 1640147, "acc-conv")]


def test_guidance_rides_on_the_release_that_stated_it():
    ev = chart_events_from("NVDA", "2026-01-01", EARNINGS, GUIDANCE, DILUTION)
    assert [e["kind"] for e in ev] == ["earnings", "earnings", "dilution", "guidance"]
    q2 = next(e for e in ev if e["accession"] == "acc-q2")
    assert q2["date"] == "2026-08-26" and q2["guidance"][0]["low"] == 105.84e9
    assert q2["title"] == "Earnings release" and q2["detail"].startswith("Quarter ended 2026-07-26")
    upd = next(e for e in ev if e["kind"] == "guidance")
    assert upd["guidance"][0]["prior_low"] == 105.84e9


def test_a_share_issue_links_to_its_filing_and_says_what_was_sold():
    ev = chart_events_from("SNOW", "2026-01-01", [], [], DILUTION)
    assert ev[0]["title"] == "Convertible" and ev[0]["detail"].startswith("Snowflake")
    assert ev[0]["url"].endswith("acc-conv-index.htm")


def test_events_before_the_window_are_left_out():
    ev = chart_events_from("NVDA", "2026-06-01", EARNINGS, GUIDANCE, [])
    assert all(e["date"] >= "2026-06-01" for e in ev)
