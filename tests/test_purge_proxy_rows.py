"""The proxy-row purge: which filing dates belong to a proxy alone."""
from __future__ import annotations

import importlib.util
import os

_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "purge_proxy_rows.py")
_spec = importlib.util.spec_from_file_location("purge_proxy_rows", _PATH)
purge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(purge)


def _pt(form: str, filed: str) -> dict:
    return {"end": "2026-03-31", "fp": "FY", "form": form, "filed": filed, "val": 1}


def test_only_a_day_with_nothing_but_a_proxy_is_purged():
    cf = {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [_pt("10-K", "2026-05-19"), _pt("DEF 14A", "2026-07-15"),
                                            _pt("DEFA14A", "2026-03-02")]}},
        # A 10-K/A filed the same day as a proxy keeps that day's rows.
        "Revenues": {"units": {"USD": [_pt("10-K/A", "2026-03-02")]}},
    }}}
    assert purge.proxy_only_dates(cf) == {"2026-07-15"}
