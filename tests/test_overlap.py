import pytest

from src.transform.market_map import REGION_SPANS
from src.transform.overlap import holders_overlap, mix_overlap, same_company, shares

NVDA = {"AI & data center": .897, "PC & gaming": .089, "Embedded & auto chips": .014}
AMD = {"AI & data center": .480, "PC & gaming": .420, "Embedded & auto chips": .100}
AVGO = {"Unsplit": .703, "Cloud & infrastructure software": .297}


def test_two_split_companies_have_one_figure():
    m = mix_overlap(NVDA, AMD)
    assert m["value"] == m["low"] == pytest.approx(.583) and not m["upper_bound"]


def test_an_unsplit_line_makes_a_range():
    m = mix_overlap(NVDA, AVGO)
    assert m == {"low": 0, "value": pytest.approx(.703), "upper_bound": True}
    assert mix_overlap(AVGO, NVDA) == m


def test_a_trace_of_unsplit_revenue_is_not_a_range():
    m = mix_overlap({"A": .995, "Unsplit": .005}, {"A": .5, "B": .5})
    assert m == {"low": .5, "value": .5, "upper_bound": False}


def test_two_others_are_not_certainly_the_same_thing():
    m = mix_overlap({"A": .6, "Other": .4}, {"A": .6, "Other": .4})
    assert m == {"low": .6, "value": pytest.approx(1.0), "upper_bound": True}


def test_a_broad_region_overlaps_only_the_groups_it_spans():
    m = mix_overlap({"Asia Pacific": .5, "United States": .5},
                    {"Europe": .6, "United States": .4}, REGION_SPANS)
    assert m == {"low": .4, "value": .4, "upper_bound": False}
    m = mix_overlap({"Asia Pacific": .5, "United States": .5},
                    {"Taiwan": .3, "Japan": .3, "United States": .4}, REGION_SPANS)
    assert m == {"low": .4, "value": pytest.approx(.9), "upper_bound": True}


def test_revenue_abroad_is_never_a_sure_zero():
    """The most common foreign label of all; it was filed under Other, which
    showed a US/abroad filer as 0% alike with China, Taiwan and Europe."""
    m = mix_overlap({"United States": .6, "Outside the United States": .4},
                    {"United States": .4, "China and Hong Kong": .6}, REGION_SPANS)
    assert m == {"low": .4, "value": pytest.approx(.8), "upper_bound": True}


def test_a_broad_region_excludes_the_groups_its_company_names():
    m = mix_overlap({"China and Hong Kong": .2, "Asia Pacific": .8},
                    {"China and Hong Kong": 1.0}, REGION_SPANS)
    assert m == {"low": .2, "value": .2, "upper_bound": False}


def test_the_most_that_fits_is_found_whatever_the_order():
    # APAC could take Japan, but only it can take Korea's place beside Europe & co.
    a = {"United States": .2, "Outside the United States": .4, "Asia Pacific": .4}
    b = {"United States": .2, "Europe": .4, "Japan": .4}
    assert mix_overlap(a, b, REGION_SPANS)["value"] == pytest.approx(1.0)


def test_a_range_too_wide_to_say_anything_is_no_figure():
    assert mix_overlap({"Rest of world": .95, "Europe": .05}, {"Japan": 1.0}, REGION_SPANS) is None


def test_empty_or_wholly_unsplit_mix_is_none():
    assert mix_overlap({}, AMD) is None
    assert mix_overlap(AMD, {}) is None
    assert mix_overlap(AMD, {"Unsplit": 1.0}) is None


def test_both_unsplit_never_exceeds_one():
    m = mix_overlap({"Unsplit": .6, "X": .4}, {"Unsplit": .7, "X": .3})
    assert m["upper_bound"] and m["low"] == .3 and m["value"] <= 1.0


def test_holders():
    h = holders_overlap(6026, 4113, 3984)
    assert abs(h["jaccard"] - 3984 / 6155) < 1e-9 and abs(h["b_in_a"] - 3984 / 4113) < 1e-9
    assert abs(h["a_in_b"] - 3984 / 6026) < 1e-9


def test_shares_and_same_company():
    assert shares([("a", 1.0), ("b", 3.0)]) == {"a": .25, "b": .75}
    assert shares([]) == {}
    assert same_company("0001", "0001") and not same_company("0001", "0002")


def test_zero_holders_is_none_not_zero():
    h = holders_overlap(0, 100, 0)
    assert h["a_in_b"] is None and h["b_in_a"] == 0.0 and h["jaccard"] == 0.0
    assert holders_overlap(0, 0, 0) == {"jaccard": None, "a_in_b": None, "b_in_a": None}
