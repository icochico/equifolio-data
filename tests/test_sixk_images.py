"""Statements a 6-K files only as pictures (ASML since Q2 2025), read into tables."""
from datetime import date

import pytest

from src.ingest import sixk_images as I
from src.ingest import sixk_results as sk
from src.ingest import sixk_statements as S

# ASML's Q3 2026 EX-99.3 as Workiva files it: one image per slide, the slide's
# words hidden after it in 1-point white type (abridged).
_INCOME_WORDS = (
    "Summary US GAAP Consolidated Statements of Operations Three months ended Nine months ended "
    "Sep 28, Sep 27, Sep 28, Sep 27, (Unaudited, &#8364;, in millions, except per share data) "
    "2025 2026 2025 2026 Net system sales 5,553.8 8,373.2 16,890.3 21,217.3 "
    "Net service and field option sales 1,962.2 3,288.8 6,058.9 8,538.1 "
    "Total net sales 7,516.0 11,662.0 22,949.2 29,755.4 "
    "Total cost of sales (3,635.7) (4,962.2) (10,759.7) (13,375.1) "
    "Gross profit 3,880.3 6,699.8 12,189.5 16,380.3 "
    "Income from operations 2,468.4 5,172.8 7,870.5 11,786.8 "
    "Net income 2,124.5 4,960.4 6,769.8 10,634.7")


def _doc(*slides: tuple[str, str]) -> str:
    body = "".join(
        f'<DIV><!-- {img} --><IMG src="{img}" title="slide" width="1365">'
        f'<DIV><FONT size="1" style="font-size:1pt;color:white">{words}</FONT></DIV></DIV>'
        for img, words in slides)
    return f"<HTML><BODY>{body}</BODY></HTML>"


_COVER = ("fs001.jpg", "Financial Statements US GAAP Q3 2026 Exhibit 99.3")
_CONTENTS = ("fs002.jpg", "Contents Consolidated Statements of Operations 3 Consolidated Balance Sheets 5")
_INCOME = ("fs003.jpg", _INCOME_WORDS)
_HTML = _doc(_COVER, _CONTENTS, _INCOME)

_TABLE = [
    ["", "Three months ended", "Three months ended", "Nine months ended", "Nine months ended"],
    ["", "Sep 28,", "Sep 27,", "Sep 28,", "Sep 27,"],
    ["(Unaudited, €, in millions, except per share data)", "2025", "2026", "2025", "2026"],
    ["Net system sales", "5,553.8", "8,373.2", "16,890.3", "21,217.3"],
    ["Total net sales", "7,516.0", "11,662.0", "22,949.2", "29,755.4"],
    ["Total cost of sales", "(3,635.7)", "(4,962.2)", "(10,759.7)", "(13,375.1)"],
    ["Gross profit", "3,880.3", "6,699.8", "12,189.5", "16,380.3"],
    ["Net income", "2,124.5", "4,960.4", "6,769.8", "10,634.7"],
]


def test_each_slide_carries_the_words_hidden_under_it():
    pages = I.pages(_HTML)
    assert [p.image for p in pages] == ["fs001.jpg", "fs002.jpg", "fs003.jpg"]
    assert pages[2].text.startswith("Summary US GAAP Consolidated Statements of Operations")
    assert "€, in millions" in pages[2].text


def test_an_image_from_elsewhere_is_not_a_page_of_the_filing():
    html = '<img src="https://example.com/logo.jpg"><p>x</p><img src="fs001.jpg"><p>y</p>'
    assert [p.image for p in I.pages(html)] == ["fs001.jpg"]


def test_a_document_wrapping_a_run_of_its_own_images_is_found_from_the_index():
    names = ["a2026_10x14xpresentation.htm", "a2026_10x14xpresentation001.jpg",
             "a2026_10x14xpresentation002.jpg", "a2026_10x14xpresentation003.jpg",
             "financial_statementsxusx.htm", "financial_statementsxusx001.jpg",
             "financial_statementsxusx002.jpg", "financial_statementsxusx003.jpg",
             "pressreleasefinancialresul.htm", "logo6ka.jpg"]
    assert I.image_documents(names) == ["a2026_10x14xpresentation.htm", "financial_statementsxusx.htm"]


def test_only_pages_printing_a_statement_are_read():
    # The cover names no statement and the contents print no figures.
    assert [p.image for p in I.statement_pages(I.pages(_HTML))] == ["fs003.jpg"]


def test_a_document_with_no_hidden_words_has_every_page_read_up_to_the_cap():
    html = "".join(f'<img src="p{i:03}.jpg">' for i in range(1, 30))
    assert len(I.statement_pages(I.pages(html))) == I.MAX_PAGES


