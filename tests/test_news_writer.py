"""News writer: per-sentence validation and the model path."""
from __future__ import annotations

import json

import logging

import pytest

from src.news import writer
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


def test_coverage_only_causal_but_hedged_rejected():
    s = [Sentence("Reportedly, NVDA fell because of export rules.", ["c1"])]
    assert _has(_v(s), "hedge_coverage")


def test_coverage_only_uncausal_unhedged_rejected():
    s = [Sentence("Export rules drew wide attention.", ["c1"])]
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


@pytest.mark.parametrize("text,cites", [
    ("NVDA fell 21% after the 8-K.", ["e1"]),
    ("NVDA fell 20% on H20 rules.", ["e1"]),
    ("NVDA fell 500% after an 8-K.", ["e1", "m1"]),
    ("Revenue grew 27% in the quarter.", ["q1"]),
    ("NVDA fell 14%, reports said.", ["c1"]),
])
def test_number_bypasses_rejected(text, cites):
    assert _has(_v([Sentence(text, cites)]), "numbers")


def test_bare_number_backed_by_bare_token_passes():
    assert _v([Sentence("Filed on the 21 of the month.", ["e1"])]) == []


@pytest.mark.parametrize("text,cites", [
    ("NVDA fell 6.2% because of tighter export rules.", ["c1", "m1"]),
    ("NVDA fell 6.2%, sending peers lower on export fears.", ["c1", "m1"]),
    ("NVDA fell because Washington tightened chip export rules.", ["t1"]),
])
def test_causal_on_coverage_or_source_rejected(text, cites):
    assert _has(_v([Sentence(text, cites)]), "hedge_coverage")


def test_hedged_coverage_plus_market_passes():
    s = [Sentence("NVDA fell 6.2%, and reports said export rules were tightened.", ["c1", "m1"])]
    assert _v(s) == []


def test_filing_backed_causal_passes():
    s = [Sentence("NVDA fell 6.2% because an 8-K disclosed a licence requirement.", ["e1", "m1"])]
    assert _v(s) == []


def test_write_does_not_log_exception_text(caplog):
    def bad(prompt):
        raise RuntimeError("https://x/?key=SECRET")
    with caplog.at_level(logging.DEBUG):
        out = write("t", "NVDA", "i", F, max_sentences=2, max_chars=220, complete=bad, ch=FakeCH())
    assert out is None
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize("text", [
    "Revenue grew 56%, which caused the stock to jump.",
    "Revenue grew 56% due  to demand.",
    "Revenue grew 56%, pushing the stock up.",
])
def test_causal_inflections_and_spacing_on_earnings_context(text):
    assert _has(_v([Sentence(text, ["q1"])]), "no_cause_earnings")


def test_after_hours_is_not_causal():
    s = [Sentence("Revenue was reported up 56% in after-hours trading.", ["q1"])]
    assert _v(s) == []


def test_blank_sentence_rejected():
    assert _has(_v([Sentence("   ", ["m1"])]), "shape")


def test_default_resolves_via_gemini_completion(monkeypatch):
    seen = []
    monkeypatch.setattr(writer.analyst_llm, "gemini_completion", lambda m: seen.append(m))
    assert write("t", "NVDA", "i", F, max_sentences=2, max_chars=220, complete=writer.DEFAULT) is None
    assert seen == ["gemini-3.5-flash"]


@pytest.mark.parametrize("text", [
    "NVDA fell 6.2% because of export rules.",
    "Sent NVDA lower.",
])
def test_causal_needs_a_hard_fact(text):
    assert _has(_v([Sentence(text, ["m1"])]), "causal_support")


def test_market_only_non_causal_passes():
    m = Fact("m2", "NVDA -6.2%; peers -5.0%", figures={"ret": -6.2, "peer": -5.0}, kind="market")
    s = [Sentence("NVDA fell 6.2% as chip peers fell 5.0%.", ["m2"])]
    assert validate(s, [m], max_sentences=2, max_chars=220) == []


# --- prompt / fingerprint / check (on-request path) ---

_CF = [Fact("rev", "Revenue grew 12.0%", {"g": 12.0}, "earnings")]
_OK = '{"sentences":[{"text":"Revenue rose 12.0%.","cites":["rev"]}]}'


def _chk(raw, facts=None):
    return writer.check(raw, facts or _CF, max_sentences=3, max_chars=220)


def test_fingerprint_is_stable_and_order_insensitive_for_figures():
    a = [Fact("x", "t", {"a": 1.0, "b": 2.0}, "k")]
    b = [Fact("x", "t", {"b": 2.0, "a": 1.0}, "k")]
    c = [Fact("x", "t2", {"a": 1.0, "b": 2.0}, "k")]
    assert writer.fingerprint("ins", a) == writer.fingerprint("ins", b)
    assert writer.fingerprint("ins", a) != writer.fingerprint("ins", c)
    assert len(writer.fingerprint("ins", a)) == 64


def test_fingerprint_changes_with_instructions():
    assert writer.fingerprint("one", _CF) != writer.fingerprint("two", _CF)


def test_prompt_is_public_and_carries_instructions_and_facts():
    p = writer.prompt("Do it.", _CF)
    assert p.startswith("Do it.") and '"id": "rev"' in p


def test_check_valid_reply():
    assert _chk(_OK) == ([Sentence("Revenue rose 12.0%.", ["rev"])], [])


def test_check_fenced_reply_parses():
    assert _chk("```json\n" + _OK + "\n```") == ([Sentence("Revenue rose 12.0%.", ["rev"])], [])


def test_check_unparseable():
    assert _chk("Sorry, I can't") == (None, ["parse: unreadable model response"])


def test_check_invalid_number():
    s, reasons = _chk('{"sentences":[{"text":"Revenue rose 13.5%.","cites":["rev"]}]}')
    assert s is None and reasons and reasons[0].startswith("numbers")


def test_check_empty_sentences():
    assert _chk('{"sentences":[]}') == ([], [])
