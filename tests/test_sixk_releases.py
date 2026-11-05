"""A foreign filer's results 6-Ks: which period each could report, what is sent to Jev."""
from datetime import date

from src.ingest import sixk_releases as sr


def test_period_candidates_follow_the_fiscal_year():
    # ZIM, December year: its June results on 19 August could be June or March.
    assert sr.period_candidates(date(2026, 8, 19), 12) == [date(2026, 6, 30), date(2026, 3, 31)]
    # A late filer's annual results in April: March has only just ended, and
    # September is still within reach.
    assert sr.period_candidates(date(2026, 4, 15), 12) == [
        date(2026, 3, 31), date(2025, 12, 31), date(2025, 9, 30)]
    # A June year steps through September, December, March and June.
    assert sr.period_candidates(date(2026, 2, 20), 6) == [date(2025, 12, 31), date(2025, 9, 30)]
    # Nothing ends in the five days before the filing.
    assert date(2026, 6, 30) not in sr.period_candidates(date(2026, 7, 3), 12)


def test_a_buyback_tally_is_not_asked_about():
    buyback = [("6-K", "Transaction in own shares. Shell plc announces that on 1 April it "
                       "purchased the following number of shares for cancellation.")]
    results = [("6-K", "Form 6-K"), ("EX-99.1", "ZIM reports consolidated results for the "
                                                "three months ended June 30, 2026")]
    assert not sr.worth_asking(buyback)
    assert sr.worth_asking(results)


def test_the_period_is_chosen_from_the_listed_ends():
    qs = sr.questions([date(2026, 6, 30), date(2026, 3, 31)])
    assert set(qs["period"]["criteria"]) == {"2026-06-30", "2026-03-31"}
    assert qs["releases_results"]["type"] == "noul"
    resp = {"answers": {"releases_results": {"noul": 0.987},
                        "period": {"choice": "2026-06-30", "confidence": 0.99,
                                   "probabilities": {"2026-06-30": 0.99, "2026-03-31": 0.01}}}}
    a = sr.answer_of(resp, [date(2026, 6, 30), date(2026, 3, 31)])
    assert a["releases_results"] == 0.987 and a["period_end"] == "2026-06-30"


def test_only_confident_answers_with_a_period_count():
    rows = [{"accession": a} for a in ("yes", "low", "noperiod", "unseen")]
    answers = {"yes": {"releases_results": 0.99, "period_end": "2026-06-30"},
               "low": {"releases_results": 0.27, "period_end": "2026-06-30"},
               "noperiod": {"releases_results": 0.9, "period_end": None}}
    assert sr.releases_of(rows, answers) == {"yes": date(2026, 6, 30)}


def test_the_fiscal_year_end_month_comes_from_the_newest_annual_report():
    rows = [{"form": "20-F", "report": "2024-12-31"}, {"form": "6-K", "report": ""},
            {"form": "20-F", "report": "2025-12-31"}]
    assert sr.fye_month(rows) == 12
    assert sr.fye_month([{"form": "10-K", "report": "2025-09-30"}]) is None
