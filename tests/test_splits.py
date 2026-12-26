"""Splits read from the filing that declared them, and confirmed by the counts."""
import pytest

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


def energous():
    """Energous' real tagging: a 1-for-20 effective 2023-08-15, declared as 20
    in some filings and 0.05 in others, and a 1-for-30 effective 2025-08-07;
    both also repeated against period ends (2024-12-31, 2025-12-31). It issued
    shares heavily around the second, so counts either side say little; the
    same quarter as first filed and as restated says exactly what happened."""
    ratio = [
        {"end": "2023-08-15", "val": 20, "filed": "2023-11-14"},
        {"end": "2023-08-15", "val": 0.05, "filed": "2025-02-27"},
        {"start": "2023-01-01", "end": "2023-09-30", "val": 20, "filed": "2023-11-14"},
        {"start": "2024-01-01", "end": "2024-12-31", "val": 0.05, "filed": "2025-02-27"},
        {"end": "2025-08-07", "val": 0.033, "filed": "2025-11-13"},
        {"start": "2025-01-01", "end": "2025-12-31", "val": 0.033, "filed": "2026-03-26"},
    ]

    def q(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "filed": filed}
    shares = [
        q("2023-04-01", "2023-06-30", 98_000_000, "2023-08-10"),   # as first filed
        q("2023-04-01", "2023-06-30", 4_900_000, "2024-08-12"),    # restated, 1-for-20
        q("2025-01-01", "2025-03-31", 28_400_000, "2025-05-13"),
        q("2025-04-01", "2025-06-30", 35_638_000, "2025-07-31"),
        q("2025-04-01", "2025-06-30", 1_187_945, "2026-08-13"),    # restated, 1-for-30
        q("2025-07-01", "2025-09-30", 1_610_246, "2025-11-13"),
        q("2026-01-01", "2026-03-31", 3_882_415, "2026-05-14"),    # issuance
        q("2026-04-01", "2026-06-30", 5_508_512, "2026-08-13"),
    ]
    return {"facts": {"us-gaap": {
        "StockholdersEquityNoteStockSplitConversionRatio1": {"units": {"pure": ratio}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": shares}}}}}


def test_a_split_is_dated_by_its_effective_date_not_a_period_end():
    dates = {d for d, _ in splits.declared_splits(energous())}
    assert dates == {"2023-08-15", "2025-08-07"}


def test_a_restated_quarter_confirms_a_split_through_heavy_issuance():
    """Energous' 1-for-30 was refused: its share count tripled through issuance
    around it, so the counts either side never matched 0.033, and every
    per-share figure before August 2025 stayed thirty times too large. Of a
    ratio declared both ways (20 and 0.05), the one the counts confirm is kept."""
    confirmed, rejected = splits.corroborated(energous())
    assert confirmed == [("2023-08-15", 0.05), ("2025-08-07", 0.033)]
    assert ("2023-08-15", 20.0) in rejected


def test_one_ratio_rounded_two_ways_is_one_split():
    """Aviat's 1-for-12 is tagged 0.0833 and 0.083333 on one date; read as two
    splits it would adjust history 144-fold."""
    cf = facts([{"end": "2016-06-14", "val": 0.0833, "filed": "2016-08-01"},
                {"end": "2016-06-14", "val": 0.083333, "filed": "2017-08-01"}], [])
    assert len(splits.declared_splits(cf)) == 1


def test_an_older_split_dated_only_by_a_period_end_is_kept():
    """Nike tagged its 2015 split against the day and its 2012 one only against a
    period end. Keeping instants alone lost 2012."""
    cf = facts([{"start": "2012-06-01", "end": "2012-11-30", "val": 2, "filed": "2013-01-04"},
                {"end": "2015-12-23", "val": 2, "filed": "2016-01-05"},
                {"start": "2015-06-01", "end": "2016-02-29", "val": 2, "filed": "2016-04-01"}], [])
    assert splits.declared_splits(cf) == [("2012-11-30", 2.0), ("2015-12-23", 2.0)]


def test_a_filing_that_has_not_restated_yet_does_not_outvote_one_that_has():
    """ICE's first 10-Q after its 2016 5-for-1 still carried 2015 on the old
    basis; the next 10-K restated it. The latest restatement speaks for the period."""
    def q(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "filed": filed}
    cf = {"facts": {"us-gaap": {
        "StockholdersEquityNoteStockSplitConversionRatio1": {"units": {"pure": [
            {"end": "2016-10-27", "val": 5, "filed": "2016-11-01"}]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            q("2015-07-01", "2015-09-30", 111e6, "2015-10-28"),
            q("2015-07-01", "2015-09-30", 111e6, "2016-11-01"),   # not restated yet
            q("2015-01-01", "2015-09-30", 112e6, "2015-10-28"),
            q("2015-01-01", "2015-09-30", 112e6, "2016-11-01"),
            q("2015-01-01", "2015-12-31", 112e6, "2016-02-04"),
            q("2015-01-01", "2015-12-31", 559e6, "2017-02-07"),   # restated
        ]}}}}}
    assert splits.corroborated(cf)[0] == [("2016-10-27", 5.0)]


def test_a_rerun_replaces_the_splits_it_no_longer_finds(monkeypatch):
    """corporate_actions is keyed (symbol, dt, kind), and load only inserts: a
    split re-dated from a period end to its effective day stayed at both dates
    and was applied twice. The run loads its own rows and deletes the older ones."""
    from src import runtime
    from src.load import clickhouse

    calls = []
    monkeypatch.setattr("src.ingest.splits.ingest_splits", lambda **k: 700)
    monkeypatch.setattr(clickhouse, "load", lambda ch, ds, dt, **k: calls.append(("load", ds)) or 700)
    monkeypatch.setattr(clickhouse, "replace_older",
                        lambda ch, table, started, n, symbols=None: calls.append(("replace", table, n)))

    class CH:
        def query(self, sql, **k):
            import types
            return types.SimpleNamespace(result_rows=[(726,)])

    assert runtime._ingest_splits("2026-10-28", ch=CH()) == 700
    assert calls == [("load", "corporate_actions"), ("replace", "corporate_actions", 700)]


def test_a_rerun_that_found_too_few_splits_deletes_nothing(monkeypatch):
    """A failed archive read must not wipe the table it would replace."""
    from src import runtime
    from src.load import clickhouse

    calls = []
    monkeypatch.setattr("src.ingest.splits.ingest_splits", lambda **k: 12)
    monkeypatch.setattr(clickhouse, "load", lambda ch, ds, dt, **k: 12)
    monkeypatch.setattr(clickhouse, "replace_older",
                        lambda *a, **k: calls.append("replace"))

    class CH:
        def query(self, sql, **k):
            import types
            return types.SimpleNamespace(result_rows=[(726,)])

    runtime._ingest_splits("2026-10-28", ch=CH())
    assert calls == []


def test_statements_put_every_share_count_on_todays_basis():
    # Basic shares are served beside diluted; a split after the filing scales both.
    from src.api.queries import statements

    sql, _ = statements("MRVL", "income", "quarterly")
    shares = "('shares_diluted', 'shares_basic', 'shares_convertible', 'shares_outstanding')"
    assert f"field IN {shares}, v * factor" in sql


def test_fundamentals_put_every_share_count_on_todays_basis():
    # The shares convertible notes add are netted against the diluted count,
    # so a split after the filing must scale both alike.
    from src.api.queries import fundamentals

    sql, _ = fundamentals(["AAL"], ["shares_convertible"])
    shares = "('shares_diluted', 'shares_basic', 'shares_convertible', 'shares_outstanding')"
    assert f"if(field IN {shares}" in sql


def test_statements_date_a_figure_by_the_filing_that_first_made_it_public():
    # Marvell's Q1 FY27 net income survives only in its Q2 10-Q's version
    # (filed 2026-08-28), which records that it was first filed 2026-05-29.
    chs = pytest.importorskip("chdb.session")
    from src.api.queries import statements

    sess = chs.Session()
    try:
        sess.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, "
                   "amount Float64) ENGINE=ReplacingMergeTree ORDER BY (symbol, dt, kind)")
        sess.query("CREATE TABLE financials_std (symbol String, statement String, period_end Date, "
                   "period_type String, field String, value Float64, filed Date, first_filed Date) "
                   "ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, field, filed)")
        sess.query("INSERT INTO financials_std VALUES ('MRVL','income','2026-05-02','quarterly',"
                   "'net_income',34.5e6,'2026-08-28','2026-05-29')")
        sql, params = statements("MRVL", "income", "quarterly")
        for k, v in params.items():
            if isinstance(v, list):
                sql = sql.replace(f"{{{k}:Array(String)}}", "[" + ",".join(f"'{x}'" for x in v) + "]")
            else:
                sql = sql.replace(f"{{{k}:String}}", f"'{v}'")
        out = str(sess.query(sql, "TabSeparated")).strip().split("\t")
        assert out[-1] == "2026-05-29"
    finally:
        sess.close()


def monster():
    """Monster's 2-for-1 of 2026: tagged against 8 July (the date approved), but
    its August 10-Q is still on the old basis, its own cover reading 979.5m
    shares on 31 July; only the November 10-Q counts 1,957.5m."""
    cf = facts(
        [{"end": "2026-07-08", "val": 2, "filed": "2026-11-06"}],
        [{"start": "2025-04-01", "end": "2025-06-30", "val": 983_000_000, "filed": "2025-08-08"},
         {"start": "2025-04-01", "end": "2025-06-30", "val": 983_000_000, "filed": "2026-08-07"},
         {"start": "2025-07-01", "end": "2025-09-30", "val": 984_966_000, "filed": "2025-11-07"},
         {"start": "2025-07-01", "end": "2025-09-30", "val": 1_969_933_000, "filed": "2026-11-06"}],
    )
    cf["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-04-30", "val": 978_008_110, "filed": "2026-05-08", "accn": "q1"},
        {"end": "2026-07-31", "val": 979_525_882, "filed": "2026-08-07", "accn": "q2"},
        {"end": "2026-10-30", "val": 1_957_511_922, "filed": "2026-11-06", "accn": "q3"},
    ]}}}
    return cf


