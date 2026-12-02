# Rookbase WhatsApp flow survey

`index.html` is a WhatsApp look-alike that lets people try two Rookbase chat flows side by side
(Flow 1 = refined all-in-one flow, Flow 2 = fragmented / progressive disclosure).
Every tap, typed message, form screen and finished task is sent to the Python API in `server/`
and stored in Postgres. People rate each flow and press **Send feedback** in the Review panel.

## Run locally

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows Git Bash; use .venv/bin/activate elsewhere
pip install -r server/requirements.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/flow_survey
export ADMIN_TOKEN=dev-token
uvicorn server.app:app --reload --port 8000
```

Open http://localhost:8000. Tables, indexes and views are created on startup (`server/schema.sql`).

## Deploy on Render

Either use the blueprint (`render.yaml`: web service + free Postgres), or by hand:

1. Create a PostgreSQL database.
2. Create a Web Service from this repo:
   - Build: `pip install -r server/requirements.txt`
   - Start: `uvicorn server.app:app --host 0.0.0.0 --port $PORT`
   - Env: `DATABASE_URL` = the database's **Internal Database URL**, `ADMIN_TOKEN` = any long secret.

The API serves the page at `/`, so no other hosting is needed. If you host `index.html` elsewhere,
set `<meta name="survey-api" content="https://your-api.onrender.com">` in it and
`ALLOWED_ORIGINS` on the API.

## API

| Method | Path            | Purpose |
|--------|-----------------|---------|
| POST   | `/api/events`   | Batched interaction events (also accepts `text/plain` from `sendBeacon`) |
| POST   | `/api/feedback` | Star ratings, notes, preferred flow, effort totals |
| GET    | `/api/stats`    | Summary of the analysis views. Header: `Authorization: Bearer $ADMIN_TOKEN` |
| GET    | `/health`       | Health check |

## Data

| Table          | One row per |
|----------------|-------------|
| `participants` | browser (random id kept in localStorage) |
| `sessions`     | page load (user agent, viewport, referrer) |
| `events`       | interaction, in order (`seq`), with a JSON `detail` |
| `task_runs`    | finished task: taps, bot messages, seconds |
| `feedback`     | flow per "Send feedback" press |

Flow `A` = Flow 1 (refined), `B` = Flow 2 (fragmented).

Event `type`s: `session_start`, `tap` (label says what: `reply_button`, `open_list`, `list_pick`, `open_form`,
`form_chip`, `form_radio`, `form_dropdown`, `form_checkbox`, `form_link`, `form_submit`), `typed`,
`bot_message`, `form_screen`, `form_back_or_close`, `task_complete`, `switch_flow`, `reset_chat`,
`review_open`, `review_close`, `rating`, `notes_edit`, `prefer`, `feedback_sent`.
PINs are never recorded.

Ready-made views: `v_flow_scores`, `v_preference`, `v_task_effort`, `v_event_counts`,
`v_session_summary`, `v_latest_feedback`.

```sql
SELECT * FROM v_flow_scores;                       -- average ratings per flow
SELECT * FROM v_task_effort ORDER BY task, flow;   -- taps / seconds per task per flow
SELECT * FROM v_preference;                        -- which flow people would ship
```
