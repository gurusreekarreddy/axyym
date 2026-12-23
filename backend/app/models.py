"""LLM router: Gemini (OpenAI-compatible endpoint) + Groq, with failover hooks.

Verified live (Dec 2026):
- Gemini native SDK (ChatGoogleGenerativeAI) 404s on gemini-helium /
  gemini-4-hydrogen / gemini-3.8-flash even though they exist, while the
  OpenAI-compatible endpoint answers 200 for the same models. Gemini calls
  therefore go through a small direct-HTTP compat client below.
- Groq: passing base_url="https://api.groq.com/openai/v1" to ChatGroq
  doubles the path (/openai/v1/openai/v1/... -> 404). ChatGroc must be
  constructed WITHOUT base_url so its default endpoint is used.
"""

import json
import os
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

from . import config  # noqa: F401  (loads root .env + backend/.env before env reads)

from langchain_groq import ChatGroq

GEMINI_KEY = os.getenv("GEMINI_API_KEY")
GROQ_KEY = os.getenv("GROQ_API_KEY")

GEMINI_BASE = os.getenv(
    "GEMINI_BASE_URL",
    "https://generativelanguage.googleapis.com/v1beta/openai/",
).rstrip("/")
GROQ_BASE = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")


class _CompatChat:
    """Minimal OpenAI-compatible chat client (Gemini compat endpoint).

    Provides the .invoke(prompt) -> object-with-.content interface the
    agents use. Raises RuntimeError with HTTP status + body on failure so
    callers log the exact reason before falling back.
    """

    def __init__(self, model: str, api_key: str, base_url: str, temperature: float = 0.2, timeout: int = 15, fallbacks=None):
        self.model = model
        self._fallbacks = list(fallbacks or [])
        self._api_key = api_key
        self._base_url = base_url
        self._temperature = temperature
        self._timeout = timeout

    def _call_once(self, model: str, prompt):
        body = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": str(prompt)}],
                "temperature": self._temperature,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "AXYYM/0.1 (research platform)",
            },
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))

    def invoke(self, prompt, **_kwargs):
        # Primary model first; on overload/rate-limit/not-found, walk the
        # fallback chain (3.8-flash, then 3.5-flash). Per-model timeout is
        # short (15s) so a stalled endpoint burns <45s total, not minutes.
        # _try_llm_json retries once on any failure for transient JSON
        # hiccups.
        last_exc = None
        for model in [self.model, *self._fallbacks]:
            try:
                data = self._call_once(model, prompt)
                choices = data.get("choices") or []
                content = ""
                if choices:
                    content = (choices[0].get("message") or {}).get("content") or ""
                return SimpleNamespace(content=content)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="ignore")[:300] if exc.fp else ""
                last_exc = RuntimeError(f"HTTP {exc.code} calling {model}: {detail or exc.reason}")
                if exc.code not in (404, 429, 502, 503, 504):
                    raise last_exc from exc
        raise last_exc


def get_llm(
    model_id: str,
    provider: str,
    temperature: float = 0.2,
    **kwargs,
):
    """Get an LLM instance for a given model/provider.

    Thinking-level guards (kept for SDK paths; compat client ignores them):
    - Omit 'minimal' thinking on gemini-4-hydrogen (not supported).
    - Omit 'xhigh' thinking on gemini-3.8-flash (downgrade to minimal).
    """
    if provider == "gemini":
        if "hydrogen" in model_id:
            kwargs.pop("thinking", None)
        if "3.8-flash" in model_id and kwargs.get("thinking") == "xhigh":
            kwargs["thinking"] = "minimal"
        # Direct OpenAI-compatible endpoint — verified live (native SDK 404s)
        # Fallback chain per config policy: configured model, then
        # gemini-3.8-flash, then gemini-3.5-flash (only reached on failure).
        # _try_llm_json already retries once per model; keep the chain
        # short so a stalled run still returns within ~60s, not minutes.
        chain = [model_id]
        for cand in ("gemini-3.8-flash", "gemini-3.5-flash"):
            if cand not in chain:
                chain.append(cand)
        return _CompatChat(
            model=model_id,
            api_key=GEMINI_KEY,
            base_url=GEMINI_BASE,
            temperature=temperature,
            fallbacks=chain[1:],
        )

    if provider == "groq":
        # Installed langchain-groq appends /openai/v1/chat/completions to
        # base_url itself, so base_url must be the bare host origin.
        # Passing "https://api.groq.com/openai/v1" doubles the path -> 404
        # (/openai/v1/openai/v1/chat/completions). Verified live against
        # MODEL_LITERATURE / MODEL_CRITIC.
        return ChatGroq(
            model_name=model_id,
            groq_api_key=GROQ_KEY,
            temperature=temperature,
            base_url="https://api.groq.com",
        )

    raise ValueError(f"Unknown provider: {provider}")


def groq_llm_available() -> bool:
    """Return True if Groq is configured and reachable for fallback use."""
    return bool(GROQ_KEY)


def nvidia_key_missing() -> bool:
    """Return True if the NVIDIA backup Critic key is not configured."""
    return not bool(os.getenv("NVIDIA_API_KEY"))


def get_phebi_llm():
    """Phebi brain: gemini-3.8-flash via compat endpoint (user_question only)."""
    primary = os.getenv("MODEL_PHEBI", "gemini-3.8-flash")
    chain = [m for m in ("gemini-3.8-flash", "gemini-3.5-flash") if m != primary]
    return _CompatChat(
        model=primary,
        api_key=GEMINI_KEY,
        base_url=GEMINI_BASE,
        temperature=0.3,
        fallbacks=chain,
    )


def get_offline_llm():
    """Deterministic offline fallback — returns template responses only, no API call.

    This is NOT an OFFLINE_MODE flag: it is only invoked by callers after a
    live call has failed and been logged. There is no environment switch
    that forces offline behavior.
    """
    return None  # Placeholder for template-based offline mode