def test_a_split_starts_after_a_filing_whose_own_cover_is_still_on_the_old_basis():
    # Dated 8 July, Monster's August 10-Q read as filed after the split and on
    # the old basis, so its counts were doubled (Q2 1,951m against a filed 976m).
    confirmed, _ = splits.corroborated(monster())
    assert confirmed == [("2026-08-08", 2.0)]


def test_a_cover_dated_before_the_split_does_not_move_it():
    # CrowdStrike filed the day after its split with a cover dated before it:
    # that count says nothing about whether the split had happened.
    cf = monster()
    cf["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"][1]["end"] = "2026-07-01"
    confirmed, _ = splits.corroborated(cf)
    assert confirmed == [("2026-07-08", 2.0)]


def test_a_cover_filed_after_the_split_is_not_the_old_basis():
    # Netflix's 10-Q of 17 July 2015 gave 426m shares at 30 June, after its
    # 7-for-1 of 14 July: dated before the split, but already restated.
    cf = facts([{"end": "2015-07-14", "val": 7, "filed": "2015-07-17"}],
               [{"end": "2015-03-31", "val": 60_600_000, "filed": "2015-04-17"},
                {"end": "2015-09-30", "val": 427_000_000, "filed": "2015-10-16"}])
    cf["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2015-03-31", "val": 60_620_721, "filed": "2015-04-17", "accn": "a"},
        {"end": "2015-06-30", "val": 426_004_831, "filed": "2015-07-17", "accn": "b"},
        {"end": "2015-09-30", "val": 427_388_288, "filed": "2015-10-16", "accn": "c"},
    ]}}}
    assert splits.corroborated(cf)[0] == [("2015-07-14", 7.0)]


