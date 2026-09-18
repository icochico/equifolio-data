-- A Schedule 13D/G names the event that triggered it (the date the stake
-- crossed a threshold or changed); the pre-2025 HTML filings do not always
-- expose it. Nullable, so an unknown date is NULL rather than a silently
-- dropped row or an invented 1970-01-01.
ALTER TABLE activist_positions MODIFY COLUMN IF EXISTS event_date Nullable(Date);
