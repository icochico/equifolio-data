"""Segment labels mapped onto the shared market list."""
from __future__ import annotations

import json
from types import SimpleNamespace

from src.transform.segment_markets import map_changed, map_company, propose

SPLIT = [("segment", "Datacenter", 120.0), ("segment", "Client and Gaming", 50.0),
         ("segment", "Embedded", 30.0), ("total", "Revenue", 200.0)]


class FakeCH:
    def __init__(self, rows=SPLIT, existing=()):
        self.rows, self.existing, self.inserted = rows, list(existing), []

    def query(self, sql, parameters=None):
        if "FROM segment_markets" in sql:
            return SimpleNamespace(result_rows=self.existing)
        if "DISTINCT cik" in sql:
            return SimpleNamespace(result_rows=[(2488,)] if self.rows else [])
        if "SELECT accession" in sql:
            return SimpleNamespace(result_rows=[("a-1", "2025-12-27")] if self.rows else [])
        if "FROM revenue_breakdown" in sql:
            return SimpleNamespace(result_rows=self.rows)
        if "company_narrative" in sql:
            return SimpleNamespace(result_rows=[("AMD", "Makes chips for data centers.")])
        raise AssertionError(sql)

    def insert(self, table, rows, column_names=None):
        assert table == "segment_markets"
        self.inserted += [dict(zip(column_names, r, strict=True)) for r in rows]


GOOD = {"Datacenter": "AI & data center", "Client and Gaming": "PC & gaming",
        "Embedded": "Embedded & auto"}


def llm_of(answer):
    return lambda prompt: json.dumps(answer)


def test_propose_parses_fenced_json_and_bad_text():
    assert propose("X", "d", ["a"], ["m"], lambda p: '```json\n{"a": "m"}\n```') == {"a": "m"}
    assert propose("X", "d", ["a"], ["m"], lambda p: "no idea") == {}


def test_a_valid_proposal_is_kept(tmp_path):
    from src.transform import market_map
    assert set(GOOD.values()) <= set(market_map.MARKETS), "fixture markets must be listed"
    ch = FakeCH()
    empty = tmp_path / "o.yaml"
    empty.write_text("{}")
    assert map_company(ch, 2488, llm_of(GOOD), empty) == "mapped"
    assert len(ch.inserted) == 3
    assert {r["source"] for r in ch.inserted} == {"llm"}
    assert {r["label"]: r["market"] for r in ch.inserted} == GOOD


def test_an_override_wins_over_the_llm(tmp_path):
    ov = tmp_path / "o.yaml"
    ov.write_text('2488:\n  "Embedded": "Industrial"\n')
    ch = FakeCH()
    assert map_company(ch, 2488, llm_of(GOOD), ov) == "mapped"
    row = next(r for r in ch.inserted if r["label"] == "Embedded")
    assert (row["market"], row["source"]) == ("Industrial", "override")


def test_a_proposal_that_fails_the_checks_is_not_written(tmp_path):
    ch = FakeCH()
    short = {k: v for k, v in GOOD.items() if k != "Embedded"}
    assert map_company(ch, 2488, llm_of(short), tmp_path / "none.yaml") == "failed"
    assert ch.inserted == []


def test_unknown_market_names_are_refused(tmp_path):
    ch = FakeCH()
    chips = llm_of({k: "Chips" for k in GOOD})
    assert map_company(ch, 2488, chips, tmp_path / "x.yaml") == "failed"
    assert ch.inserted == []


def test_no_split_is_no_segment_data(tmp_path):
    ch = FakeCH(rows=[])
    assert map_company(ch, 2488, llm_of(GOOD), tmp_path / "x.yaml") == "no_segment_data"


def test_map_changed_skips_companies_already_mapped():
    done = [(2488, label) for label in GOOD]
    ch = FakeCH(existing=done)
    assert map_changed(ch, llm_of(GOOD)) == 0
    assert ch.inserted == []


class ManyCH(FakeCH):
    """Several companies, each with the same split."""
    def __init__(self, ciks):
        super().__init__()
        self.ciks = ciks

    def query(self, sql, parameters=None):
        if "DISTINCT cik" in sql:
            return SimpleNamespace(result_rows=[(c,) for c in self.ciks])
        return super().query(sql, parameters)

    def insert(self, table, rows, column_names=None):
        self.inserted += [dict(zip(column_names, r, strict=True)) for r in rows]


def test_map_changed_continues_past_a_company_whose_llm_raises():
    ch = ManyCH([1, 2])
    calls = []

    def llm(prompt):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("rate limited")
        return json.dumps(GOOD)

    assert map_changed(ch, llm) == 1
    assert {r["cik"] for r in ch.inserted} == {2}


def test_map_changed_stops_after_consecutive_failures():
    ch = ManyCH(list(range(1, 11)))
    calls = []

    def llm(prompt):
        calls.append(1)
        raise RuntimeError("down")

    assert map_changed(ch, llm, max_consecutive_failures=3) == 0
    assert len(calls) == 3


def test_the_default_stop_is_twenty_failures():
    import inspect

    from src.transform.segment_markets import map_changed as mc
    assert inspect.signature(mc).parameters["max_consecutive_failures"].default == 20


def test_the_split_is_read_from_revenue_breakdown_final():
    """revenue_breakdown is a ReplacingMergeTree: without FINAL a refiled row
    and the row it replaces would both count."""
    from src.transform.segment_markets import latest_split

    class Recording(FakeCH):
        def __init__(self):
            super().__init__()
            self.sql = []

        def query(self, sql, parameters=None):
            self.sql.append(sql)
            return super().query(sql, parameters)

    ch = Recording()
    assert latest_split(ch, 2488) is not None
    reads = [s for s in ch.sql if "revenue_breakdown" in s]
    assert len(reads) == 2
    assert all("FROM revenue_breakdown FINAL" in s for s in reads)