def test_without_a_cover_on_the_new_basis_the_date_stands():
    # Monster with no November cover: nothing shows the split happened later.
    cf = monster()
    del cf["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"][2]
    assert splits.corroborated(cf)[0] == [("2026-07-08", 2.0)]


def test_a_reverse_split_keeps_its_tagged_date():
    assert splits.effective_date(monster(), "2026-07-08", 0.5) == "2026-07-08"


def test_a_split_dated_only_by_periods_starts_with_the_first_restated_filing():
    """Fibrobiologics' 1-for-20 of early 2026 is tagged against the quarter, the
    half and the nine months. Dated 30 September, its EPS filed in April and
    July, already on the new basis, was adjusted again: $-0.66 read $-13.20."""
    cf = facts([{"start": "2026-01-01", "end": e, "val": 0.05, "filed": f} for e, f in (
        ("2026-03-31", "2026-04-30"), ("2026-06-30", "2026-07-31"), ("2026-09-30", "2026-11-16"))],
        [{"end": "2025-03-31", "val": 36_000_000, "filed": "2025-05-12"},
         {"end": "2025-06-30", "val": 38_000_000, "filed": "2025-08-12"},
         {"end": "2025-03-31", "val": 1_800_000, "filed": "2026-04-30"},
         {"end": "2025-06-30", "val": 1_900_000, "filed": "2026-07-31"},
         {"end": "2025-09-30", "val": 40_000_000, "filed": "2025-11-12"},
         {"end": "2025-09-30", "val": 2_000_000, "filed": "2026-11-16"}])
    assert splits.corroborated(cf)[0] == [("2026-04-30", 0.05)]


