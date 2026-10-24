"""Nasdaq Trader symbol directories -> EOD tickers."""
from src.ingest.symbols import parse_symbol_directory

NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N
TSLL|Direxion Daily TSLA Bull 2X Shares|G|N|N|100|Y|N
ZVZZT|NASDAQ TEST STOCK|G|Y|N|100|N|N
ACAHW|Acri Capital Acquisition Corp - Warrant|G|N|N|100|N|N
AACIU|Armada Acquisition Corp III - Units|G|N|N|100|N|N
File Creation Time: 1023202621:31|||||||"""

OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
BRK.B|Berkshire Hathaway Inc. New Common Stock|N|BRK.B|N|40|N|BRK.B
ABR$D|Arbor Realty Trust 6.375% Series D Preferred|N|ABRpD|N|100|N|ABR-D
ET|Energy Transfer LP Common Units|N|ET|N|100|N|ET
File Creation Time: 1023202621:31|||||||"""


def test_shares_and_etfs_are_kept_in_platform_form():
    assert parse_symbol_directory(NASDAQ) == ["AAPL", "TSLL"]


def test_class_suffix_takes_a_dash_and_preferreds_are_left_out():
    # Energy Transfer's "Common Units" is its common equity.
    assert parse_symbol_directory(OTHER) == ["BRK-B", "ET"]
