# Rookbase WhatsApp flow survey

`public/index.html` is a WhatsApp look-alike that lets people try two Rookbase chat flows side by side
(Flow 1 = refined all-in-one flow, Flow 2 = fragmented / progressive disclosure).
Every tap, typed message, form screen and finished task is sent to the FastAPI app in `server/`
and stored in Postgres. People rate each flow and press **Send feedback** in the Review panel.
A results dashboard lives at a secret path you choose (`ADMIN_PATH`).

## Deploy on Vercel

1. Create a Postgres database (e.g. on Render) and copy its **External** connection URL.
2. Import this repo in Vercel. It is detected as FastAPI via `pyproject.toml`
   (`[tool.vercel] entrypoint = "server.app:app"`); `public/` is served from Vercel's CDN.
3. Set environment variables:
   - `DATABASE_URL`: the Postgres URL.
   - `ADMIN_PATH`: a hard-to-guess path, e.g. `results-7hq2kx9`. The dashboard is then at
     `https://<your-app>.vercel.app/results-7hq2kx9`. Anyone with that link can see the results.
4. Deploy. Tables, indexes and views are created automatically on the first request.

Survey link for testers: `https://<your-app>.vercel.app/`

## Run locally

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows Git Bash; use .venv/bin/activate elsewhere
pip install -r requirements.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/flow_survey
export ADMIN_PATH=results-dev
uvicorn server.app:app --reload --port 8000
```

Survey: http://localhost:8000 · Dashboard: http://localhost:8000/results-dev

## Routes

| Method | Path                               | Purpose |
|--------|------------------------------------|---------|
| GET    | `/`                                | Survey page |
| POST   | `/api/events`                      | Batched interaction events (also accepts `text/plain` from `sendBeacon`) |
| POST   | `/api/feedback`                    | Star ratings, notes, preferred flow, effort totals |
| GET    | `/<ADMIN_PATH>`                    | Results dashboard |
| GET    | `/<ADMIN_PATH>/data`               | Dashboard data (JSON) |
| GET    | `/<ADMIN_PATH>/export/<name>.csv`  | CSV download: `latest_feedback`, `feedback`, `task_runs`, `events`, `sessions`, `participants`, `flow_scores`, `task_effort` |
| GET    | `/health`                          | Health check |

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
`not_understood`, `bot_message`, `form_screen`, `form_back_or_close`, `task_complete`, `switch_flow`,
`reset_chat`, `review_open`, `review_close`, `rating`, `notes_edit`, `prefer`, `feedback_sent`.
PINs are never recorded.

Views: `v_flow_scores`, `v_preference`, `v_task_effort`, `v_event_counts`, `v_session_summary`, `v_latest_feedback`.
