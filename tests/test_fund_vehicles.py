"""Resolving a venture fund's holding vehicles to the companies behind them."""
from pathlib import Path

from src.ingest import fund_vehicles as fv
from src.ingest.nport import private_id

EXCERPT = Path(__file__).parent / "fixtures" / "nport" / "vcx_ncsr_2026-03-31_excerpt.txt"

#: The Fundrise Innovation Fund's March 2026 N-PORT positions that the
#: schedule does not name, plus two it does.
POSITIONS = [(n, v) for n, v in [
    ("DBH1 LP", 72_479_780), ("Quiet OA Access LP", 64_613_489), ("SaxeCap Advisors VIII, LP", 56_388_340),
    ("HOF Capital AG Follow On, LLC", 36_029_463), ("8VC ANSE SPV, LP", 30_231_356),
    ("SP Private Investments XIII, LLC", 26_856_090), ("AI Access 12, LLC", 20_000_000),
    ("HOF Capital AP Growth, LLC", 19_548_977), ("Databricks, Inc.", 23_256_000), ("Epic Games, Inc.", 19_179_610),
]]


def _positions():
    return [{"holding_cusip": private_id(n), "issuer": n, "title": n, "value": float(v)} for n, v in POSITIONS]


def test_number_fragments_from_pdf_conversion_are_rejoined():
    assert "84,163" in fv.report_text("<div>84,16 3</div>")
    assert "16.5 %" in fv.report_text("<div>16.</div><div>5&#8204;</div><div>%</div>")
    assert "$ 112,418" in fv.report_text("$ 112 ,418")


def test_every_vehicle_resolves_to_its_company():
    text = fv.report_text(EXCERPT.read_text())
    found = fv.resolve(text, _positions())
    by_name = {n: found.get(private_id(n)) for n, _ in POSITIONS}
    # Anthropic is three vehicles: 56,388 + 36,029 + 20,000 = 112,418 (thousands).
    assert {by_name[n] for n in ("SaxeCap Advisors VIII, LP", "HOF Capital AG Follow On, LLC",
                                 "AI Access 12, LLC")} == {"Anthropic, PBC"}
    assert by_name["Quiet OA Access LP"] == by_name["HOF Capital AP Growth, LLC"] == "OpenAI Group PBC"
    assert by_name["DBH1 LP"] == "Databricks, Inc"
    assert by_name["8VC ANSE SPV, LP"] == "Anduril Industries, Inc"
    assert by_name["SP Private Investments XIII, LLC"] == "SpaceX"
    # Companies the schedule names directly are not vehicles.
    assert by_name["Databricks, Inc."] is None and by_name["Epic Games, Inc."] is None


def test_an_ambiguous_match_is_left_unresolved():
    rows = [{"name": "Anthropic, PBC", "type": "SPV", "value": 30_000_000}]
    positions = [{"holding_cusip": "~a", "value": 30_000_000.0}, {"holding_cusip": "~b", "value": 30_000_200.0}]
    assert fv.match_vehicles(rows, positions) == {}


def test_a_renamed_vehicle_inherits_its_company_at_the_same_value():
    """DBH1 LP in March is AI Growth GRT, LLC in June, at the same $72,479,780."""
    resolved = [{"fund_series_id": "F", "value": 72_479_780.0, "company": "Databricks, Inc"}]
    later = [{"fund_series_id": "F", "holding_cusip": "~new", "issuer": "AI Growth GRT, LLC",
              "value": 72_479_780.0, "period_end": "2026-06-30"},
             {"fund_series_id": "F", "holding_cusip": "~other", "issuer": "Other LP",
              "value": 1_000.0, "period_end": "2026-06-30"}]
    out = fv.carry_forward(resolved, later)
    assert [(r["vehicle"], r["company"], r["method"]) for r in out] == [("AI Growth GRT, LLC", "Databricks, Inc", "same-value")]
