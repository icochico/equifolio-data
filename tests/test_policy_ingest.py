from datetime import date

import pandas as pd

from src.ingest import policy

T = date(2026, 12, 24)


def test_congress_changes_on_3_january():
    assert policy.congress_of(date(2026, 12, 24)) == 119
    assert policy.congress_of(date(2027, 1, 2)) == 119
    assert policy.congress_of(date(2027, 1, 3)) == 120
    assert policy.congress_end(119) == date(2027, 1, 3)


def test_only_texts_a_chamber_passed_count():
    f = lambda n, d="20-Dec-2026 22:47": {"justFileName": n, "formattedLastModifiedTime": d}  # noqa: E731
    got = policy.passed_bills(
        [
            {
                "files": [
                    f("BILLS-119s6088es.xml"),
                    f("BILLS-119hr6875ih.xml"),
                    f("BILLS-119hr1eh.xml", "01-Jan-2025 10:00"),
                    f("BILLS-119hjres7enr.xml"),
                ]
            }
        ],
        date(2026, 12, 1),
    )
    assert got == {(119, "s", 6088), (119, "hjres", 7)}


A = [
    (
        date(2026, 12, 20),
        "Passed/agreed to in Senate: Passed Senate without amendment by Unanimous Consent.",
    ),
    (
        date(2026, 12, 21),
        "Passed/agreed to in House: On motion to suspend the rules and pass the bill Agreed to",
    ),
]


def test_stage_is_read_off_the_actions():
    s = lambda a, today=T: policy.bill_stage(a, 119, today)  # noqa: E731
    assert s([(T, "Referred to the Committee on Finance.")]) is None
    assert s(A[:1]) == ("passed_one", date(2026, 12, 20))
    assert s(A) == ("passed_both", date(2026, 12, 21))
    sent = [*A, (date(2026, 12, 21), "Presented to President.")]
    assert s(sent) == ("presented", date(2026, 12, 21))
    assert s([*sent, (date(2026, 12, 30), "Became Public Law No: 119-200.")]) == (
        "enacted",
        date(2026, 12, 30),
    )
    assert s([*sent, (date(2026, 12, 30), "Vetoed by President.")])[0] == "vetoed"


def test_a_bill_dies_with_its_congress_and_an_unanswered_one_lapses():
    assert policy.bill_stage(A, 119, date(2027, 1, 3)) == ("lapsed", date(2027, 1, 3))
    sent = [*A, (date(2026, 12, 21), "Presented to President.")]
    # Still on the President's desk when the Congress ends: the ten days run on.
    assert policy.bill_stage(sent, 119, date(2027, 1, 4))[0] == "presented"
    assert policy.bill_stage(sent, 119, date(2027, 2, 1))[0] == "lapsed"


BILL = b"""<billStatus><bill><number>6088</number><type>S</type><introducedDate>2026-12-20</introducedDate>
<congress>119</congress><title>Export Controls Modernization Act of 2026</title><actions>
<item><actionDate>2026-12-20</actionDate><text>Passed Senate without amendment</text></item>
<item><actionDate>2026-12-21</actionDate><text>Presented to President.</text></item></actions>
<textVersions><item><type>Engrossed in Senate</type><formats><item><url>https://x/BILLS-119s6088es.xml</url></item></formats></item>
<item><type>Enrolled Bill</type><formats><item><url>https://x/uslm/BILLS-119s6088enr.xml</url></item>
<item><url>https://x/xml/BILLS-119s6088enr.xml</url></item></formats></item></textVersions></bill></billStatus>"""


def test_a_bill_uses_its_latest_text():
    d = policy.parse_bill(BILL, T)
    assert (d.id, d.stage, d.text_key) == ("bill-119-s-6088", "presented", "BILLS-119s6088enr.xml")
    assert "/uslm/" not in d.text_url
    assert d.url == "https://www.congress.gov/bill/119th-congress/senate-bill/6088"


