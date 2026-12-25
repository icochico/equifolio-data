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


def test_spelled_numbers_are_read_by_their_bracketed_figure():
    """Quoin and RedHill spell the count out and give the digits in brackets."""
    assert extract_ratio("American Depositary Shares , each representing thirty-five (35) Ordinary Shares, "
                         "no par value")[0] == 35
    assert extract_ratio("American Depositary Shares, each representing ten thousand (10,000) Ordinary "
                         "Shares (1) RDHL")[0] == 10_000


def test_the_right_to_receive_one_share_is_a_ratio():
    """Davide Campari: "each representing the right to receive one Class A ordinary share"."""
    assert extract_ratio("American Depositary Shares, each representing the right to receive one "
                         "Class A ordinary share, nominal value")[0] == 1


def test_zero_width_spaces_do_not_hide_not_applicable():
    r = extract_ratio("D. American Depositary Shares ​ Not applicable . ​ 152 Table of Contents")
    assert r[:2] == (1.0, "direct")


def test_filings_without_depositary_shares_are_direct():
    for text in (
        "D. American Depositary Shares We do not have any American Depositary Shares. PART II",
        "ICON plc's American Depositary Receipt (“ADR”) program was terminated on January 31, 2013",
        "“ADSs” refers to our American depositary shares, each of which represented our "
        "ordinary share, prior to termination of the depositary agreement in May 2025",
    ):
        assert extract_ratio(text)[:2] == (1.0, "direct"), text
    # Lower-case "ads" are advertisements, not a depositary programme.
    assert extract_ratio("Revenue from ads on our marketplace grew; ads pricing rose.")[:2] == (1.0, "direct")


def test_a_ratio_that_held_before_a_change_is_not_the_current_one():
    """Boqii: "each represented 150 Class A ordinary shares before the mandatory
    exchange of the ADSs ... and removal of the ADS program"."""
    r = extract_ratio("“ADSs” refers to the American depositary shares, each represented 150 Class A "
                      "ordinary shares (defined below) before the mandatory exchange of the ADSs for Class A "
                      "ordinary shares and removal of the ADS program effective July 11, 2025")
    assert r[:2] == (1.0, "direct")


# Coca-Cola FEMSA: the ADS bundles units, and a unit bundles shares of two series.
KOF_COVER = ("Securities registered or to be registered pursuant to Section 12(b) of the Act: "
             "American Depositary Shares, each representing 10 units KOF New York Stock Exchange , Inc. "
             "Units, each consisting of 3 Series B shares and 5 Series L shares, without par value - "
             "New York Stock Exchange, Inc. (not for trading, for listing purposes only)")
# Televisa: Global Depositary Shares over CPOs, a CPO over four series.
TV_COVER = ("Section 12(b) of the Act: Global Depositary Shares (“GDSs”), each representing five Ordinary "
            "Participation Certificates (Certificados de Participación Ordinarios) (“CPOs”)  TV  New York "
            "Stock Exchange CPO s, each representing twenty-five Series “A” Shares, twenty-two Series “B” "
            "Shares, thirty-five Series “D” Shares and thirty-five Series “L” Shares, without par value")


def test_a_depositary_share_over_units_counts_the_shares_in_each_unit():
    assert extract_ratio(KOF_COVER)[:2] == (80, "cover")


def test_global_depositary_shares_over_cpos_count_every_series():
    assert extract_ratio(TV_COVER)[:2] == (585, "cover")


def test_global_depositary_shares_are_not_a_direct_listing():
    # Televisa read as "direct" (ratio 1): a $770bn market cap for a $1.3bn company.
    assert extract_ratio("holders of Global Depositary Shares, or GDSs, may vote") is None


def test_a_unit_whose_contents_are_not_stated_is_silence():
    assert extract_ratio("American Depositary Shares, each representing 10 units KOF New York") is None


def test_global_depositary_notes_are_debt_not_a_depositary_programme():
    # Credicorp lists its common shares directly; its 20-F mentions Peru's bonds.
    assert extract_ratio("including Global Depositary Notes for the new 2039 sovereign bond")[:2] == (1.0, "direct")


def test_par_value_qualifiers_do_not_end_a_units_share_list():
    # BR Partners: 4 units x (1 common + 2 preferred).
    text = ("Section 12(b) of the Act: Units, each composed of one common share, no par value, and two "
            "preferred shares, no par value -- Nasdaq Stock Market LLC American Depositary Shares, each "
            "representing four units (or a right to receive four units)")
    assert extract_ratio(text)[:2] == (12, "cover")


# FEMSA counts its capital, and earns per share, in units: its ratio is units.
FMX_COVER = ("Section 12(b) of the Act: American Depositary Shares, each representing 10 BD Units, and each "
             "BD Unit consisting of one Series B Share, two Series D-B Shares and two Series D-L Shares "
             "FMX New York Stock Exchange. number of outstanding shares of each of the issuer’s classes of "
             "capital or common stock as of the close of the period covered by the annual report: "
             "2,015,185,015 BD Units, each consisting of one Series B Share, two Series D-B Shares and two "
             "Series D-L Shares, without par value. The BD Units represent a total of 2,015,185,015 Series B "
             "Shares, 4,030,370,030 Series D-B Shares and 4,030,370,030 Series D-L Shares. 1,417,048,500 "
             "B Units, each consisting of five Series B Shares without par value. Indicate by check mark")


def test_unit_basis_reads_units_per_depositary_share_and_units_outstanding():
    assert adr_ratio.unit_basis(FMX_COVER) == (10, 3_432_233_515)
    assert adr_ratio.unit_basis(KOF_COVER) == (10, None)


def test_a_count_filed_in_units_takes_the_unit_ratio():
    assert adr_ratio.settle(50, (10, 3_432_233_515), 3_432_233_515) == 10
    # Cemex's cover tags its CPOs but its EPS is per share (44bn): shares.
    assert adr_ratio.settle(30, (10, 14_507_429_244), 44_000_000_000) == 30
    assert adr_ratio.settle(80, (10, None), 16_806_658_096) == 80
    assert adr_ratio.settle(80, None, None) == 80


def test_parse_settles_a_unit_ratio_on_the_filed_count(tmp_path):
    (tmp_path / "1061736.txt").write_text(f"FMX\t0001\t2026-04-24\n{FMX_COVER}", encoding="utf-8")
    s = adr_ratio.AdrRatioScraper({}, data_dir=tmp_path)
    assert s.parse(tmp_path)["ratio"].to_list() == [50]
    assert s.parse(tmp_path, filed_counts={"FMX": 3_432_233_515})["ratio"].to_list() == [10]


def test_foreign_filers_come_from_every_profile_folder(tmp_path):
    import json

    from src.ingest.adr_ratio import foreign_filers

    def profile(day, name, cik):
        d = tmp_path / "bronze" / "sec" / "company_profiles" / f"dt={day}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.json").write_text(json.dumps({
            "cik": cik, "name": name, "tickers": [name], "exchanges": ["NYSE"], "stateOfIncorporation": "F5",
            "addresses": {"business": {"stateOrCountry": "F5", "isForeignLocation": 1}}}))
    profile("2026-12-06", "TSM", 1046179)
    profile("2026-12-13", "NEWCO", 5)
    assert set(foreign_filers(str(tmp_path))) == {1046179, 5}
