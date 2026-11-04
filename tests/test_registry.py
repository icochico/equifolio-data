"""The metric registry loads, validates clean, and topo-sorts consistently."""
from __future__ import annotations

import registry as R


def test_registry_loads_and_validates() -> None:
    reg = R.load()
    assert R.validate(reg) == []
    assert len(reg.facts) >= 30
    assert len(reg.metrics) >= 80
    # tier sanity
    assert any(m.tier == 2 for m in reg.metrics.values())


def test_topo_order_puts_deps_first() -> None:
    reg = R.load()
    order = R.topo_order(reg)
    assert set(order) == set(reg.metrics)
    pos = {m: i for i, m in enumerate(order)}
    for mid, m in reg.metrics.items():
        for dep in m.metric_deps():
            assert pos[dep] < pos[mid], f"{dep} must come before {mid}"


def test_every_metric_input_resolves() -> None:
    reg = R.load()
    for mid, m in reg.metrics.items():
        for inp in m.inputs:
            if "fact" in inp:
                assert inp["fact"] in reg.facts, f"{mid}: bad fact {inp['fact']}"
            if "metric" in inp:
                assert inp["metric"] in reg.metrics, f"{mid}: bad metric {inp['metric']}"


def test_the_institutional_flow_is_a_share_count() -> None:
    # Tagged currency, it reached the AI review as "$35.7M" for Nebius's
    # 35.7 million shares bought, and the review flagged its own reading.
    reg = R.load()
    assert reg.metrics["institutional_net_flow"].raw["unit"] == "shares"
