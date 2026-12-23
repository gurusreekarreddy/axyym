"""Central environment loading for AXYYM backend.

Explicitly loads, in order:
  1. C:\\Users\\ADMIN\\axyym\\.env          (project root)
  2. C:\\Users\\ADMIN\\axyym\\backend\\.env  (if present)
  3. ./.env found from the working directory

Import this module FIRST in entry points (main/models/db) so every
os.getenv() below sees the loaded values. No OFFLINE_MODE flag exists
anywhere in this codebase — offline behavior is only the deterministic
fallback when a live call actually fails (and it is always logged).
"""

import os
from pathlib import Path

from dotenv import load_dotenv

_HERE = Path(__file__).resolve()
_ROOT_ENV = _HERE.parents[2] / ".env"
_BACKEND_ENV = _HERE.parents[1] / ".env"

for _candidate in (_ROOT_ENV, _BACKEND_ENV):
    if _candidate.exists():
        load_dotenv(_candidate, override=False)

# Also pick up a .env in the current working directory (searching upward)
load_dotenv(override=False)


def _mask(value: str) -> str:
    if not value:
        return "MISSING"
    if len(value) <= 8:
        return "set (short)"
    return f"{value[:4]}...{value[-2:]} OK"


def log_startup_config() -> None:
    """Print which keys/models are configured (masked). Called on startup."""
    print("[AXYYM] ===== startup config =====", flush=True)
    print(f"[AXYYM] GEMINI_API_KEY={_mask(os.getenv('GEMINI_API_KEY', ''))}", flush=True)
    print(f"[AXYYM] GROQ_API_KEY={_mask(os.getenv('GROQ_API_KEY', ''))}", flush=True)
    nvidia = os.getenv("NVIDIA_API_KEY", "")
    print(f"[AXYYM] NVIDIA_API_KEY={_mask(nvidia) if nvidia else 'not set'}", flush=True)
    print(
        "[AXYYM] Models: "
        f"LEAD={os.getenv('MODEL_LEAD', 'gemini-helium')} | "
        f"LITERATURE={os.getenv('MODEL_LITERATURE', 'openai/gpt-oss-20b')} | "
        f"DATA={os.getenv('MODEL_DATA', 'qwen/qwen3.8-27b')} | "
        f"HYPOTHESIS={os.getenv('MODEL_HYPOTHESIS', 'gemini-4-hydrogen')} | "
        f"EXPERIMENT={os.getenv('MODEL_EXPERIMENT', 'gemini-3.8-flash')} | "
        f"CRITIC={os.getenv('MODEL_CRITIC', 'openai/gpt-oss-120b')} | "
        f"REPORT={os.getenv('MODEL_REPORT', 'gemini-helium')} | "
        f"PHEBI={os.getenv('MODEL_PHEBI', 'gemini-3.8-flash')}",
        flush=True,
    )
    if not os.getenv("GEMINI_API_KEY") and not os.getenv("GROQ_API_KEY"):
        print(
            "[AXYYM] WARNING: no LLM API keys loaded — LLM agents will use "
            "deterministic offline fallback (literature APIs still run live).",
            flush=True,
        )
    print("[AXYYM] ==============================", flush=True)
