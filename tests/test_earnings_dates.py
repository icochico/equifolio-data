"""Earnings dates from SEC filings: pairing releases with periods, and projecting."""
from datetime import date, datetime

from src.api import queries
from src.ingest import earnings_dates as ed


def f(form, filed, report, accepted, acc, items=""):
    return {"form": form, "filed": filed, "report": report, "accepted": accepted, "accession": acc}


# Micron, fiscal 2025-26 (52/53-week year ending the Thursday nearest 31 August).
MU = [
    # Older fiscal years only as their 10-Ks: enough to show the year-end rule.
    f("10-K", "2020-10-30", "2020-09-03", "2020-10-30T18:00:00.000Z", "fy20"),
    f("10-K", "2021-10-29", "2021-09-02", "2021-10-29T18:00:00.000Z", "fy21"),
    f("10-K", "2022-10-14", "2022-09-01", "2022-10-14T18:00:00.000Z", "fy22"),
    f("10-K", "2023-10-06", "2023-08-31", "2023-10-06T18:00:00.000Z", "fy23"),
    f("8-K", "2024-09-25", "2024-09-25", "2024-09-25T20:01:00.000Z", "k24q4"),
    f("10-K", "2024-10-04", "2024-08-29", "2024-10-04T18:00:00.000Z", "fy24"),
    f("8-K", "2024-12-18", "2024-12-18", "2024-12-18T21:02:00.000Z", "k25q1"),
    f("10-Q", "2024-12-19", "2024-11-28", "2024-12-18T23:00:00.000Z", "q25q1"),
    f("8-K", "2025-03-20", "2025-03-20", "2025-03-20T20:02:00.000Z", "k25q2"),
    f("10-Q", "2025-03-21", "2025-02-27", "2025-03-20T23:00:00.000Z", "q25q2"),
    f("8-K", "2025-06-25", "2025-06-25", "2025-06-25T20:03:10.000Z", "k25q3"),
    f("10-Q", "2025-06-26", "2025-05-29", "2025-06-25T22:50:42.000Z", "q25q3"),
    f("8-K", "2025-09-23", "2025-09-23", "2025-09-23T20:02:28.000Z", "k25q4"),
    f("10-K", "2025-10-03", "2025-08-28", "2025-10-03T18:42:25.000Z", "fy25"),
    f("8-K", "2025-12-17", "2025-12-17", "2025-12-17T21:03:26.000Z", "k26q1"),
    f("10-Q", "2025-12-18", "2025-11-27", "2025-12-17T23:47:44.000Z", "q26q1"),
    f("8-K", "2026-03-18", "2026-03-18", "2026-03-18T20:02:14.000Z", "k26q2"),
    f("10-Q", "2026-03-19", "2026-02-26", "2026-03-18T23:00:06.000Z", "q26q2"),
    f("8-K", "2026-06-24", "2026-06-24", "2026-06-24T20:02:01.000Z", "k26q3"),
    f("10-Q", "2026-06-25", "2026-05-28", "2026-06-24T22:59:46.000Z", "q26q3"),
]
# Fiscal year ends straddling 31 August, as the older filings show them.
MU_FY_HISTORY = [date(2020, 9, 3), date(2021, 9, 2), date(2022, 9, 1), date(2023, 8, 31),
                 date(2024, 8, 29), date(2025, 8, 28)]


def test_acceptance_stamps_are_utc_and_sessions_are_eastern():
    # Microsoft's July release: 20:04 UTC is 16:04 in New York, after the close.
    t = ed.accepted_et("2026-07-29T20:04:53.000Z")
    assert t == datetime(2026, 7, 29, 16, 4, 53)
    assert ed.session(t) == "amc"
    # Uber, 10:56 UTC in August: 06:56 Eastern, before the open.
    assert ed.session(ed.accepted_et("2026-08-05T10:56:58.000Z")) == "bmo"
    # Winter time: 21:04 UTC in January is still 16:04 Eastern.
    assert ed.accepted_et("2026-01-28T21:04:38.000Z").hour == 16
    assert ed.session(datetime(2026, 1, 5, 12, 0)) == "dmh"


