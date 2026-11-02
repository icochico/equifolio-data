"""Proof-of-concept: compile pure-arithmetic registry metrics into ClickHouse SQL.

A metric is auto-compilable when its formula is plain arithmetic over fact ids and
other auto-compilable metrics (operators + - * / ( ), plus `??` -> coalesce, and
the row-wise SQL functions in ALLOWED_FUNCS, `nan` included). Such
a metric is fully INLINED down to fact columns and emitted as a SELECT expression.

Metrics that need windows/aggregations (avg/sum/stddev/count/CAGR), time lags
(`revenue[t-1y]`), market price, gold-dataset aggregation (13F/Form 4), or are
opinionated cross-sectional scores are NOT auto-compiled — they get a hand-written
executor. This tool reports the split so you can see exactly what's mechanical.

Assumed input relation (built by the normalization layer):
    facts_wide(symbol, period_end, period_type, filed, <one column per fact id>)

Run:  python metrics/engine/compile_sql.py
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import registry as R  # noqa: E402
from executors import EXECUTORS  # noqa: E402

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Row-wise SQL functions (and the `nan` literal) a formula may use and stay
#: compilable: none aggregates, windows or lags.
ALLOWED_FUNCS = {"coalesce", "greatest", "if", "and", "or", "isNull", "isNotNull", "nan"}


def _normalize(formula: str) -> str:
    # `a ?? b` -> coalesce(a, b) (single top-level use in the registry).
    if " ?? " in formula:
        left, right = formula.split(" ?? ", 1)
        formula = f"coalesce({left.strip()}, {right.strip()})"
    return formula


def is_compilable(mid: str, reg: R.Registry, cache: dict[str, bool]) -> bool:
    if mid in cache:
        return cache[mid]
    m = reg.metrics[mid]
    cache[mid] = False  # guard against cycles
    if m.needs_price or m.has_price_input() or m.source_inputs():
        return False
    if not m.formula.strip() or m.category == "scores":
        return False  # scores (no arithmetic formula) go to the scoring engine
    f = _normalize(m.formula)
    if "[" in f:  # time-lagged reference
        return False
    ok = True
    for tok in set(IDENT.findall(f)):
        if tok in ALLOWED_FUNCS or tok in reg.facts:
            continue
        if tok in reg.metrics:
            if not is_compilable(tok, reg, cache):
                ok = False
                break
            continue
        ok = False  # unknown identifier => an aggregate/window func or bad ref
        break
    cache[mid] = ok
    return ok


def inline(mid: str, reg: R.Registry) -> str:
    """Return a SQL expression for `mid` fully inlined to fact columns (f.<id>)."""
    m = reg.metrics[mid]
    f = _normalize(m.formula)

    def sub(match: re.Match) -> str:
        tok = match.group(0)
        if tok in ALLOWED_FUNCS:
            return tok
        if tok in reg.facts:
            return f"f.{tok}"
        if tok in reg.metrics:
            return f"({inline(tok, reg)})"
        return tok

    return IDENT.sub(sub, f)


def skip_reason(mid: str, reg: R.Registry) -> str:
    m = reg.metrics[mid]
    if m.needs_price or m.has_price_input():
        return "needs market price (Tier 2)"
    if m.source_inputs():
        return f"gold-dataset aggregation ({', '.join(m.source_inputs())})"
    if m.category == "scores":
        return "opinionated cross-sectional score"
    f = _normalize(m.formula)
    if "[" in f:
        return "time-lag / window reference"
    funcs = {t for t in IDENT.findall(f)
             if t not in ALLOWED_FUNCS and t not in reg.facts and t not in reg.metrics}
    if funcs:
        return f"aggregate/window function ({', '.join(sorted(funcs))})"
    return "depends on a non-compilable metric"


def main() -> None:
    reg = R.load()
    problems = R.validate(reg)
    if problems:
        print("REGISTRY INVALID:", *problems, sep="\n  ")
        sys.exit(1)

    cache: dict[str, bool] = {}
    order = R.topo_order(reg)
    compilable = [m for m in order if is_compilable(m, reg, cache)]
    skipped = [m for m in order if m not in set(compilable)]

    print(f"# {len(compilable)}/{len(order)} metrics auto-compile to pure-fact SQL\n")
    print("SELECT\n    f.symbol,\n    f.period_end,\n    f.period_type,")
    lines = [f"    round({inline(m, reg)}, 4) AS {m}" for m in compilable]
    print(",\n".join(lines))
    print("FROM facts_wide AS f;")

    have_exec = [m for m in skipped if m in EXECUTORS]
    scored = [m for m in skipped if m not in EXECUTORS and reg.metrics[m].category == "scores"]
    todo = [m for m in skipped if m not in EXECUTORS and m not in scored]
    print(f"\n# --- {len(have_exec)} executor-backed (executors.py): {', '.join(have_exec)}")
    print(f"# --- {len(scored)} scoring-engine (scores.py): {', '.join(scored)}")
    print(f"# --- {len(todo)} metrics still need an executor ---")
    by_reason: dict[str, list[str]] = {}
    for m in todo:
        by_reason.setdefault(skip_reason(m, reg), []).append(m)
    for reason in sorted(by_reason):
        ms = by_reason[reason]
        print(f"#  [{len(ms):2}] {reason}: {', '.join(ms)}")


if __name__ == "__main__":
    main()
