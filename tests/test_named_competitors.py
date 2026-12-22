"""The competitors a 10-K names, matched to listed companies."""
from __future__ import annotations

from src.transform.named_competitors import aliases, common_words, core, mentions, sentences

LISTED = [
    (1, "Keysight Technologies, Inc."), (2, "NETSCOUT SYSTEMS INC"), (3, "Crane NXT, Co."),
    (4, "Crane Co"), (5, "COHERENT CORP."), (6, "TARGET CORP"), (7, "Viavi Solutions Inc."),
    (8, "General Motors Co"), (9, "General Mills Inc"),
]
VIAV_10K = (
    "Competition NSE competitors include Anritsu Corporation, EXFO Inc., Keysight Technologies "
    "Inc., NetScout Systems, Inc., Riverbed Technology, Inc., Rohde & Schwarz and VeEX Inc. "
    "While we face multiple competitors for each of our product families, we have one of the "
    "broadest portfolios. OSP competitors include providers of anti-counterfeiting technologies "
    "such as Giesecke & Devrient and Crane NXT; and manufacturers of passive optical components "
    "such as Coherent. We compete for engineers with Target and Keysight.")


def test_the_legal_suffix_is_not_the_name():
    assert core("NETSCOUT SYSTEMS INC") == ["netscout", "systems"]
    assert core("The Coca-Cola Company") == ["coca-cola"]


def test_only_sentences_about_competing_for_business():
    out = sentences(VIAV_10K)
    assert any("Keysight Technologies" in s for s in out)
    # Competing for staff names companies that are not competitors.
    assert not any("engineers" in s for s in out)


def test_the_names_in_a_competition_section_are_found():
    index = aliases(LISTED, common=set())
    found = mentions(VIAV_10K, index)
    assert {1, 2, 3, 5} <= set(found)
    # "Crane NXT" is read as itself, not also as "Crane" (Crane Co), and an
    # unlisted competitor (Anritsu, EXFO) is simply not matched.
    assert 4 not in found and 7 not in found


def test_a_first_word_two_companies_share_is_neither_of_theirs():
    index = aliases(LISTED, common=set())
    assert ("crane",) not in index and ("general",) not in index
    assert index[("keysight",)] == 1 and index[("crane", "nxt")] == 3


def test_an_ordinary_word_is_not_a_company():
    """"target" is written in lower case in filings, so "Target" at the start
    of a sentence is not Target Corporation; its full name still is."""
    common = common_words(["We compete with others to target new customers and markets."] * 10)
    index = aliases(LISTED, common)
    assert ("target",) not in index
    assert mentions("Our competitors include Target and Walmart.", index) == {}


def test_a_name_matches_only_as_written_with_capitals():
    index = aliases(LISTED, common=set())
    assert mentions("We compete on coherent optical systems.", index) == {}
    assert mentions("We compete with Coherent in optical systems.", index) == {5: 1}


def test_a_place_in_many_registrant_names_is_no_name_alone():
    listed = [(10, "Canada Goose Holdings Inc."), (11, "Illinois Tool Works Inc")]
    others = ["Canada Goose Holdings Inc.", "Bank of Canada Holdings", "Canada Southern Corp",
              "Illinois Tool Works Inc", "First Illinois Corp", "Illinois Power Co"]
    index = aliases(listed, common=set(), registrants=others)
    assert ("canada",) not in index and ("illinois",) not in index
    found = mentions("Our competitors include Canada Goose and others in Canada.", index)
    assert found == {10: 1}


def test_an_exchange_in_ticker_notation_is_not_a_rival():
    index = aliases([(12, "Nasdaq, Inc.")], common=set())
    assert mentions("He led a competitor of ours (Nasdaq: APCC) from 2005, with Schneider.",
                    index) == {}
    assert mentions("Our competitors include Nasdaq and other exchanges.", index) == {12: 1}


def test_a_sentence_must_say_who_competes():
    index = aliases([(13, "Trump Media & Technology Group Corp.")], common=set())
    text = ("President Trump issued an Executive Order on drug prices, increasing competitive "
            "pressure on pricing.")
    assert mentions(text, index) == {}


def test_a_first_word_running_into_another_name_is_another_company():
    index = aliases([(14, "Arbor Realty Trust Inc"), (1, "Keysight Technologies, Inc.")],
                    common=set())
    assert mentions("Our competitors include Arbor Networks and Keysight Inc.", index) == {1: 1}


def test_a_first_word_inside_the_filers_own_brand_is_not_a_rival():
    index = aliases([(14, "Arbor Realty Trust Inc"), (15, "Radware Ltd"),
                     (16, "Akamai Technologies Inc")], common=set())
    text = ("We compete under the NetScout Arbor brand with vendors including Radware, "
            "Akamai and F5.")
    assert mentions(text, index) == {15: 1, 16: 1}


