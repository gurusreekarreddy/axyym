# AXYYM — Agentic AI-Powered Scientific Research Platform

Full-stack MVP: FastAPI + LangGraph backend, Next.js frontend (chat UI, Datasets drawer, 4 palettes × light/dark, DB login, PetCompanion).

## Stack

| Layer | Technology |
|-------|-----------|
| API | FastAPI |
| Orchestration | LangGraph (7 agents) |
| Database | SQLite (WAL mode) |
| Stats | pandas + SciPy + statsmodels |
| LLM | Google AI Studio (Gemini) + Groq |
| Transport | WebSocket (wss://) + HTTP |
| Deployment | Docker + Docker Compose |

## Project Structure

```
axyym/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py          # FastAPI + WebSocket
│   │   ├── db.py            # SQLite connection + WAL + schema init
│   │   ├── schema.sql       # DDL: runs, artifacts, test_ledger, telemetry
│   │   ├── schemas.py       # Pydantic v2 contracts
│   │   ├── models.py        # LLM router (Gemini/Groq + failover)
│   │   ├── sandbox.py       # Deterministic stats executor
│   │   ├── auditor.py       # Epistemic gates
│   │   ├── agents.py        # 7 agent node functions
│   │   └── graph.py         # LangGraph state machine
│   └── requirements.txt
├── frontend/
│   ├── app/                   # Next.js App Router (page, layout, theme tokens)
│   ├── components/            # Sidebar pieces, PetCompanion, icons
│   ├── lib/                   # API + WebSocket helpers
│   └── package.json
├── docker/
│   └── Dockerfile
├── docker-compose.yml
├── .env.example
├── .gitignore
├── .github/workflows/deploy.yml
└── README.md
```

## Quick Start

### 1. Clone and configure

```bash
git clone <your-repo-url>
cd axyym
cp .env.example .env
# Edit .env and add your GEMINI_API_KEY and GROQ_API_KEY
```

### 2. Run with Docker (recommended)

```bash
docker compose up --build
```

Backend available at: `http://localhost:8000`  
API docs: `http://localhost:8000/docs`

### 3. Run locally (without Docker)

Backend:

```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Frontend (second terminal, Node 18+):

```bash
cd frontend
npm install
npm run dev
```

App: `http://localhost:3000` — register an account, then attach a CSV and send a research question.
First registered user inherits any pre-auth demo runs.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/run` | Start a research run (CSV + question) |
| GET | `/status/{run_id}` | Current run status |
| GET | `/artifact/{artifact_id}` | Fetch a JSON artifact |
| GET | `/report/{run_id}` | Final verified report (includes `background_section`, `confirmatory_section`, `exploratory_section`) |
| WS | `wss:///ws/{run_id}` | Live stream of node events |

## Model Lineup (2 API keys)

| Agent | Model | Provider |
|-------|-------|----------|
| Research Lead | gemini-helium | Google AI Studio |
| Literature | openai/gpt-oss-20b | Groq |
| Data | qwen/qwen3.8-27b | Groq |
| Hypothesis | gemini-4-hydrogen | Google AI Studio |
| Experiment | gemini-3.8-flash | Google AI Studio |
| Critic | openai/gpt-oss-120b | Groq |
| Report | gemini-helium | Google AI Studio |

Failover: Groq 429 → Gemini; Gemini 429 → Groq.

## Report Structure

Each final report (`GET /report/{run_id}`) includes:

| Section | Description |
|---------|-------------|
| **Background** | Context for the research question — text-only mode, PDF document mode, or confirmatory stats mode (variables, n, epistemic tier) |
| **Confirmatory Findings** | Statistical result (OLS coefficient, BH-FDR adjusted p, null result) or literature synthesis |
| **Exploratory Findings** | Covariate screening and exploratory notes |
| **Source Audit** | Uploaded PDF claims vs external literature agreements/contradictions |
| **Limitations** | Recorded limitations and caveats |
| **Citations** | Artifact IDs and metric keys referenced |


## Epistemic Safeguards

- Deterministic Python stats (no LLM math)
- Pre-registration lock + BH-FDR adjustment
- Causal verb ceiling (Tier 1/2 cannot claim causation)
- Z-confounder sensitivity OLS (Simpson's paradox detection)
- Verbatim abstract entailment audit
- NULL_RESULT_CONFIRMED terminal state (no infinite critique loops)
- Critic retry budget: max 2 per node

## Deployment

- **Local:** `docker compose up --build`
- **Cloud:** Connect this repo to Render, Railway, or Fly.io
- **Frontend:** Deploy Next.js separately on Vercel

## License

MIT