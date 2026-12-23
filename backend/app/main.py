"""FastAPI application: HTTP endpoints + WebSocket live stream.

Frontend contract (matches AXYYM mockup):
- POST /run            -> {run_id, status}; pipeline runs in background
- GET  /runs           -> sidebar history list
- GET  /status/{id}    -> header + breadcrumb (current_node, rows, SHA)
- GET  /artifact/{id}  -> typed JSON artifact
- GET  /report/{id}    -> final verified report
- WS   /ws/{run_id}    -> {type, request_id, payload, timestamp} envelope:
    sync_state, node_start, node_end, experiment_result, critic_result,
    audit_pass, null_result_triggered, report_complete,
    phebi_reply, run_paused, run_cancelled, error, ping
  Client -> server: user_question {text}, pause_run, cancel_run, sync_state
"""

import asyncio
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

try:
    from . import config as _config  # explicitly loads root .env + backend/.env

    from .config import log_startup_config
except Exception:
    _config = None

    def log_startup_config() -> None:  # type: ignore[no-redef]
        pass

if not os.getenv("GEMINI_API_KEY") and not os.getenv("GROQ_API_KEY"):
    print(
        "[AXYYM] WARNING: No GEMINI_API_KEY / GROQ_API_KEY loaded from .env — "
        "LLM agents will use deterministic offline fallback and literature "
        "search results will be limited. Add keys to backend .env (see .env.example).",
        flush=True,
    )

from . import models as model_mod
from .agents import detect_variables
from .auth import create_token, decode_token, get_current_user, hash_password, verify_password
from .db import (
    Base,
    SessionLocal,
    engine,
    get_latest_artifact,
    init_db,
    log_telemetry,
)
from .graph import build_graph
from .sandbox import hash_csv, run_stratified_ols, validate_csv
from .schemas import AuthResponse, LoginRequest, RegisterRequest, RunResponse, UserOut


def os_get(key: str, default: str) -> str:
    return os.getenv(key, default)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def upload_path(run_id: str) -> Path:
    base = Path(os.getenv("UPLOAD_DIR", "artifacts/uploads"))
    return base / f"{run_id}.csv"