def test_a_split_is_not_moved_onto_the_restatement_of_an_earlier_one():
    """Tonix made two 1-for-10s. The second is tagged 29 October to 1 November
    2019; its 10-K of March restated by ten for the first."""
    cf = facts([{"start": "2019-10-29", "end": "2019-11-01", "val": 0.1, "filed": "2020-03-24"}],
               [{"end": "2017-12-31", "val": 7_800, "filed": "2018-03-09"},
                {"end": "2017-12-31", "val": 780, "filed": "2019-03-18"},
                {"end": "2018-09-30", "val": 900, "filed": "2019-03-19"},
                {"end": "2018-09-30", "val": 90, "filed": "2019-11-08"}])
    assert splits.corroborated(cf)[0] == [("2019-11-01", 0.1)]


@pytest.mark.parametrize("second, ratio", [("2024-06-27", 0.029), ("2024-06-26", 0.026)])
def test_one_split_rounded_two_ways_is_confirmed_once(second, ratio):
    """Nuwellis' 1-for-35 is tagged 0.028 on 26 June 2024 and 0.029 on the 27th."""
    cf = facts([{"end": "2024-06-26", "val": 0.028, "filed": "2024-08-13"},
                {"end": second, "val": ratio, "filed": "2025-08-14"}],
               [{"end": "2023-06-30", "val": 1_000_000, "filed": "2023-08-10"},
                {"end": "2023-06-30", "val": 28_571, "filed": "2024-08-13"}])
    assert len(splits.corroborated(cf)[0]) == 1


def test_no_restated_filing_leaves_the_period_date():
    cf = facts([{"start": "2025-10-01", "end": "2025-12-31", "val": 5, "filed": "2026-01-29"}],
               [{"end": "2025-09-30", "val": 209_505_000, "filed": "2025-10-30"},
                {"end": "2026-03-31", "val": 1_039_884_000, "filed": "2026-04-23"}])
    assert splits.corroborated(cf)[0] == [("2025-12-31", 5.0)]


def test_counts_that_did_not_move_confirm_no_split():
    """BorgWarner tags its 2023 spin-off's price adjustment, 1.13, as a split
    ratio. Its share count never moved, and 1.0 is within a quarter of 1.13."""
    cf = facts([{"start": "2023-01-01", "end": "2023-12-31", "val": 1.13, "filed": "2024-02-08"}],
               [{"end": "2023-06-30", "val": 234_400_000, "filed": "2023-08-02"},
                {"end": "2024-06-30", "val": 227_200_000, "filed": "2024-07-31"}])
    assert splits.corroborated(cf) == ([], [("2023-12-31", 1.13)])


