"""Revenue lines mapped onto the shared market list."""
from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.transform.segment_markets import (
    WHOLE,
    annual_split,
    map_company,
    map_new,
    propose,
    read_years,
)

END = date(2025, 12, 27)


def rows(cik, parts, *, currency="USD", total=None):
    """revenue_breakdown rows as `queries.overlap_annual_breakdown` selects
    them. `parts`: (kind, member, value[, scope])."""
    whole = total or sum(p[2] for p in parts if p[0] == parts[0][0])
    out = []
    for kind, member, value, *scope in [("total", "", whole), *parts]:
        out.append((cik, "a-1", "10-K", date(2026, 2, 4), member, kind,
                    f"x:{member.replace(' ', '')}Member" if member else "", "",
                    scope[0] if scope else "", value * 1e6, "Revenues", date(2024, 12, 29), END,
                    12, currency, 1e6))
    return out


SPLIT = [("segment", "Datacenter", 120.0), ("segment", "Client and Gaming", 50.0),
         ("segment", "Embedded", 30.0)]


def split_of(parts, **kw):
    return annual_split(read_years(rows(1, parts, **kw)).get(1))


def test_lines_repeated_under_another_scope_count_once():
    """Qualcomm, Walmart and J&J tag each segment twice; adding both up failed
    the check and left them unmapped."""
    s = split_of([("segment", "QCT", 60.0), ("segment", "QTL", 40.0),
                  ("segment", "QCT", 60.0, "OperatingSegmentsMember"),
                  ("segment", "QTL", 40.0, "OperatingSegmentsMember")], total=100.0)
    assert dict(s.lines) == {"QCT": 60e6, "QTL": 40e6} and s.total == 100e6


def test_products_are_used_over_segments_that_are_places():
    """Apple's segments are regions; its products say what it sells."""
    s = split_of([("segment", "Americas", 60.0), ("segment", "Europe", 40.0),
                  ("product", "iPhone", 55.0), ("product", "Mac", 45.0)], total=100.0)
    assert s.kind == "product" and dict(s.lines) == {"iPhone": 55e6, "Mac": 45e6}


def test_a_filing_without_a_split_is_one_line():
    s = split_of([("segment", "Advertising", 98.0)], total=100.0)
    assert (s.kind, s.lines) == ("whole", [(WHOLE, 100e6)])
    assert annual_split(None) is None


class FakeCH:
    def __init__(self, parts=SPLIT, existing=()):
        self.parts, self.existing, self.inserted = parts, list(existing), []

    def query(self, sql, parameters=None):
        if "FROM segment_markets" in sql:
            return SimpleNamespace(result_rows=self.existing)
        if "DISTINCT cik" in sql:
            return SimpleNamespace(result_rows=[(2488,)] if self.parts else [])
        if "FROM revenue_breakdown FINAL" in sql:
            return SimpleNamespace(result_rows=rows(parameters["ciks"][0], self.parts)
                                   if self.parts else [])
        if "company_narrative" in sql:
            return SimpleNamespace(result_rows=[("AMD", "Makes chips for data centers.")])
        raise AssertionError(sql)

    def insert(self, table, rows, column_names=None):
        assert table == "segment_markets"
        self.inserted += [dict(zip(column_names, r, strict=True)) for r in rows]


GOOD = {"Datacenter": "AI & data center", "Client and Gaming": "PC & gaming",
        "Embedded": "Embedded & auto chips"}


def llm_of(answer):
    return lambda prompt: json.dumps(answer)


def test_propose_parses_fenced_json_and_bad_text():
    assert propose("X", "d", [("a", 1.0)], lambda p: '```json\n{"a": "m"}\n```') == {"a": "m"}
    assert propose("X", "d", [("a", 1.0)], lambda p: "no idea") == {}


def test_the_prompt_gives_each_market_its_gloss_and_each_line_its_share():
    seen = []
    propose("AMD", "Chips.", [("Datacenter", 3.0), ("Gaming", 1.0)],
            lambda p: seen.append(p) or "{}")
    assert "- Datacenter (75%)" in seen[0] and "- Payments: card networks" in seen[0]


def test_the_llm_call_fits_the_installed_sdk(monkeypatch):
    """The first version sent `temperature`, which the SDK refuses: every
    mapping failed and no test noticed."""
    anthropic = pytest.importorskip("anthropic")
    import inspect

    from src import ai
    from src.transform import segment_markets

    sent = {}

    def create(**kw):
        sent.update(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")])

    monkeypatch.setattr(ai, "claude",
                        lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    segment_markets.anthropic_llm()("p")
    allowed = inspect.signature(anthropic.resources.messages.Messages.create).parameters
    assert set(sent) <= set(allowed)


def test_no_sampling_parameter_is_sent(monkeypatch):
    from src import ai
    from src.transform import segment_markets

    sent = {}

    def create(**kw):
        sent.update(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")])

    monkeypatch.setattr(ai, "claude",
                        lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    segment_markets.anthropic_llm()("p")
    assert not {"temperature", "top_p", "top_k"} & set(sent)


def test_a_valid_proposal_is_kept(tmp_path):
    ch = FakeCH()
    empty = tmp_path / "o.yaml"
    empty.write_text("{}")
    assert map_company(ch, 2488, llm_of(GOOD), empty) == "mapped"
    assert {r["source"] for r in ch.inserted} == {"llm"}
    assert {r["label"]: r["market"] for r in ch.inserted} == GOOD


def test_an_override_wins_over_the_llm(tmp_path):
    ov = tmp_path / "o.yaml"
    ov.write_text('2488:\n  "Embedded": "Industrial machinery"\n')
    ch = FakeCH()
    assert map_company(ch, 2488, llm_of(GOOD), ov) == "mapped"
    row = next(r for r in ch.inserted if r["label"] == "Embedded")
    assert (row["market"], row["source"]) == ("Industrial machinery", "override")


def test_the_shipped_overrides_name_listed_markets():
    from src.transform.market_map import MARKETS
    from src.transform.segment_markets import load_overrides
    got = load_overrides()
    assert got[1730168]["Semiconductor Solutions"] == "Unsplit"
    assert all(m in MARKETS for lines in got.values() for m in lines.values())


def test_a_bad_proposal_is_asked_again_once_then_not_written():
    ch, answers = FakeCH(), [{"Datacenter": "Chips"}, GOOD]
    assert map_company(ch, 2488, lambda p: json.dumps(answers.pop(0))) == "mapped"
    ch, calls = FakeCH(), []

    def bad(prompt):
        calls.append(1)
        return json.dumps({k: "Chips" for k in GOOD})

    assert map_company(ch, 2488, bad) == "failed"
    assert ch.inserted == [] and len(calls) == 2


def test_no_annual_figures_is_no_segment_data():
    assert map_company(FakeCH(parts=[]), 2488, llm_of(GOOD)) == "no_segment_data"


def test_a_company_already_mapped_is_not_put_to_the_model_again():
    ch = FakeCH(existing=[("segment", label) for label in GOOD])

    def never(prompt):
        raise AssertionError("asked again")

    assert map_new(ch, 2488, never) == 0
    assert ch.inserted == []


def test_a_new_line_has_the_company_mapped():
    ch = FakeCH(existing=[("segment", label) for label in list(GOOD)[1:]])
    assert map_new(ch, 2488, llm_of(GOOD)) == 1
    assert {r["label"] for r in ch.inserted} == set(GOOD)


def test_a_refused_proposal_is_reported():
    with pytest.raises(RuntimeError, match="failed the checks"):
        map_new(FakeCH(), 2488, llm_of(dict.fromkeys(GOOD, "Nowhere")))
