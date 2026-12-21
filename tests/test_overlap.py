from src.transform.overlap import holders_overlap, mix_overlap, same_company, shares

NVDA = {"AI & data center": .897, "PC & gaming": .089, "Embedded & auto": .014}
AMD = {"AI & data center": .480, "PC & gaming": .420, "Embedded & auto": .100}
AVGO = {"Unsplit": .703, "Infrastructure software": .297}


def test_nvda_amd_markets():
    v, upper = mix_overlap(NVDA, AMD)
    assert abs(v - .583) < .001 and not upper


def test_unsplit_makes_an_upper_bound():
    v, upper = mix_overlap(NVDA, AVGO)
    assert abs(v - .703) < .001 and upper


def test_holders():
    h = holders_overlap(6026, 4113, 3984)
    assert abs(h["jaccard"] - 3984 / 6155) < 1e-9 and abs(h["b_in_a"] - 3984 / 4113) < 1e-9
    assert abs(h["a_in_b"] - 3984 / 6026) < 1e-9


def test_empty_mix_is_none():
    assert mix_overlap({}, AMD) == (None, False)
    assert mix_overlap(AMD, {}) == (None, False)


def test_shares_and_same_company():
    s = shares([("a", 1.0), ("b", 3.0)])
    assert s == {"a": .25, "b": .75}
    assert shares([]) == {}
    assert same_company("0001", "0001") and not same_company("0001", "0002")


def test_both_unsplit_never_exceeds_one():
    v, upper = mix_overlap({"Unsplit": .6, "X": .4}, {"Unsplit": .7, "Y": .3})
    assert upper and v <= 1.0


def test_zero_holders_is_none_not_zero():
    h = holders_overlap(0, 100, 0)
    assert h["a_in_b"] is None and h["b_in_a"] == 0.0 and h["jaccard"] == 0.0
    h = holders_overlap(100, 0, 0)
    assert h["b_in_a"] is None and h["a_in_b"] == 0.0
    h = holders_overlap(0, 0, 0)
    assert h == {"jaccard": None, "a_in_b": None, "b_in_a": None}