def _extract_numeric_table_csv(pdf_bytes: bytes) -> Optional[str]:
    """Best numeric table in a PDF as CSV text, or None.

    Strict validation so prose/equation fragments are never turned into
    fake datasets: needs a clean text header row, >=5 data rows, >=2 cols,
    and >=50% numeric data cells. Uses pdfplumber ruled-table extraction.
    """
    import csv as _csv
    import io as _io

    def _is_num(x: str) -> bool:
        try:
            float(x.replace("%", "").replace(",", "").replace("$", "").strip())
            return True
        except Exception:
            return False

    try:
        import pdfplumber
    except Exception:
        return None
    best = None
    best_score = 0
    try:
        with pdfplumber.open(_io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables() or []:
                    rows = [
                        [("" if c is None else str(c)).strip() for c in row] for row in table
                    ]
                    rows = [r for r in rows if any(r)]
                    if len(rows) < 6:
                        continue
                    ncols = max(len(r) for r in rows)
                    if ncols < 2:
                        continue
                    rows = [r + [""] * (ncols - len(r)) for r in rows]
                    header, data = rows[0], [r for r in rows[1:] if any(r)]
                    if any(not h for h in header) or len(set(header)) < len(header):
                        continue
                    if sum(_is_num(h) for h in header) > len(header) // 2:
                        continue
                    if len(data) < 5:
                        continue
                    cells = [c for r in data for c in r if c != ""]
                    if not cells:
                        continue
                    numeric_ratio = sum(_is_num(c) for c in cells) / len(cells)
                    numeric_cols = sum(
                        any(_is_num(r[j]) for r in data) for j in range(ncols)
                    )
                    if numeric_ratio < 0.5 or numeric_cols < 1:
                        continue
                    score = len(data) * ncols * numeric_ratio
                    if score > best_score:
                        best, best_score = rows, score
    except Exception:
        return None
    if best is None:
        return None
    out = _io.StringIO()
    _csv.writer(out).writerows(best)
    return out.getvalue()


app = FastAPI(title="AXYYM Backend", version="0.1.0")

# Frontend origins: comma-separated CORS_ORIGINS env var, default localhost:3000
_cors_origins = os.getenv("CORS_ORIGINS", "")
_allow_origins = [o.strip() for o in _cors_origins.split(",") if o.strip()] or [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    try:
        log_startup_config()
    except Exception:
        pass
    Base.metadata.create_all(bind=engine)
    init_db()


@app.get("/")
async def root():
    return {
        "service": "AXYYM Backend",
        "status": "ok",
        "docs": "/docs",
        "endpoints": ["POST /run", "GET /runs", "GET /status/{run_id}", "GET /artifact/{id}", "GET /report/{run_id}", "WS /ws/{run_id}"],
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# WebSocket connection manager
# ---------------------------------------------------------------------------

class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, List[WebSocket]] = {}
        self.heartbeat_interval = int(os_get("WS_HEARTBEAT_SECONDS", "20"))

    async def connect(self, websocket: WebSocket, run_id: str):
        await websocket.accept()
        self.active_connections.setdefault(run_id, []).append(websocket)
        asyncio.create_task(self._heartbeat(websocket, run_id))

    def disconnect(self, websocket: WebSocket, run_id: str):
        if run_id in self.active_connections:
            self.active_connections[run_id] = [
                ws for ws in self.active_connections[run_id] if ws != websocket
            ]
            if not self.active_connections[run_id]:
                del self.active_connections[run_id]

    async def _heartbeat(self, websocket: WebSocket, run_id: str):
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            try:
                await websocket.send_json(
                    {
                        "type": "ping",
                        "run_id": run_id,
                        "request_id": str(uuid.uuid4()),
                        "payload": {},
                        "timestamp": utc_now(),
                    }
                )
            except Exception:
                self.disconnect(websocket, run_id)
                break

    async def broadcast(self, run_id: str, message: Dict[str, Any]):
        if run_id not in self.active_connections:
            return
        dead = []
        for ws in list(self.active_connections[run_id]):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, run_id)


manager = ConnectionManager()
_background_tasks = set()


async def _emit(run_id: str, msg_type: str, payload: Dict[str, Any], request_id: Optional[str] = None):
    await manager.broadcast(
        run_id,
        {
            "type": msg_type,
            "run_id": run_id,
            "request_id": request_id or str(uuid.uuid4()),
            "payload": payload,
            "timestamp": utc_now(),
        },
    )


def _telemetry(run_id: str, node: str, event_type: str):
    db = SessionLocal()
    try:
        log_telemetry(db, run_id, node, event_type)
    except Exception:
        db.rollback()
    finally:
        db.close()


def _update_run(run_id: str, **fields: Any):
    if not fields:
        return
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE runs SET {sets} WHERE run_id = :run_id"), {**fields, "run_id": run_id})
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Status payload shared by /status, /runs, sync_state
# ---------------------------------------------------------------------------

NODE_ORDER = ["research_lead", "literature", "data", "hypothesis", "experiment", "critic", "report"]
NODE_LABELS = {
    "research_lead": "Lead",
    "literature": "Literature",
    "data": "Data",
    "hypothesis": "Hypothesis",
    "experiment": "Experiment",
    "critic": "Critic",
    "report": "Report",
}


def _run_status_payload(run_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT run_id, research_question, csv_filename, csv_hash, csv_schema, "
                "max_retries, status, null_result_confirmed, created_at, completed_at "
                "FROM runs WHERE run_id = :id"
            ),
            {"id": run_id},
        ).fetchone()
        if not row:
            return None
        schema = {}
        try:
            schema = json.loads(row[4]) if row[4] else {}
        except Exception:
            schema = {}
        artifacts = db.execute(
            text("SELECT writer, MAX(version) FROM artifacts WHERE run_id = :id GROUP BY writer"),
            {"id": run_id},
        ).fetchall()
        artifact_versions = {r[0]: r[1] for r in artifacts}
        tele = db.execute(
            text(
                "SELECT node, event_type FROM telemetry WHERE run_id = :id "
                "ORDER BY timestamp, event_id"
            ),
            {"id": run_id},
        ).fetchall()
        completed_nodes: List[str] = []
        current_node: Optional[str] = None
        for node_name, event_type in tele:
            if event_type == "node_end" and node_name not in completed_nodes:
                completed_nodes.append(node_name)
            current_node = node_name
        if row[6] == "complete":
            current_node = "report"
            if "report" not in completed_nodes:
                completed_nodes.append("report")
        elif row[6] == "pending" and not tele:
            current_node = None
        elif current_node is None and artifact_versions:
            for n in NODE_ORDER:
                if n in artifact_versions:
                    current_node = n

        return {
            "run_id": row[0],
            "title": row[1],
            "research_question": row[1],
            "csv_filename": row[2],
            "csv_hash": row[3],
            "rows": schema.get("rows"),
            "columns": schema.get("columns") or [],
            "max_retries": row[5],
            "status": row[6],
            "null_result_confirmed": bool(row[7]),
            "created_at": row[8],
            "completed_at": row[9],
            "current_node": current_node,
            "completed_nodes": completed_nodes,
            "artifact_versions": artifact_versions,
        }
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------

def _merge_into(final: Dict[str, Any], update: Dict[str, Any]):
    for key, value in (update or {}).items():
        if key in ("completed_nodes", "unresolved_limitations") and isinstance(value, list):
            cur = final.setdefault(key, [])
            for item in value:
                if item not in cur:
                    cur.append(item)
        elif key in ("artifact_versions", "retry_counts") and isinstance(value, dict):
            final.setdefault(key, {}).update(value)
        else:
            final[key] = value


