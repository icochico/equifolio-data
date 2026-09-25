"""ADS ratio extraction from 20-F prose. Each case is wording lifted from a
real filing; the expected ratio is that depositary's published ratio."""
import pytest

from src.ingest import adr_ratio
from src.ingest.adr_ratio import extract_ratio, is_foreign, listed_tickers

COVER_PAD = "x " * 20_000  # pushes a statement past the cover window


@pytest.mark.parametrize("text, ratio", [
    # TSMC: only in a footnote to the ownership table.
    (COVER_PAD + "held in the form of ADSs (each ADS represents five (5) common shares) held", 5),
    # Banco de Chile: the cover's 12(b) table, digits.
    ("American Depositary Shares, each representing 200 shares BCH New York Stock Exchange", 200),
    # Shell: no "each".
    ("Registered American Depositary Shares representing two ordinary shares with a nominal", 2),
    # Novartis: a bare "share".
    ("American Depositary Shares each representing 1 share NVS New York Stock Exchange", 1),
    # Toyota: "shares of the registrant's Common Stock".
    ("Each American Depositary Share representing ten shares of the registrant's Common Stock.", 10),
    # Itaú: the listed ADS is over a preferred share.
    ("American Depositary Shares (as evidenced by American Depositary Receipts), each "
     "representing one Preferred Share", 1),
    ("ADSs, each representing one-half of one ordinary share", 0.5),
    ("four ordinary shares per ADS", 4),
])
def test_ratio_wordings(text, ratio):
    got = extract_ratio(text)
    assert got is not None and got[0] == pytest.approx(ratio)


def test_cover_wins_over_a_historical_ratio_later_in_the_text():
    text = ("ADSs, each representing eight Class A ordinary shares. " + COVER_PAD
            + "before the ratio change, each ADS represented one Class A ordinary share. "
            + "each ADS represented one Class A ordinary share.")
    assert extract_ratio(text)[:2] == (8, "cover")


def test_equally_stated_rivals_are_ambiguous():
    text = COVER_PAD + "each ADS represents two ordinary shares. each ADS represents three ordinary shares."
    assert extract_ratio(text) is None


def test_no_depositary_is_a_direct_listing():
    assert extract_ratio("Class A ordinary shares BTDR Nasdaq")[:2] == (1.0, "direct")


@pytest.mark.parametrize("text", [
    # Bitdeer's Item 12.D.
    "C. Other Securities Not applicable. D. American Depositary Shares Not applicable. 133 PART II",
    # AstraZeneca, 2026.
    "In 2026, the Company terminated its American Depositary Receipt (“ADR”) programme and "
    "directly listed all of its Ordinary Shares",
])
def test_stated_absence_is_a_direct_listing(text):
    assert extract_ratio(text)[:2] == (1.0, "direct")


def test_mentioned_but_unparseable_is_silence():
    assert extract_ratio("holders of ADSs representing such shares may vote") is None


def test_counts_are_not_ratios():
    # "ADSs representing 18.3% of the issued share capital" / huge counts.
    assert extract_ratio("holders of ADSs, representing 250,000,000 ordinary shares in total") is None


def test_listed_tickers_skip_otc_lines():
    prof = {"tickers": ["TSM", "TSMWF"], "exchanges": ["NYSE", "OTC"]}
    assert listed_tickers(prof) == ["TSM"]


@pytest.mark.parametrize("prof, foreign", [
    ({"addresses": {"business": {"stateOrCountry": "F3", "isForeignLocation": None}}}, True),
    ({"stateOfIncorporation": "E9", "addresses": {"business": {"stateOrCountry": "CA"}}}, True),
    ({"addresses": {"business": {"isForeignLocation": 1}}}, True),
    ({"stateOfIncorporation": "DE", "addresses": {"business": {"stateOrCountry": "CA"}}}, False),
])
def test_is_foreign(prof, foreign):
    assert is_foreign(prof) is foreign


def test_ordinal_fractions():
    # SK Telecom's cover.
    got = extract_ratio("American Depositary Shares , each representing five-ninths of one share "
                        "of Common Stock SKM New York Stock Exchange")
    assert got[0] == pytest.approx(5 / 9)


def test_the_old_side_of_a_ratio_change_is_not_a_ratio():
    # Himax: the 2009 change is described twice; the current ratio must win.
    change = ("changed the ADS ratio from one ADS representing one ordinary share to one ADS "
              "representing two ordinary shares. ")
    text = COVER_PAD + change * 2 + "each ADS represents two ordinary shares."
    assert extract_ratio(text)[:2] == (2, "text")


def test_cover_is_found_by_its_12b_table_not_its_position():
    # Turkcell's 12(b) table sits far into the document; a later section still
    # describes the pre-change ratio.
    text = (COVER_PAD + "Securities registered pursuant to Section 12(b) of the Act: American "
            "Depositary Shares, each representing 2.5 ordinary shares TKC. " + COVER_PAD
            + "ADSs represent five of our ordinary shares. ADSs represent five of our ordinary shares.")
    assert extract_ratio(text)[:2] == (2.5, "cover")


def test_the_newest_periodic_report_is_read_whatever_its_form():
    """DBV Technologies moved from 20-F to 10-K/10-Q; its 2020 20-F said half an
    ordinary share per ADS, its 2026 10-Q says five."""
    recent = {"form": ["8-K", "10-Q", "8-K", "10-K", "20-F"]}
    assert adr_ratio.latest_report(recent) == 1
    assert adr_ratio.latest_report({"form": ["8-K", "6-K"]}) is None


def test_a_penny_share_programme_ratio_is_read_from_the_cover():
    """DXF's ADS is 60,000 class A shares; the old 5,000 ceiling dropped it."""
    text = ("Securities registered pursuant to Section 12(b) of the Act: American depositary "
            "shares, each representing 60,000 class A ordinary shares DXF NYSE American LLC")
    assert extract_ratio(text)[0] == 60_000


def test_a_large_number_in_the_body_is_still_a_count_not_a_ratio():
    text = ("x " * 20_000) + ("We sold ADSs representing 2,500,000 ordinary shares in the "
                              "offering. Each ADS represents two ordinary shares.")
    assert extract_ratio(text)[0] == 2


def test_a_filing_that_says_it_has_no_ads_is_direct():
    assert extract_ratio("D. American Depositary Shares The Company does not have any "
                         "outstanding American Depositary Shares or American Depositary Receipts.")[0] == 1.0
    assert extract_ratio("D. American Depositary Shares None. PART II")[0] == 1.0
