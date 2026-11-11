"""Generate src/transform/gaap_map.yaml from the registry's facts.yaml.

facts.yaml is the single source of truth for standardized-field -> us-gaap tag
mappings; this materialises the transform-layer map the normalization step reads.
Keeping it generated (not hand-maintained) means the registry and the transform
never drift.

Run:  python src/transform/build_gaap_map.py
"""
from __future__ import annotations

import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FACTS = os.path.join(ROOT, "metrics", "registry", "facts.yaml")
OUT = os.path.join(ROOT, "src", "transform", "gaap_map.yaml")


def build() -> list[dict]:
    facts = yaml.safe_load(open(FACTS))
    out = []
    for f in facts:
        out.append(
            {
                "field": f["id"],
                "statement": f.get("statement", "income"),
                "unit": f.get("unit", "currency"),
                "sign": f.get("sign", "as_reported"),
                # taxonomy: dei tags live under facts.dei, everything else us-gaap.
                "taxonomy": "dei" if f.get("statement") == "dei" else "us-gaap",
                "tags": f["xbrl"],  # ordered; first present wins, unless select: max
                # optional component-sum fallback (e.g. MSFT splits D&A)
                **({"components": f["components"]} if f.get("components") else {}),
                **({"components_verify": True} if f.get("components_verify") else {}),
                **({"components_mode": f["components_mode"]} if f.get("components_mode") else {}),
                **({"components_subsumed": f["components_subsumed"]} if f.get("components_subsumed") else {}),
                **({"components_successors": f["components_successors"]} if f.get("components_successors") else {}),
                # `select: max` ranks candidate tags by value rather than by
                # position — see the dedupe in normalize.py.
                **({"select": f["select"]} if f.get("select") else {}),
                # Tags read only for periods the `tags` leave uncovered.
                **({"fallback_tags": f["fallback"]} if f.get("fallback") else {}),
                # Tags that win outright when filed, ahead of `select`.
                **({"prefer": f["prefer"]} if f.get("prefer") else {}),
                # The fallback tags are a different concept: see
                # `_prefer_primary_concept` in normalize.py.
                **({"primary_concept": list(f["primary_concept"])} if f.get("primary_concept") else {}),
                # A net figure read only as a floor under a footnote tag
                # (`_net_interest_over_the_debt_note` in normalize.py).
                **({"net_floor": f["net_floor"]} if f.get("net_floor") else {}),
                # The tag that wins a near-tie under `select: max`.
                **({"near_max": f["near_max"]} if f.get("near_max") else {}),
                # IFRS equivalents, read from the `ifrs-full` taxonomy for
                # foreign private issuers filing 20-F/40-F.
                **({"ifrs_tags": f["ifrs"]} if f.get("ifrs") else {}),
            }
        )
    return out


def main() -> None:
    mapping = build()
    header = (
        "# GENERATED from metrics/registry/facts.yaml by build_gaap_map.py — do not edit.\n"
        "# field <- first present tag in `tags` (order matters). `sign: abs` = take abs.\n"
    )
    with open(OUT, "w") as fh:
        fh.write(header)
        yaml.safe_dump(mapping, fh, sort_keys=False, default_flow_style=False)
    print(f"wrote {OUT}: {len(mapping)} fields")


if __name__ == "__main__":
    main()
