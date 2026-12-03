-- Rookbase flow survey: storage for participant behaviour and feedback.
-- Safe to run repeatedly (the server runs it on startup).

-- ── Who took part ────────────────────────────────────────────────────────────
-- participant_id is a random UUID kept in the browser's localStorage, so the
-- same person on the same browser is one participant across visits.
CREATE TABLE IF NOT EXISTS participants (
  id          uuid PRIMARY KEY,
  first_seen  timestamptz NOT NULL DEFAULT now(),
  last_seen   timestamptz NOT NULL DEFAULT now()
);

-- One row per page load.
CREATE TABLE IF NOT EXISTS sessions (
  id              uuid PRIMARY KEY,
  participant_id  uuid NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
  started_at      timestamptz NOT NULL DEFAULT now(),
  last_seen       timestamptz NOT NULL DEFAULT now(),
  viewport        text
);
-- Browser string and referrer were dropped to save space.
ALTER TABLE sessions DROP COLUMN IF EXISTS user_agent;
ALTER TABLE sessions DROP COLUMN IF EXISTS referrer;
CREATE INDEX IF NOT EXISTS sessions_participant_idx ON sessions (participant_id);
CREATE INDEX IF NOT EXISTS sessions_started_idx     ON sessions (started_at);

-- ── Everything they did (taps, typed messages, form screens, tasks…) ────────
CREATE TABLE IF NOT EXISTS events (
  id              bigserial PRIMARY KEY,
  participant_id  uuid NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
  session_id      uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq             integer NOT NULL,              -- order within the session
  flow            text CHECK (flow IN ('A', 'B')),
  type            text NOT NULL,                 -- see README for the list
  label           text,
  detail          jsonb NOT NULL DEFAULT '{}'::jsonb,
  client_ts       timestamptz,
  received_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, seq)                       -- retries never double count
);
CREATE INDEX IF NOT EXISTS events_participant_idx ON events (participant_id);
-- Nothing queries by these, and the JSON index alone can rival the table's size.
DROP INDEX IF EXISTS events_flow_type_idx;
DROP INDEX IF EXISTS events_client_ts_idx;
DROP INDEX IF EXISTS events_detail_idx;

-- ── Finished tasks, pulled out of events for easy maths ─────────────────────
CREATE TABLE IF NOT EXISTS task_runs (
  id              bigserial PRIMARY KEY,
  participant_id  uuid NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
  session_id      uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq             integer NOT NULL,
  flow            text NOT NULL CHECK (flow IN ('A', 'B')),
  task            text NOT NULL,
  taps            integer NOT NULL,
  bot_messages    integer NOT NULL,
  seconds         integer NOT NULL,
  completed_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, seq)
);
CREATE INDEX IF NOT EXISTS task_runs_flow_task_idx   ON task_runs (flow, task);
CREATE INDEX IF NOT EXISTS task_runs_participant_idx ON task_runs (participant_id);

-- ── What they told us ───────────────────────────────────────────────────────
-- One row per flow per "Send feedback" press. Re-sending adds a new row;
-- the views below use each participant's latest answer.
CREATE TABLE IF NOT EXISTS feedback (
  id              bigserial PRIMARY KEY,
  participant_id  uuid NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
  session_id      uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  flow            text NOT NULL CHECK (flow IN ('A', 'B')),
  ease            smallint CHECK (ease    BETWEEN 1 AND 5),
  speed           smallint CHECK (speed   BETWEEN 1 AND 5),
  clarity         smallint CHECK (clarity BETWEEN 1 AND 5),
  trust           smallint CHECK (trust   BETWEEN 1 AND 5),
  notes           text,
  preferred_flow  text CHECK (preferred_flow IN ('A', 'B')),
  taps            integer,
  bot_messages    integer,
  form_screens    integer,
  submitted_at    timestamptz NOT NULL DEFAULT now()
);
-- Finished tasks the person did in this flow (kept in their browser, sent with the feedback):
-- [{ "name": "Send to Rookbase user", "taps": 7, "bot": 3, "secs": 12 }, ...]
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS tasks jsonb NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX IF NOT EXISTS feedback_flow_idx        ON feedback (flow);
CREATE INDEX IF NOT EXISTS feedback_participant_idx ON feedback (participant_id, flow, submitted_at DESC);

-- ── Views for analysis ──────────────────────────────────────────────────────
-- (flow 'A' = Flow 1 / refined, 'B' = Flow 2 / fragmented)

CREATE OR REPLACE VIEW v_latest_feedback AS
SELECT DISTINCT ON (participant_id, flow) *
FROM feedback
ORDER BY participant_id, flow, submitted_at DESC;

CREATE OR REPLACE VIEW v_flow_scores AS
SELECT flow,
       count(*)                       AS responses,
       round(avg(ease), 2)            AS avg_ease,
       round(avg(speed), 2)           AS avg_speed,
       round(avg(clarity), 2)         AS avg_clarity,
       round(avg(trust), 2)           AS avg_trust,
       round(avg((coalesce(ease,0) + coalesce(speed,0) + coalesce(clarity,0) + coalesce(trust,0))::numeric
                 / nullif((ease IS NOT NULL)::int + (speed IS NOT NULL)::int + (clarity IS NOT NULL)::int + (trust IS NOT NULL)::int, 0)), 2)
                                      AS avg_overall
FROM v_latest_feedback
GROUP BY flow;

CREATE OR REPLACE VIEW v_preference AS
SELECT preferred_flow, count(*) AS participants
FROM (
  SELECT DISTINCT ON (participant_id) participant_id, preferred_flow
  FROM feedback
  WHERE preferred_flow IS NOT NULL
  ORDER BY participant_id, submitted_at DESC
) latest
GROUP BY preferred_flow;

CREATE OR REPLACE VIEW v_task_effort AS
SELECT flow, task,
       count(*)                                                     AS runs,
       count(DISTINCT participant_id)                               AS participants,
       round(avg(taps), 1)                                          AS avg_taps,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY taps)            AS median_taps,
       round(avg(bot_messages), 1)                                  AS avg_bot_messages,
       round(avg(seconds), 1)                                       AS avg_seconds,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds)         AS median_seconds
FROM task_runs
GROUP BY flow, task;

CREATE OR REPLACE VIEW v_event_counts AS
SELECT flow, type, count(*) AS events, count(DISTINCT participant_id) AS participants
FROM events
GROUP BY flow, type;

CREATE OR REPLACE VIEW v_session_summary AS
SELECT s.id AS session_id,
       s.participant_id,
       s.started_at,
       max(e.client_ts) - min(e.client_ts)                          AS duration,
       count(*) FILTER (WHERE e.type = 'tap'   AND e.flow = 'A')    AS taps_flow1,
       count(*) FILTER (WHERE e.type = 'tap'   AND e.flow = 'B')    AS taps_flow2,
       count(*) FILTER (WHERE e.type = 'typed')                     AS typed_messages,
       count(*) FILTER (WHERE e.type = 'task_complete')             AS tasks_completed,
       count(*) FILTER (WHERE e.type = 'switch_flow')               AS flow_switches,
       bool_or(e.type = 'feedback_sent')                            AS sent_feedback
FROM sessions s
LEFT JOIN events e ON e.session_id = s.id
GROUP BY s.id;
