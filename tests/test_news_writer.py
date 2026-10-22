"""News writer: per-sentence validation and the model path."""
from __future__ import annotations

import json

from src.news.writer import Fact, Sentence, validate, write

F = [Fact("e1", "8-K filed Oct 21: export licence requirement for H20 chips", kind="filing"),
     Fact("m1", "NVDA -6.2%; S&P 500 -0.4%", figures={"ret": -6.2, "spx": -0.4}, kind="market"),
     Fact("c1", "Coverage: 14 articles from 9 outlets on NVDA and export rules", kind="coverage"),
     Fact("q1", "Quarter ended Jul 27, 2026: revenue +56% y/y", figures={"rev_yoy": 56.0}, kind="earnings_context"),
     Fact("t1", "Nvidia shares tumble as Washington tightens chip export rules", kind="source_text")]


def _v(sentences, **kw):
    kw.setdefault("max_sentences", 2)
    kw.setdefault("max_chars", 220)
    return validate(sentences, F, **kw)


def _has(reasons, rule):
    return any(r.startswith(rule) for r in reasons)


def test_valid_explanation_passes():
    s = [Sentence("NVDA fell 6.2% after an 8-K disclosed a new export licence requirement.", ["e1", "m1"])]
    assert _v(s) == []


def test_uncited_sentence_rejected():
    assert _has(_v([Sentence("NVDA fell 6.2%.", [])]), "cites")


def test_unknown_cite_rejected():
    assert _has(_v([Sentence("NVDA fell 6.2%.", ["m1", "zz"])]), "cites")


def test_number_not_in_facts_rejected():
    assert _has(_v([Sentence("NVDA fell 7.5%.", ["m1"])]), "numbers")


def test_number_within_tolerance_passes():
    assert _v([Sentence("NVDA fell 6.24%.", ["m1"])]) == []


def test_fact_text_dates_pass():
    assert _v([Sentence("The quarter ended Jul 27, 2026.", ["q1"])]) == []


def test_causal_word_on_earnings_context_rejected():
    s = [Sentence("Shares moved because revenue grew 56%.", ["q1"])]
    assert _has(_v(s), "no_cause_earnings")


def test_coverage_only_must_hedge():
    s = [Sentence("NVDA fell because of export rules.", ["c1"])]
    assert _has(_v(s), "hedge_coverage")


def test_coverage_only_hedged_passes():
    assert _v([Sentence("Reports said export rules were tightened.", ["c1"])]) == []


def test_copying_six_words_of_a_title_rejected():
    s = [Sentence("Analysts saw shares tumble as Washington tightens chip limits.", ["e1"])]
    assert _has(_v(s), "no_copy")


def test_too_many_sentences_rejected():
    s = [Sentence("NVDA fell 6.2%.", ["m1"])] * 3
    assert _has(_v(s), "shape")


def test_sentence_too_long_rejected():
    assert _has(_v([Sentence("NVDA fell 6.2%.", ["m1"])], max_chars=5), "shape")


def test_empty_list_rejected_by_validate():
    assert _has(_v([]), "shape")


def test_write_returns_none_without_a_model():
    def boom(prompt):
        raise AssertionError("must not be called")
    assert write("t", "NVDA", "Explain.", F, max_sentences=2, max_chars=220, complete=None) is None


class FakeCH:
    def __init__(self):
        self.calls = []

    def insert(self, table, rows, column_names=None):
        self.calls.append((table, rows, column_names))


def test_write_logs_rejection_and_returns_none():
    ch = FakeCH()
    raw = json.dumps({"sentences": [{"text": "NVDA fell 6.2%.", "cites": []}]})
    out = write("explain", "NVDA", "Explain.", F, max_sentences=2, max_chars=220,
                complete=lambda p: raw, ch=ch)
    assert out is None
    table, rows, _ = ch.calls[0]
    assert table == "news_rejections"
    assert rows[0][0] == "explain" and rows[0][1] == "NVDA" and rows[0][2]


def test_write_returns_sentences_on_success_and_fenced_json():
    raw = "```json\n" + json.dumps({"sentences": [{"text": "NVDA fell 6.2%.", "cites": ["m1"]}]}) + "\n```"
    seen = []
    out = write("t", "NVDA", "Explain.", F, max_sentences=2, max_chars=220,
                complete=lambda p: seen.append(p) or raw)
    assert out == [Sentence("NVDA fell 6.2%.", ["m1"])]
    assert "Use only these facts." in seen[0] and '"id": "m1"' in seen[0]


def test_write_empty_sentences_means_unsupported():
    ch = FakeCH()
    out = write("t", "NVDA", "Explain.", F, max_sentences=2, max_chars=220,
                complete=lambda p: '{"sentences":[]}', ch=ch)
    assert out == [] and ch.calls == []


def test_write_parse_failure_returns_none_and_logs():
    ch = FakeCH()
    out = write("t", "NVDA", "Explain.", F, max_sentences=2, max_chars=220,
                complete=lambda p: "not json", ch=ch)
    assert out is None and ch.calls
