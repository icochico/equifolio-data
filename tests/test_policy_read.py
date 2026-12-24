from datetime import date

import pytest

from src.ingest.policy import Doc
from src.transform import policy_impact as pi
from src.transform import policy_read as pr

T = date(2026, 12, 24)
DOC = Doc("fr-1", "federal_register", "Chips", "u", T, "final_rule", T, None, "fr-1", "u")
TEXT = (
    "Preamble. The Secretary shall require a license for the export of covered chips to China. End."
)
FORM = {
    "material": True,
    "mechanism": "export_control",
    "direction": "restricts",
    "novelty": "new",
    "countries": ["China"],
    "markets": ["AI & data center"],
    "summary": "Licences for chips.",
    "effect": "Requires a licence.",
    "starts_on": None,
    "starts_after_days": 0,
    "quote": "shall require a license for the export of covered chips to China",
}


def test_screen_returns_only_ids_it_was_given():
    ask = lambda *a: {"keep": ["fr-1", "fr-999"]}  # noqa: E731
    assert pr.screen([DOC], ask) == {"fr-1"}


@pytest.mark.parametrize(
    "change, p, status",
    [
        ({}, 0.9, "live"),
        ({"quote": "shall ban every single chip sold to China"}, 0.9, "rejected"),
        ({"countries": []}, 0.9, "rejected"),
        ({"markets": ["Wizardry"]}, 0.9, "rejected"),
        ({}, 0.2, "rejected"),
        ({"material": False}, 0.9, "skipped"),
    ],
)
def test_a_reading_is_live_only_when_every_check_passes(change, p, status):
    assert pr.read(DOC, TEXT, lambda *a: {**FORM, **change}, lambda *a: p)["status"] == status


def test_quotes_match_through_typography_but_not_when_trivial():
    assert pr.quoted(
        "the company’s sales — in China were halted",
        "x The company's  sales - in China were halted.",
    )
    assert not pr.quoted("China", "China China")


ROWS = [  # cik, accession, filed, kind, member, label, value, period_end, months
    (1, "a", date(2026, 12, 9), "total", "", "", 100.0, date(2026, 10, 25), 9),
    (1, "a", date(2026, 12, 9), "geography", "country:CN", "China", 6.0, date(2026, 10, 25), 9),
    (1, "a", date(2026, 12, 9), "geography", "country:HK", "Hong Kong", 2.0, date(2026, 10, 25), 9),
    (
        1,
        "a",
        date(2026, 12, 9),
        "geography",
        "x:ChinaMember",
        "China including Hong Kong",
        8.0,
        date(2026, 10, 25),
        9,
    ),
    (
        1,
        "a",
        date(2026, 12, 9),
        "geography",
        "country:US",
        "UNITED STATES",
        70.0,
        date(2026, 10, 25),
        9,
    ),
    (2, "b", date(2026, 12, 9), "total", "", "", 100.0, date(2026, 10, 25), 3),
    (
        2,
        "b",
        date(2026, 12, 9),
        "geography",
        "srt:AsiaPacificMember",
        "Asia Pacific",
        60.0,
        date(2026, 10, 25),
        3,
    ),
]


def test_exposure_counts_hong_kong_once_and_never_guesses_from_a_region():
    e = pi.exposures(ROWS)
    assert e[1].shares == pytest.approx({"China": 0.08, "United States": 0.70})
    assert 2 not in e


EV = {
    "id": "e",
    "title": "Act",
    "summary": "s",
    "text_key": "k",
    "read_key": "k",
    "delay_days": 0,
    "status": "live",
    "stage": "presented",
    "stage_date": date(2026, 12, 21),
    "effective_date": None,
    "direction": "restricts",
    "mechanism": "export_control",
    "novelty": "partly_new",
    "countries": ["China", "Hong Kong"],
    "markets": ["AI & data center"],
}


def test_a_company_outside_the_markets_or_barely_there_is_not_read():
    e = pi.exposures(ROWS)[1]
    assert pi.matching(EV, e, {"AI & data center"}) == ("China", pytest.approx(0.08))
    assert pi.matching(EV, e, {"Restaurants, travel & leisure"}) is None
    assert pi.matching({**EV, "countries": ["Japan"]}, e, {"AI & data center"}) is None


IM = {
    "share": 0.10,
    "band": "some",
    "stated_pct": None,
    "excluded": False,
    "period_end": date(2026, 10, 25),
}


