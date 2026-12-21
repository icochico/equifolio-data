from src.transform.market_map import (
    MARKETS,
    REGION_GROUPS,
    choose_split,
    load_markets,
    mapping_checks,
    region_group,
)


def _r(kind, label, value):
    return {"kind": kind, "label": label, "value": value}


def test_product_split_is_used_when_it_adds_up():
    rows = [_r("product", "Data Center", 193.74), _r("product", "Gaming", 16.04),
            _r("product", "Professional Visualization", 3.19), _r("product", "Automotive", 2.35),
            _r("product", "OEM and Other", 0.62), _r("segment", "Compute And Networking", 193.48),
            _r("segment", "Graphics", 22.46), _r("total", "", 215.94)]
    kind, used = choose_split(rows)
    assert kind == "product" and len(used) == 5


def test_segment_split_when_products_do_not_add_up():
    rows = [_r("product", "Client", 10.64), _r("product", "Gaming", 3.91),
            _r("segment", "Datacenter", 16.64), _r("segment", "Client and Gaming", 14.55),
            _r("segment", "Embedded", 3.45), _r("total", "", 34.64)]
    assert choose_split(rows)[0] == "segment"


def test_no_split_is_none():
    assert choose_split([_r("total", "", 10.0)]) is None


def test_region_groups():
    assert region_group("UNITED STATES") == "United States"
    assert region_group("China Including Hong Kong [Member]") == "China and Hong Kong"
    assert region_group("TAIWAN") == "Taiwan"
    assert region_group("Asia Pacific [Member]") is None
    assert region_group("Other Countries [Member]") == "Other"
    assert region_group("Narnia") == "Other"


def test_rest_of_world_labels_are_broad_not_other():
    """"International" or "foreign" is everything outside the home country,
    which may include any group: a broad region (an upper bound), not Other."""
    for label in ("International", "Foreign", "Other Foreign Countries [Member]",
                  "Other International"):
        assert region_group(label) is None, label
    assert region_group("Domestic") == "United States"


def test_mapping_must_cover_the_total_within_two_percent():
    rows = [_r("segment", "A", 60.0), _r("segment", "B", 40.0)]
    assert mapping_checks(rows, {"A": "AI & data center", "B": "PC & gaming"}, 100.0)
    assert not mapping_checks(rows, {"A": "AI & data center"}, 100.0)
    assert not mapping_checks(rows, {"A": "AI & data center", "B": "Not a market"}, 100.0)


def test_config_lists():
    markets, regions = load_markets()
    assert markets == MARKETS and regions == REGION_GROUPS
    assert "Unsplit" in markets and len(regions) == 8
