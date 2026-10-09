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


def test_the_headline_is_the_item_sentence_in_the_filers_words():
    docs = [("8-K", "FORM 8-K ... Item 8.01 Other Events. On September 15, 2026, Laser Photonics "
             "Corp. closed its public offering of 10,500,000 shares of common stock at $0.75 per "
             "share. The net proceeds will fund working capital. Item 9.01 Financial Statements")]
    assert ec.headline(docs) == ("On September 15, 2026, Laser Photonics Corp. closed its public "
                                 "offering of 10,500,000 shares of common stock at $0.75 per share")


def test_a_pointer_sentence_gives_way_to_what_it_announces():
    docs = [("8-K", "Item 7.01 Regulation FD Disclosure. On October 7, 2026, the Company issued a "
             "press release announcing that its Board declared a monthly distribution of $0.08 "
             "per share. A copy is attached.")]
    assert ec.headline(docs).startswith("Its Board declared a monthly distribution of $0.08")


def test_with_no_item_sentence_the_press_release_title_is_used():
    docs = [("8-K", "Item 7.01 Regulation FD Disclosure. The information in Exhibit 99.1 is "
             "furnished."),
            ("EX-99.1", "Exhibit 99.1 Acme Announces Closing of $7.9 Million Public Offering "
             "ORLANDO, FL / ACCESS Newswire / September 15, 2026 / Acme Corp. today announced")]
    assert ec.headline(docs) == "Acme Announces Closing of $7.9 Million Public Offering"


def test_dilution_is_named_by_security_and_every_answer_can_be_none():
    q = ec.questions()["securities_kind"]
    assert q["type"] == "choice" and "none" in q["criteria"]
    assert set(ec.DILUTIVE) <= set(ec.SECURITIES) and "debt" not in ec.DILUTIVE


def test_a_cross_reference_is_skipped_for_the_item_it_points_to():
    docs = [("8-K", "Item 1.01 Entry into a Material Definitive Agreement. On September 23, 2026, "
             "Celularity Inc. entered into a Securities Purchase Agreement to sell 2,000,000 "
             "shares. Item 3.02 Unregistered Sales of Equity Securities. The disclosure set "
             "forth in Item 1.01 above is incorporated herein by reference.")]
    assert ec.headline(docs).startswith("On September 23, 2026, Celularity Inc. entered into")
    docs = [("8-K", "Item 3.02 Unregistered Sales of Equity Securities. The disclosure set "
             "forth in Item 8.01 below is incorporated by reference into this Item 3.02. "
             "Item 8.01 Other Events. On September 23, 2026, Beyond Meat, Inc. exchanged $15.0 "
             "million of its convertible notes for shares.")]
    assert ec.headline(docs).startswith("On September 23, 2026, Beyond Meat, Inc. exchanged")


def test_item_headings_are_read_however_the_filer_words_them():
    for heading in ("Item 1.01 Entry into Material Definitive Agreement.",
                    "Item 1.01- Entry into a Definitive Material Agreement"):
        docs = [("8-K", f"{heading} Effective as of September 18, 2026, Bravo Multinational "
                 "Incorporated issued 1,621,026 shares of Preferred Stock to MWP.")]
        assert ec.headline(docs).startswith("Effective as of September 18, 2026, Bravo")


def test_information_provided_in_another_item_is_a_cross_reference():
    docs = [("8-K", "Item 1.01 Entry into a Material Definitive Agreement. On October 6, 2026, "
             "Paramount Skydance Corp. issued $2.0 billion of senior notes. Item 2.03 Creation "
             "of a Direct Financial Obligation or an Obligation under an Off-Balance Sheet "
             "Arrangement of a Registrant. The information provided in Item 1.01 with respect to "
             "the Notes applies here.")]
    assert ec.headline(docs).startswith("On October 6, 2026, Paramount Skydance Corp. issued")
