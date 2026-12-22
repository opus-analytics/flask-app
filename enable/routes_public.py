"""Public, token-only endpoints: contributor invite acceptance and manager / 360 review submission.

Tokens are random (256-bit), stored as SHA-256 only, single use and time limited. Responses for unknown
tokens are 404 and do not reveal whether an email exists. Rate limited per client IP.
"""
import bcrypt
import datetime

from flask import jsonify, request

from . import enable_bp, repo, tokens, validation
from .errors import ApiError
from .limits import limit_get, limit_post
from .scoring import compute_score

INVALID_INVITE = "This invitation link is invalid or has expired."
INVALID_REVIEW = "This review link is invalid."
SUBMITTED_REVIEW = "This review has already been submitted."
EXPIRED_REVIEW = "This review link has expired."
COMMENT_MAX = 2000


def _now():
    return datetime.datetime.utcnow()


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    return body


def _live_invite(token):
    """Member row for a pending, unexpired invite, else 404."""
    row = repo.member_for_invite_hash(tokens.hash_token(token))
    if row is None or row["invite_expires_at"] is None or row["invite_expires_at"] <= _now():
        raise ApiError(404, INVALID_INVITE)
    return row


@enable_bp.route("/invite/<token>", methods=["GET"])
@limit_get
def get_invite(token):
    row = _live_invite(token)
    user = repo.find_user(row["user_email"])
    return jsonify({"email": row["user_email"], "fullName": (user["full_name"] if user else "") or ""}), 200


@enable_bp.route("/invite/<token>", methods=["POST"])
@limit_post
def accept_invite(token):
    body = _body()
    new_password = validation.password(body.get("password"))
    now = _now()
    token_hash = tokens.hash_token(token)
    row = _live_invite(token)
    password_hash = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    with repo.transaction() as cur:
        # Single use: the claim only succeeds while the hash still matches and has not expired.
        if repo.claim_invite(cur, row["user_email"], token_hash, now) != 1:
            raise ApiError(404, INVALID_INVITE)
        repo.set_user_password(cur, row["user_email"], password_hash)
    return jsonify({"message": "Your password is set. You can now sign in."}), 200


def _review_or_error(token):
    """Review row for a token, after state checks: 404 unknown or the contributor / managing admin is no longer
    active; 409 submitted; 410 expired."""
    now = _now()
    row = repo.review_by_token_hash(tokens.hash_token(token))
    if row is None:
        raise ApiError(404, INVALID_REVIEW)
    if (repo.active_subscription(row["user_email"], repo.CONTRIBUTOR_PRODUCT, now) is None
            or repo.active_subscription(row["owner_email"], repo.ADMIN_PRODUCT, now) is None):
        raise ApiError(404, INVALID_REVIEW)
    if row["submitted_at"] is not None:
        raise ApiError(409, SUBMITTED_REVIEW)
    if row["expires_at"] <= now:
        raise ApiError(410, EXPIRED_REVIEW)
    return row


def _catalog_rows(row):
    skills = repo.skills(row["job_function_id"], row["job_title_id"])
    return skills


@enable_bp.route("/review/<token>", methods=["GET"])
@limit_get
def get_review(token):
    row = _review_or_error(token)
    self_levels = {
        (item["id"], bool(item["isCore"])): int(item["rating"])
        for item in (repo.json_load(row["self_ratings"]) or [])
    }
    skills = [
        {
            "id": s["id"],
            "isCore": s["isCore"],
            "title": s["title"],
            "descr": s["descr"] or "",
            "selfRating": self_levels.get((s["id"], s["isCore"])),
        }
        for s in _catalog_rows(row)
    ]
    return jsonify({
        "contributorName": row["contributor_name"] or "",
        "jobTitle": row["job_title"] or "",
        "kind": row["kind"],
        "skills": skills,
    }), 200


@enable_bp.route("/review/<token>", methods=["POST"])
@limit_post
def submit_review(token):
    row = _review_or_error(token)
    body = _body()
    catalog = {(s["id"], s["isCore"]): s["title"] for s in _catalog_rows(row)}
    ratings = validation.ratings(body.get("ratings"), catalog)
    comment = validation.optional_text(body.get("comment"), "Comment", max_len=COMMENT_MAX) or None
    try:
        score = compute_score([r["rating"] for r in ratings], row["years_experience"])
    except ValueError as e:
        raise ApiError(400, str(e))
    with repo.transaction() as cur:
        # The conditional UPDATE is the single-use gate; a concurrent second submit gets rowcount 0.
        if repo.submit_review(cur, row["id"], repo.json_dump(ratings), score, comment, _now()) != 1:
            raise ApiError(409, SUBMITTED_REVIEW)
    return jsonify({"message": "Thank you. Your review has been submitted."}), 200
