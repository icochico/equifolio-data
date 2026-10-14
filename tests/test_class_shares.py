"""Shares outstanding per class, and tickers spelled as the symbols master does."""
from src.ingest.class_shares import parse_cover
from src.ingest.ftd import align_tickers


def page(header: str, *rows: list[str]) -> str:
    def tr(cells):
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
    return "<table>" + tr([header, "6 Months Ended", ""]) + tr(["Jun. 30, 2026", "Jul. 31, 2026"]) \
        + "".join(tr(r) for r in rows) + "</table>"


def test_an_up_c_lists_one_class_named_in_the_main_section():
    # Fluence: the symbol beside the 12(b) title; the counts in class sections.
    got = parse_cover(page(
        "COVER - shares",
        ["Title of 12(b) Security", "Class A common stock, $0.00001 par value", ""],
        ["Trading Symbol", "FLNC", ""],
        ["Class A common stock", "", ""],
        ["Document Information [Line Items]", "", ""],
        ["Entity Common Stock, Shares Outstanding", "", "143,163,588"],
        ["Class B-1 common stock", "", ""],
        ["Document Information [Line Items]", "", ""],
        ["Entity Common Stock, Shares Outstanding", "", "41,432,781"]))
    assert got == [{"symbol": "FLNC", "class_name": "Class A common stock", "shares": 143163588.0,
                    "total_shares": 184596369.0, "as_of": "2026-07-31"}]


def test_each_listed_class_with_its_own_symbol_and_the_stated_scale():
    # Alphabet: counts in millions, symbols in the class sections, notes listed too.
    got = parse_cover(page(
        "COVER PAGE - shares shares in Millions",
        ["Class A Common Stock", "", ""],
        ["Trading Symbol", "GOOGL", ""],
        ["Entity Common Stock, Shares Outstanding", "", "5,868"],
        ["Class C share repurchases", "", ""],
        ["Trading Symbol", "GOOG", ""],
        ["Entity Common Stock, Shares Outstanding", "", "5,527"],
        ["2.375% Senior Notes due 2028", "", ""],
        ["Title of 12(b) Security", "2.375% Senior Notes due 2028", ""],
        ["Class B Common Stock", "", ""],
        ["Entity Common Stock, Shares Outstanding", "", "835"]))
    assert {(r["symbol"], r["shares"]) for r in got} == {("GOOGL", 5.868e9), ("GOOG", 5.527e9)}
    assert got[0]["total_shares"] == 12.23e9


def test_a_generic_header_does_not_end_a_class_section_and_dots_become_dashes():
    # Meta's "Entity Information" between a class header and its count.
    got = parse_cover(page(
        "Cover Page - shares",
        ["Title of 12(b) Security", "Class A Common Stock, $0.000006 par value", ""],
        ["Trading Symbol", "META", ""],
        ["Common Class A", "", ""],
        ["Entity Information", "", ""],
        ["Entity Common Stock, Shares Outstanding", "", "2,205,128,509"],
        ["Common Class B", "", ""],
        ["Entity Information", "", ""],
        ["Entity Common Stock, Shares Outstanding", "", "342,377,716"]))
    assert [(r["symbol"], r["shares"]) for r in got] == [("META", 2205128509.0)]
    brk = parse_cover(page(
        "Cover - shares",
        ["Common Class A [Member]", "", ""], ["Trading Symbol", "BRK.A", ""],
        ["Entity Common Stock, Shares Outstanding", "", "488,450"],
        ["Common Class B [Member]", "", ""], ["Trading Symbol", "BRK.B", ""],
        ["Entity Common Stock, Shares Outstanding", "", "1,408,035,161"]))
    assert [r["symbol"] for r in brk] == ["BRK-A", "BRK-B"]


def test_a_single_class_cover_yields_nothing():
    single = page("Cover - shares", ["Trading Symbol", "AAPL", ""],
                  ["Entity Common Stock, Shares Outstanding", "", "14,800,000,000"])
    assert parse_cover(single) == []


def test_fails_to_deliver_tickers_take_the_masters_spelling():
    rows = [{"cusip": "084670702", "ticker": "BRKB"}, {"cusip": "037833100", "ticker": "AAPL"},
            {"cusip": "x", "ticker": "ABC"}]
    got = align_tickers(rows, {"BRK-B", "BRK-A", "AAPL", "AB-C", "A-BC"})
    assert [r["ticker"] for r in got] == ["BRK-B", "AAPL", "ABC"]  # ABC is ambiguous: kept


def test_an_unlisted_class_given_a_placeholder_symbol_gets_no_row():
    got = parse_cover(page(
        "Cover - shares",
        ["Class A Common Stock", "", ""], ["Trading Symbol", "BXBL", ""],
        ["Entity Common Stock, Shares Outstanding", "", "9,409,633"],
        ["Class D Limited Partnership Units", "", ""], ["Trading Symbol", "None", ""],
        ["Entity Common Stock, Shares Outstanding", "", "6,505,030"],
        ["Exchangeable Units [Member]", "", ""], ["Trading Symbol", "BLK 35", ""],
        ["Entity Common Stock, Shares Outstanding", "", "100"]))
    assert [r["symbol"] for r in got] == ["BXBL"]