def test_a_brand_names_its_owner_and_a_giant_keeps_a_shared_first_word():
    listed = [(20, "Alphabet Inc.", 4.2e12), (21, "Meta Platforms, Inc.", 1.8e12),
              (22, "Meta Critical Minerals Inc.", 5e7), (23, "Illinois Tool Works Inc", 7e10)]
    index = aliases(listed, common=set(),
                    registrants=["Meta Platforms, Inc.", "Meta Critical Minerals Inc.",
                                 "Illinois Tool Works Inc", "First Illinois Corp"])
    text = "Key competitors include OpenAI, Anthropic, Google, Meta, and Microsoft."
    assert mentions(text, index) == {20: 1, 21: 1}
    # A place stays out however large the company that starts with it.
    assert ("illinois",) not in index


DEFENSE = [(936468, "LOCKHEED MARTIN CORP"), (1094285, "TELEDYNE TECHNOLOGIES INC"),
           (101829, "RTX Corp"), (1027664, "ELBIT SYSTEMS LTD"), (2064124, "Figure Technology Solutions, Inc."),
           (50, "OEM Inc")]
LPTH_10K = ("Companies in this category are frequently both competitors and customers, and include "
            "Lockheed Martin Corporation, Anduril Industries, Inc., Teledyne FLIR, RTX Corporation "
            "and Elbit Systems Ltd. Manufacturing Facilities. Our manufacturing is performed here.")


def test_a_short_name_in_capitals_is_a_company():
    """LightPath's 10-K names RTX Corporation; "rtx" was too short to be a name
    on its own (MIN_FIRST_WORD), so RTX was never found. Three letters in
    capitals, as written, is a name; in lower case or common acronyms it is not."""
    index = aliases(DEFENSE, common=set())
    assert 101829 in mentions(LPTH_10K, index)
    assert mentions("We compete with Rtx in radar systems.", index) == {}
    assert mentions("Our competitors include OEM suppliers.", index) == {}


def test_a_brand_named_with_its_owner_is_the_owner():
    """"Teledyne FLIR" read as a different company that begins with Teledyne
    (the Arbor Networks rule), so Teledyne dropped out of LightPath's peers.
    FLIR is Teledyne's."""
    index = aliases(DEFENSE, common=set())
    found = mentions(LPTH_10K, index)
    assert {936468, 1094285, 101829, 1027664} <= set(found)


def test_a_caption_is_not_a_company():
    """Energous' 10-K runs "Figure 2 below illustrates..." into its competition
    heading, and every filer naming a figure "competed" with Figure Technology."""
    index = aliases(DEFENSE, common=set())
    text = ("Figure 2 below illustrates a high-level view of the network: Our Competition "
            "Devices are charged with wires. Competing approaches include inductive charging.")
    assert mentions(text, index) == {}


def test_a_number_after_a_full_name_is_still_the_company():
    index = aliases([(9, "MICROSOFT CORP")], common=set())
    assert mentions("Our competitors include Microsoft 365 and others.", index) == {9: 1}


def test_an_industry_acronym_is_not_a_company():
    index = aliases([(1, "GEO GROUP INC"), (2, "PCB BANCORP"), (3, "FMC CORP")], common=set())
    assert ("geo",) not in index  # "Group" is a legal suffix, so GEO is its whole name
    assert mentions("We compete with operators of LEO and GEO satellite networks.", index) == {}
    assert mentions("Our competitors include FMC -376 and other KRAS inhibitors.",
                    aliases([(3, "FMC CORP")], common=set())) == {}


def test_only_the_competition_sentences_of_each_newest_report_are_kept(tmp_path):
    """The full texts of 7,700 annual reports are 4 GB, all the scheduler's
    container has; what is read from them is a few KB each."""
    from src.transform.named_competitors import newest_reports

    filler = "Our plants are in Ohio. " * 5000
    for name, head, text in (
            ("AAA", "1\tacc-old\t2025-02-01", "We compete with Oldco."),
            ("AAA.B", "1\tacc-new\t2026-02-01", f"{filler}Our competitors include Newco and others. {filler}"),
            ("BBB", "2\tacc-b\t2026-03-01", "We make paint."),
            ("BAD", "not a header", "We compete with Nobody.")):
        (tmp_path / f"{name}.txt").write_text(f"{head}\n{text}", encoding="utf-8")
    got = newest_reports(sorted(tmp_path.glob("*.txt")))
    assert set(got) == {1, 2} and got[2] == ("acc-b", "2026-03-01", [])
    accession, filed, kept = got[1]
    assert (accession, filed) == ("acc-new", "2026-02-01")
    assert kept == ["Our competitors include Newco and others"]


def test_kept_sentences_read_as_the_text_they_came_from():
    kept = sentences(VIAV_10K)
    index = aliases([(1, "Keysight Technologies, Inc."), (2, "Spirent Communications plc")], set())
    assert kept and mentions(kept, index) == mentions(VIAV_10K, index)
    assert common_words([kept] * 3) == common_words([VIAV_10K] * 3)