async def run_pipeline(run_id: str, research_question: str, csv_path: str, csv_hash: str, csv_schema: dict, document_context: str = "", file_type: str = "csv"):
    _update_run(run_id, status="running")
    _telemetry(run_id, "research_lead", "node_start")

    initial_state: Dict[str, Any] = {
        "run_id": run_id,
        "research_question": research_question,
        "csv_path": csv_path,
        "text_only": not csv_path,
        "document_context": document_context,
        "file_type": file_type,
        "research_mode": (
            "stats" if csv_path else "literature_cross_verification" if file_type == "pdf" else "literature_synthesis"
        ),
        "csv_hash": csv_hash,
        "csv_schema": csv_schema,
        "current_node": "pending",
        "completed_nodes": [],
        "artifact_versions": {},
        "retry_counts": {},
        "max_retries": int(os_get("CRITIC_MAX_RETRIES", "2")),
        "status": "running",
        "null_result_confirmed": False,
        "unresolved_limitations": [],
    }
    final_state: Dict[str, Any] = dict(initial_state)
    final_state["completed_nodes"] = []
    final_state["artifact_versions"] = {}
    final_state["retry_counts"] = {}
    final_state["unresolved_limitations"] = []

    checkpointer = None
    try:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()
    except Exception:
        checkpointer = None

    graph = build_graph(checkpointer=checkpointer)
    events_seen = False

    try:
        async for event in graph.astream_events(
            initial_state,
            config={"configurable": {"thread_id": run_id}},
            version="v2",
        ):
            kind = event.get("event")
            name = event.get("name")
            if name not in NODE_LABELS:
                continue
            if kind == "on_chain_start":
                events_seen = True
                _telemetry(run_id, name, "node_start")
                await _emit(
                    run_id,
                    "node_start",
                    {
                        "node": name,
                        "label": NODE_LABELS[name],
                        "current_node": name,
                        "completed_nodes": list(final_state.get("completed_nodes") or []),
                    },
                )
            elif kind == "on_chain_end":
                events_seen = True
                output = (event.get("data") or {}).get("output") or {}
                if isinstance(output, dict):
                    _merge_into(final_state, output)
                _telemetry(run_id, name, "node_end")
                await _emit(
                    run_id,
                    "node_end",
                    {
                        "node": name,
                        "label": NODE_LABELS[name],
                        "current_node": name,
                        "artifact_id": output.get("last_artifact_id") if isinstance(output, dict) else None,
                        "completed_nodes": list(final_state.get("completed_nodes") or []),
                    },
                )
                if isinstance(output, dict):
                    if name == "hypothesis" and output.get("test_spec_hash"):
                        _telemetry(run_id, name, "audit_pass")
                        await _emit(
                            run_id,
                            "audit_pass",
                            {
                                "node": name,
                                "message": output.get("hypothesis_text") or "Hypotheses locked (CONFIRMATORY).",
                                "test_spec_hash": output.get("test_spec_hash"),
                            },
                        )
                    if name == "experiment" and output.get("experiment_result"):
                        await _emit(run_id, "experiment_result", output["experiment_result"])
                    if name == "critic" and output.get("critic_result"):
                        await _emit(run_id, "critic_result", output["critic_result"])
                        if output.get("null_result_confirmed"):
                            _telemetry(run_id, name, "null_result_triggered")
                            await _emit(
                                run_id,
                                "null_result_triggered",
                                {"node": name, "message": "NULL_RESULT_CONFIRMED"},
                            )
    except Exception as exc:
        _update_run(run_id, status="failed", completed_at=utc_now())
        _telemetry(run_id, str(final_state.get("current_node") or "pipeline"), "node_end")
        await _emit(run_id, "error", {"message": str(exc)[:500]})
        return

    # Reconcile from DB if event stream names differed in this LangGraph version
    if not events_seen or not final_state.get("completed_nodes"):
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT artifact_id, writer, payload FROM artifacts "
                    "WHERE run_id = :id ORDER BY timestamp, artifact_id"
                ),
                {"id": run_id},
            ).fetchall()
        finally:
            db.close()
        for artifact_id, writer, payload_json in rows:
            if writer not in (final_state.get("completed_nodes") or []):
                final_state.setdefault("completed_nodes", []).append(writer)
            await _emit(
                run_id,
                "node_end",
                {"node": writer, "label": NODE_LABELS.get(writer, writer), "artifact_id": artifact_id},
            )
            try:
                payload = json.loads(payload_json or "{}")
            except Exception:
                payload = {}
            if writer == "experiment":
                res = payload.get("results") or {}
                await _emit(
                    run_id,
                    "experiment_result",
                    {
                        "heading": "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE",
                        "message": final_state.get("hypothesis_text") or "Experiment complete.",
                        "artifact_id": artifact_id,
                        "result": {
                            "model": "OLS Regression",
                            "n": res.get("n"),
                            "dependent": res.get("dependent_var"),
                            "independent": (res.get("independent_vars") or [None])[0],
                            "coefficient": res.get("coefficient"),
                            "ci": res.get("ci"),
                            "p_value": res.get("p_value"),
                            "p_fdr": res.get("adjusted_p_bh"),
                            "adjusted_p_bh": res.get("adjusted_p_bh"),
                            "confounders": res.get("confounders") or [],
                        },
                    },
                )
            if writer == "critic":
                await _emit(
                    run_id,
                    "critic_result",
                    {
                        "heading": "AXYYM RESEARCH ENGINE / CRITIC & AUDITOR",
                        "message": payload.get("feedback", ""),
                        "artifact_id": artifact_id,
                        "verdict": payload.get("verdict"),
                        "methodology_valid": payload.get("methodology_valid"),
                        "effect_significant": payload.get("effect_significant"),
                        "suspected_confounder": payload.get("suspected_confounder"),
                    },
                )
                if payload.get("null_result_confirmed") or (
                    payload.get("methodology_valid") and not payload.get("effect_significant")
                ):
                    final_state["null_result_confirmed"] = True

    # Final status from DB (report artifact present => complete)
    db = SessionLocal()
    try:
        report_row = db.execute(
            text(
                "SELECT artifact_id FROM artifacts WHERE run_id = :id "
                "AND writer = 'report' ORDER BY version DESC LIMIT 1"
            ),
            {"id": run_id},
        ).fetchone()
    finally:
        db.close()

    null_confirmed = bool(final_state.get("null_result_confirmed"))
    if report_row:
        _update_run(
            run_id,
            status="complete",
            completed_at=utc_now(),
            null_result_confirmed=1 if null_confirmed else 0,
        )
        await _emit(
            run_id,
            "report_complete",
            {
                "status": "complete",
                "null_result_confirmed": null_confirmed,
                "report_url": f"/report/{run_id}",
                "artifact_id": report_row[0],
            },
        )
    else:
        _update_run(run_id, status="partial", completed_at=utc_now())
        await _emit(
            run_id,
            "report_complete",
            {"status": "partial", "null_result_confirmed": null_confirmed, "report_url": f"/report/{run_id}"},
        )


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

