"""Authentication: PBKDF2 password hashing + HMAC-signed JWT-style tokens.

Stdlib only (no extra dependencies): passwords are hashed with
PBKDF2-HMAC-SHA256 (600k iterations, per-user salt) and stored in the
``users`` table. Tokens are HS256-signed JWTs (24h expiry) signed with
``AUTH_SECRET`` (set a strong value in .env for anything beyond local dev).
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, Optional

from fastapi import Header, HTTPException
from sqlalchemy import text

from .db import SessionLocal

_PBKDF2_ITERATIONS = 600_000
_TOKEN_TTL_SECONDS = 24 * 60 * 60


def _secret() -> bytes:
    return os.getenv("AUTH_SECRET", "axyym-dev-secret-change-me").encode("utf-8")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, iterations, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def create_token(user_id: str, email: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = {"sub": user_id, "email": email, "iat": now, "exp": now + _TOKEN_TTL_SECONDS}
    signing = (
        f"{_b64(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    signature = hmac.new(_secret(), signing.encode("ascii"), hashlib.sha256).digest()
    return f"{signing}.{_b64(signature)}"


def decode_token(token: str) -> Dict[str, Any]:
    """Verify signature + expiry. Raises ValueError on any problem."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("malformed token")
    header_b64, payload_b64, signature_b64 = parts
    expected = _b64(
        hmac.new(_secret(), f"{header_b64}.{payload_b64}".encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(signature_b64, expected):
        raise ValueError("invalid signature")
    payload = json.loads(_unb64(payload_b64).decode("utf-8"))
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("token expired")
    return payload


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT user_id, name, email FROM users WHERE user_id = :id"),
            {"id": user_id},
        ).fetchone()
    finally:
        db.close()
    if not row:
        return None
    return {"user_id": row[0], "name": row[1], "email": row[2]}


def get_current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """FastAPI dependency: require `Authorization: Bearer <token>`."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    try:
        payload = decode_token(authorization.split(" ", 1)[1].strip())
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user = get_user_by_id(str(payload.get("sub") or ""))
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return user