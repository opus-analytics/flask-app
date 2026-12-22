"""Subscription-gated auth for Enable. Identity comes from the JWT only (routes.auth.verify_token).

admin_required: active 'Enable' subscription -> g.admin_email (the admin's own email).
contributor_required: active 'Enable-Contributor' subscription -> g.user_email, g.owner_email (the managing admin;
for legacy rows with no managing admin, the contributor's own email). A managed contributor also needs the
admin's 'Enable' subscription to be active.
"""
import datetime
from functools import wraps

from flask import g, jsonify
from flask_httpauth import HTTPTokenAuth

from routes.auth import verify_token  # existing JWT check; returns the user's email or None

from . import repo
from .errors import ApiError

auth = HTTPTokenAuth(scheme="Bearer")
auth.verify_token(verify_token)


@auth.error_handler
def _unauthorized(status):
    return jsonify({"message": "Your session has expired. Please sign in again."}), status


def admin_required(fn):
    @wraps(fn)
    @auth.login_required
    def wrapper(*args, **kwargs):
        email = auth.current_user()
        now = datetime.datetime.utcnow()
        if not repo.active_subscription(email, repo.ADMIN_PRODUCT, now):
            raise ApiError(403, "An active Enable subscription is required.")
        g.admin_email = email
        return fn(*args, **kwargs)

    return wrapper


def contributor_required(fn):
    @wraps(fn)
    @auth.login_required
    def wrapper(*args, **kwargs):
        email = auth.current_user()
        now = datetime.datetime.utcnow()
        sub = repo.active_subscription(email, repo.CONTRIBUTOR_PRODUCT, now)
        if not sub:
            raise ApiError(403, "An active Enable-Contributor subscription is required.")
        owner = repo.member_owner(email)
        if owner is not None:
            # Managed by an admin: that admin's Enable subscription must still be active.
            if not repo.active_subscription(owner, repo.ADMIN_PRODUCT, now):
                raise ApiError(403, "The Enable account that manages you is no longer active.")
        else:
            # Legacy Enable-Contributor row with no managing admin: it keeps access, owned by itself.
            owner = sub["owner"] or email
        g.user_email = email
        g.owner_email = owner
        return fn(*args, **kwargs)

    return wrapper
