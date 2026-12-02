"""
Rookbase flow survey API (runs on Vercel as a FastAPI function, or locally with uvicorn).

  GET  /                          the survey page (public/index.html; Vercel serves it from its CDN)
  GET  /health                    liveness + database check
  POST /api/events                batched interaction events from the page
  POST /api/feedback              ratings, notes and preferred flow
  GET  /<ADMIN_PATH>              results dashboard (anyone with the path can view it)
  GET  /<ADMIN_PATH>/data         dashboard data as JSON
  GET  /<ADMIN_PATH>/export/<name>.csv   raw tables / views as CSV

Env:
  DATABASE_URL     postgres connection string
  ADMIN_PATH       secret path for the dashboard (dashboard is off when unset)
  ALLOWED_ORIGINS  comma-separated origins allowed to call the API (default: *)
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field, ValidationError, field_validator

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCHEMA = (HERE / "schema.sql").read_text(encoding="utf-8")
MAX_BODY = 256 * 1024  # bytes

_pool: Optional[ConnectionPool] = None
_schema_ready = False


def pool() -> ConnectionPool:
    """One small pool per function instance; created on first use and checked before each
    checkout, because serverless instances can sit frozen long enough for Postgres to drop idle
    connections."""
    global _pool, _schema_ready
    if _pool is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise HTTPException(500, "DATABASE_URL is not set")
        _pool = ConnectionPool(
            url, min_size=0, max_size=int(os.environ.get("DB_POOL_MAX", "3")),
            max_idle=60, check=ConnectionPool.check_connection, open=True,
        )
    if not _schema_ready:
        with _pool.connection() as conn:
            # Advisory lock so instances starting together don't race on DDL.
            conn.execute("SELECT pg_advisory_lock(424242)")
            try:
                conn.execute(SCHEMA)
            finally:
                conn.execute("SELECT pg_advisory_unlock(424242)")
        _schema_ready = True
    return _pool


def admin_path() -> Optional[str]:
    p = (os.environ.get("ADMIN_PATH") or "").strip().strip("/")
    return p or None


# ── Payloads ─────────────────────────────────────────────────────────────────

Flow = Literal["A", "B"]


class Event(BaseModel):
    seq: int = Field(ge=0)
    type: str = Field(min_length=1, max_length=40)
    flow: Optional[Flow] = None
    label: Optional[str] = Field(default=None, max_length=300)
    detail: dict[str, Any] = Field(default_factory=dict)
    ts: Optional[float] = None  # client epoch milliseconds

    @field_validator("detail")
    @classmethod
    def small_detail(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v)) > 4000:
            raise ValueError("detail too large")
        return v


class ClientInfo(BaseModel):
    participant_id: UUID
    session_id: UUID
    user_agent: Optional[str] = Field(default=None, max_length=500)
    viewport: Optional[str] = Field(default=None, max_length=40)
    referrer: Optional[str] = Field(default=None, max_length=500)


class EventBatch(ClientInfo):
    events: list[Event] = Field(max_length=500)


class FlowAnswers(BaseModel):
    ease: Optional[int] = Field(default=None, ge=1, le=5)
    speed: Optional[int] = Field(default=None, ge=1, le=5)
    clarity: Optional[int] = Field(default=None, ge=1, le=5)
    trust: Optional[int] = Field(default=None, ge=1, le=5)
    notes: Optional[str] = Field(default=None, max_length=5000)
    taps: Optional[int] = Field(default=None, ge=0)
    bot_messages: Optional[int] = Field(default=None, ge=0)
    form_screens: Optional[int] = Field(default=None, ge=0)

    def has_answer(self) -> bool:
        return any(v is not None for v in (self.ease, self.speed, self.clarity, self.trust)) or bool(
            (self.notes or "").strip()
        )


class Feedback(ClientInfo):
    preferred_flow: Optional[Flow] = None
    flows: dict[Flow, FlowAnswers]


# ── App ──────────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    if _pool is not None:
        _pool.close(timeout=0.3)  # Vercel allows ~500ms for shutdown


app = FastAPI(title="Rookbase flow survey", lifespan=lifespan, docs_url=None, redoc_url=None)
origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["*"])


async def read_json(request: Request, model: type[BaseModel]) -> Any:
    """Parse the body whatever its content type (sendBeacon posts text/plain)."""
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "Payload too large")
    try:
        return model.model_validate_json(body)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False))


def touch_session(cur, c: ClientInfo) -> None:
    cur.execute(
        "INSERT INTO participants (id) VALUES (%s) ON CONFLICT (id) DO UPDATE SET last_seen = now()",
        (c.participant_id,),
    )
    cur.execute(
        """
        INSERT INTO sessions (id, participant_id, user_agent, viewport, referrer)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET last_seen = now()
        """,
        (c.session_id, c.participant_id, c.user_agent, c.viewport, c.referrer),
    )


@app.get("/")
def page():
    # On Vercel, public/index.html is served by the CDN before this runs; this covers local dev.
    return FileResponse(ROOT / "public" / "index.html")


@app.get("/health")
def health():
    with pool().connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.post("/api/events")
async def events(request: Request):
    batch: EventBatch = await read_json(request, EventBatch)
    with pool().connection() as conn, conn.cursor() as cur:
        touch_session(cur, batch)
        cur.executemany(
            """
            INSERT INTO events (participant_id, session_id, seq, flow, type, label, detail, client_ts)
            VALUES (%s, %s, %s, %s, %s, %s, %s, to_timestamp(%s / 1000.0))
            ON CONFLICT (session_id, seq) DO NOTHING
            """,
            [
                (batch.participant_id, batch.session_id, e.seq, e.flow, e.type, e.label, Jsonb(e.detail), e.ts)
                for e in batch.events
            ],
        )
        tasks = [e for e in batch.events if e.type == "task_complete" and e.flow]
        if tasks:
            cur.executemany(
                """
                INSERT INTO task_runs (participant_id, session_id, seq, flow, task, taps, bot_messages, seconds)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (session_id, seq) DO NOTHING
                """,
                [
                    (
                        batch.participant_id, batch.session_id, e.seq, e.flow, (e.label or "unknown")[:120],
                        int(e.detail.get("taps", 0)), int(e.detail.get("bot", 0)), int(e.detail.get("secs", 0)),
                    )
                    for e in tasks
                ],
            )
    return {"ok": True, "received": len(batch.events)}


@app.post("/api/feedback")
async def feedback(request: Request):
    fb: Feedback = await read_json(request, Feedback)
    rows = [(flow, a) for flow, a in fb.flows.items() if a.has_answer()]
    if not rows and not fb.preferred_flow:
        raise HTTPException(422, "Rate a flow, write a note or pick a preferred flow first.")
    with pool().connection() as conn, conn.cursor() as cur:
        touch_session(cur, fb)
        if not rows:  # only a preference was given
            rows = [(fb.preferred_flow, FlowAnswers())]
        cur.executemany(
            """
            INSERT INTO feedback (participant_id, session_id, flow, ease, speed, clarity, trust, notes,
                                  preferred_flow, taps, bot_messages, form_screens)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    fb.participant_id, fb.session_id, flow, a.ease, a.speed, a.clarity, a.trust,
                    (a.notes or "").strip() or None, fb.preferred_flow, a.taps, a.bot_messages, a.form_screens,
                )
                for flow, a in rows
            ],
        )
    return {"ok": True}


