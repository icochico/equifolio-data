"""The pure half of the Jev 8-K classifier: what it reads and what it asks."""
from src.transform import eightk_classify as ec

SUBMISSION = """<SEC-DOCUMENT>
<DOCUMENT>
<TYPE>8-K
<TEXT><html><div style="display:none"><ix:header><ix:hidden>acme-20261002 false
0000001 P3Y</ix:hidden></ix:header></div><p>Item 8.01 Other Events. On October 2, 2026 the
Company issued the press release attached as Exhibit 99.1.</p></html></TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<TEXT><p>Acme Corp. announces pricing of $150 million public offering of common stock</p></TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>GRAPHIC
<TEXT>begin 644 logo.jpg
M_]C_X``02D9)1@</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-101.SCH
<TEXT><xs:schema/></TEXT>
</DOCUMENT>
</SEC-DOCUMENT>"""


def test_only_the_8k_and_its_press_releases_are_read():
    docs = ec.documents(SUBMISSION)
    assert [k for k, _ in docs] == ["8-K", "EX-99.1"]
    assert "public offering" in docs[1][1] and "<p>" not in docs[1][1]
    assert docs[0][1].startswith("Item 8.01"), "inline XBRL's hidden facts are not text"


def test_state_names_the_filer_and_splits_the_item_titles():
    s = ec.build_state("Acme Corp", "ACME", "Other Events · Financial Statements and Exhibits",
                       ec.documents(SUBMISSION))
    assert s["ticker"] == "ACME"
    assert s["sec_items"] == ["Other Events", "Financial Statements and Exhibits"]
    assert s["exhibits"][0]["type"] == "EX-99.1"


def test_state_stays_inside_the_budget_however_long_the_exhibits():
    docs = [("8-K", "x" * 50_000), ("EX-99.1", "a" * 50_000), ("EX-99.2", "b" * 50_000)]
    s = ec.build_state("A", "A", "Other Events", docs)
    total = len(s["form_8k_text"]) + sum(len(e["text"]) for e in s["exhibits"])
    assert total <= ec.MAX_CHARS
    assert len(s["exhibits"][0]["text"]) == ec.MAX_EXHIBIT_CHARS, \
        "the first exhibit is read in full first"


def test_every_question_can_say_nothing_fits():
    q = ec.questions()
    assert "other" in q["event_type"]["criteria"]
    assert len(q["event_type"]["criteria"]) <= 255
    assert 2 <= len(q["price_relevance"]["criteria"]) <= 10


def test_flatten_keeps_the_decision_and_its_uncertainty():
    answers = {
        "event_type": {"type": "choice", "choice": "financing", "confidence": 0.91,
                       "probabilities": {"financing": 0.93, "deal": 0.05, "other": 0.002}},
        "has_guidance": {"type": "noul", "noul": 0.03},
        "issues_securities": {"type": "noul", "noul": 0.98},
        "price_relevance": {"type": "score", "score": 3.2, "confidence": 0.7,
                            "probabilities": {}, "legend": {}},
    }
    f = ec.flatten(answers)
    assert f["event_type"] == "financing" and f["issues_securities"] == 0.98
    assert f["event_probabilities"] == {"financing": 0.93, "deal": 0.05}


def test_a_result_becomes_a_table_row_with_its_question_version():
    result = {"accession": "0001-26-000001", "symbol": "ACME", "cik": "42", "filed": "2026-10-08",
              "event_type": "guidance", "event_confidence": 0.97,
              "event_probabilities": {"guidance": 0.98, "investor_materials": 0.02},
              "has_guidance": 0.99, "issues_securities": 0.01, "price_relevance": 3.1,
              "price_relevance_confidence": 0.8, "model": "jev-1.13.0"}
    row = ec.silver_row(result)
    assert set(row) == set(ec.SILVER_COLUMNS)
    assert row["cik"] == 42 and row["questions"] == ec.QUESTIONS_VERSION
    assert '"guidance": 0.98' in row["event_probabilities"]


def test_debt_housekeeping_has_its_own_type():
    """The pilot's commonest error: note redemptions and tenders forced into `deal`."""
    assert "debt_management" in ec.EVENT_TYPES
    assert "debt_management" in ec.EVENT_TYPES["deal"]["not_for"]
