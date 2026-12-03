# Rookbase WhatsApp flow survey

`public/index.html` is a WhatsApp look-alike that lets people try two Rookbase chat flows side by side
(Flow 1 = refined all-in-one flow, Flow 2 = fragmented / progressive disclosure).
Every tap, typed message, form screen and finished task is sent to the FastAPI app in `server/`
and stored in Postgres. People rate each flow and press **Send feedback** in the Review panel.
Results are on a public dashboard at `/admin` on the backend.

## Deploy: page on Vercel, API + database on Render

**Render**
1. Create a PostgreSQL database.
2. Create a Web Service from this repo:
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn server.app:app --host 0.0.0.0 --port $PORT`
   - Env: `DATABASE_URL` = the database's **Internal Database URL**,
     `ALLOWED_ORIGINS` = your Vercel URL (e.g. `https://your-survey.vercel.app`).

**Vercel**
1. Import this repo and set **Root Directory** to `public` (a plain static site).
2. In `public/index.html`, set the API address:
   `<meta name="survey-api" content="https://your-service.onrender.com">`

Survey for testers: `https://your-survey.vercel.app/`
Dashboard: `https://your-service.onrender.com/admin` (no login; anyone with the link can see it)

Render's free plan sleeps after ~15 minutes idle (first request then takes up to a minute)
and free databases expire after ~30 days, so download the CSVs from the dashboard before then.

## Run locally

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows Git Bash; use .venv/bin/activate elsewhere
pip install -r requirements.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/flow_survey
uvicorn server.app:app --reload --port 8000
```

Survey: http://localhost:8000 · Dashboard: http://localhost:8000/admin

Tables, indexes and views are created automatically on the first request (`server/schema.sql`).

## Routes

| Method | Path                        | Purpose |
|--------|-----------------------------|---------|
| GET    | `/`                         | Survey page (local dev; on Vercel it's served from `public/`) |
| POST   | `/api/events`               | Batched interaction events (also accepts `text/plain` from `sendBeacon`) |
| POST   | `/api/feedback`             | Star ratings, notes, preferred flow, effort totals |
| GET    | `/admin`                    | Results dashboard |
| GET    | `/admin/data`               | Dashboard data (JSON) |
| GET    | `/admin/export/<name>.csv`  | CSV download: `latest_feedback`, `feedback`, `task_runs`, `events`, `sessions`, `participants`, `flow_scores`, `task_effort` |
| GET    | `/health`                   | Health check |

## Data

| Table          | One row per |
|----------------|-------------|
| `participants` | browser (random id kept in localStorage) |
| `sessions`     | page load (viewport) |
| `events`       | interaction, in order (`seq`), with a JSON `detail` |
| `task_runs`    | finished task: taps, bot messages, seconds |
| `feedback`     | flow per "Send feedback" press |

Flow `A` = Flow 1 (refined), `B` = Flow 2 (fragmented).

Event `type`s: `session_start`, `tap` (label says what: `reply_button`, `open_list`, `list_pick`, `open_form`,
`form_chip`, `form_radio`, `form_dropdown`, `form_checkbox`, `form_link`, `form_submit`, `open_image`, `save_image`),
`typed`, `not_understood`, `form_screen`, `form_back_or_close`, `task_complete`, `switch_flow`,
`feedback_sent`. Bot messages, review-panel clicks and form field values are not stored; ratings, notes and
the preferred flow are in `feedback`. PINs are never recorded.

Views: `v_flow_scores`, `v_preference`, `v_task_effort`, `v_event_counts`, `v_session_summary`, `v_latest_feedback`.
