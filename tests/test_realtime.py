"""Real-time EDGAR feed: Atom parsing, dedup watermark, routing, interval schedule."""
from __future__ import annotations

from datetime import datetime

from src.ingest import realtime
from src.scheduler import Schedule

# Trimmed real `action=getcurrent` Atom output (shape preserved).
FEED = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>Latest Filings</title>
<entry>
<title>10-Q - GATX CORP (0000040211) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/40211/x-index.htm"/>
<summary type="html">
 &lt;b&gt;Filed:&lt;/b&gt; 2026-07-31 &lt;b&gt;AccNo:&lt;/b&gt; 0000040211-26-000079 &lt;b&gt;Size:&lt;/b&gt; 9 MB
</summary>
<updated>2026-07-31T13:54:54-04:00</updated>
<id>urn:tag:sec.gov,2008:accession-number=0000040211-26-000079</id>
</entry>
<entry>
<title>4 - COOK TIMOTHY D (0001214156) (Reporting)</title>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-07-31 &lt;b&gt;AccNo:&lt;/b&gt; 0000320193-26-000100 </summary>
<updated>2026-07-31T13:40:00-04:00</updated>
<id>urn:tag:sec.gov,2008:accession-number=0000320193-26-000100</id>
</entry>
</feed>"""


def test_parse_current_feed_extracts_filing_metadata():
    rows = realtime.parse_current_feed(FEED)
    assert len(rows) == 2
    q = rows[0]
    assert q["form"] == "10-Q" and q["cik"] == "0000040211"
    assert q["company"] == "GATX CORP"
    assert q["accession"] == "0000040211-26-000079" and q["filed"] == "2026-07-31"
    assert q["updated"].startswith("2026-07-31T13:54")


def test_new_filings_skips_seen_and_dedups_batch():
    rows = realtime.parse_current_feed(FEED)
    seen = {"0000040211-26-000079"}                       # 10-Q already ingested
    fresh = realtime.new_filings(rows, seen)
    assert [f["form"] for f in fresh] == ["4"]
    # duplicate inside one batch is collapsed
    assert len(realtime.new_filings(rows + rows, set())) == 2


def test_route_splits_by_ingest_path():
    b = realtime.route([
        {"form": "10-Q"}, {"form": "10-K"}, {"form": "4"}, {"form": "4/A"},
        {"form": "13F-HR"}, {"form": "SC 13D/A"}, {"form": "8-K"},   # 8-K: no route yet
    ])
    assert len(b["fundamentals"]) == 2
    assert len(b["insider_transactions"]) == 2
    assert len(b["institutional_holdings"]) == 1
    assert len(b["activist_positions"]) == 1


def test_fetch_current_survives_feed_errors(monkeypatch):
    monkeypatch.setattr("src.ingest.sec.get_text",
                        lambda url: (_ for _ in ()).throw(OSError("boom")))
    assert realtime.fetch_current("10-Q") == []      # poller keeps running


def test_interval_schedule_fires_every_n_minutes_in_window():
    s = Schedule(hour=11, every_minutes=5, until_hour=24,
                 weekdays=frozenset({0, 1, 2, 3, 4}))
    tue = datetime(2026, 7, 28, 13, 5)                # Tuesday 13:05 -> fires
    assert s.matches(tue)
    assert not s.matches(tue.replace(minute=7))       # off-interval
    assert not s.matches(tue.replace(hour=9))         # before the window
    assert not s.matches(datetime(2026, 8, 1, 13, 5))  # Saturday
    # interval jobs opt out of catch-up (the last fire is minutes ago)
    assert s.previous_fire(tue) is None


def test_fixed_schedule_unchanged():
    s = Schedule(hour=3, minute=0)
    assert s.matches(datetime(2026, 7, 28, 3, 0))
    assert not s.matches(datetime(2026, 7, 28, 3, 1))
    assert s.previous_fire(datetime(2026, 7, 28, 4, 0)) == datetime(2026, 7, 28, 3, 0)



def test_a_busy_feed_is_paged_back_to_the_last_filing_seen():
    """After the close, more than a page of Form 4s arrives between polls."""
    def page(n, start):
        return [{"accession": f"A{start + i}", "form": "4"} for i in range(n)]

    calls = []

    def fetch(form, count, start):
        calls.append(start)
        return page(count, start)

    # A120 was ingested by the last poll: paging stops on the page that holds it.
    got = realtime.fetch_since_seen("4", {"A120"}, count=100, fetch=fetch)
    assert calls == [0, 100]
    assert len(got) == 200


def test_paging_stops_at_a_short_page_and_at_the_cap():
    calls = []

    def short(form, count, start):
        calls.append(start)
        return [{"accession": f"B{start + i}", "form": "4"} for i in range(30)]

    assert len(realtime.fetch_since_seen("4", set(), fetch=short)) == 30 and calls == [0]

    def endless(form, count, start):
        return [{"accession": f"C{start + i}", "form": "4"} for i in range(count)]

    assert len(realtime.fetch_since_seen("4", set(), count=10, max_pages=3, fetch=endless)) == 30


def test_schedule_13_forms_route_as_the_old_names_did():
    from src.ingest import realtime
    got = realtime.route([{"form": "SCHEDULE 13G/A"}, {"form": "SCHEDULE 13D"}, {"form": "SC 13G"}])
    assert len(got["activist_positions"]) == 3


def test_paging_asks_postgres_about_each_pages_accessions():
    """The poller compared the feed against the newest 5,000 seen_filings
    rows. A daily 13F window marks more than that, and a filing read before
    it then looked new: read again, and the paging ran on past it."""
    def fetch(form, count, start):
        return [{"accession": f"A{start + i}", "form": "4"} for i in range(count)]

    asked: list[list[str]] = []

    def lookup(accs):
        asked.append(list(accs))
        return {"A150"} & set(accs)

    seen: set[str] = set()
    got = realtime.fetch_since_seen("4", seen, count=100, fetch=fetch, lookup=lookup)
    assert len(got) == 200 and len(asked) == 2
    assert seen == {"A150"}, "what Postgres knew is kept for new_filings"
    assert [f["accession"] for f in realtime.new_filings(got, seen)].count("A150") == 0


def test_a_form_name_with_a_space_is_quoted(monkeypatch):
    """"SCHEDULE 13D" went into the URL as it was: refused, and never read."""
    asked = []
    monkeypatch.setattr("src.ingest.sec.get_text", lambda url: asked.append(url) or "")
    realtime.fetch_current("SCHEDULE 13D")
    assert "SCHEDULE+13D" in asked[0] and " " not in asked[0]


def test_only_form_4_itself_is_an_insider_filing():
    got = realtime.route([{"form": f} for f in ("4", "4/A", "424B2", "485BXT", "497", "40-F")])
    assert [f["form"] for f in got["insider_transactions"]] == ["4", "4/A"]
