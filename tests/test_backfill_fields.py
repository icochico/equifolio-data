"""backfill_fields: newest bronze per CIK, only the named fields, per ticker."""
import json

from src.ingest import backfill_fields as bf


def _cf(cik, **tags):
    # Balance-sheet facts are instants: an end date, no start.
    return {"cik": cik, "facts": {"us-gaap": {
        tag: {"units": {"USD": [
            {"end": "2026-06-30", "fp": "Q2", "fy": 2026, "form": "10-Q",
             "filed": "2026-07-30", "val": val},
        ]}} for tag, val in tags.items()}}}


def _write(root, part, cik, cf):
    d = root / "bronze" / "edgar" / "financials_std" / f"dt={part}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"CIK{cik:010d}.json"
    p.write_text(json.dumps(cf))
    return p


def test_the_newest_partition_wins(tmp_path):
    _write(tmp_path, "2026-10-08", 7, _cf(7, OperatingLeaseLiability=1.0))
    newer = _write(tmp_path, "2026-10-11", 7, _cf(7, OperatingLeaseLiability=2.0))
    only = _write(tmp_path, "2026-10-08", 8, _cf(8, OperatingLeaseLiability=3.0))
    assert bf.newest_bronze(tmp_path) == {"0000000007": newer, "0000000008": only}


def test_only_the_named_fields_one_set_per_ticker(tmp_path):
    p = _write(tmp_path, "2026-10-08", 9, _cf(
        9, OperatingLeaseLiability=5e9, MinorityInterest=2e9, Goodwill=1e9))
    rows = bf.rows_for(p, {"operating_lease_liability", "minority_interest"}, ["AAA", "AAA-P"])
    got = {(r["symbol"], r["field"], r["value"]) for r in rows}
    assert got == {("AAA", "operating_lease_liability", 5e9), ("AAA", "minority_interest", 2e9),
                   ("AAA-P", "operating_lease_liability", 5e9), ("AAA-P", "minority_interest", 2e9)}
    assert all(r["cik"] == 9 and r["statement"] == "balance" for r in rows)
