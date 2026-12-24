from datetime import date, datetime

import pytest

from src.ingest.policy import Doc
from src.transform import policy_job as job
from src.transform import policy_read as pr

T = date(2026, 12, 24)
TEXT = "The Secretary shall require a license for the export of covered chips to China."
FORM = {
    "material": True,
    "mechanism": "export_control",
    "direction": "restricts",
    "novelty": "new",
    "countries": ["China"],
    "markets": ["AI & data center"],
    "summary": "Licences.",
    "effect": "Requires a licence.",
    "starts_on": None,
    "starts_after_days": 0,
    "quote": "shall require a license for the export of covered chips",
}


def doc(i="bill-119-s-1", stage="presented", key="enr", day=T, eff=None):
    return Doc(i, "congress", "Act", "u", T, stage, day, eff, key, "t")


class Store:
    """The policy tables, in memory; the newest row per key wins."""

    def __init__(self):
        self.t = {"policy_events": {}, "policy_impacts": {}}

    def insert(self, table, rows, column_names):
        keys = 1 if table == "policy_events" else 2
        for r in rows:
            assert len(r) == len(column_names)
            self.t[table][tuple(r[:keys])] = tuple(r)

    def query(self, sql, parameters=None):
        if "FROM policy_events" in sql:
            rows = list(self.t["policy_events"].values())
        elif "FROM policy_impacts" in sql:
            i = job.IMPACT.index("basis")
            at = job.IMPACT.index("updated_at")
            newest = sorted(self.t["policy_impacts"].values(), key=lambda r: r[at])
            rows = list({r[0]: (r[0], r[i]) for r in newest}.values())
        elif "argMax(accession" in sql:
            rows = [(1, "acc")]
        elif "FROM revenue_breakdown" in sql:
            d = date(2026, 12, 9)
            e = date(2026, 10, 25)
            rows = [
                (1, "acc", d, "total", "", "", 100.0, e, 9),
                (1, "acc", d, "geography", "country:CN", "China", 20.0, e, 9),
            ]
        elif "FROM segment_markets" in sql:
            rows = [(1, "AI & data center")]
        else:
            rows = [(1, "CHIP", "Chip Co")]
        return type("R", (), {"result_rows": rows})


def ask(system, user, schema, effort):
    if system == pr.SCREEN:
        return {"keep": [x.split(" | ")[0] for x in user.splitlines() if "Act" in x]}
    return dict(FORM)


def events(ch, docs, ask=ask, judge=lambda *a: 0.9):
    """The daily collection, then a press."""
    job.collect_events(ch, T, lambda *a: docs)
    job.read_events(ch, ask, judge, lambda d: TEXT)
    return job.events(ch)


def test_a_bill_is_read_once_and_then_only_moves():
    ch = Store()
    assert events(ch, [doc()])["bill-119-s-1"]["status"] == "live"

    def never(*a):
        raise AssertionError("read again")

    e = events(ch, [doc(stage="enacted", day=date(2026, 12, 30))], never)["bill-119-s-1"]
    assert (e["stage"], e["stage_date"], e["status"]) == ("enacted", date(2026, 12, 30), "live")
    assert events(ch, [doc(stage="vetoed")], never)["bill-119-s-1"]["stage"] == "vetoed"


def test_an_amended_text_is_read_again():
    ch = Store()
    events(ch, [doc()])
    e = events(
        ch,
        [doc(key="enr2")],
        lambda s, u, *_: (
            {**ask(s, u, 0, 0), "direction": "mixed"} if s == pr.READ else ask(s, u, 0, 0)
        ),
    )
    assert e["bill-119-s-1"]["direction"] == "mixed"


def test_a_failed_reading_stays_queued_for_the_next_run():
    ch = Store()

    def down(system, *a):
        if system == pr.READ:
            raise pr.NoAnswer("refusal")
        return ask(system, *a)

    assert events(ch, [doc()], down)["bill-119-s-1"]["status"] == "queued"
    assert events(ch, [])["bill-119-s-1"]["status"] == "live"


def test_an_outage_ends_the_run_with_an_error():
    ch = Store()

    def down(system, *a):
        if system == pr.READ:
            raise ConnectionError("overloaded")
        return ask(system, *a)

    with pytest.raises(RuntimeError, match="in a row"):
        events(ch, [doc(f"bill-119-s-{i}") for i in range(20)], down)