def _require_run_owner(run_id: str, user_id: str):
    """404 unless the run exists and belongs to this user (per-user history)."""
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT user_id FROM runs WHERE run_id = :id"), {"id": run_id}
        ).fetchone()
    finally:
        db.close()
    if not row or row[0] != user_id:
        raise HTTPException(status_code=404, detail="Run not found")


@app.post("/auth/register", response_model=AuthResponse)
async def register(payload: RegisterRequest):
    email = payload.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Invalid email address")
    user_id = str(uuid.uuid4())
    db = SessionLocal()
    try:
        existing = db.execute(
            text("SELECT user_id FROM users WHERE email = :email"), {"email": email}
        ).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Email already registered")
        user_count = db.execute(text("SELECT COUNT(*) FROM users")).fetchone()[0]
        db.execute(
            text(
                "INSERT INTO users (user_id, name, email, password_hash, created_at) "
                "VALUES (:user_id, :name, :email, :password_hash, :created_at)"
            ),
            {
                "user_id": user_id,
                "name": payload.name.strip(),
                "email": email,
                "password_hash": hash_password(payload.password),
                "created_at": utc_now(),
            },
        )
        if int(user_count) == 0:
            # First account inherits any pre-auth demo runs
            db.execute(
                text("UPDATE runs SET user_id = :user_id WHERE user_id IS NULL"),
                {"user_id": user_id},
            )
        db.commit()
    finally:
        db.close()
    token = create_token(user_id, email)
    return AuthResponse(
        access_token=token,
        user=UserOut(user_id=user_id, name=payload.name.strip(), email=email),
    )