def test_the_statements_exhibit_is_read_and_the_slides_and_statutory_report_are_not():
    assert I.is_statements_document(_HTML, "financial_statementsxusx.htm")
    deck = _doc(("p001.jpg", "ASML 2026 third-quarter results Veldhoven"), _INCOME)
    assert not I.is_statements_document(deck, "presentationinvestorrela.htm")
    report = _doc(("p001.jpg", "Powering technology forward Statutory Interim Report 2026"), _INCOME)
    assert not I.is_statements_document(report, "statutoryinterimreport20.htm")


def test_a_document_with_a_table_of_its_own_is_left_to_the_text_reader():
    assert not I.is_statements_document(_HTML.replace("<BODY>", "<BODY><table><tr><td>x</td></tr></table>"),
                                        "financial_statementsxusx.htm")


def test_a_table_every_figure_of_which_the_page_prints_is_kept():
    page = I.pages(_HTML)[2]
    assert I.verified([_TABLE], page) == [_TABLE]


def test_a_table_with_one_figure_the_page_does_not_print_is_dropped_whole():
    page = I.pages(_HTML)[2]
    misread = [row[:] for row in _TABLE]
    misread[6][2] = "6,689.8"  # gross profit, one digit wrong
    assert I.verified([misread, _TABLE], page) == [_TABLE]


def test_a_page_with_no_hidden_words_is_left_to_the_statement_proofs():
    assert I.verified([_TABLE], I.Page("p.jpg", "")) == [_TABLE]


def test_a_transcription_reads_as_a_results_document():
    page = I.pages(_HTML)[2]
    html = "<html><body>" + I.to_html([_TABLE], page) + "</body></html>"
    tables = sk.tables_of(html)
    assert tables[0][4] == ["Total net sales", "7,516.0", "11,662.0", "22,949.2", "29,755.4"]
    assert sk.currency_of(I._text(html)) == "EUR"


def test_a_reply_is_parsed_into_rows_of_strings():
    assert I.parse_reply('{"tables": [{"rows": [["Net income", "2,124.5"]]}, {"rows": []}]}') == [
        [["Net income", "2,124.5"]]]


class _Budgeted:
    def __init__(self):
        self.calls = 0


def test_a_document_the_runs_budget_cannot_finish_is_not_read(monkeypatch):
    api = _Budgeted()
    monkeypatch.setattr(I, "read_page", lambda *_: (api.__setattr__("calls", api.calls + 1), [_TABLE])[1])
    with pytest.raises(I.NotRead):
        I.transcribe(_HTML, lambda n: b"", api, I.Budget(0))
    assert api.calls == 0
    out = I.transcribe(_HTML, lambda n: b"", api, I.Budget(5))
    assert api.calls == 1 and "<table>" in out


def test_a_failed_page_leaves_the_document_for_the_next_run(monkeypatch):
    def boom(*_):
        raise RuntimeError("overloaded")

    monkeypatch.setattr(I, "read_page", boom)
    with pytest.raises(I.NotRead):
        I.transcribe(_HTML, lambda n: b"", object(), I.Budget(5))


# ---------------------------------------------------------------- the statements reader


@pytest.mark.parametrize("header, ok", [
    ("Three months ended Sep 27, 2026", True),   # ASML's Sunday quarter end
    ("Sep 30, 2026", True),
    ("Nine months ended Sept. 27, 2026", True),
    ("Sep 28, 2025", False),                    # the year-ago column
    ("Dec 31, 2025", False),                    # the 20-F's year end
    ("Sep 20, 2026", False),                    # more than a week out
])
def test_a_column_dated_within_a_week_of_the_quarter_end_names_it(header, ok):
    assert S.names_quarter(header, date(2026, 9, 30)) is ok


def test_a_statement_anchors_on_a_release_figure_rounded_to_the_million():
    labels = {"total net sales": S.Learned("revenue", 1, None)}
    rows = S.rows_of([["Total net sales", "7,691.7", "9,326.5", "15,433.2", "18,093.4"]])
    # On file from the release: €9,326 million.
    assert S._income_column(rows, {"revenue": 9_326e6}, labels) == (2, 1e6)
    # A figure on file to the decimal is not given that slack.
    assert S._income_column(rows, {"revenue": 9_326.1e6}, labels) is None


def test_a_reply_that_broke_its_schema_leaves_the_document_unread():
    """Read as "no table", the statements would never be tried again."""
    class Api:
        class messages:
            @staticmethod
            def create(**kw):
                assert kw["model"] == "claude-opus-5-6"
                return type("R", (), {"stop_reason": "schema_enforcement_failed", "content": []})()

    with pytest.raises(ValueError, match="schema"):
        I.read_page(Api, b"x", "p.jpg")
