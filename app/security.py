"""Password hashing, token encryption, CSRF, login throttling."""
import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request

from .config import settings

# ---------- passwords (stdlib scrypt: no extra dependency) ----------
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=_N, r=_R, p=_P, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


# ---------- encryption of OAuth refresh tokens at rest ----------
def _fernet() -> Fernet:
    key = settings.fernet_key
    if not key:  # dev fallback: derive a key from SECRET_KEY (set FERNET_KEY in production!)
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest()).decode()
    return Fernet(key.encode())


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


# ---------- CSRF (synchronizer token stored in the signed session) ----------
def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def verify_csrf(request: Request):
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    sent = request.headers.get("x-csrf-token")
    if not sent:
        form = await request.form()
        sent = form.get("csrf")
    expected = request.session.get("csrf", "")
    if not sent or not expected or not secrets.compare_digest(str(sent), expected):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


# ---------- naive in-memory login throttle (use Redis if you run several web processes) ----------
_failures: dict[str, list[float]] = defaultdict(list)
_WINDOW, _LIMIT = 600, 8


def too_many_attempts(key: str) -> bool:
    now = time.time()
    _failures[key] = [t for t in _failures[key] if now - t < _WINDOW]
    return len(_failures[key]) >= _LIMIT


def record_failure(key: str):
    _failures[key].append(time.time())
