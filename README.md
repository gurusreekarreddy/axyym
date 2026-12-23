# AXYYM — Agentic AI-Powered Scientific Research Platform

FastAPI + LangGraph backend (7 agents) and Next.js frontend. Register, attach a CSV/PDF (optional), and ask a research question — get a structured report (Background → Confirmatory/Exploratory Findings → Source Audit → Limitations → Citations).

## 🔗 Live Demo

- **App:** https://gurusreekarreddy-axyym.pages.dev
- **Backend API:** https://axyym-demo.duckdns.org (`/health`, `/docs`)

## Stack & Deployment Platforms

| Layer | Technology / Platform |
|---|---|
| Frontend | Next.js → **Cloudflare Pages** (static export) |
| Backend | FastAPI + LangGraph (7 agents) → **AWS EC2** (Docker behind Caddy, HTTPS) |
| Database | SQLite on EC2 (Supabase PostgreSQL schema included: `backend/app/schema.postgres.sql`) |
| Stats | pandas + SciPy + statsmodels (deterministic, no LLM math) |
| LLM | Google AI Studio (Gemini) + Groq, with failover |
| Transport | HTTPS + WebSocket (`wss://`) |

## Run Locally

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

App: `http://localhost:3000`

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/welcome` | AI welcome message for the logged-in user |
| POST | `/auth/register` · `/auth/login` | Accounts |
| POST | `/run` | Start a research run (CSV/PDF + question) |
| GET | `/status/{run_id}` · `/report/{run_id}` | Run status · final report |
| GET | `/artifact/{artifact_id}` | Fetch an artifact |
| WS | `/ws/{run_id}` | Live agent events |

## Deployment

- **Frontend — Cloudflare Pages:** static-export build, then `npx wrangler pages deploy out`. Build env vars: `NEXT_STATIC_EXPORT=true`, `NEXT_PUBLIC_API_URL=https://axyym-demo.duckdns.org`, `NEXT_PUBLIC_WS_URL=wss://axyym-demo.duckdns.org`.
- **Backend — AWS EC2:** Docker from `docker/Dockerfile` behind Caddy (automatic HTTPS for a DuckDNS domain). Set env vars: `GEMINI_API_KEY`, `GROQ_API_KEY`, `DATABASE_URL`, `CORS_ORIGINS=https://gurusreekarreddy-axyym.pages.dev`.

## Guardrails

- Never commit `.env`, `frontend/.env.local`, `node_modules/`, `.next/`, `*.db`, or access keys.
- Run uvicorn with a **single worker** (SQLite + WebSockets).
- After backend edits, verify `curl http://127.0.0.1:8000/health` returns `{"status":"ok"}`.

## License

MIT
