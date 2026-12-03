-- One-off: clear out data the survey no longer records, then give the space back.
-- Run it once against the database (e.g. psql "$DATABASE_URL" -f server/cleanup.sql).

DELETE FROM events
WHERE type IN ('bot_message', 'review_open', 'review_close', 'rating', 'notes_edit', 'prefer');

-- Drop the long text that taps used to carry.
UPDATE events SET detail = detail - 'message' WHERE type = 'tap' AND detail ? 'message';
UPDATE events SET detail = detail - 'fields' - 'button' WHERE type = 'tap' AND label = 'form_submit';
UPDATE events SET detail = '{}'::jsonb WHERE type = 'session_start' AND detail <> '{}'::jsonb;

-- A plain DELETE leaves the space reserved; this rewrites the tables so the database shrinks.
VACUUM FULL events;
VACUUM FULL sessions;