def test_only_periodic_reports_and_item_2_02_eight_ks_are_kept():
    cols = {"form": ["8-K", "8-K", "10-Q", "4", "10-Q/A"],
            "filingDate": ["2026-01-01"] * 5, "reportDate": [""] * 5,
            "acceptanceDateTime": [""] * 5, "accessionNumber": list("abcde"),
            "items": ["2.02,9.01", "5.02", "", "", ""]}
    assert [r["accession"] for r in ed.filings(cols)] == ["a", "c"]


def test_each_period_is_paired_with_the_release_before_its_report():
    rels = ed.releases(MU)
    assert [(r["period_end"], r["released_at"].date(), r["form"]) for r in rels][-2:] == [
        (date(2026, 2, 26), date(2026, 3, 18), "8-K"),
        (date(2026, 5, 28), date(2026, 6, 24), "8-K"),
    ]
    assert all(r["session"] == "amc" for r in rels if r["form"] == "8-K")
    fy25 = next(r for r in rels if r["period_end"] == date(2025, 8, 28))
    assert fy25["annual"] and fy25["released_at"].date() == date(2025, 9, 23)


def test_a_preliminary_announcement_is_not_taken_for_the_results():
    rows = [f("8-K", "2026-01-12", "", "2026-01-12T12:00:00.000Z", "prelim"),
            f("8-K", "2026-02-10", "", "2026-02-10T21:05:00.000Z", "results"),
            f("10-K", "2026-02-20", "2025-12-31", "2026-02-20T21:00:00.000Z", "10k")]
    (r,) = ed.releases(rows)
    assert r["accession"] == "results"


def test_a_company_without_a_release_reports_through_its_filing():
    rows = [f("10-Q", "2026-08-07", "2026-06-30", "2026-08-07T11:19:12.000Z", "q")]
    (r,) = ed.releases(rows)
    assert r["form"] == "10-Q" and r["session"] == "bmo"


def test_results_out_before_the_report_are_kept_with_an_inferred_period():
    rows = MU + [f("8-K", "2026-09-29", "", "2026-09-29T20:02:00.000Z", "k26q4")]
    last = ed.releases(rows)[-1]
    assert last["accession"] == "k26q4" and last["inferred_period"]
    assert last["period_end"] == date(2026, 9, 3)


def test_fifty_three_week_years_move_the_period_end_a_week():
    # The Thursday nearest 31 August 2026 is 3 September, not 27 August.
    assert ed.next_year_period(date(2025, 8, 28), MU_FY_HISTORY) == date(2026, 9, 3)
    # And in an ordinary year, 364 days on.
    assert ed.next_year_period(date(2024, 8, 29), MU_FY_HISTORY) == date(2025, 8, 28)
    # Calendar filers stay on the month end.
    assert ed.next_year_period(date(2025, 9, 30), [date(2025, 9, 30)]) == date(2026, 9, 30)
    assert ed.next_year_period(date(2024, 2, 29), [date(2024, 2, 29)]) == date(2025, 2, 28)


def test_a_company_that_left_a_52_53_week_year_stays_on_the_month_end():
    # TransMedics closed its 2019 quarters on Saturdays, then moved to calendar
    # quarters in 2020: the old Saturdays do not make 31 December 2025 a
    # 52/53-week year end.
    history = [date(2019, 12, 28)] + [date(y, 12, 31) for y in range(2020, 2026)]
    assert ed.next_year_period(date(2025, 12, 31), history) == date(2026, 12, 31)


