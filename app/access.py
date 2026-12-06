"""Website access code, plus separate keys for the agent and partner APIs."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time

from fastapi import HTTPException, Request, Response

COOKIE = "lp_access"
ADMIN_COOKIE = "lp_admin"
MAX_AGE = 60 * 60 * 24 * 30


def gate_token(code: str) -> str:
    return hmac.new(code.encode("utf-8"), b"lp-buddy-access", hashlib.sha256).hexdigest()


def codes_match(submitted: str, expected: str) -> bool:
    submitted_b = submitted.encode("utf-8")
    expected_b = expected.encode("utf-8")
    if len(submitted_b) != len(expected_b):
        return False
    return hmac.compare_digest(submitted_b, expected_b)


def cookie_matches(request: Request, code: str | None) -> bool:
    if not code:
        return True
    got = request.cookies.get(COOKIE, "")
    expected = gate_token(code)
    if len(got) != len(expected):
        return False
    return hmac.compare_digest(got, expected)


def require_access(request: Request) -> None:
    code = request.app.state.settings.access_code
    if code and not cookie_matches(request, code):
        raise HTTPException(status_code=401, detail="Enter the access code.")


def admin_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"lp-buddy-admin", hashlib.sha256).hexdigest()


def admin_cookie_matches(request: Request, password: str | None) -> bool:
    if not password:
        return False
    got = request.cookies.get(ADMIN_COOKIE, "")
    expected = admin_token(password)
    if len(got) != len(expected):
        return False
    return hmac.compare_digest(got, expected)


def require_admin(request: Request) -> None:
    password = request.app.state.settings.admin_password
    if not password or not admin_cookie_matches(request, password):
        raise HTTPException(status_code=401, detail="Enter the admin password.")


def grant_admin(response: Response, request: Request, password: str) -> None:
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(
        ADMIN_COOKIE,
        admin_token(password),
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def require_agent(request: Request) -> None:
    key = request.app.state.settings.agent_key
    if not key:
        raise HTTPException(status_code=404, detail="The agent API is not configured.")
    if not codes_match(bearer_token(request), key):
        raise HTTPException(status_code=401, detail="That agent key is not right.")


_PARTNER_LOCK = threading.Lock()
_PARTNER_WINDOW_SEC = 60 * 60


def require_partner(request: Request) -> None:
    key = request.app.state.settings.partner_key
    if not key:
        raise HTTPException(status_code=404, detail="The partner API is not configured.")
    if not codes_match(bearer_token(request), key):
        raise HTTPException(status_code=401, detail="That partner key is not right.")
    limit = request.app.state.settings.partner_asks_per_hour
    if limit <= 0:
        return
    now = time.time()
    with _PARTNER_LOCK:
        hits = [stamp for stamp in request.app.state.partner_hits if now - stamp < _PARTNER_WINDOW_SEC]
        if len(hits) >= limit:
            raise HTTPException(status_code=429, detail="That partner key has reached its ask limit for this hour.")
        hits.append(now)
        request.app.state.partner_hits = hits


def grant_access(response: Response, request: Request, code: str) -> None:
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(
        COOKIE,
        gate_token(code),
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
