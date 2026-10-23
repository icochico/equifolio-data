"""Backfills and a one-session check for the news feed.

    python -m src.news backfill filings [--days 90]
    python -m src.news backfill macro [--months 12]
    python -m src.news backfill earnings-comments
    python -m src.news why --session YYYY-MM-DD

There is no GDELT backfill: its feed is not kept for history.
"""
from __future__ import annotations

import argparse
import logging
from datetime import date, datetime, time, timedelta, timezone

from src.news import earnings_comment, filings, macro, moves

CHUNK_DAYS = 10


def _ch_client():  # pragma: no cover - live client
    from src.cli import _ch_client as make
    return make()


def _today() -> date:
    return date.today()


def _months_back(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    last = (date(y + (m == 11), (m + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m + 1, min(d.day, last))


def _filings(args) -> int:
    ch, since = _ch_client(), _today() - timedelta(days=args.days)
    starts = [since + timedelta(days=i) for i in range(0, args.days, CHUNK_DAYS)]
    total = 0
    for i, lo in enumerate(starts):
        until = starts[i + 1] if i + 1 < len(starts) else None      # the last chunk runs to today
        n = filings.run(ch, lo, retry_empty=True, until=until)
        print(f"filings {lo} to {until or 'today'}: {n} items")
        total += n
    print(f"filings: {total} items")
    return 0


def _macro(args) -> int:
    today = _today()
    n = macro.backfill(_ch_client(), _months_back(today, args.months), today)
    print(f"macro: {n} items")
    return 0


def _earnings_comments(args) -> int:
    n = earnings_comment.run(_ch_client(), _today(), symbols=None, max_calls=None)
    print(f"earnings comments: {n} written")
    return 0


def _why(args) -> int:
    # 23:15 UTC is after the New York close all year, so last_session resolves to this date
    # (or to the session before it when the date was not a trading day).
    now = datetime.combine(args.session, time(23, 15), tzinfo=timezone.utc)
    n = moves.run(_ch_client(), now, "close")
    print(f"why {args.session}: {n} rows")
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m src.news")
    sub = p.add_subparsers(dest="cmd", required=True)
    bf = sub.add_parser("backfill").add_subparsers(dest="what", required=True)
    f = bf.add_parser("filings")
    f.add_argument("--days", type=int, default=90)
    f.set_defaults(fn=_filings)
    m = bf.add_parser("macro")
    m.add_argument("--months", type=int, default=12)
    m.set_defaults(fn=_macro)
    bf.add_parser("earnings-comments").set_defaults(fn=_earnings_comments)
    w = sub.add_parser("why")
    w.add_argument("--session", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    w.set_defaults(fn=_why)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    from src.observability import quiet_http_clients
    quiet_http_clients()      # request URLs can carry API keys
    args = _parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
