import pytest

from src.transform.market_map import (
    MARKET_GLOSS,
    MARKETS,
    REGION_GROUPS,
    REGION_SPANS,
    mapping_checks,
    region_group,
)


@pytest.mark.parametrize("label,group", [
    ("UNITED STATES", "United States"),
    ("China Including Hong Kong [Member]", "China and Hong Kong"),
    ("TAIWAN", "Taiwan"), ("Domestic", "United States"), ("Canada", "Other"),
    ("United States and Canada", "Americas"),
    ("Asia Pacific [Member]", "Asia Pacific"), ("Americas", "Americas"),
    ("Outside the United States", "Outside the United States"),
    ("International", "Outside the United States"),
    ("Europe, Middle East and Africa", "Europe, Middle East & Africa"),
    ("Other Countries [Member]", "Rest of world"), ("Narnia", "Rest of world"),
])
def test_region_groups(label, group):
    assert region_group(label) == group


def test_a_mapping_needs_a_listed_market_for_every_line():
    good = {"A": "AI & data center", "B": "PC & gaming"}
    assert mapping_checks(["A", "B"], good)
    assert not mapping_checks(["A", "B"], {"A": "AI & data center"})
    assert not mapping_checks(["A", "B"], {**good, "B": "Not a market"})
    assert not mapping_checks([], {})


def test_config_is_consistent():
    assert {"Unsplit", "Other"} <= set(MARKETS) and all(MARKET_GLOSS.values())
    assert len(REGION_GROUPS) == 8
    for name, spans in REGION_SPANS.items():
        assert name not in REGION_GROUPS and spans <= set(REGION_GROUPS), name
