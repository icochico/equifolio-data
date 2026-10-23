"""Earnings comment: the lead, the facts and the writer's limits. No ClickHouse here."""
from __future__ import annotations

import json
from datetime import date

from src.news import earnings_comment as ec

TODAY = date(2026, 10, 22)


def _q(**kw):
    base = dict(symbol="NVDA", period_end=date(2026, 7, 27), filed=date(2026, 8, 26), fy=2027, fq=2,
                values={"revenue": 46.7e9, "operating_income": 28.4e9, "net_income": 26.4e9, "eps_diluted": 1.08},
                year_ago={"revenue": 30.0e9, "operating_income": 18.6e9, "net_income": 16.6e9, "eps_diluted": 0.67},
                guidance={})
    base.update(kw)
    return ec.QuarterFacts(**base)


def _model(sentences):
    return lambda prompt: json.dumps({"sentences": [{"text": t, "cites": c} for t, c in sentences]})


def test_lead_names_quarter_and_filing_date():
    assert ec.lead(_q(), TODAY) == "Quarter ended Jul 27, 2026 (filed Aug 26, 2026): "
    assert ec.lead(_q(period_end=date(2026, 6, 30), filed=date(2026, 8, 6)), TODAY) \
        == "Quarter ended Jun 30, 2026 (filed Aug 6, 2026): "


def test_stored_comment_has_no_stale_tail():
    ok = _model([("Revenue grew 55.7% year on year.", ["rev_yoy"])])
    old = _q(period_end=date(2026, 5, 31))          # 144 days before today
    assert "120 days" not in ec.comment(old, TODAY, ok, None)     # added when served, so it never freezes
    fresh = ec.comment(_q(), TODAY, ok, None)
    assert fresh.startswith("Quarter ended Jul 27, 2026 (filed Aug 26, 2026): Revenue grew 55.7%")


def test_stale_notice_is_added_at_serve_time_once():
    tail = " These figures are more than 120 days old."
    assert ec.with_stale_notice("Revenue fell.", date(2026, 5, 31), TODAY) == "Revenue fell." + tail
    assert ec.with_stale_notice("Revenue fell." + tail, date(2026, 5, 31), TODAY) == "Revenue fell." + tail
    assert ec.with_stale_notice("Revenue fell.", date(2026, 6, 24), TODAY) == "Revenue fell."      # exactly 120
    assert ec.with_stale_notice("Revenue fell." + tail, date(2026, 7, 27), TODAY) == "Revenue fell."


def test_facts_compute_growth_and_margin():
    fs = {f.id: f for f in ec.facts(_q())}
    assert "+55.7%" in fs["rev_yoy"].text and fs["rev_yoy"].figures["revenue_yoy_pct"] == 55.7
    m = fs["op_margin"]
    assert m.figures["operating_margin_pct"] == 60.8 and m.figures["operating_margin_change_pts"] == -1.2
    assert all(f.kind == "earnings_context" for f in fs.values())


def test_no_growth_against_a_loss_or_missing_year_ago():
    q = _q(year_ago={"revenue": 30.0e9, "net_income": -1.0e9})
    ids = {f.id for f in ec.facts(q)}
    assert "rev_yoy" in ids and "ni_yoy" not in ids and "eps_yoy" not in ids


def test_guidance_position():
    def pos(rng):
        fs = {f.id: f for f in ec.facts(_q(guidance={"revenue": rng}))}
        return fs["rev_guidance"].text
    assert "within" in pos((45.5e9, 47.5e9))
    assert "above" in pos((40e9, 45e9))
    assert "below" in pos((48e9, 50e9))
    assert "$45.5 billion" in pos((45.5e9, 47.5e9))
    assert "rev_guidance" not in {f.id for f in ec.facts(_q())}


def test_comment_never_causal():
    bad = _model([("Shares fell because revenue grew 55.7%.", ["rev_yoy"])])
    assert ec.comment(_q(), TODAY, bad, None) is None


def test_no_comment_when_model_gives_nothing():
    assert ec.comment(_q(), TODAY, _model([]), None) is None
    assert ec.comment(_q(), TODAY, None, None) is None


def test_instructions_forbid_causes_and_price():
    seen = []
    ec.comment(_q(), TODAY, lambda p: seen.append(p) or "{}", None)
    assert "never" in seen[0].lower() and "stock" in seen[0].lower()
