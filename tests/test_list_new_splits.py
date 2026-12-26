"""The dry run of the split rule: what it would add, drop and re-date."""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

from tests.test_splits import carvana, servicenow, stonex

SCRIPT = Path(__file__).parent.parent / "scripts" / "list_new_splits.py"


def test_the_list_names_every_split_a_run_would_change(tmp_path):
    archive = tmp_path / "companyfacts.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for cik, cf in ((1, stonex()), (2, carvana()), (3, servicenow()), (4, {"facts": {}})):
            z.writestr(f"CIK{cik:010d}.json", json.dumps(cf))
    (tmp_path / "tickers.tsv").write_text("SNEX\t1\nCVNA\t2\nNOW\t3\nOLD\t4\nGONE\t5\n")
    (tmp_path / "stored.tsv").write_text(
        "SNEX\t2026-03-20\t1.5\nNOW\t2025-12-18\t5\nOLD\t2024-01-02\t3\nLEFT\t2020-01-02\t2\n")
    run = subprocess.run([sys.executable, str(SCRIPT), "--zip", str(archive), "--jobs", "2",
                          "--tickers", str(tmp_path / "tickers.tsv"), "--stored", str(tmp_path / "stored.tsv")],
                         capture_output=True, text=True, check=True)
    heads = [line for line in run.stdout.splitlines() if line.startswith(("ADD", "DROP", "REDATE"))]
    assert heads == [
        "ADD CVNA 2026-05-08 5 [inverse] tagged 0.2 at 2026-05-08",
        "ADD SNEX 2026-07-17 1.5 [product] tagged 1.5 at 2026-07-17",
        "DROP OLD 2024-01-02 3 [not accepted] tagged nothing",
        "REDATE NOW 2025-12-05 (was 2025-12-18) 5 [counts] tagged 5 at 2025-12-05"]
    assert "141,000,000 (filed 2025-07-31) -> 705,000,000 (filed 2026-07-30), x5" in run.stdout
    assert "dropped by a run (1): LEFT" in run.stdout
    assert "5 filers, 3 tag a split ratio, 1 not in the archive" in run.stdout