def test_a_rule_keeps_its_own_effective_date():
    r = {
        "title": "Entity List",
        "document_number": "2026-1",
        "publication_date": "2026-12-22",
        "type": "Rule",
        "effective_on": "2027-01-15",
        "raw_text_url": "u",
        "html_url": "h",
        "abstract": None,
    }
    d = policy.parse_rule(r)
    assert (d.stage, d.effective) == ("final_rule", date(2027, 1, 15))
    assert policy.parse_rule({**r, "type": "Proposed Rule"}).stage == "proposed_rule"
    assert policy.parse_rule({**r, "raw_text_url": None}) is None


def test_a_long_text_keeps_its_opening_and_the_passages_that_matter():
    t = "START " + "x" * 400_000 + " a tariff of 25 percent on imports " + "y" * 400_000
    got = policy.fit(t)
    assert len(got) < policy.MAX_TEXT * 1.05
    assert got.startswith("START") and "tariff of 25 percent" in got


def test_country_risk_ranks_the_latest_month_in_its_own_history():
    f = pd.DataFrame(
        {
            "month": pd.date_range("2026-01-01", periods=4, freq="MS"),
            "GPRC_CHN": [1.0, 4.0, 2.0, 3.0],
            "GPRC_XXX": [1.0] * 4,
        }
    )
    assert policy.country_risk(f, {"CHN": "China"}) == [("China", date(2026, 4, 1), 3.0, 0.75)]


def test_a_notice_asking_for_comments_is_a_proposal():
    r = {
        "title": "Notice of Determination and Request for Comments Concerning Proposed Action",
        "document_number": "2026-2",
        "publication_date": "2026-12-22",
        "type": "Notice",
        "effective_on": None,
        "raw_text_url": "u",
        "html_url": "h",
        "abstract": None,
    }
    assert policy.parse_rule(r).stage == "proposed_rule"
    assert (
        policy.parse_rule({**r, "title": "Notice of Modification of Section 301 Action"}).stage
        == "final_rule"
    )


def test_a_bill_changed_by_the_second_chamber_has_to_go_back():
    house = (date(2026, 12, 10), "Passed/agreed to in House: On passage Passed.")
    senate = (date(2026, 12, 20), "Passed/agreed to in Senate: Passed Senate with an amendment.")
    s = lambda *a, **k: policy.bill_stage(list(a), 119, T, **k)[0]  # noqa: E731
    assert s(house, senate) == "passed_one"
    agreed = "On motion that the House agree to the Senate amendment Agreed to by voice vote."
    assert s(house, senate, (date(2026, 12, 21), agreed)) == "passed_both"
    assert s(house, senate, enrolled=True) == "passed_both"
    # The first chamber amending its own bill sends nothing back.
    assert s(
        (house[0], "Passed House, as amended"), (senate[0], "Passed Senate without amendment")
    ) == ("passed_both")


def _get(bad):
    import json
    import urllib.error

    def get(url, accept):
        if "/json/" in url:
            names = [f"BILLS-119s{n}es.xml" for n in range(1, 7)] if "/119/2/s" in url else []
            return json.dumps(
                {
                    "files": [
                        {"justFileName": n, "formattedLastModifiedTime": "20-Dec-2026 10:00"}
                        for n in names
                    ]
                }
            ).encode()
        n = int(url.rsplit("119s", 1)[1][:-4])
        if n in bad:
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)
        return BILL.replace(b"6088</number>", f"{n}</number>".encode())

    return get


def test_a_missing_bill_record_does_not_stop_the_others_but_an_outage_does():
    import pytest

    got = policy.bills(T, date(2026, 12, 1), _get({3}))
    assert len(got) == 5
    with pytest.raises(RuntimeError, match="6 of 6"):
        policy.bills(T, date(2026, 12, 1), _get(set(range(1, 7))))


def test_a_record_without_an_introduction_date_uses_its_first_action():
    x = BILL.replace(b"<introducedDate>2026-12-20</introducedDate>", b"")
    assert policy.parse_bill(x, T).published == date(2026, 12, 20)
