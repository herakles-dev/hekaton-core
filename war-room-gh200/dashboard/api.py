"""
Hekaton War Room Dashboard — FastAPI backend (port 8475)

Endpoints:
  GET  /                            Index page (Jinja2)
  GET  /api/missions                Paginated mission list
  GET  /api/missions/{mission_id}   Full mission detail + rounds + scores + memory
  GET  /api/missions/{mission_id}/rounds  Debate round timeline
  GET  /api/stats                   Aggregate statistics + 30-day trend
  GET  /api/formations              Available formations from config/formations/*.yaml
  GET  /api/queue                   Mission queue status
  WS   /ws/live                     Real-time debate updates via PG LISTEN/NOTIFY

Database: postgresql://hekaton:hekaton@localhost:5470/hekaton (override via DATABASE_URL)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import asyncpg
import uvicorn
import yaml
from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

try:
    from ..zmq_broker.config_loader import load_formation_yaml as _load_formation_yaml
except ImportError:
    try:
        from zmq_broker.config_loader import load_formation_yaml as _load_formation_yaml
    except ImportError:
        _load_formation_yaml = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

logger = logging.getLogger("hekaton.dashboard")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql://hekaton:hekaton@localhost:5470/hekaton",
)

DASHBOARD_PORT: int = int(os.getenv("DASHBOARD_PORT", "8475"))

# Paths relative to this file
_HERE = Path(__file__).parent
FORMATIONS_DIR = Path(__file__).parents[2] / "config" / "formations"
TEMPLATES_DIR = _HERE / "templates"
STATIC_DIR = _HERE / "static"

# ---------------------------------------------------------------------------
# Database pool
# ---------------------------------------------------------------------------

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool | None:
    """Return the global connection pool, or None if DB is unreachable."""
    return _pool


async def _create_pool() -> asyncpg.Pool | None:
    """Attempt to open a connection pool; log and return None on failure."""
    try:
        pool = await asyncpg.create_pool(
            DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=30,
        )
        logger.info("Database pool ready: %s", DATABASE_URL)
        return pool
    except Exception as exc:
        logger.warning("Database unavailable — dashboard will show empty state. Reason: %s", exc)
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pool
    _pool = await _create_pool()
    yield
    if _pool:
        await _pool.close()
        logger.info("Database pool closed")


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Hekaton War Room Dashboard",
    description="Observability API for the Hekaton autonomous development harness",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static assets + templates (optional — only mount if directories exist)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates: Jinja2Templates | None = None
if TEMPLATES_DIR.exists():
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


# ---------------------------------------------------------------------------
# Pydantic response models
# ---------------------------------------------------------------------------


class MissionSummary(BaseModel):
    mission_id: str
    target: str
    success: Optional[bool]
    final_auditor_score: Optional[float]
    debate_rounds_count: int
    runtime_seconds: Optional[int]
    started_at: Optional[str]
    formation: Optional[str]  # first element of formations[]


class MissionListResponse(BaseModel):
    missions: list[MissionSummary]
    total: int
    limit: int
    offset: int


class DebateRound(BaseModel):
    round_number: int
    persona: str
    content: str
    verdict: Optional[str]
    score: Optional[float]
    token_count: int
    latency_ms: Optional[int]
    model_id: Optional[str]
    created_at: Optional[str]


class SitrepScores(BaseModel):
    overall_score: float
    grounding_score: Optional[float]
    completeness_score: Optional[float]
    specificity_score: Optional[float]
    consistency_score: Optional[float]
    scored_at: Optional[str]


class MemoryEpisode(BaseModel):
    target_name: str
    target_type: str
    mission_pass: bool
    final_score: Optional[float]
    debate_round_count: int
    transcript_summary: str
    key_findings: list[str]
    lessons_learned: Optional[str]


class MissionDetail(BaseModel):
    mission_id: str
    target: str
    mode: str
    phase: str
    formations: list[str]
    config: Optional[dict]
    started_at: Optional[str]
    completed_at: Optional[str]
    runtime_seconds: Optional[int]
    success: Optional[bool]
    autonomy_level: int
    debate_rounds_count: int
    final_auditor_score: Optional[float]
    target_type: Optional[str]
    debate_rounds: list[DebateRound]
    sitrep_scores: Optional[SitrepScores]
    memory_episode: Optional[MemoryEpisode]


class RoundsResponse(BaseModel):
    rounds: list[DebateRound]


class PassRateTrendPoint(BaseModel):
    date: str
    rate: float


class StatsResponse(BaseModel):
    total_missions: int
    pass_rate: float
    avg_rounds: float
    avg_score: float
    total_cost_usd: float
    missions_by_formation: dict[str, int]
    pass_rate_trend: list[PassRateTrendPoint]


class FormationInfo(BaseModel):
    name: str
    description: str
    topology: str
    instance_count: int
    estimated_vram_gb: Optional[float]
    tags: list[str]
    min_personas: int
    max_personas: int


class FormationsResponse(BaseModel):
    formations: list[FormationInfo]


class QueueItem(BaseModel):
    mission_id: str
    target_name: str
    target_type: str
    priority: int
    status: str
    queued_at: Optional[str]
    started_at: Optional[str]
    completed_at: Optional[str]
    worker_id: Optional[str]
    error_message: Optional[str]


class QueueResponse(BaseModel):
    queued: int
    running: int
    completed: int
    failed: int
    items: list[QueueItem]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ts(value: Any) -> Optional[str]:
    """Convert asyncpg datetime to ISO-8601 string, or return None."""
    if value is None:
        return None
    return value.isoformat()


def _empty_list_response(limit: int, offset: int) -> dict:
    return {"missions": [], "total": 0, "limit": limit, "offset": offset}


def _db_unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": "Database unavailable — service starting or unreachable"},
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def index(request: Request):
    if templates is None:
        return JSONResponse(
            {"status": "ok", "service": "Hekaton War Room Dashboard", "port": DASHBOARD_PORT}
        )
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/missions", include_in_schema=False)
async def missions_page(request: Request):
    if templates is None:
        return JSONResponse({"error": "templates not loaded"}, status_code=503)
    return templates.TemplateResponse(request=request, name="missions.html")


@app.get("/missions/{mission_id}", include_in_schema=False)
async def mission_detail_page(request: Request, mission_id: str):
    if templates is None:
        return JSONResponse({"error": "templates not loaded"}, status_code=503)
    return templates.TemplateResponse(request=request, name="mission.html", context={"mission_id": mission_id})


@app.get("/formations", include_in_schema=False)
async def formations_page(request: Request):
    if templates is None:
        return JSONResponse({"error": "templates not loaded"}, status_code=503)
    return templates.TemplateResponse(request=request, name="formations.html")


@app.get("/live", include_in_schema=False)
async def live_page(request: Request):
    if templates is None:
        return JSONResponse({"error": "templates not loaded"}, status_code=503)
    return templates.TemplateResponse(request=request, name="live.html")


@app.get("/queue", include_in_schema=False)
async def queue_page(request: Request):
    if templates is None:
        return JSONResponse({"error": "templates not loaded"}, status_code=503)
    return templates.TemplateResponse(request=request, name="queue.html")


@app.get("/api/missions", response_model=MissionListResponse, tags=["missions"])
async def list_missions(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    success: Optional[bool] = Query(default=None),
    formation: Optional[str] = Query(default=None),
):
    """List missions with optional filters. Returns total count for pagination."""
    pool = await get_pool()
    if pool is None:
        return _empty_list_response(limit, offset)

    conditions: list[str] = []
    params: list[Any] = []

    if success is not None:
        params.append(success)
        conditions.append(f"success = ${len(params)}")

    if formation is not None:
        params.append(formation)
        conditions.append(f"${len(params)} = ANY(formations)")

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    count_q = f"SELECT COUNT(*) FROM missions {where_clause}"
    list_q = f"""
        SELECT mission_id, target, success, final_auditor_score,
               debate_rounds_count, runtime_seconds, started_at, formations
        FROM missions
        {where_clause}
        ORDER BY started_at DESC
        LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
    """

    try:
        async with pool.acquire() as conn:
            total_row = await conn.fetchrow(count_q, *params)
            total = total_row[0] if total_row else 0
            rows = await conn.fetch(list_q, *params, limit, offset)
    except Exception as exc:
        logger.error("list_missions query failed: %s", exc)
        return _empty_list_response(limit, offset)

    missions = [
        MissionSummary(
            mission_id=r["mission_id"],
            target=r["target"],
            success=r["success"],
            final_auditor_score=r["final_auditor_score"],
            debate_rounds_count=r["debate_rounds_count"] or 0,
            runtime_seconds=r["runtime_seconds"],
            started_at=_ts(r["started_at"]),
            formation=r["formations"][0] if r["formations"] else None,
        )
        for r in rows
    ]

    return MissionListResponse(missions=missions, total=total, limit=limit, offset=offset)


@app.get("/api/missions/{mission_id}", response_model=MissionDetail, tags=["missions"])
async def get_mission(mission_id: str):
    """Full mission record including debate rounds, SITREP scores, and memory episode."""
    pool = await get_pool()
    if pool is None:
        raise HTTPException(status_code=503, detail="Database unavailable")

    try:
        async with pool.acquire() as conn:
            mission_row = await conn.fetchrow(
                """
                SELECT mission_id, target, mode, phase, formations, config,
                       started_at, completed_at, runtime_seconds, success,
                       autonomy_level, debate_rounds_count, final_auditor_score, target_type
                FROM missions
                WHERE mission_id = $1
                """,
                mission_id,
            )

            if mission_row is None:
                raise HTTPException(status_code=404, detail=f"Mission {mission_id!r} not found")

            rounds_rows = await conn.fetch(
                """
                SELECT round_number, persona, content, verdict, score,
                       token_count, latency_ms, model_id, created_at
                FROM debate_rounds
                WHERE mission_id = $1
                ORDER BY round_number ASC, id ASC
                """,
                mission_id,
            )

            sitrep_row = await conn.fetchrow(
                """
                SELECT overall_score, grounding_score, completeness_score,
                       specificity_score, consistency_score, scored_at
                FROM sitrep_scores
                WHERE mission_id = $1
                ORDER BY scored_at DESC
                LIMIT 1
                """,
                mission_id,
            )

            mem_row = await conn.fetchrow(
                """
                SELECT target_name, target_type, mission_pass, final_score,
                       debate_round_count, transcript_summary, key_findings, lessons_learned
                FROM memory_episodes
                WHERE mission_id = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                mission_id,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("get_mission query failed for %s: %s", mission_id, exc)
        raise HTTPException(status_code=500, detail="Query error")

    rounds = [
        DebateRound(
            round_number=r["round_number"],
            persona=r["persona"],
            content=r["content"],
            verdict=r["verdict"],
            score=r["score"],
            token_count=r["token_count"] or 0,
            latency_ms=r["latency_ms"],
            model_id=r["model_id"],
            created_at=_ts(r["created_at"]),
        )
        for r in rounds_rows
    ]

    sitrep = None
    if sitrep_row:
        sitrep = SitrepScores(
            overall_score=sitrep_row["overall_score"],
            grounding_score=sitrep_row["grounding_score"],
            completeness_score=sitrep_row["completeness_score"],
            specificity_score=sitrep_row["specificity_score"],
            consistency_score=sitrep_row["consistency_score"],
            scored_at=_ts(sitrep_row["scored_at"]),
        )

    memory_episode = None
    if mem_row:
        memory_episode = MemoryEpisode(
            target_name=mem_row["target_name"],
            target_type=mem_row["target_type"],
            mission_pass=mem_row["mission_pass"],
            final_score=mem_row["final_score"],
            debate_round_count=mem_row["debate_round_count"],
            transcript_summary=mem_row["transcript_summary"],
            key_findings=list(mem_row["key_findings"] or []),
            lessons_learned=mem_row["lessons_learned"],
        )

    config_val = mission_row["config"]
    if isinstance(config_val, str):
        try:
            config_val = json.loads(config_val)
        except Exception:
            logger.debug("mission config JSON parse failed, defaulting to empty dict", exc_info=True)
            config_val = {}

    return MissionDetail(
        mission_id=mission_row["mission_id"],
        target=mission_row["target"],
        mode=mission_row["mode"],
        phase=mission_row["phase"],
        formations=list(mission_row["formations"] or []),
        config=config_val if isinstance(config_val, dict) else {},
        started_at=_ts(mission_row["started_at"]),
        completed_at=_ts(mission_row["completed_at"]),
        runtime_seconds=mission_row["runtime_seconds"],
        success=mission_row["success"],
        autonomy_level=mission_row["autonomy_level"] or 0,
        debate_rounds_count=mission_row["debate_rounds_count"] or 0,
        final_auditor_score=mission_row["final_auditor_score"],
        target_type=mission_row["target_type"],
        debate_rounds=rounds,
        sitrep_scores=sitrep,
        memory_episode=memory_episode,
    )