@app.post("/auth/login", response_model=AuthResponse)
async def login(payload: LoginRequest):
    email = payload.email.strip().lower()
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT user_id, name, email, password_hash FROM users WHERE email = :email"
            ),
            {"email": email},
        ).fetchone()
    finally:
        db.close()
    if not row or not verify_password(payload.password, row[3]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = create_token(row[0], row[2])
    return AuthResponse(
        access_token=token,
        user=UserOut(user_id=row[0], name=row[1], email=row[2]),
    )


@app.get("/welcome")
async def welcome(current_user: Dict[str, Any] = Depends(get_current_user)):
    """AI-generated welcome message addressed to the logged-in user."""
    import random

    name = current_user.get("name") or current_user.get("email") or "Researcher"
    try:
        llm = model_mod.get_phebi_llm()
        prompt = (
            f"Write a short, friendly, one-sentence welcome message for a user named {name} "
            f"who is starting a scientific research session on AXYYM. "
            f"Mention their name and encourage them to ask a research question. "
            f"Keep it under 30 words. No markdown, just plain text."
        )
        response = await asyncio.wait_for(
            asyncio.to_thread(llm.invoke, prompt), timeout=15
        )
        content = getattr(response, "content", response)
        if isinstance(content, list):
            content = "".join(
                b.get("text", "") if isinstance(b, dict) else str(b) for b in content
            )
        message = str(content).strip()[:200]
        if not message:
            raise ValueError("empty response")
        return {"message": message, "name": name}
    except Exception:
        fallbacks = [
            f"Welcome back, {name}! Ready to explore some data?",
            f"Hello {name}! What research question shall we tackle today?",
            f"Hi {name}! Your next discovery is waiting — ask away.",
            f"Welcome, {name}! Let's turn questions into insights.",
            f"Greetings {name}! What shall we investigate together?",
        ]
        return {"message": random.choice(fallbacks), "name": name}


@app.post("/run", response_model=RunResponse)
async def start_run(
    research_question: str = Form(...),
    csv_file: Optional[UploadFile] = File(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Start a research run and launch the pipeline.

    File routing by extension:
    - .csv  -> saved binary to artifacts/uploads/{run_id}.csv, stats sandbox
    - .pdf  -> text extracted into document_context, live literature
               cross-verification mode (never passed to pd.read_csv)
    - none  -> text-only literature synthesis mode
    """
    run_id = str(uuid.uuid4())
    dest = upload_path(run_id)  # .../{run_id}.csv
    has_file = bool(csv_file is not None and getattr(csv_file, "filename", None))
    original_name = (csv_file.filename or "") if has_file else ""
    lower_name = original_name.lower()
    is_pdf = lower_name.endswith(".pdf")
    is_csv = lower_name.endswith(".csv") or lower_name.endswith(".tsv")

    document_context = ""
    file_type = "none"
    csv_filename_db = original_name or "text_only"
    dest_path_str = ""

    if has_file and not (is_pdf or is_csv):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{original_name}'. Upload a .csv or .pdf file.",
        )

    if has_file:
        data = await csv_file.read()
        max_bytes = int(os_get("MAX_CSV_MB", "10")) * 1024 * 1024
        if len(data) > max_bytes:
            raise HTTPException(status_code=400, detail=f"File exceeds {os_get('MAX_CSV_MB', '10')} MB")
        dest.parent.mkdir(parents=True, exist_ok=True)

        if is_pdf:
            file_type = "pdf"
            pdf_dest = dest.with_suffix(".pdf")
            with open(pdf_dest, "wb") as f:
                f.write(data)
            try:
                import io

                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(data))
                parts = []
                for page in reader.pages:
                    try:
                        parts.append(page.extract_text() or "")
                    except Exception:
                        continue
                document_context = "\n".join(parts)[:60000].strip()
                pdf_pages = len(reader.pages)
            except Exception as exc:
                pdf_dest.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail=f"Could not read PDF: {str(exc)[:300]}")
            if not document_context:
                pdf_dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=400,
                    detail="No readable text found in PDF (scanned/image-only PDFs are not supported).",
                )
            csv_info = {
                "columns": [],
                "dtypes": {},
                "rows": 0,
                "text_only": True,
                "file_type": "pdf",
                "pdf_pages": pdf_pages,
                "document_context": document_context[:4000],
            }
            # PDF-first-class upgrade: if the PDF contains a real numeric
            # table, also materialize it as a CSV dataset so the stats
            # pipeline (descriptive stats, OLS, BH-FDR) runs on it too.
            # Prose/equation PDFs simply stay in document mode below.
            table_csv = _extract_numeric_table_csv(data)
            if table_csv is not None:
                try:
                    with open(dest, "w", encoding="utf-8", newline="") as f:
                        f.write(table_csv)
                    table_info = validate_csv(str(dest.resolve()))
                except Exception:
                    dest.unlink(missing_ok=True)
                else:
                    csv_info = {
                        **table_info,
                        "file_type": "pdf",
                        "text_only": False,
                        "pdf_pages": pdf_pages,
                        "document_context": document_context[:4000],
                        "pdf_table_extracted": True,
                    }
                    dest_path_str = str(dest.resolve())
            file_hash = hashlib.sha256(data).hexdigest()
        else:
            file_type = "csv"
            with open(dest, "wb") as f:
                f.write(data)
            try:
                csv_info = validate_csv(str(dest.resolve()))
            except ValueError as exc:
                dest.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail=str(exc))
            csv_info = {**csv_info, "file_type": "csv"}
            file_hash = hash_csv(str(dest.resolve()))
            dest_path_str = str(dest.resolve())
    else:
        csv_info = {"columns": [], "dtypes": {}, "rows": 0, "text_only": True, "file_type": "none"}
        file_hash = hashlib.sha256(research_question.encode("utf-8")).hexdigest()

    now = utc_now()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO runs (run_id, user_id, research_question, csv_filename, csv_hash, "
                "csv_schema, max_retries, status, created_at) VALUES (:run_id, :user_id, :question, "
                ":filename, :hash, :schema, :retries, :status, :created)"
            ),
            {
                "run_id": run_id,
                "user_id": current_user["user_id"],
                "question": research_question,
                "filename": csv_filename_db,
                "hash": file_hash,
                "schema": json.dumps(csv_info),
                "retries": int(os_get("CRITIC_MAX_RETRIES", "2")),
                "status": "pending",
                "created": now,
            },
        )
        db.commit()
    finally:
        db.close()

    task = asyncio.create_task(
        run_pipeline(
            run_id, research_question, dest_path_str, file_hash, csv_info,
            document_context=document_context, file_type=file_type,
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    return RunResponse(run_id=run_id, status="pending")


@app.get("/runs")
async def list_runs(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Sidebar history: only the logged-in user's runs, newest first."""
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT run_id FROM runs WHERE user_id = :user_id "
                "ORDER BY created_at DESC LIMIT 100"
            ),
            {"user_id": current_user["user_id"]},
        ).fetchall()
    finally:
        db.close()
    result = []
    for (rid,) in rows:
        payload = _run_status_payload(rid)
        if payload:
            result.append(payload)
    return result


@app.get("/status/{run_id}")
async def get_status(run_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    _require_run_owner(run_id, current_user["user_id"])
    payload = _run_status_payload(run_id)
    if not payload:
        raise HTTPException(status_code=404, detail="Run not found")
    return payload


@app.get("/artifact/{artifact_id}")
async def get_artifact(artifact_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT a.payload, a.writer, a.version, a.verified_by_python "
                "FROM artifacts a JOIN runs r ON r.run_id = a.run_id "
                "WHERE a.artifact_id = :id AND r.user_id = :user_id"
            ),
            {"id": artifact_id, "user_id": current_user["user_id"]},
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Artifact not found")
        return {
            "artifact_id": artifact_id,
            "writer": row[1],
            "version": row[2],
            "verified_by_python": bool(row[3]),
            "payload": json.loads(row[0]),
        }
    finally:
        db.close()


@app.get("/report/{run_id}")
async def get_report(run_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    _require_run_owner(run_id, current_user["user_id"])
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT payload FROM artifacts WHERE run_id = :id AND writer = 'report' "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"id": run_id},
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Report not found")
        payload = json.loads(row[0])
        # Badge fields for the frontend Final Report card
        exp_row = db.execute(
            text(
                "SELECT registration_tier, epistemic_tier, payload FROM artifacts "
                "WHERE run_id = :id AND writer = 'experiment' "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"id": run_id},
        ).fetchone()
        registration_tier = exp_row[0] if exp_row else None
        epistemic_tier = exp_row[1] if exp_row else None
        exp_status = None
        if exp_row and exp_row[2]:
            try:
                exp_status = (json.loads(exp_row[2]).get("results") or {}).get("status")
            except Exception:
                exp_status = None
        critic_row = db.execute(
            text(
                "SELECT payload FROM artifacts WHERE run_id = :id AND writer = 'critic' "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"id": run_id},
        ).fetchone()
        critic_methodology_valid = None
        if critic_row and critic_row[0]:
            try:
                critic_methodology_valid = json.loads(critic_row[0]).get("methodology_valid")
            except Exception:
                critic_methodology_valid = None
        # A failed experiment / invalid methodology can never be CONFIRMATORY
        failed = exp_status == "error" or critic_methodology_valid is False
        null_confirmed = bool(payload.get("null_result_confirmed"))
        if null_confirmed and not failed:
            badge = "NULL_RESULT_CONFIRMED"
        elif failed:
            badge = "INCOMPLETE"
        elif registration_tier:
            badge = str(registration_tier).upper()
        else:
            badge = "CONFIRMATORY"
        return {
            "run_id": run_id,
            "markdown": payload.get("markdown", ""),
            "artifact_citations": payload.get("artifact_citations", []),
            "unresolved_limitations": payload.get("unresolved_limitations", []),
            "confirmatory_section": payload.get("confirmatory_section", ""),
            "exploratory_section": payload.get("exploratory_section", ""),
            "background_section": payload.get("background_section", ""),
            "null_result_confirmed": null_confirmed,
            "registration_tier": registration_tier,
            "epistemic_tier": epistemic_tier,
            "experiment_status": exp_status,
            "badge": badge,
        }
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Follow-up helpers (mockup: Simpson's paradox question, Phebi questions)
# ---------------------------------------------------------------------------

AGE_BINS = [["18-35", 18, 35], ["36-55", 36, 55], ["56+", 56, None]]


def _stratified_followup(run_id: str, question: str) -> Dict[str, Any]:
    csv_file = upload_path(run_id)
    status_payload = _run_status_payload(run_id) or {}
    columns = status_payload.get("columns") or []
    age_col = next((c for c in columns if c.lower() == "age"), None)
    if age_col is None:
        age_col = next((c for c in columns if "age" in c.lower()), None)

    db = SessionLocal()
    try:
        hyp = get_latest_artifact(db, run_id, "hypothesis")
        exp = get_latest_artifact(db, run_id, "experiment")
    finally:
        db.close()

    dependent = ""
    independent = ""
    for art in (hyp, exp):
        if not art:
            continue
        p = art.get("payload") or {}
        spec = p.get("test_spec") or {}
        dependent = dependent or spec.get("dependent_variable") or ""
        indep_list = spec.get("independent_variables") or []
        independent = independent or (indep_list[0] if indep_list else "")
        hyps = p.get("hypotheses") or []
        if hyps:
            dependent = dependent or hyps[0].get("dependent_var", "")
            independent = independent or hyps[0].get("independent_var", "")
        res = p.get("results") or {}
        dependent = dependent or res.get("dependent_var", "")
        if res.get("independent_vars"):
            independent = independent or res["independent_vars"][0]
    if not dependent or not independent:
        dependent, independent = detect_variables(columns)

    base = {
        "heading": "AXYYM RESEARCH ENGINE / CRITIC & AUDITOR",
        "dependent_var": dependent,
        "independent_var": independent,
        "stratum_col": age_col,
    }
    if age_col is None:
        return {
            **base,
            "message": "No age column found in this dataset, so I cannot stratify by age cohort. Check the CSV columns.",
            "simpson_present": False,
            "homogeneous": False,
            "cohorts": [],
        }
    if not csv_file.exists():
        return {
            **base,
            "message": "Uploaded CSV not found for this run; cannot run the stratification check.",
            "simpson_present": False,
            "homogeneous": False,
            "cohorts": [],
        }

    res = run_stratified_ols(str(csv_file.resolve()), dependent, independent, age_col, AGE_BINS)
    if res.get("status") != "ok":
        return {
            **base,
            "message": f"Stratification check failed: {res.get('message', 'unknown error')}",
            "simpson_present": False,
            "homogeneous": False,
            "cohorts": [],
        }

    cohorts = res.get("cohorts") or []
    signs = []
    for c in cohorts:
        coef = c.get("coefficient")
        if coef is None:
            continue
        signs.append(1 if float(coef) > 0 else -1 if float(coef) < 0 else 0)
    signs = [s for s in signs if s != 0]
    homogeneous = bool(signs) and all(s == signs[0] for s in signs)
    simpson = bool(signs) and not homogeneous and len(cohorts) >= 2
    label = str(independent).capitalize() or "Effect"
    if homogeneous:
        message = (
            f"Stratification check complete. {label} effect is homogeneous across "
            "all age cohorts (18–35, 36–55, 56+). Simpson's paradox: Not present."
        )
    else:
        message = (
            f"Stratification check complete. {label} effect direction differs across "
            "age cohorts (18–35, 36–55, 56+). Simpson's paradox: Present — review "
            "subgroup effects before concluding."
        )
    _telemetry(run_id, "critic", "audit_pass")
    return {
        **base,
        "message": message,
        "simpson_present": simpson,
        "homogeneous": homogeneous,
        "cohorts": cohorts,
        "overall": res.get("overall"),
    }


_CANNED_PHEBI = [
    (
        ("p-value", "p value", "pvalue"),
        "It's like a surprise score — low means the result probably isn't just luck!",
        "thinking",
    ),
    (
        ("bh-fdr", "fdr", "false positive", "multiple test"),
        "BH-FDR checks many tests at once so one lucky result doesn't fool us. Adjusted p is the safer number to read.",
        "thinking",
    ),
    (
        ("confounder", "confound"),
        "A confounder is a third thing that influences both sides and can make a fake connection look real. We test it with an extra regression.",
        "concerned",
    ),
    (
        ("causal", "causes", "cause"),
        "This dataset is observational, so we say 'associated with' — not 'causes'. Causation needs a stronger design.",
        "thinking",
    ),
    (
        ("null", "not significant", "no effect"),
        "No significant effect can still be good science — it means the method was clean and the answer is simply 'not detected here'.",
        "celebrating",
    ),
    (
        ("ols", "regression", "coefficient", "beta"),
        "OLS draws the best straight line through the data. The coefficient says how much the outcome changes for a one-unit increase in the predictor.",
        "thinking",
    ),
    (
        ("correlation", "correlat"),
        "Correlation just says two things move together — it doesn't say one causes the other.",
        "thinking",
    ),
]


def _phebi_context_line(run_id: str) -> str:
    db = SessionLocal()
    try:
        exp = get_latest_artifact(db, run_id, "experiment")
    finally:
        db.close()
    if not exp:
        return "I'm watching this run. Ask me about p-values, BH-FDR, confounders, or null results!"
    res = (exp.get("payload") or {}).get("results") or {}
    if res.get("status") == "skipped":
        return ("No tabular dataset attached — running literature audit and "
                "Critic check instead. Attach a CSV for OLS / BH-FDR statistics.")
    if res.get("status") != "ok":
        return "The experiment hit a problem — Phebi is watching the Critic handle it."
    indep = (res.get("independent_vars") or ["the predictor"])[0]
    dep = res.get("dependent_var") or "the outcome"
    adj = res.get("adjusted_p_bh", res.get("p_value"))
    return (
        f"In this run, {indep} is associated with {dep} "
        f"(BH-FDR adjusted p = {adj}). Ask me about p-values, BH-FDR, confounders, or Simpson's paradox!"
    )


async def _phebi_reply(run_id: str, text: str) -> Dict[str, Any]:
    q = (text or "").lower()
    for keys, reply, mood in _CANNED_PHEBI:
        if any(k in q for k in keys):
            return {"text": reply, "reply": reply, "mood": mood}
    # Best-effort fast LLM (Phase-2 Phebi brain), deterministic fallback after
    try:
        llm = model_mod.get_phebi_llm()
        prompt = (
            "You are Phebi, a friendly helper. Answer in ONE simple sentence, "
            f"no jargon: {text}"
        )
        response = await asyncio.wait_for(
            asyncio.to_thread(llm.invoke, prompt), timeout=12
        )
        content = getattr(response, "content", response)
        if isinstance(content, list):
            content = "".join(
                b.get("text", "") if isinstance(b, dict) else str(b) for b in content
            )
        reply = str(content).strip()[:500]
        if reply:
            return {"text": reply, "reply": reply, "mood": "thinking"}
    except Exception:
        pass
    reply = await asyncio.to_thread(_phebi_context_line, run_id)
    return {"text": reply, "reply": reply, "mood": "idle"}


# ---------------------------------------------------------------------------
# WebSocket replay (client connects after POST /run, may miss early events)
# ---------------------------------------------------------------------------

def _experiment_ws_payload(artifact_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    res = payload.get("results") or {}
    indep = (res.get("independent_vars") or [None])[0]
    return {
        "heading": "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE",
        "message": (
            f"Preregistered Confirmatory Hypotheses locked "
            f"(H₀: β₁ = 0, H₁: β₁ ≠ 0) — {indep} → {res.get('dependent_var')}."
        ),
        "artifact_id": artifact_id,
        "result": {
            "model": "OLS Regression",
            "n": res.get("n"),
            "dependent": res.get("dependent_var"),
            "independent": indep,
            "coefficient": res.get("coefficient"),
            "ci": res.get("ci"),
            "p_value": res.get("p_value"),
            "p_fdr": res.get("adjusted_p_bh"),
            "adjusted_p_bh": res.get("adjusted_p_bh"),
            "adjusted_p_bonferroni": res.get("adjusted_p_bonferroni"),
            "confounders": res.get("confounders") or [],
        },
    }


def _critic_ws_payload(artifact_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "heading": "AXYYM RESEARCH ENGINE / CRITIC & AUDITOR",
        "message": payload.get("feedback", ""),
        "artifact_id": artifact_id,
        "verdict": payload.get("verdict"),
        "methodology_valid": payload.get("methodology_valid"),
        "effect_significant": payload.get("effect_significant"),
        "suspected_confounder": payload.get("suspected_confounder"),
        "confounder_collapsed": bool(payload.get("confounder_collapsed")),
        "null_result_confirmed": bool(payload.get("null_result_confirmed")),
    }


async def _replay_run(websocket: WebSocket, run_id: str):
    """Replay telemetry + latest experiment/critic cards on (re)connect.

    Frontend should de-duplicate experiment_result/critic_result by
    payload.artifact_id (a live broadcast can rarely race the replay).
    """
    db = SessionLocal()
    try:
        tele_rows = db.execute(
            text(
                "SELECT node, event_type FROM telemetry WHERE run_id = :id "
                "ORDER BY timestamp, event_id"
            ),
            {"id": run_id},
        ).fetchall()
        exp = get_latest_artifact(db, run_id, "experiment")
        critic = get_latest_artifact(db, run_id, "critic")
    finally:
        db.close()

    try:
        for node_name, event_type in tele_rows:
            if event_type in ("node_start", "node_end", "audit_pass", "null_result_triggered"):
                await websocket.send_json(
                    {
                        "type": event_type,
                        "run_id": run_id,
                        "request_id": str(uuid.uuid4()),
                        "payload": {
                            "node": node_name,
                            "label": NODE_LABELS.get(node_name, node_name),
                            "current_node": node_name,
                        },
                        "timestamp": utc_now(),
                    }
                )
        if exp and (exp.get("payload") or {}).get("results", {}).get("status") == "ok":
            await websocket.send_json(
                {
                    "type": "experiment_result",
                    "run_id": run_id,
                    "request_id": str(uuid.uuid4()),
                    "payload": _experiment_ws_payload(exp["artifact_id"], exp["payload"]),
                    "timestamp": utc_now(),
                }
            )
        if critic:
            await websocket.send_json(
                {
                    "type": "critic_result",
                    "run_id": run_id,
                    "request_id": str(uuid.uuid4()),
                    "payload": _critic_ws_payload(critic["artifact_id"], critic["payload"]),
                    "timestamp": utc_now(),
                }
            )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------

@app.websocket("/ws/{run_id}")
async def websocket_stream(websocket: WebSocket, run_id: str):
    # Auth: ?token=<JWT from /auth/login or /auth/register>, run must belong to user
    token = websocket.query_params.get("token") or ""
    try:
        ws_payload = decode_token(token)
    except Exception:
        await websocket.close(code=4401)
        return
    db = SessionLocal()
    try:
        owner_row = db.execute(
            text("SELECT user_id FROM runs WHERE run_id = :id"), {"id": run_id}
        ).fetchone()
    finally:
        db.close()
    if not owner_row or owner_row[0] != str(ws_payload.get("sub") or ""):
        await websocket.close(code=4403)
        return
    await manager.connect(websocket, run_id)
    try:
        sync_payload = _run_status_payload(run_id) or {"status": "connected"}
        await websocket.send_json(
            {
                "type": "sync_state",
                "run_id": run_id,
                "request_id": str(uuid.uuid4()),
                "payload": sync_payload,
                "timestamp": utc_now(),
            }
        )
        await _replay_run(websocket, run_id)

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            payload_in = data.get("payload") if isinstance(data.get("payload"), dict) else {}
            request_id = data.get("request_id") or payload_in.get("request_id") or str(uuid.uuid4())

            if msg_type in ("ping", "pong"):
                continue

            if msg_type == "sync_state":
                fresh = _run_status_payload(run_id) or {"status": "connected"}
                await websocket.send_json(
                    {
                        "type": "sync_state",
                        "run_id": run_id,
                        "request_id": request_id,
                        "payload": fresh,
                        "timestamp": utc_now(),
                    }
                )

            elif msg_type == "user_question":
                text_q = data.get("text") or payload_in.get("text") or ""
                q_low = str(text_q).lower()
                if any(
                    k in q_low for k in ("simpson", "stratifi", "age cohort", "subgroup")
                ):
                    result_payload = await asyncio.to_thread(
                        _stratified_followup, run_id, str(text_q)
                    )
                    await _emit(run_id, "critic_result", result_payload, request_id=request_id)
                else:
                    reply_payload = await _phebi_reply(run_id, str(text_q))
                    await _emit(run_id, "phebi_reply", reply_payload, request_id=request_id)

            elif msg_type == "pause_run":
                await _emit(run_id, "run_paused", {}, request_id=request_id)

            elif msg_type == "cancel_run":
                _update_run(run_id, status="failed", completed_at=utc_now())
                await _emit(run_id, "run_cancelled", {}, request_id=request_id)

    except WebSocketDisconnect:
        manager.disconnect(websocket, run_id)
    except Exception as exc:
        try:
            await websocket.send_json(
                {
                    "type": "error",
                    "run_id": run_id,
                    "request_id": str(uuid.uuid4()),
                    "payload": {"message": str(exc)[:500]},
                    "timestamp": utc_now(),
                }
            )
        except Exception:
            pass
        manager.disconnect(websocket, run_id)