def test_one_split_repeated_in_later_periods_is_not_two():
    """Nektar's one 1-for-15 of June 2025 is tagged against December 2024,
    March 2025 and March 2026; its filing of August 2025 first restated."""
    cf = facts([{"start": "2024-01-01", "end": "2024-12-31", "val": 0.066667, "filed": "2025-08-08"},
                {"start": "2026-01-01", "end": "2026-03-31", "val": 0.07, "filed": "2026-05-08"}],
               [{"end": e, "val": v, "filed": f} for e, v, f in (
                   ("2024-06-30", 184_000_000, "2024-08-08"), ("2024-06-30", 12_300_000, "2025-08-08"),
                   ("2024-12-31", 185_000_000, "2025-03-14"), ("2024-12-31", 12_350_000, "2026-03-13"),
                   ("2025-03-31", 186_000_000, "2025-05-08"), ("2025-03-31", 12_400_000, "2026-05-08"))])
    assert [d for d, _ in splits.corroborated(cf)[0]] == ["2025-08-08"]


def test_two_splits_of_one_ratio_two_years_apart_stay_two():
    """Flowers Foods, 3-for-2 in June 2011 and again in June 2013."""
    cf = facts([{"start": "2011-01-02", "end": "2011-12-31", "val": 1.5, "filed": "2012-02-29"},
                {"start": "2012-12-30", "end": "2013-12-28", "val": 1.5, "filed": "2014-02-19"}],
               [{"end": e, "val": v, "filed": f} for e, v, f in (
                   ("2010-07-17", 92, "2010-08-19"), ("2010-07-17", 138, "2011-08-17"),
                   ("2010-10-09", 92, "2010-11-10"), ("2010-10-09", 138, "2011-11-10"),
                   ("2011-01-01", 92, "2011-02-23"), ("2011-01-01", 138, "2012-02-29"),
                   ("2012-07-14", 138, "2012-08-15"), ("2012-07-14", 207, "2013-08-13"),
                   ("2012-10-06", 138, "2012-11-08"), ("2012-10-06", 207, "2013-11-13"),
                   ("2012-12-29", 138, "2013-02-20"), ("2012-12-29", 207, "2014-02-19"))])
    assert [d for d, _ in splits.corroborated(cf)[0]] == ["2011-08-17", "2013-08-13"]


def _monthly(*ends):
    return [{"start": e[:8] + "01", "end": e, "val": 0.13, "filed": "2024-05-09"} for e in ends]


def test_one_split_tagged_against_two_months_is_one():
    """MetaVia's 1-for-8 of December 2023 is tagged against June 2023 too. Its
    2022 count, filed before both and after both, moved by eight, not 64."""
    cf = facts(_monthly("2023-06-30", "2023-12-31"),
               [{"end": "2022-12-31", "val": 2_573_624, "filed": "2023-03-30"},
                {"end": "2022-12-31", "val": 321_703, "filed": "2024-03-28"},
                {"end": "2023-03-31", "val": 40_472_026, "filed": "2023-05-12"},
                {"end": "2023-03-31", "val": 5_059_003, "filed": "2024-05-09"},
                {"end": "2023-09-30", "val": 40_517_356, "filed": "2023-11-13"},
                {"end": "2023-09-30", "val": 5_064_670, "filed": "2024-11-07"}])
    assert splits.corroborated(cf)[0] == [("2023-12-31", 0.13)]


def test_two_equal_splits_within_a_year_stay_two():
    """Copart, 2-for-1 in November 2022 and again in August 2023."""
    cf = facts([{"end": "2022-10-03", "val": 2, "filed": "2022-11-18"},
                {"end": "2023-08-04", "val": 2, "filed": "2023-11-21"}],
               [{"start": s, "end": e, "val": v, "filed": f} for s, e, v, f in (
                   ("2021-08-01", "2022-04-30", 241, "2022-05-25"), ("2021-08-01", "2022-04-30", 482, "2023-05-25"),
                   ("2022-02-01", "2022-04-30", 240, "2022-05-25"), ("2022-02-01", "2022-04-30", 481, "2023-05-25"),
                   ("2021-08-01", "2022-07-31", 241, "2022-09-27"), ("2021-08-01", "2022-07-31", 964, "2023-09-28"),
                   ("2022-08-01", "2022-10-31", 482, "2022-11-18"), ("2022-08-01", "2022-10-31", 964, "2023-11-21"),
                   ("2022-11-01", "2023-01-31", 482, "2023-02-24"), ("2022-11-01", "2023-01-31", 965, "2024-02-27"))])
    assert [d for d, _ in splits.corroborated(cf)[0]] == ["2022-10-03", "2023-08-04"]