@app.get(
    "/api/missions/{mission_id}/rounds",
    response_model=RoundsResponse,
    tags=["missions"],
)
async def get_rounds(mission_id: str):
    """Debate round timeline for a single mission."""
    pool = await get_pool()
    if pool is None:
        raise HTTPException(status_code=503, detail="Database unavailable")

    try:
        async with pool.acquire() as conn:
            # Verify mission exists
            exists = await conn.fetchval(
                "SELECT 1 FROM missions WHERE mission_id = $1", mission_id
            )
            if not exists:
                raise HTTPException(status_code=404, detail=f"Mission {mission_id!r} not found")

            rows = await conn.fetch(
                """
                SELECT round_number, persona, content, verdict, score,
                       token_count, latency_ms, model_id, created_at
                FROM debate_rounds
                WHERE mission_id = $1
                ORDER BY round_number ASC, id ASC
                """,
                mission_id,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("get_rounds query failed for %s: %s", mission_id, exc)
        raise HTTPException(status_code=500, detail="Query error")

    rounds = [
        DebateRound(
            round_number=r["round_number"],
            persona=r["persona"],
            content=r["content"],
            verdict=r["verdict"],
            score=r["score"],
            token_count=r["token_count"] or 0,
            latency_ms=r["latency_ms"],
            model_id=r["model_id"],
            created_at=_ts(r["created_at"]),
        )
        for r in rows
    ]
    return RoundsResponse(rounds=rounds)


@app.get("/api/stats", response_model=StatsResponse, tags=["stats"])
async def get_stats():
    """Aggregate statistics: pass rate, cost, formation breakdown, 30-day trend."""
    pool = await get_pool()
    if pool is None:
        return StatsResponse(
            total_missions=0,
            pass_rate=0.0,
            avg_rounds=0.0,
            avg_score=0.0,
            total_cost_usd=0.0,
            missions_by_formation={},
            pass_rate_trend=[],
        )

    try:
        async with pool.acquire() as conn:
            agg = await conn.fetchrow(
                """
                SELECT
                    COUNT(*)                                     AS total_missions,
                    COALESCE(AVG(CASE WHEN success THEN 1.0 ELSE 0.0 END), 0.0) AS pass_rate,
                    COALESCE(AVG(debate_rounds_count), 0.0)     AS avg_rounds,
                    COALESCE(AVG(final_auditor_score), 0.0)     AS avg_score
                FROM missions
                """
            )

            cost_row = await conn.fetchrow(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS total_cost FROM mission_costs"
            )
            total_cost = float(cost_row["total_cost"]) if cost_row else 0.0

            # Formation breakdown: unnest the formations TEXT[] and count
            formation_rows = await conn.fetch(
                """
                SELECT formation, COUNT(*) AS cnt
                FROM (
                    SELECT unnest(formations) AS formation
                    FROM missions
                    WHERE formations IS NOT NULL AND array_length(formations, 1) > 0
                ) f
                GROUP BY formation
                ORDER BY cnt DESC
                """
            )
            missions_by_formation = {r["formation"]: r["cnt"] for r in formation_rows}

            # 30-day daily pass rate trend
            trend_rows = await conn.fetch(
                """
                SELECT
                    DATE(started_at AT TIME ZONE 'UTC')                         AS day,
                    ROUND(AVG(CASE WHEN success THEN 1.0 ELSE 0.0 END)::NUMERIC, 4) AS rate
                FROM missions
                WHERE started_at >= NOW() - INTERVAL '30 days'
                  AND success IS NOT NULL
                GROUP BY day
                ORDER BY day ASC
                """
            )
            trend = [
                PassRateTrendPoint(date=str(r["day"]), rate=float(r["rate"]))
                for r in trend_rows
            ]

    except Exception as exc:
        logger.error("get_stats query failed: %s", exc)
        return StatsResponse(
            total_missions=0,
            pass_rate=0.0,
            avg_rounds=0.0,
            avg_score=0.0,
            total_cost_usd=0.0,
            missions_by_formation={},
            pass_rate_trend=[],
        )

    return StatsResponse(
        total_missions=int(agg["total_missions"]),
        pass_rate=float(agg["pass_rate"]),
        avg_rounds=float(agg["avg_rounds"]),
        avg_score=float(agg["avg_score"]),
        total_cost_usd=total_cost,
        missions_by_formation=missions_by_formation,
        pass_rate_trend=trend,
    )


@app.get("/api/formations", response_model=FormationsResponse, tags=["formations"])
async def get_formations():
    """
    List available formations by reading config/formations/*.yaml.

    Returns name, description, topology, total instance count, estimated VRAM,
    tags, and persona count bounds.
    """
    if not FORMATIONS_DIR.exists():
        logger.warning("Formations directory not found: %s", FORMATIONS_DIR)
        return FormationsResponse(formations=[])

    result: list[FormationInfo] = []

    for yaml_path in sorted(FORMATIONS_DIR.glob("*.yaml")):
        try:
            if _load_formation_yaml is not None:
                data = _load_formation_yaml(str(yaml_path))
            else:
                import yaml as _yaml  # noqa: PLC0415
                with yaml_path.open("r") as fh:
                    data = _yaml.safe_load(fh)
        except Exception as exc:
            logger.warning("Could not parse formation %s: %s", yaml_path.name, exc)
            continue

        if not isinstance(data, dict):
            continue

        # Count total instances across all personas
        personas = data.get("personas", {}) or {}
        instance_count = sum(
            p.get("instance_count", 1) if isinstance(p, dict) else 1
            for p in personas.values()
        )

        # VRAM from memory_budget block (not all formations have it)
        memory_budget = data.get("memory_budget", {}) or {}
        estimated_vram_gb: Optional[float] = memory_budget.get("estimated_vram_gb")
        if estimated_vram_gb is not None:
            estimated_vram_gb = float(estimated_vram_gb)

        result.append(
            FormationInfo(
                name=data.get("name", yaml_path.stem),
                description=data.get("description", ""),
                topology=data.get("topology", ""),
                instance_count=instance_count,
                estimated_vram_gb=estimated_vram_gb,
                tags=data.get("tags", []),
                min_personas=data.get("min_personas", 1),
                max_personas=data.get("max_personas", instance_count),
            )
        )

    return FormationsResponse(formations=result)


@app.get("/api/queue", response_model=QueueResponse, tags=["queue"])
async def get_queue():
    """Current mission queue status — counts by status and full item list."""
    pool = await get_pool()
    if pool is None:
        return QueueResponse(queued=0, running=0, completed=0, failed=0, items=[])

    try:
        async with pool.acquire() as conn:
            count_rows = await conn.fetch(
                """
                SELECT status, COUNT(*) AS cnt
                FROM mission_queue
                GROUP BY status
                """
            )
            counts = {r["status"]: int(r["cnt"]) for r in count_rows}

            item_rows = await conn.fetch(
                """
                SELECT mission_id, target_name, target_type, priority, status,
                       queued_at, started_at, completed_at, worker_id, error_message
                FROM mission_queue
                ORDER BY priority DESC, queued_at DESC
                LIMIT 200
                """
            )
    except Exception as exc:
        logger.error("get_queue query failed: %s", exc)
        return QueueResponse(queued=0, running=0, completed=0, failed=0, items=[])

    items = [
        QueueItem(
            mission_id=r["mission_id"],
            target_name=r["target_name"],
            target_type=r["target_type"],
            priority=r["priority"],
            status=r["status"],
            queued_at=_ts(r["queued_at"]),
            started_at=_ts(r["started_at"]),
            completed_at=_ts(r["completed_at"]),
            worker_id=r["worker_id"],
            error_message=r["error_message"],
        )
        for r in item_rows
    ]

    return QueueResponse(
        queued=counts.get("queued", 0),
        running=counts.get("running", 0),
        completed=counts.get("completed", 0),
        failed=counts.get("failed", 0),
        items=items,
    )


# ---------------------------------------------------------------------------
# WebSocket — real-time mission updates
# ---------------------------------------------------------------------------


class ConnectionManager:
    """Tracks active WebSocket connections and broadcasts to all of them."""

    def __init__(self):
        self._connections: list[WebSocket] = []
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket):
        await ws.accept()
        async with self._lock:
            self._connections.append(ws)
        logger.debug("WS client connected (total: %d)", len(self._connections))

    async def disconnect(self, ws: WebSocket):
        async with self._lock:
            self._connections = [c for c in self._connections if c is not ws]
        logger.debug("WS client disconnected (total: %d)", len(self._connections))

    async def broadcast(self, payload: dict):
        text = json.dumps(payload)
        dead: list[WebSocket] = []
        async with self._lock:
            targets = list(self._connections)
        for ws in targets:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.disconnect(ws)


