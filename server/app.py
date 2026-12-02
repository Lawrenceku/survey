"""
Rookbase flow survey API.

  GET  /              the survey page (../index.html)
  GET  /health        liveness + database check
  POST /api/events    batched interaction events from the page
  POST /api/feedback  ratings, notes and preferred flow
  GET  /api/stats     analysis views (needs  Authorization: Bearer $ADMIN_TOKEN)

Env:
  DATABASE_URL     postgres connection string (Render: the database's Internal URL)
  ADMIN_TOKEN      secret for /api/stats (stats are disabled when unset)
  ALLOWED_ORIGINS  comma-separated origins allowed to call the API (default: *)
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field, ValidationError, field_validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
MAX_BODY = 256 * 1024  # bytes

pool: Optional[ConnectionPool] = None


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
    global pool
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    pool = ConnectionPool(url, min_size=1, max_size=int(os.environ.get("DB_POOL_MAX", "5")), open=True)
    with pool.connection() as conn:
        # Advisory lock so several workers starting together don't race on DDL.
        conn.execute("SELECT pg_advisory_lock(424242)")
        try:
            conn.execute(SCHEMA)
        finally:
            conn.execute("SELECT pg_advisory_unlock(424242)")
    yield
    pool.close()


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
        """
        INSERT INTO participants (id) VALUES (%s)
        ON CONFLICT (id) DO UPDATE SET last_seen = now()
        """,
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
    return FileResponse(ROOT / "index.html")


@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.post("/api/events")
async def events(request: Request):
    batch: EventBatch = await read_json(request, EventBatch)
    with pool.connection() as conn, conn.cursor() as cur:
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
    with pool.connection() as conn, conn.cursor() as cur:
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


@app.get("/api/stats")
def stats(request: Request):
    token = os.environ.get("ADMIN_TOKEN")
    if not token or request.headers.get("authorization") != f"Bearer {token}":
        raise HTTPException(401, "Unauthorized")
    out: dict[str, Any] = {}
    with pool.connection() as conn, conn.cursor() as cur:
        for view in ("v_flow_scores", "v_preference", "v_task_effort", "v_event_counts"):
            cur.execute(f"SELECT * FROM {view}")
            cols = [d.name for d in cur.description]
            out[view] = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.execute("SELECT count(*) FROM participants")
        out["participants"] = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM sessions")
        out["sessions"] = cur.fetchone()[0]
    return json.loads(json.dumps(out, default=str))