def _counts(*filed, tag="WeightedAverageNumberOfDilutedSharesOutstanding"):
    """{tag: points} from (start, end, value, filed)."""
    return {tag: {"units": {"shares": [{"start": s, "end": e, "val": v, "filed": f}
                                       for s, e, v, f in filed]}}}


def _doc(ratios, *counts):
    cf = {"facts": {"us-gaap": {splits.SPLIT_TAGS[0]: {"units": {"pure": [
        {"end": e, "val": r, "filed": f} for e, r, f in ratios]}}}}}
    for c in counts:
        cf["facts"]["us-gaap"].update(c)
    return cf


def stonex(*tagged):
    """StoneX (SNEX): 3-for-2 on 20 March 2026 and again on 17 July, 119 days
    apart. The March quarter was refiled between them, June's after both."""
    return _doc(tagged or [("2026-03-20", 1.5, "2026-05-08"), ("2026-07-17", 1.5, "2026-08-07")],
                _counts(("2025-01-01", "2025-03-31", 50.0e6, "2025-05-08"),
                        ("2025-01-01", "2025-03-31", 75.0e6, "2026-05-08"),
                        ("2025-04-01", "2025-06-30", 51.0e6, "2025-08-07"),
                        ("2025-04-01", "2025-06-30", 114.75e6, "2026-08-07"),
                        ("2025-07-01", "2025-09-30", 52.0e6, "2025-11-25"),
                        ("2025-07-01", "2025-09-30", 117.0e6, "2026-11-24")),
                _counts(("2025-01-01", "2025-03-31", 48.0e6, "2025-05-08"),
                        ("2025-01-01", "2025-03-31", 72.0e6, "2026-05-08"),
                        ("2025-04-01", "2025-06-30", 49.0e6, "2025-08-07"),
                        ("2025-04-01", "2025-06-30", 110.25e6, "2026-08-07"),
                        tag="WeightedAverageNumberOfSharesOutstandingBasic"))


def test_two_equal_splits_months_apart_are_both_confirmed():
    confirmed, rejected = splits.corroborated(stonex())
    assert confirmed == [("2026-03-20", 1.5), ("2026-07-17", 1.5)] and rejected == []


def test_two_equal_splits_are_told_from_their_own_announcements():
    # Each tagged on the day it was announced too: four dates, two splits.
    cf = stonex(("2026-03-03", 1.5, "2026-05-08"), ("2026-03-20", 1.5, "2026-05-08"),
                ("2026-07-01", 1.5, "2026-08-07"), ("2026-07-17", 1.5, "2026-08-07"))
    assert splits.corroborated(cf)[0] == [("2026-03-20", 1.5), ("2026-07-17", 1.5)]


def test_one_split_tagged_twice_whose_counts_moved_once_stays_one():
    cf = _doc([("2026-03-20", 1.5, "2026-05-08"), ("2026-07-17", 1.5, "2026-08-07")],
              _counts(("2025-01-01", "2025-03-31", 50.0e6, "2025-05-08"),
                      ("2025-01-01", "2025-03-31", 75.0e6, "2026-05-08"),
                      ("2025-04-01", "2025-06-30", 51.0e6, "2025-08-07"),
                      ("2025-04-01", "2025-06-30", 76.5e6, "2026-08-07"),
                      ("2025-07-01", "2025-09-30", 52.0e6, "2025-11-25"),
                      ("2025-07-01", "2025-09-30", 78.0e6, "2026-11-24")))
    assert len(splits.corroborated(cf)[0]) == 1