def test_the_next_release_keeps_last_years_lag_weekday_and_session():
    rels = ed.releases(MU)
    nxt = ed.project(rels, date(2026, 9, 25))
    first = nxt[0]
    # FY26 ends 3 Sep; last year's release came 26 days after the period, on a
    # Tuesday, after the close.
    assert first["period_end"] == date(2026, 9, 3)
    assert first["expected"] == date(2026, 9, 29) and first["expected"].weekday() == 1
    assert first["session"] == "amc" and first["method"] == "same_quarter"
    assert first["basis_released"] == date(2025, 9, 23)


def test_a_dormant_filer_gets_no_projection():
    assert ed.project(ed.releases(MU), date(2028, 1, 1)) == []


def test_backtest_measures_against_what_was_known_a_year_before():
    errs = ed.backtest(ed.releases(MU))
    # The years released through an 8-K are projected within a week; the
    # older ones, known here only by their 10-K, are not comparable.
    assert errs[-4:] == [-1, 0, -1, 0]


def test_calendar_query_serves_projections_only_while_the_period_is_unreported():
    sql, params = queries.earnings_calendar("2026-09-25", "2026-11-24", ["mu"])
    assert params["syms"] == ["MU"]
    assert "'reported'" in sql and "'projected'" in sql
    assert "p.period_end > r.last_p + 20" in sql
    assert "max(computed_at)" in sql


def test_a_truncated_archive_is_not_taken_for_a_complete_one(tmp_path):
    import zipfile
    whole = tmp_path / "whole.zip"
    with zipfile.ZipFile(whole, "w") as zf:
        zf.writestr("CIK0000000001.json", "{}" * 5000)
    cut = tmp_path / "cut.zip"
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
    assert ed._complete_zip(whole)
    assert not ed._complete_zip(cut)
    assert not ed._complete_zip(tmp_path / "missing.zip")


def test_a_new_listing_is_projected_at_its_latest_lag():
    """Cerebras: 83 days after its first quarter (the IPO), 43 after its second."""
    from datetime import date, datetime

    from src.ingest.earnings_dates import project
    rels = [
        {"period_end": date(2026, 3, 31), "annual": False, "released_at": datetime(2026, 6, 23, 16, 43),
         "session": "amc", "accession": "a", "form": "8-K", "inferred_period": False},
        {"period_end": date(2026, 6, 30), "annual": False, "released_at": datetime(2026, 8, 12, 16, 9),
         "session": "amc", "accession": "b", "form": "8-K", "inferred_period": False},
    ]
    nxt = project(rels, today=date(2026, 10, 1))[0]
    assert nxt["period_end"] == date(2026, 9, 30) and nxt["method"] == "latest_lag"
    assert date(2026, 11, 8) <= nxt["expected"] <= date(2026, 11, 15)


# ZIM: a 20-F a year, its quarters on 6-K (`sixk_releases` says which).
ZIM = [
    f("20-F", "2025-03-20", "2024-12-31", "2025-03-20T10:00:00.000Z", "20f24"),
    f("6-K", "2024-11-20", "", "2024-11-20T12:05:00.000Z", "q324"),
    f("6-K", "2025-03-12", "", "2025-03-12T11:05:00.000Z", "fy24"),
    f("6-K", "2025-03-12", "", "2025-03-12T11:06:00.000Z", "notice"),
    f("6-K", "2025-05-19", "", "2025-05-19T11:07:00.000Z", "q125"),
    f("6-K", "2025-06-05", "", "2025-06-05T10:00:00.000Z", "q125-interim"),
    f("6-K", "2025-08-20", "", "2025-08-20T11:07:00.000Z", "q225"),
    f("6-K", "2025-11-20", "", "2025-11-20T12:17:00.000Z", "q325"),
    f("20-F", "2026-03-18", "2025-12-31", "2026-03-18T10:00:00.000Z", "20f25"),
    f("6-K", "2026-03-09", "", "2026-03-09T11:09:00.000Z", "fy25"),
    f("6-K", "2026-05-20", "", "2026-05-20T11:05:00.000Z", "q126"),
    f("6-K", "2026-08-19", "", "2026-08-19T11:17:00.000Z", "q226"),
]
ZIM_6K = {"q324": date(2024, 9, 30), "fy24": date(2024, 12, 31), "q125": date(2025, 3, 31),
          "q125-interim": date(2025, 3, 31), "q225": date(2025, 6, 30), "q325": date(2025, 9, 30),
          "fy25": date(2025, 12, 31), "q126": date(2026, 3, 31), "q226": date(2026, 6, 30)}


