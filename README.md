# AXYYM — Agentic AI-Powered Scientific Research Platform

A 7-agent research engine that turns a question (+ optional CSV/PDF) into a structured, audited report — with deterministic statistics and **no LLM-generated math**.
**Live demo:** https://gurusreekarreddy-axyym.pages.dev · **API:** https://axyym-demo.duckdns.org/docs

<!-- TODO: add screenshot of live report view -->

## Why AXYYM? Epistemic Safeguards

| Failure mode | AXYYM safeguard | Where in code |
|---|---|---|
| Hallucinated math | All regressions, p-values, and CIs execute deterministically in Python (`run_ols`, statsmodels); computed artifacts tagged `verified_by_python=True` | `backend/app/sandbox.py`, `agents.py` (Experiment) |
| p-hacking / HARKing | Hypothesis spec is hash-locked (`test_spec_hash`) before execution; if the spec changes, registration downgrades `CONFIRMATORY → EXPLORATORY` | `auditor.py`, `agents.py` (Hypothesis/Experiment) |
| Multiple-testing inflation | Every test is appended to `test_ledger`; Benjamini–Hochberg FDR + Bonferroni adjustments computed across all tests in the run | `agents.py` (Experiment), `auditor.py` |
| Overstated causality | Causal-verb gate: Tier 1/2 (associational) evidence cannot use causal verbs in report text | `auditor.py` (`check_causal_verb`) |
| Forced positive narrative | Explicit `NULL_RESULT_CONFIRMED` terminal state — a clean null result ends the pipeline instead of forcing a positive story; append-only versioned artifacts (`artifact_id`, `revision_of`) keep the full audit trail | `graph.py`, `db.py` (`save_artifact`) |

## 7-Agent Architecture

`Research Lead → Literature ∥ Data → Hypothesis → Experiment → Critic [PASS / REVISE, max 2 retries] → Report`

| Agent | Role |
|---|---|
| Research Lead | Scopes the question: sub-questions, keywords, candidate variables |
| Literature | Retrieves external papers for context and cross-verification |
| Data | Parses CSV/PDF, inspects schema, computes descriptive stats |
| Hypothesis | Formulates testable hypotheses and locks the test specification |
| Experiment | Runs deterministic OLS + confounder checks in the sandbox |
| Critic | Adversarially audits methodology, entailment, and null results |
| Report | Synthesizes the structured, badged final report |

## Try It in 60 Seconds

1. Open the [live demo](https://gurusreekarreddy-axyym.pages.dev) and register an account.
2. Attach [`examples/sample_data.csv`](examples/sample_data.csv) (30 synthetic rows, no PII).
3. Ask: **"Does study_hours predict exam_score after controlling for sleep_hours?"**
4. Watch the 7 agents run live (WebSocket), then read the Confirmatory/Exploratory report.

## Stack & Deployment

| Layer | Technology / Platform |
|---|---|
| Frontend | Next.js 14 → **Cloudflare Pages** (static export, `frontend/out`) |
| Backend | FastAPI + LangGraph → **AWS EC2** (Docker behind Caddy, automatic HTTPS) |
| Domain | DuckDNS (`axyym-demo.duckdns.org`) → EC2 Elastic IP |
| Database | SQLite (WAL) live on EC2; Supabase PostgreSQL schema ready (`backend/app/schema.postgres.sql`) |
| LLM | Google AI Studio (Gemini) + Groq, with failover on rate limits |
| Transport | HTTPS + WebSocket (`wss://`, live agent events) |

## Run Locally & API Reference

Requires **Python 3.11+** and **Node 20+**.

```bash
git clone https://github.com/gurusreekarreddy/axyym.git
cd axyym
cp .env.example .env   # add GEMINI_API_KEY and GROQ_API_KEY
```

**Backend:**
```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**Frontend** (second terminal):
```bash
cd frontend
npm install
npm run dev
```

App: `http://localhost:3000` — API docs: `http://localhost:8000/docs`

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/welcome` | AI welcome message for the logged-in user |
| POST | `/auth/register` · `/auth/login` | Accounts |
| POST | `/run` | Start a research run (CSV/PDF + question) |
| GET | `/status/{run_id}` · `/report/{run_id}` | Run status · final report |
| GET | `/artifact/{artifact_id}` | Fetch an artifact |
| WS | `/ws/{run_id}` | Live agent events |

**Guardrails:** never commit `.env`, `frontend/.env.local`, `node_modules/`, `.next/`, `*.db`, or access keys · run uvicorn with a **single worker** (SQLite + WebSockets) · after backend edits, verify `curl http://127.0.0.1:8000/health` returns `{"status":"ok"}`.

## Repo Structure

```text
axyym/
├── backend/app/            # FastAPI routes, LangGraph pipeline, sandbox, auditor, db
├── frontend/               # Next.js 14 UI (Cloudflare Pages static export)
├── examples/sample_data.csv
├── docker/                 # Backend & frontend Dockerfiles
├── cloudbuild.frontend.yaml
└── .env.example
```

## Current Limitations & Roadmap

- **Live today:** single-worker `uvicorn` (SQLite + WebSocket state), SQLite database and uploads on the EC2 instance disk.
- **Planned:** Supabase PostgreSQL migration (schema ready), object storage for uploads (S3 / Supabase Storage), multi-worker scaling with Redis pub/sub for WebSocket fan-out.

## License

[MIT](https://opensource.org/licenses/MIT)
