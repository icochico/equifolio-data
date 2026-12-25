"""Old bronze partitions are packed, losslessly, and nothing else is touched."""
import tarfile
from datetime import date

import zstandard

from src.load import bronze_archive as ba


def _partition(root, source, dataset, name, files):
    p = root / "bronze" / source / dataset / name
    p.mkdir(parents=True)
    for fname, text in files.items():
        (p / fname).write_text(text)
    return p


def test_an_old_partition_becomes_one_archive_holding_every_file(tmp_path):
    old = _partition(tmp_path, "edgar", "financials_std", "dt=2026-09-04",
                     {"CIK0000002488.json": '{"facts": ' + '"x" ' * 500 + "}",
                      "CIK0001002047.json": "{}"})
    new = _partition(tmp_path, "edgar", "financials_std", "dt=2026-09-29", {"CIK1.json": "{}"})
    cache = tmp_path / "bronze" / "release_text"
    cache.mkdir()
    (cache / "0000002488-17-000150.txt").write_text("release")

    done = ba.archive_bronze(tmp_path, older_than_days=14, today=date(2026, 9, 30))

    assert [a.path.name for a in done] == ["dt=2026-09-04.tar.zst"]
    assert not old.exists() and new.is_dir(), "only the old partition is packed"
    assert (cache / "0000002488-17-000150.txt").exists(), "a cache that is not a partition stays"
    with open(done[0].path, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh) as zr, \
            tarfile.open(fileobj=zr, mode="r|") as tar:
        names = {}
        for m in tar:
            names[m.name] = tar.extractfile(m).read().decode()
    assert names["dt=2026-09-04/CIK0001002047.json"] == "{}"
    assert names["dt=2026-09-04/CIK0000002488.json"].startswith('{"facts"')
    assert done[0].bytes_out < done[0].bytes_in


def test_a_partition_named_for_a_run_is_aged_by_when_it_was_written(tmp_path):
    p = _partition(tmp_path, "sec", "submissions", "dt=rebuild-20260930b", {"a.json": "{}"})
    from datetime import UTC, datetime
    assert ba.partition_date(p) == datetime.fromtimestamp(p.stat().st_mtime, UTC).date()
    assert ba.partition_date(tmp_path / "dt=2026-09-28-ipo") == date(2026, 9, 28)
    assert ba.candidates(tmp_path / "bronze", 14, today=ba.partition_date(p)) == []


def test_a_partition_packed_before_keeps_its_first_archive(tmp_path):
    for text in ("first", "second"):
        p = _partition(tmp_path, "edgar", "financials_std", "dt=2026-09-04", {f"{text}.json": text})
        ba.archive_partition(p)
    names = sorted(f.name for f in (tmp_path / "bronze" / "edgar" / "financials_std").iterdir())
    assert names == ["dt=2026-09-04.2.tar.zst", "dt=2026-09-04.tar.zst"]