_manager = ConnectionManager()


async def _pg_listen_loop():
    """
    Background task: connect to PostgreSQL LISTEN/NOTIFY channels and
    broadcast incoming notifications to all connected WebSocket clients.

    Channels used:
      - debate_round_inserted   payload: {mission_id, round_number, persona, verdict, score}
      - mission_completed       payload: {mission_id, success, final_score}

    Falls back to a 2-second poll if LISTEN/NOTIFY is unavailable.
    """
    pool = await get_pool()

    # ---- LISTEN/NOTIFY path ----
    if pool is not None:
        try:
            conn: asyncpg.Connection = await pool.acquire()

            async def _on_round(connection, pid, channel, payload_str):
                try:
                    data = json.loads(payload_str)
                    await _manager.broadcast({"type": "round", **data})
                except Exception as exc:
                    logger.warning("WS round broadcast error: %s", exc)

            async def _on_mission_complete(connection, pid, channel, payload_str):
                try:
                    data = json.loads(payload_str)
                    await _manager.broadcast({"type": "mission_complete", **data})
                except Exception as exc:
                    logger.warning("WS mission_complete broadcast error: %s", exc)

            await conn.add_listener("debate_round_inserted", _on_round)
            await conn.add_listener("mission_completed", _on_mission_complete)
            logger.info("WS: PostgreSQL LISTEN/NOTIFY active")

            # Hold the connection open indefinitely
            while True:
                await asyncio.sleep(60)

        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("LISTEN/NOTIFY setup failed, falling back to poll: %s", exc)
            # Fall through to poll mode

    # ---- Poll fallback ----
    logger.info("WS: falling back to 2-second poll mode")
    last_round_id: int = 0
    last_mission_id: str = ""

    while True:
        try:
            await asyncio.sleep(2)
            if pool is None:
                continue

            async with pool.acquire() as conn:
                # New debate rounds since last seen
                new_rounds = await conn.fetch(
                    """
                    SELECT id, mission_id, round_number, persona, verdict, score
                    FROM debate_rounds
                    WHERE id > $1
                    ORDER BY id ASC
                    LIMIT 50
                    """,
                    last_round_id,
                )
                for r in new_rounds:
                    await _manager.broadcast(
                        {
                            "type": "round",
                            "mission_id": r["mission_id"],
                            "round_number": r["round_number"],
                            "persona": r["persona"],
                            "verdict": r["verdict"],
                            "score": r["score"],
                        }
                    )
                    last_round_id = max(last_round_id, r["id"])

                # Newly completed missions
                new_completed = await conn.fetch(
                    """
                    SELECT mission_id, success, final_auditor_score
                    FROM missions
                    WHERE completed_at IS NOT NULL
                      AND success IS NOT NULL
                      AND mission_id > $1
                    ORDER BY completed_at DESC
                    LIMIT 10
                    """,
                    last_mission_id,
                )
                for m in new_completed:
                    await _manager.broadcast(
                        {
                            "type": "mission_complete",
                            "mission_id": m["mission_id"],
                            "success": m["success"],
                            "final_score": m["final_auditor_score"],
                        }
                    )
                    if m["mission_id"] > last_mission_id:
                        last_mission_id = m["mission_id"]

        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("WS poll iteration error: %s", exc)


