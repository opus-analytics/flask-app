"""Rate limiting for the unauthenticated /invite and /review endpoints (keyed on client IP).

Own Limiter instance (no default limits); app.py calls `limiter.init_app(app)`. Storage is in-memory
per process unless RATELIMIT_STORAGE_URI is set.
"""
import os

from flask import g, jsonify
from flask_limiter import Limiter, RateLimitExceeded
from flask_limiter.util import get_remote_address

GET_LIMIT = "60/minute"
POST_LIMIT = "20/minute"
RATE_LIMIT_MESSAGE = "Too many requests. Please try again shortly."

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[],
    storage_uri=os.environ.get("RATELIMIT_STORAGE_URI") or "memory://",
    strategy="fixed-window",
)

limit_get = limiter.limit(GET_LIMIT)
limit_post = limiter.limit(POST_LIMIT)


def _user_key():
    """Authenticated caller's email (set by the auth decorator, which must run before the limit)."""
    return g.get("user_email") or g.get("admin_email") or get_remote_address()


def user_limit(value: str):
    """Per-user limit for mail- and LLM-sending routes. Place it INSIDE the auth decorator."""
    return limiter.limit(value, key_func=_user_key)


def register_rate_limit_handler(bp):
    @bp.errorhandler(RateLimitExceeded)
    def _too_many(e):
        resp = jsonify({"message": RATE_LIMIT_MESSAGE})
        resp.status_code = 429
        for k, v in (e.get_headers() if hasattr(e, "get_headers") else []):
            if k.lower() == "retry-after":
                resp.headers[k] = v
        return resp