def test_six_k_filings_are_kept_for_the_classifier():
    cols = {"form": ["6-K", "6-K/A"], "filingDate": ["2026-01-01"] * 2, "reportDate": [""] * 2,
            "acceptanceDateTime": [""] * 2, "accessionNumber": ["a", "b"], "items": ["", ""]}
    assert [r["accession"] for r in ed.filings(cols)] == ["a"]


def test_a_foreign_filers_quarters_come_from_its_results_six_ks():
    rels = ed.releases(ZIM, ZIM_6K)
    got = [(r["period_end"], r["released_at"].date(), r["form"], r["annual"]) for r in rels]
    assert got == [
        (date(2024, 9, 30), date(2024, 11, 20), "6-K", False),
        # The year's results went out a week before the 20-F.
        (date(2024, 12, 31), date(2025, 3, 12), "6-K", True),
        # The announcement, not the interim report a fortnight later.
        (date(2025, 3, 31), date(2025, 5, 19), "6-K", False),
        (date(2025, 6, 30), date(2025, 8, 20), "6-K", False),
        (date(2025, 9, 30), date(2025, 11, 20), "6-K", False),
        (date(2025, 12, 31), date(2026, 3, 9), "6-K", True),
        (date(2026, 3, 31), date(2026, 5, 20), "6-K", False),
        (date(2026, 6, 30), date(2026, 8, 19), "6-K", False),
    ]
    # Before: the 20-Fs alone, and the next date a year away.
    assert [r["period_end"] for r in ed.releases(ZIM)] == [date(2024, 12, 31), date(2025, 12, 31)]


def test_a_foreign_filers_next_quarter_is_projected():
    nxt = ed.project(ed.releases(ZIM, ZIM_6K), date(2026, 11, 4))[0]
    assert nxt["period_end"] == date(2026, 9, 30)
    # The September quarter a year earlier came 51 days on, on a Thursday.
    assert nxt["expected"] == date(2026, 11, 19)
    assert not nxt["annual"]


def test_the_bulk_archive_yields_each_filers_name(tmp_path):
    """The weekly bulk run classified 6-Ks with no company names: the 6-K
    classifier was asked about each filing with the issuer's name blank."""
    import json
    import zipfile

    from src.ingest import earnings_dates as ed

    zp = tmp_path / "submissions.zip"
    recent = {"form": ["6-K"], "filingDate": ["2026-10-30"], "reportDate": [""],
              "acceptanceDateTime": [""], "items": [""], "accessionNumber": ["a-1"]}
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("CIK0000001000.json", json.dumps({"name": "Acme NV",
                                                      "filings": {"recent": recent}}))
        zf.writestr("CIK0000001000-submissions-001.json", json.dumps(recent))
    names: dict[int, str] = {}
    by_cik = ed.read_bulk(zp, {1000}, names=names)
    assert len(by_cik[1000]) == 2
    assert names == {1000: "Acme NV"}


def test_a_packed_archive_is_not_taken_for_a_folder(tmp_path):
    """ops:archive-bronze packs an old folder into a .tar.zst beside it, and
    ingest:earnings-bulk failed on one from 16 November to 21 December 2026."""
    from src.ingest.earnings_dates import prune_archives

    for d in ("dt=2026-12-13", "dt=2026-12-21"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "submissions.zip").write_bytes(b"z")
    (tmp_path / "dt=2026-12-10.tar.zst").write_bytes(b"z")
    prune_archives(tmp_path, "2026-12-21")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dt=2026-12-10.tar.zst", "dt=2026-12-21"]