_listen_task: asyncio.Task | None = None


@app.on_event("startup")
async def start_listen_task():
    global _listen_task
    _listen_task = asyncio.create_task(_pg_listen_loop())


@app.on_event("shutdown")
async def stop_listen_task():
    if _listen_task and not _listen_task.done():
        _listen_task.cancel()
        try:
            await _listen_task
        except asyncio.CancelledError:
            pass


@app.websocket("/ws/live")
async def websocket_live(websocket: WebSocket):
    """
    Real-time mission feed. Clients receive JSON objects:
      {type: "round", mission_id, round_number, persona, verdict, score}
      {type: "mission_complete", mission_id, success, final_score}

    The connection is kept open; the server pushes updates via PostgreSQL
    LISTEN/NOTIFY (or a 2-second poll fallback).
    """
    await _manager.connect(websocket)
    try:
        # Send initial ping so client knows connection is live
        await websocket.send_json({"type": "connected", "ts": time.time()})
        # Block until client disconnects (we're push-only; client may send pings)
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                # Send keepalive ping
                await websocket.send_json({"type": "ping", "ts": time.time()})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WS session ended: %s", exc)
    finally:
        await _manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


@app.get("/health", tags=["meta"])
async def health():
    pool = await get_pool()
    db_ok = False
    if pool is not None:
        try:
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_ok = True
        except Exception:
            pass
    return {"status": "ok", "db": "connected" if db_ok else "unavailable"}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    uvicorn.run(
        "api:app",
        host="0.0.0.0",
        port=DASHBOARD_PORT,
        reload=False,
        log_level="info",
    )