# ── Results dashboard ────────────────────────────────────────────────────────

DASHBOARD_QUERIES: dict[str, str] = {
    "totals": """
        SELECT (SELECT count(*) FROM participants)                       AS participants,
               (SELECT count(*) FROM sessions)                           AS sessions,
               (SELECT count(DISTINCT participant_id) FROM feedback)     AS feedback_people,
               (SELECT count(*) FROM task_runs)                          AS tasks,
               (SELECT count(*) FROM events WHERE type = 'tap')          AS taps,
               (SELECT count(*) FROM events WHERE type = 'typed')        AS typed,
               (SELECT max(received_at) FROM events)                     AS last_event_at
    """,
    "scores": "SELECT * FROM v_flow_scores ORDER BY flow",
    "preference": "SELECT * FROM v_preference ORDER BY preferred_flow",
    "task_effort": "SELECT * FROM v_task_effort ORDER BY task, flow",
    "behaviour": """
        SELECT flow,
               count(DISTINCT participant_id) FILTER (WHERE type IN ('tap', 'typed'))           AS people,
               count(*) FILTER (WHERE type = 'tap')                                              AS taps,
               count(*) FILTER (WHERE type = 'typed')                                            AS typed,
               count(*) FILTER (WHERE type = 'not_understood')                                   AS not_understood,
               count(*) FILTER (WHERE type = 'form_screen')                                      AS form_screens,
               count(*) FILTER (WHERE type = 'tap' AND label = 'form_submit')                    AS form_submits,
               count(*) FILTER (WHERE type = 'form_back_or_close')                               AS form_closes,
               count(*) FILTER (WHERE type = 'task_complete')                                    AS tasks
        FROM events
        WHERE flow IS NOT NULL
        GROUP BY flow ORDER BY flow
    """,
    "daily": """
        SELECT d::date AS day, count(s.id) AS sessions
        FROM generate_series(current_date - 29, current_date, interval '1 day') d
        LEFT JOIN sessions s ON s.started_at::date = d::date
        GROUP BY d ORDER BY d
    """,
    "unmatched_typed": """
        SELECT flow, lower(label) AS text, count(*) AS times
        FROM events
        WHERE type = 'not_understood'
        GROUP BY flow, lower(label)
        ORDER BY times DESC LIMIT 25
    """,
    "notes": """
        SELECT flow, ease, speed, clarity, trust, notes, preferred_flow, submitted_at
        FROM v_latest_feedback
        WHERE notes IS NOT NULL
        ORDER BY submitted_at DESC LIMIT 200
    """,
    "sessions": """
        SELECT session_id, started_at, duration, taps_flow1, taps_flow2, typed_messages,
               tasks_completed, flow_switches, sent_feedback
        FROM v_session_summary
        ORDER BY started_at DESC LIMIT 100
    """,
}

