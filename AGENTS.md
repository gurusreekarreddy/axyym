# AXYYM Agent Guardrails

- Always commit/checkpoint before modifying `backend/app/` or SQLite schemas.
- Never run Uvicorn with `--workers` (SQLite + WebSockets require a single worker).
- Never commit `.env`, `frontend/.env.local`, `.venv/`, `node_modules/`, `.next/`, or `*.db`.
- Export `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_WS_URL` before running `npm run build`.
- After any backend edit, verify `curl http://127.0.0.1:8000/health` returns 200 before finishing.
- Always stop `npm run dev` before running `npm run build` so they don't overwrite `frontend/.next/`.