@pytest.mark.parametrize(
    "ev, im, status, risk",
    [
        ({}, {}, "pending", 0.03),
        ({"stage": "enacted", "stage_date": date(2026, 12, 23)}, {}, "in_force", 0.03),
        # A rule published but not yet effective waits for its date.
        ({"stage": "final_rule", "effective_date": date(2027, 1, 15)}, {}, "pending", 0.03),
        # Half the last twelve months already ran under it.
        ({"stage": "enacted", "stage_date": date(2026, 4, 25)}, {}, "in_force", 0.015),
        ({"stage": "enacted", "stage_date": date(2025, 10, 1)}, {}, "in_figures", 0.0),
        # Signed, but it applies only from 2028.
        (
            {
                "stage": "enacted",
                "stage_date": date(2025, 11, 1),
                "effective_date": date(2028, 1, 1),
            },
            {},
            "pending",
            0.03,
        ),
        (
            {"stage": "enacted", "stage_date": date(2026, 12, 1), "delay_days": 180},
            {},
            "pending",
            0.03,
        ),
        ({}, {"excluded": True}, "in_figures", 0.0),
        ({"novelty": "already_law"}, {}, "in_figures", 0.0),
        ({"direction": "helps"}, {}, "helps", 0.0),
        # A tariff costs money, not sales, even when the company puts a figure on it.
        ({"mechanism": "import_tariff"}, {"stated_pct": 3.0}, "cost", 0.0),
        ({}, {"band": "unknown"}, "unsized", 0.0),
        ({}, {"band": "none", "stated_pct": 9.0}, "no_effect", 0.0),
        ({}, {"band": "unknown", "stated_pct": 2.0}, "pending", 0.02),
    ],
)
def test_effect(ev, im, status, risk):
    got = pi.effect({**EV, **ev}, {**IM, **im}, T)
    assert (got["status"], got["revenue_at_risk"]) == (status, pytest.approx(risk, abs=6e-4))


def test_an_answer_without_a_real_quote_carries_no_number():
    text = "New export controls on China could reduce our data center sales, which were $1 billion."
    a = {"event": "e", "band": "most", "stated_pct": 12.0, "excluded": True, "reason": "r"}
    run = lambda q: pi.assess(
        "X", [(EV, "China", 0.1)], text, lambda *_: {"impacts": [{**a, "quote": q}]}
    )["e"]  # noqa: E731
    assert run("we expect to lose every sale in China")["band"] == "unknown"
    assert run("we expect to lose every sale in China")["stated_pct"] is None
    assert run("export controls on China could reduce our data center sales")["band"] == "most"


def test_a_company_whose_report_is_silent_is_not_sent_to_the_model():
    def ask(*_):
        raise AssertionError("called")

    assert pi.assess("X", [(EV, "China", 0.1)], "We sell shoes.", ask)["e"]["band"] == "unknown"


def test_closed_and_old_measures_are_not_open():
    assert pi.is_open(EV, T)
    assert not pi.is_open({**EV, "stage": "lapsed"}, T)
    assert not pi.is_open({**EV, "status": "rejected"}, T)
    assert not pi.is_open({**EV, "stage": "enacted", "stage_date": date(2025, 1, 1)}, T)


def test_the_second_reader_judges_the_quoted_provision_not_the_whole_law():
    seen = []

    def judge(state, statement):
        seen.append(statement)
        return 0.9

    pr.read(DOC, TEXT, lambda *a: FORM, judge)
    assert seen == ["Requires a licence."]


def test_a_size_says_whether_the_company_filed_it():
    sized = lambda **k: pi.effect(EV, {**IM, **k}, T)["sized"]  # noqa: E731
    assert (sized(), sized(stated_pct=2.0), sized(band="unknown")) == ("judged", "filed", "")


def test_the_latest_period_counts_even_without_a_country_split():
    newer = (1, "c", date(2027, 3, 1), "total", "", "", 40.0, date(2027, 1, 25), 3)
    assert pi.exposures([*ROWS, newer])[1].period_end == date(2027, 1, 25)


def test_a_new_tariff_does_not_have_the_company_read_again():
    tariff = {**EV, "id": "t", "mechanism": "import_tariff"}
    assert pi.basis([EV, tariff], "a") == pi.basis([EV], "a")
    assert pi.basis([EV], "b") != pi.basis([EV], "a") != pi.basis([{**EV, "read_key": "z"}], "a")


def test_a_law_that_applies_later_stays_open_until_well_after_it_starts():
    law = {
        **EV,
        "stage": "enacted",
        "stage_date": date(2025, 1, 1),
        "effective_date": date(2028, 1, 1),
    }
    assert pi.is_open(law, T)
    assert pi.effect(law, IM, T)["since"] == date(2028, 1, 1)
    # A bill still pending is dated by its stage, whatever day its text names.
    assert pi.effect({**law, "stage": "presented"}, IM, T)["since"] == date(2025, 1, 1)


@pytest.mark.parametrize(
    "stated, quote, share, band, filed",
    [
        (3.0, "about 3% of revenue would end", 0.10, "some", 3.0),
        (3.5, "about 3.5 percent of revenue would end", 0.10, "some", 3.5),
        (40.0, "sales of data center chips to China of $20 million", 0.05, "trace", None),
        # The country's whole share, repeated, is not a loss.
        (9.0, "China was 9% of revenue", 0.09, "trace", None),
        (9.0, "we expect to lose all sales to China, 9% of revenue", 0.09, "all", 9.0),
        (30.0, "30% of revenue", 0.10, "all", 10.0),
        (None, "3%", 0.1, "some", None),
    ],
)
def test_a_filed_size_is_in_the_quote_and_within_the_country(stated, quote, share, band, filed):
    assert pi.filed_pct(stated, quote, share, band) == (
        filed if filed is None else pytest.approx(filed)
    )


def test_a_measure_the_model_skips_is_asked_again_once_then_written_down_as_unknown():
    text = "Export controls on China could reduce our data center sales."
    calls = []

    def ask(system, user, schema, effort):
        calls.append(user)
        return {"impacts": []}

    got = pi.assess("X", [(EV, "China", 0.1)], text, ask)
    assert got["e"]["band"] == "unknown" and len(calls) == 2
