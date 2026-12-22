"""Per-stock options sentiment: put/call and IV aggregates from a CBOE chain."""
from __future__ import annotations

import json

from src.ingest import options_sentiment as osent


def chain(*, spot=100.0, options=None) -> str:
    return json.dumps({"data": {"current_price": spot, "options": options or []}})


def opt(occ, volume=0, oi=0, iv=0.0):
    return {"option": occ, "volume": volume, "open_interest": oi, "iv": iv}


# OCC: root + YYMMDD + C|P + 8-digit strike in thousandths.
P100 = "AAPL260918P00100000"
C100 = "AAPL260918C00100000"
P080 = "AAPL260918P00080000"
C120 = "AAPL260918C00120000"


def test_a_put_is_told_from_a_call_by_its_occ_symbol():
    assert osent.is_put(P100) and osent.is_put(P080)
    assert not osent.is_put(C100) and not osent.is_put(C120)
    assert not osent.is_put("garbage")


def test_strike_is_read_in_thousandths():
    assert osent._strike(P100) == 100.0
    assert osent._strike(C120) == 120.0
    assert osent._strike("nope") is None


def test_put_call_ratios_come_from_both_volume_and_open_interest():
    """Volume is today's flow, open interest is the accumulated position. They
    disagree often — NVDA measured 0.549 on volume against 0.870 on OI — and
    which one is read changes the conclusion, so both are stored."""
    row = osent.summarize(
        chain(options=[opt(P100, volume=50, oi=400), opt(C100, volume=100, oi=200)]),
        "AAPL", "2026-09-09")
    assert row["put_call_volume"] == 0.5
    assert row["put_call_oi"] == 2.0


def test_an_empty_side_is_null_not_zero():
    """'No calls traded' is not a put/call ratio of zero."""
    row = osent.summarize(
        chain(options=[opt(P100, volume=50, oi=0), opt(C100, volume=0, oi=10)]),
        "AAPL", "2026-09-09")
    assert row["put_call_volume"] is None, "no call volume means no ratio"
    assert row["put_call_oi"] == 0.0, "zero puts against real calls IS a ratio of zero"


def test_atm_iv_ignores_contracts_far_from_the_money():
    """A 5% band, so a $5 stock and a $500 stock are measured on comparable
    contracts rather than whatever happens to be listed."""
    row = osent.summarize(
        chain(spot=100.0, options=[
            opt(P100, volume=1, oi=1, iv=0.40),   # at the money
            opt(P080, volume=1, oi=1, iv=0.90),   # 20% away: skewed, excluded
            opt(C100, volume=1, oi=1, iv=0.30),
            opt(C120, volume=1, oi=1, iv=0.80),
        ]), "AAPL", "2026-09-09")
    assert row["iv_atm_put"] == 0.40
    assert row["iv_atm_call"] == 0.30
    # The wings still count toward the median across the whole chain.
    assert row["iv_median_put"] == 0.65


def test_skew_is_put_iv_over_call_iv_at_the_money():
    """Put IV above call IV at the same moneyness is the market paying up for
    downside protection — the clearest per-stock read of fear there is."""
    row = osent.summarize(
        chain(options=[opt(P100, oi=1, iv=0.50), opt(C100, oi=1, iv=0.30)]),
        "AAPL", "2026-09-09")
    assert abs(row["iv_skew"] - 0.20) < 1e-9

    flat = osent.summarize(
        chain(options=[opt(P100, oi=1, iv=0.30), opt(C100, oi=1, iv=0.30)]),
        "AAPL", "2026-09-09")
    assert abs(flat["iv_skew"]) < 1e-9


def test_a_chain_with_nothing_usable_is_absence_not_a_row():
    """A symbol with no listed options must not become a put/call ratio of zero."""
    assert osent.summarize(chain(options=[]), "AAPL", "2026-09-09") is None
    assert osent.summarize("", "AAPL", "2026-09-09") is None
    assert osent.summarize("not json", "AAPL", "2026-09-09") is None
    # Puts but no calls is not a comparison.
    assert osent.summarize(chain(options=[opt(P100, oi=5)]), "AAPL", "2026-09-09") is None
    # No spot means nothing can be judged at the money.
    assert osent.summarize(
        json.dumps({"data": {"options": [opt(P100), opt(C100)]}}), "AAPL", "2026-09-09") is None


def test_the_payload_size_is_recorded_so_a_thin_day_stays_identifiable():
    """The chain itself is not retained — 1.5MB per symbol per day for eight
    numbers — so the summary carries enough to spot a truncated fetch later."""
    payload = chain(options=[opt(P100, oi=1, iv=0.4), opt(C100, oi=1, iv=0.3)])
    row = osent.summarize(payload, "AAPL", "2026-09-09")
    assert row["contracts"] == 2
    assert row["payload_bytes"] == len(payload)
    assert row["source"] == "cboe"


def _refusing(monkeypatch, code):
    import urllib.error

    calls, slept = [], []

    def urlopen(req, timeout):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, code, "no", None, None)

    monkeypatch.setattr(osent.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(osent.time, "sleep", slept.append)
    return calls, slept


def test_a_source_that_refuses_us_ends_the_run_in_moments(monkeypatch, tmp_path):
    """CBOE has answered 403 since 18 November 2026. Three tries and twelve
    seconds of waits for each of 500 names held the daily lane 100 minutes."""
    import pytest

    calls, slept = _refusing(monkeypatch, 403)
    scraper = osent.OptionsSentimentScraper([f"S{i}" for i in range(500)], data_dir=tmp_path)
    with pytest.raises(RuntimeError, match="got nothing for 2026-12-21.*403"):
        scraper.fetch("2026-12-21")
    assert len(calls) == osent.MAX_CONSECUTIVE_FAILURES and slept == []


def test_a_passing_server_error_is_still_retried(monkeypatch):
    import urllib.error

    import pytest

    calls, _ = _refusing(monkeypatch, 503)
    with pytest.raises(urllib.error.HTTPError):
        osent._get("AAPL")
    assert len(calls) == 3