def test_shares_issued_between_two_tags_of_one_split_are_not_a_second_one():
    # The counts either side moved by 2.25, but no period was restated by it.
    cf = _doc([("2026-03-20", 1.5, "2026-05-08"), ("2026-07-17", 1.5, "2026-08-07")],
              _counts(("2025-07-01", "2025-09-30", 50.0e6, "2025-11-25"),
                      ("2025-10-01", "2025-12-31", 50.0e6, "2026-02-06"),
                      ("2026-04-01", "2026-06-30", 112.5e6, "2026-08-07")))
    assert len(splits.corroborated(cf)[0]) < 2


def test_two_unequal_splits_no_filing_separates_are_judged_by_their_product():
    cf = _doc([("2026-02-20", 2, "2026-08-07"), ("2026-07-17", 3, "2026-08-07")],
              _counts(("2025-04-01", "2025-06-30", 50.0e6, "2025-08-07"),
                      ("2025-04-01", "2025-06-30", 300.0e6, "2026-08-07"),
                      ("2025-01-01", "2025-06-30", 49.0e6, "2025-08-07"),
                      ("2025-01-01", "2025-06-30", 294.0e6, "2026-08-07")))
    assert splits.corroborated(cf)[0] == [("2026-02-20", 2.0), ("2026-07-17", 3.0)]


def carvana(*more, moved=5.0):
    """Carvana (CVNA): a 5-for-1 of May 2026 tagged 0.2."""
    return _doc([("2026-05-08", 0.2, "2026-07-30"), *more],
                _counts(("2025-04-01", "2025-06-30", 141.0e6, "2025-07-31"),
                        ("2025-04-01", "2025-06-30", 141.0e6 * moved, "2026-07-30"),
                        ("2025-07-01", "2025-09-30", 144.0e6, "2025-10-30"),
                        ("2025-07-01", "2025-09-30", 144.0e6 * moved, "2026-10-29"),
                        ("2026-01-01", "2026-03-31", 146.0e6, "2026-04-30"),
                        ("2026-04-01", "2026-06-30", 735.0e6, "2026-07-30")))


def test_a_split_tagged_upside_down_is_read_the_right_way_up():
    assert splits.corroborated(carvana()) == ([("2026-05-08", 5.0)], [])


def test_a_rounded_upside_down_ratio_is_the_whole_number_it_stands_for():
    cf = carvana(moved=3.0)
    cf["facts"]["us-gaap"][splits.SPLIT_TAGS[0]]["units"]["pure"][0]["val"] = 0.33
    assert splits.corroborated(cf)[0] == [("2026-05-08", 3.0)]


def test_an_inverse_no_count_was_refiled_across_is_read_from_the_counts_either_side():
    # As Carvana stood until its next 10-K: a true 1-for-5 would have cut these.
    def cf(tagged, after):
        return _doc([("2026-05-08", tagged, "2026-07-30")],
                    _counts(("2025-10-01", "2025-12-31", 145.0e6, "2026-02-18"),
                            ("2026-01-01", "2026-03-31", 146.0e6, "2026-04-30"),
                            ("2026-04-01", "2026-06-30", after, "2026-07-30")))
    assert splits.corroborated(cf(0.2, 735.0e6)) == ([("2026-05-08", 5.0)], [])
    assert splits.corroborated(cf(0.2, 600.0e6)) == ([], [("2026-05-08", 0.2)])
    # Only a forward split is read so: a count cut to a fifth has other causes.
    assert splits.corroborated(cf(5, 29.0e6)) == ([], [("2026-05-08", 5.0)])


def test_an_inverse_is_refused_beside_another_split_or_a_move_that_is_not_its_own():
    assert splits.corroborated(carvana(("2026-01-15", 3, "2026-02-18")))[0] == []
    assert splits.corroborated(carvana(moved=4.4))[0] == []


def test_the_list_names_the_rule_behind_each_split():
    notes = []
    splits.corroborated(stonex(), notes)
    assert [(n["dt"], n["rule"]) for n in notes] == [("2026-03-20", "product"), ("2026-07-17", "product")]
    notes = []
    splits.corroborated(carvana(), notes)
    assert [(n["tagged"], n["rule"]) for n in notes] == [(0.2, "inverse")]
    notes = []
    splits.corroborated(servicenow(), notes)
    assert [n["rule"] for n in notes] == ["counts"]