EXPORTS: dict[str, str] = {
    "feedback": "SELECT * FROM feedback ORDER BY submitted_at",
    "latest_feedback": "SELECT * FROM v_latest_feedback ORDER BY submitted_at",
    "task_runs": "SELECT * FROM task_runs ORDER BY completed_at",
    "events": "SELECT * FROM events ORDER BY session_id, seq",
    "sessions": "SELECT * FROM v_session_summary ORDER BY started_at",
    "participants": "SELECT * FROM participants ORDER BY first_seen",
    "flow_scores": "SELECT * FROM v_flow_scores ORDER BY flow",
    "task_effort": "SELECT * FROM v_task_effort ORDER BY task, flow",
}


def check_admin(slug: str) -> None:
    if not admin_path() or slug != admin_path():
        raise HTTPException(404, "Not Found")


def _jsonable(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    if hasattr(v, "total_seconds"):
        return v.total_seconds()
    if isinstance(v, (UUID,)):
        return str(v)
    if v.__class__.__name__ == "Decimal":
        return float(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


@app.get("/{slug}")
def dashboard(slug: str):
    check_admin(slug)
    return FileResponse(HERE / "admin.html", headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.get("/{slug}/data")
def dashboard_data(slug: str):
    check_admin(slug)
    out: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat()}
    with pool().connection() as conn, conn.cursor() as cur:
        for key, sql in DASHBOARD_QUERIES.items():
            cur.execute(sql)
            cols = [d.name for d in cur.description]
            out[key] = [{c: _jsonable(v) for c, v in zip(cols, row)} for row in cur.fetchall()]
    out["totals"] = out["totals"][0]
    return Response(json.dumps(out), media_type="application/json", headers={"Cache-Control": "no-store"})


@app.get("/{slug}/export/{name}.csv")
def export_csv(slug: str, name: str):
    check_admin(slug)
    sql = EXPORTS.get(name)
    if not sql:
        raise HTTPException(404, "Unknown export")
    buf = bytearray()
    with pool().connection() as conn, conn.cursor() as cur:
        with cur.copy(f"COPY ({sql}) TO STDOUT WITH (FORMAT csv, HEADER)") as copy:
            for chunk in copy:
                buf += chunk
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(
        bytes(buf), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}-{stamp}.csv"', "Cache-Control": "no-store"},
    )
