"""Splits read from the filing that declared them, and confirmed by the counts."""
from src.ingest import splits


def facts(ratio_points, share_points, tag="StockholdersEquityNoteStockSplitConversionRatio1"):
    return {"facts": {"us-gaap": {
        tag: {"units": {"pure": ratio_points}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": share_points}},
    }}}


def servicenow():
    """The real shape: 5-for-1 on 2025-12-05, counts 209m before and 1,034m after."""
    return facts(
        [{"end": "2025-12-05", "val": 5, "filed": "2026-01-29"},
         {"end": "2025-12-05", "val": 5, "filed": "2026-04-23"}],
        [{"end": "2025-09-30", "val": 209_505_000, "filed": "2025-10-30"},
         {"end": "2025-06-30", "val": 206_000_000, "filed": "2025-07-24"},
         {"end": "2026-03-31", "val": 1_039_884_000, "filed": "2026-04-23"},
         {"end": "2026-06-30", "val": 1_034_334_000, "filed": "2026-07-23"}],
    )


def test_a_declared_split_is_read_once_per_date():
    assert splits.declared_splits(servicenow()) == [("2025-12-05", 5.0)]


def test_the_filed_share_counts_confirm_the_ratio():
    confirmed, rejected = splits.corroborated(servicenow())
    assert confirmed == [("2025-12-05", 5.0)]
    assert rejected == []


def test_a_ratio_the_counts_contradict_is_skipped_not_guessed():
    """A 1-for-10 reverse split tagged as 10 would adjust history the wrong way
    by a hundredfold. The counts fell, so the tag is not confirmed."""
    cf = facts(
        [{"end": "2025-12-05", "val": 10, "filed": "2026-01-29"}],
        [{"end": "2025-09-30", "val": 100_000_000, "filed": "2025-10-30"},
         {"end": "2026-03-31", "val": 10_000_000, "filed": "2026-04-23"}],
    )
    confirmed, rejected = splits.corroborated(cf)
    assert confirmed == []
    assert rejected == [("2025-12-05", 10.0)]


def test_a_reverse_split_tagged_as_a_fraction_is_confirmed():
    cf = facts(
        [{"end": "2025-12-05", "val": 0.1, "filed": "2026-01-29"}],
        [{"end": "2025-09-30", "val": 100_000_000, "filed": "2025-10-30"},
         {"end": "2026-03-31", "val": 10_000_000, "filed": "2026-04-23"}],
    )
    assert splits.corroborated(cf)[0] == [("2025-12-05", 0.1)]


def test_no_counts_either_side_means_no_confirmation():
    cf = facts([{"end": "2025-12-05", "val": 5, "filed": "2026-01-29"}], [])
    assert splits.corroborated(cf) == ([], [("2025-12-05", 5.0)])


def test_a_ratio_of_one_is_not_a_split():
    cf = facts([{"end": "2025-12-05", "val": 1, "filed": "2026-01-29"}], [])
    assert splits.declared_splits(cf) == []


def test_absurd_ratios_are_tagging_errors():
    cf = facts([{"end": "2025-12-05", "val": 5000, "filed": "2026-01-29"}], [])
    assert splits.declared_splits(cf) == []


def test_the_older_unsuffixed_tag_is_read_too():
    cf = facts(
        [{"end": "2013-01-01", "val": 2, "filed": "2013-03-08"}],
        [{"end": "2012-12-31", "val": 50_000_000, "filed": "2012-06-01"},
         {"end": "2013-06-30", "val": 100_000_000, "filed": "2013-07-01"}],
        tag="StockholdersEquityNoteStockSplitConversionRatio",
    )
    assert splits.corroborated(cf)[0] == [("2013-01-01", 2.0)]


def test_rows_carry_the_silver_columns():
    rows = splits.rows_for("NOW", servicenow(), "2026-09-21T00:00:00")
    assert rows == [{"symbol": "NOW", "dt": "2025-12-05", "kind": "split",
                     "amount": 5.0, "ingested_at": "2026-09-21T00:00:00"}]
    assert set(rows[0]) == set(splits.SILVER_COLUMNS)


def test_one_split_tagged_against_several_dates_is_one_event():
    """Nvidia's 2021 4-for-1 is declared against both 3 June and 19 July.
    Compounding them would adjust everything before by sixteen."""
    cf = facts(
        [{"end": "2021-06-03", "val": 4, "filed": "2021-05-27"},
         {"end": "2021-07-19", "val": 4, "filed": "2021-08-20"}],
        [{"end": "2021-03-31", "val": 620_000_000, "filed": "2021-05-01"},
         {"end": "2021-10-31", "val": 2_500_000_000, "filed": "2021-11-20"}],
    )
    assert splits.declared_splits(cf) == [("2021-07-19", 4.0)]


def test_two_real_splits_of_the_same_ratio_stay_separate():
    cf = facts(
        [{"end": "2021-07-19", "val": 4, "filed": "2021-08-20"},
         {"end": "2024-06-07", "val": 4, "filed": "2024-06-10"}],
        [{"end": "2021-03-31", "val": 100_000_000, "filed": "2021-05-01"},
         {"end": "2024-10-31", "val": 400_000_000, "filed": "2024-11-20"}],
    )
    assert [d for d, _ in splits.declared_splits(cf)] == ["2021-07-19", "2024-06-07"]


def test_a_second_split_is_judged_against_the_basis_just_before_it():
    """NVIDIA: 4-for-1 in 2021, 10-for-1 in 2024. Counts from before 2021 sit
    on a third basis and must not drag the 2024 comparison to 40x."""
    from src.ingest.splits import corroborated

    def c(filed, end, val):
        return {"filed": filed, "end": end, "val": val}
    shares = ([c(f"20{y}-03-01", f"20{y}-01-31", 610e6) for y in range(16, 21)]      # pre-2021
              + [c("2020-11-20", "2020-10-25", 620e6), c("2021-05-26", "2021-05-02", 626e6)]
              + [c("2021-08-18", "2021-08-01", 2_520e6)]
              + [c(f"20{y}-05-26", f"20{y}-04-30", 2_480e6) for y in range(22, 25)]  # 2021-24
              + [c("2023-11-21", "2023-10-29", 2_494e6)]
              + [c("2024-08-28", "2024-07-28", 24_578e6), c("2024-11-20", "2024-10-27", 24_774e6)])
    cf = {"facts": {"us-gaap": {
        "StockholdersEquityNoteStockSplitConversionRatio1": {"units": {"pure": [
            {"end": "2021-07-19", "val": 4, "filed": "2021-08-18"},
            {"end": "2024-06-30", "val": 10, "filed": "2024-08-28"}]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": shares}}}}}
    confirmed, rejected = corroborated(cf)
    assert confirmed == [("2021-07-19", 4.0), ("2024-06-30", 10.0)] and rejected == []
