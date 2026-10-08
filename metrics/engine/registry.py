"""Load the metric registry, build the dependency DAG, validate, topo-sort.

Pure stdlib + pyyaml. The registry is the source of truth; the compute engine
(this package) turns it into an execution plan. See metrics/registry/README.md.
"""
from __future__ import annotations

import glob
import os
from dataclasses import dataclass

import yaml

REGISTRY_DIR = os.path.join(os.path.dirname(__file__), "..", "registry")


@dataclass
class Fact:
    id: str
    raw: dict


@dataclass
class Metric:
    id: str
    raw: dict

    @property
    def formula(self) -> str:
        return self.raw.get("formula", "") or ""

    @property
    def inputs(self) -> list[dict]:
        return self.raw.get("inputs", []) or []

    @property
    def tier(self) -> int | None:
        return self.raw.get("tier")

    @property
    def category(self) -> str:
        return self.raw.get("category", "")

    @property
    def needs_price(self) -> bool:
        return bool(self.raw.get("needs_price"))

    @property
    def valid_range(self) -> tuple[float, float] | None:
        """Values a meaningful result can take. Outside it the ratio is an
        artefact of a near-zero base (a $5M-revenue biotech's -18,788% FCF
        margin) and is stored as not meaningful rather than ranked."""
        r = self.raw.get("valid_range")
        return (float(r[0]), float(r[1])) if r else None

    def metric_deps(self) -> list[str]:
        return [i["metric"] for i in self.inputs if "metric" in i]

    def fact_deps(self) -> list[str]:
        return [i["fact"] for i in self.inputs if "fact" in i]

    def has_price_input(self) -> bool:
        return any("price" in i for i in self.inputs)

    def source_inputs(self) -> list[str]:
        return [i["source"] for i in self.inputs if "source" in i]


@dataclass
class Registry:
    facts: dict[str, Fact]
    metrics: dict[str, Metric]


def load(registry_dir: str = REGISTRY_DIR) -> Registry:
    facts: dict[str, Fact] = {}
    metrics: dict[str, Metric] = {}
    for path in sorted(glob.glob(os.path.join(registry_dir, "*.yaml"))):
        data = yaml.safe_load(open(path)) or []
        is_facts = os.path.basename(path) == "facts.yaml"
        for d in data:
            if is_facts:
                facts[d["id"]] = Fact(d["id"], d)
            else:
                metrics[d["id"]] = Metric(d["id"], d)
    return Registry(facts, metrics)


def validate(reg: Registry) -> list[str]:
    """Return a list of problems; empty = clean."""
    problems: list[str] = []
    for mid, m in reg.metrics.items():
        for dep in m.fact_deps():
            if dep not in reg.facts:
                problems.append(f"{mid}: unknown fact '{dep}'")
        for dep in m.metric_deps():
            if dep not in reg.metrics:
                problems.append(f"{mid}: unknown metric '{dep}'")
    problems += [f"cycle: {' -> '.join(c)}" for c in _cycles(reg)]
    return problems


def _cycles(reg: Registry) -> list[list[str]]:
    WHITE, GREY, BLACK = 0, 1, 2
    color = {k: WHITE for k in reg.metrics}
    found: list[list[str]] = []

    def dfs(u: str, stack: list[str]) -> None:
        color[u] = GREY
        for v in reg.metrics[u].metric_deps():
            if v not in reg.metrics:
                continue
            if color[v] == GREY:
                found.append(stack + [u, v])
                return
            if color[v] == WHITE:
                dfs(v, stack + [u])
        color[u] = BLACK

    for k in reg.metrics:
        if color[k] == WHITE:
            dfs(k, [])
    return found


def topo_order(reg: Registry) -> list[str]:
    """Metric ids in dependency order (deps before dependents)."""
    order: list[str] = []
    seen: set[str] = set()

    def visit(mid: str, path: tuple[str, ...]) -> None:
        if mid in seen:
            return
        if mid in path:  # defensive; validate() already detects cycles
            return
        for dep in reg.metrics[mid].metric_deps():
            if dep in reg.metrics:
                visit(dep, path + (mid,))
        seen.add(mid)
        order.append(mid)

    for mid in reg.metrics:
        visit(mid, ())
    return order


if __name__ == "__main__":
    reg = load()
    problems = validate(reg)
    print(f"facts={len(reg.facts)}  metrics={len(reg.metrics)}")
    t1 = sum(1 for m in reg.metrics.values() if m.tier == 1)
    t2 = sum(1 for m in reg.metrics.values() if m.tier == 2)
    print(f"tier1={t1}  tier2={t2}")
    print("validation:", "clean" if not problems else problems)
    order = topo_order(reg)
    print(f"topo order OK ({len(order)} metrics); first 8: {order[:8]}")
