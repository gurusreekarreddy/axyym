# AXYYM — Agentic AI-Powered Scientific Research Platform

Full-stack MVP: FastAPI + LangGraph backend, Next.js frontend (chat UI, datasets drawer, DB login, PetCompanion).

## Stack

| Layer | Technology |
|-------|-----------|
| API | FastAPI |
| Orchestration | LangGraph (7 agents) |
| Database | SQLite (WAL mode) |
| Stats | pandas + SciPy + statsmodels |
| LLM | Google AI Studio (Gemini) + Groq |
| Transport | WebSocket + HTTP |
| Deployment | Docker + Docker Compose |

## Quick Start

### 1. Clone and configure
```bash
git clone <your-repo-url>
cd axyym
cp .env.example .env
# Add your GEMINI_API_KEY and GROQ_API_KEY to .env
```

### 2. Run with Docker (recommended)
```bash
docker compose up --build
```
Backend: `http://localhost:8000` — API docs: `http://localhost:8000/docs`

### 3. Run locally (without Docker)
**Backend:**
```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```
**Frontend** (second terminal, Node 18+):
```bash
cd frontend
npm install
npm run dev
```
App: `http://localhost:3000` — register an account, attach a CSV, send a research question.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/auth/register` | Register a user |
| POST | `/auth/login` | Log in |
| POST | `/run` | Start a research run (CSV + question) |
| GET | `/status/{run_id}` | Current run status |
| GET | `/artifact/{artifact_id}` | Fetch a JSON artifact |
| GET | `/report/{run_id}` | Final verified report |
| WS | `/ws/{run_id}` | Live stream of node events |

## Report Structure

Each final report includes:

| Section | Description |
|---------|-------------|
| **Background** | Context for the research question — text-only mode, PDF document mode, or confirmatory stats mode |
| **Confirmatory Findings** | Statistical result (OLS coefficient, BH-FDR adjusted p, null result) or literature synthesis |
| **Exploratory Findings** | Covariate screening and exploratory notes |
| **Source Audit** | Uploaded PDF claims vs external literature |
| **Limitations** | Recorded limitations and caveats |
| **Citations** | Artifact IDs and metric keys referenced |

## Guardrails

- Never commit `.env`, `frontend/.env.local`, `.venv/`, `node_modules/`, `.next/`, or `*.db`
- Run uvicorn with a single worker (SQLite + WebSockets)
- Export `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_WS_URL` before `npm run build`
- Verify `curl http://127.0.0.1:8000/health` returns 200 after backend edits

## Deployment

### Docker Compose (local or server)
```bash
cp .env.example .env
# Add your GEMINI_API_KEY and GROQ_API_KEY to .env
docker compose up --build
```
Backend: `http://localhost:8000` | Frontend: `http://localhost:3000`

### Cloud platforms
- **Backend:** Render, Railway, Fly.io — connect this repo, set env vars from `.env.example`
- **Frontend:** Vercel — connect the repo, set `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_WS_URL`
- **Database:** SQLite file persists in `backend/artifacts/axyym.db` (use a mounted volume on cloud)

## License

MIT
