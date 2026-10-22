"""News item model: ids, credits."""
from __future__ import annotations

from datetime import datetime

from src.news import items


def _item(**kw) -> items.Item:
    base = dict(id="0" * 16, kind="filing", symbols=["AAPL"], occurred_at=datetime(2026, 10, 20, 12, 0),
                title="t", summary="s", source="sec", links=[], importance=3, author="sec", meta={})
    base.update(kw)
    return items.Item(**base)


def test_item_id_is_deterministic_and_source_scoped():
    assert items.item_id("sec", "0001-26-1") == items.item_id("sec", "0001-26-1")
    assert items.item_id("sec", "x") != items.item_id("bls", "x")
    assert len(items.item_id("sec", "x")) == 16


def test_credits_for_dedupes_and_orders_by_registry():
    its = [_item(source="gdelt"), _item(source="sec"), _item(source="gdelt")]
    assert items.credits_for(its) == [items.CREDITS["sec"], items.CREDITS["gdelt"]]


def test_bea_credit_carries_the_api_notice():
    assert "is not endorsed or certified by BEA" in items.CREDITS["bea"]


def test_credit_registry_and_kinds():
    assert list(items.CREDITS) == ["sec", "bls", "bea", "fed", "treasury", "gdelt"]
    assert items.CREDITS["sec"] == "Source: U.S. Securities and Exchange Commission (EDGAR)"
    assert items.KINDS == ("filing", "earnings", "macro", "geo", "coverage")


def test_credits_for_ignores_unknown_sources():
    assert items.credits_for([_item(source="template")]) == []