def test_a_company_is_assessed_once_until_something_changes():
    ch = Store()
    events(ch, [doc()])
    text = "Export controls: sales of data center chips to China of $20 million would end."
    calls = []

    def assess(system, user, schema, effort):
        calls.append(user)
        return {
            "impacts": [
                {
                    "event": "bill-119-s-1",
                    "band": "most",
                    "stated_pct": None,
                    "excluded": False,
                    "reason": "r",
                    "quote": "sales of data center chips to China of $20 million",
                }
            ]
        }

    def go():
        return job.update_impacts(
            ch,
            assess,
            T,
            lambda c: [
                {"accession": "acc", "url": "f", "form": "10-Q", "filed": "x", "text": text}
            ],
            {1},
        )

    assert (go(), go(), len(calls)) == (1, 0, 1)
    row = dict(zip(job.IMPACT, next(iter(ch.t["policy_impacts"].values())), strict=True))
    assert (row["band"], row["share"], row["filing_url"]) == ("most", pytest.approx(0.2), "f")
    assert isinstance(row["updated_at"], datetime)
    events(ch, [doc(key="enr2")])
    assert go() == 1


def test_a_run_that_dies_while_screening_keeps_what_it_collected():
    ch = Store()

    def down(*a):
        raise pr.NoAnswer("overloaded")

    with pytest.raises(pr.NoAnswer):
        events(ch, [doc()], down)
    assert events(ch, [])["bill-119-s-1"]["status"] == "live"


def test_a_live_measure_keeps_its_reading_until_the_new_text_is_read():
    ch = Store()
    events(ch, [doc()])

    def down(system, *a):
        assert system == pr.READ, "a live measure is not screened again"
        raise ConnectionError("overloaded")

    e = events(ch, [doc(key="enr2", stage="enacted")], down)["bill-119-s-1"]
    assert (e["status"], e["stage"], e["mechanism"]) == ("live", "enacted", "export_control")
    assert (e["read_key"], e["text_key"]) == ("enr", "enr2")
    assert events(ch, [])["bill-119-s-1"]["read_key"] == "enr2"


def test_a_failed_check_on_the_new_text_keeps_the_old_reading():
    ch = Store()
    events(ch, [doc()])
    e = events(ch, [doc(key="enr2")], judge=lambda *a: 0.1)["bill-119-s-1"]
    assert (e["status"], e["read_key"]) == ("live", "enr2")


def test_a_text_that_never_yields_an_answer_is_given_up_and_blocks_nothing():
    ch, calls = Store(), []

    def refuse(system, *a):
        if system == pr.READ:
            calls.append(1)
            raise pr.NoAnswer("refusal")
        return ask(system, *a)

    docs = [doc(f"bill-119-s-{i}") for i in range(12)]
    for _ in range(5):
        got = events(ch, docs, refuse)
    assert len(calls) == 12 * job.MAX_TRIES
    assert {e["status"] for e in got.values()} == {"rejected"}


def test_a_lapsed_bill_is_still_asked_after_for_a_while():
    ch, asked = Store(), []
    events(ch, [doc()])
    events(ch, [doc(stage="lapsed")])

    def go(today):
        job.collect_events(ch, today, lambda t, since, still: asked.append(still) or [])

    go(date(2027, 1, 5))
    go(date(2027, 4, 1))
    assert asked == [["bill-119-s-1"], []]
    # Signed after all.
    assert events(ch, [doc(stage="enacted")])["bill-119-s-1"]["stage"] == "enacted"


def test_the_start_read_from_a_law_survives_a_later_look_at_the_record():
    ch = Store()
    late = lambda s, u, *a: (
        {**ask(s, u, *a), "starts_on": "2028-01-01"} if s == pr.READ else ask(s, u, *a)
    )  # noqa: E731
    events(ch, [doc()], late)
    e = events(ch, [doc(stage="enacted")])["bill-119-s-1"]
    assert (e["stage"], e["effective_date"]) == ("enacted", date(2028, 1, 1))


def test_a_provision_that_starts_after_its_rule_is_dated_by_the_provision():
    ch = Store()

    def later(s, u, *a):
        got = ask(s, u, *a)
        return {**got, "starts_on": "2027-04-01"} if s == pr.READ else got

    rule = doc(stage="final_rule", eff=date(2026, 11, 30))
    assert events(ch, [rule], later)["bill-119-s-1"]["effective_date"] == date(2027, 4, 1)
    assert events(ch, [rule])["bill-119-s-1"]["effective_date"] == date(2027, 4, 1)


def test_the_daily_collection_asks_no_model_and_leaves_the_reading_for_a_press():
    ch = Store()
    assert job.collect_events(ch, T, lambda *a: [doc()]) == 1
    assert job.events(ch)["bill-119-s-1"]["status"] == "new"
    # The stage still moves by itself.
    events(ch, [])
    job.collect_events(ch, T, lambda *a: [doc(stage="enacted")])
    e = job.events(ch)["bill-119-s-1"]
    assert (e["status"], e["stage"]) == ("live", "enacted")


def test_a_press_during_the_collection_is_not_undone():
    ch = Store()
    job.collect_events(ch, T, lambda *a: [doc()])

    def slow(*a):
        job.read_events(ch, ask, lambda *a: 0.9, lambda d: TEXT)
        return [doc(stage="enacted")]

    job.collect_events(ch, T, slow)
    e = job.events(ch)["bill-119-s-1"]
    assert (e["status"], e["stage"]) == ("live", "enacted")
