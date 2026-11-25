"""/v1/guidance: a fourth quarter and its fiscal year end on the same day."""
from datetime import date

from src.api.routes import data

_URL = "https://www.sec.gov/x"
# (metric, basis, scope, fy, fq, period_end, unit, low, high, prior_low, prior_high,
#  filed, accession, url, evidence), newest filing first, as queries.company_guidance orders them.
_GUIDANCE = [
    ("revenue", "", "quarter", 2026, 4, date(2026, 12, 31), "usd", 4.313e9, 4.513e9, None, None,
     date(2026, 10, 28), "a3", _URL, "Q4 net sales $4,313M - $4,513M"),
    ("revenue", "", "year", 2026, 0, date(2026, 12, 31), "usd", 14.45e9, 14.85e9, None, None,
     date(2026, 10, 28), "a3", _URL, "FY net sales $14,450M - $14,850M"),
    ("revenue", "", "year", 2026, 0, date(2026, 12, 31), "usd", 13.8e9, 14.2e9, None, None,
     date(2026, 7, 29), "a2", _URL, "FY net sales $13,800M - $14,200M"),
]


def _stub(monkeypatch):
    def rows(client, sql, params=None):
        return _GUIDANCE if "company_guidance" in sql else [("quarterly", date(2026, 9, 30), 4.3128e9)]
    monkeypatch.setattr(data, "_rows", rows)


def test_a_fourth_quarter_and_its_year_are_both_current(monkeypatch):
    _stub(monkeypatch)
    got = data.guidance("VRT", plan=None, client=None)
    assert {(f["scope"], f["low"]) for f in got["current"]} == {("quarter", 4.313e9), ("year", 14.45e9)}


def test_a_quarter_is_not_revised_against_its_year(monkeypatch):
    """Vertiv's fourth-quarter outlook read as a 68% cut of the year's."""
    _stub(monkeypatch)
    cur = {f["scope"]: f for f in data.guidance("VRT", plan=None, client=None)["current"]}
    assert cur["quarter"]["revision"] is None
    assert round(cur["year"]["revision"], 4) == round(14.65 / 14.0 - 1, 4)
