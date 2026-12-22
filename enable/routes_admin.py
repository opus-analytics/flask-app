"""Admin (Enable subscription) endpoints: contributor management and the company overview.
Every query is scoped to g.admin_email; another admin's contributor is a 404."""
import datetime

import bcrypt
import mysql.connector
from flask import g, jsonify, request

from . import enable_bp, mail, repo, schemas, tokens, validation
from .auth import admin_required
from .limits import user_limit
from .errors import ApiError
from .scoring import RATING_POINTS

SKILL_GAP_LIMIT = 10


def _now():
    return datetime.datetime.utcnow()


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    return body


def _member_or_404(email):
    member = repo.member_for_owner(g.admin_email, validation.email(email, "Email"))
    if member is None:
        raise ApiError(404, "Contributor not found.")
    return member


def _pre_existing(member):
    """Account that already existed when the admin added it: created and 'activated' in the same request."""
    return member["activated_at"] is not None and member["activated_at"] == member["created_at"]


def _contributor_json(member):
    return schemas.to_contributor(member, schemas.stats_for(repo.assessments_for_user(member["user_email"])))


def _hashed_placeholder_password():
    return bcrypt.hashpw(tokens.new_token().encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


@enable_bp.route("/admin/contributors", methods=["GET"])
@admin_required
def list_contributors():
    members = repo.members_for_owner(g.admin_email)
    stats = schemas.stats_by_user(repo.assessments_for_owner(g.admin_email))
    contributors = [
        schemas.to_contributor(m, stats.get(m["user_email"], {"assessmentCount": 0, "latestScore": None}))
        for m in members
    ]
    count = sum(1 for c in contributors if c["status"] != "inactive")
    return jsonify({"count": count, "contributors": contributors}), 200


def _stored_email(requested, user):
    """An existing users row decides the address: the stored spelling is used everywhere; a different account
    (e.g. an accent-insensitive collation match) is refused."""
    if user is None:
        return requested
    if user["email"].lower() != requested.lower():
        raise ApiError(409, "This email matches an existing account with a different spelling. "
                            "Use the account's exact address.")
    return user["email"]


def _prepare_invite_account(cur, email, user, full_name, now):
    """Before an invite: a new account gets a placeholder password; a non-verified one has its password replaced
    by a random placeholder and its pending verification token cleared. Verified accounts are never touched."""
    if user is None:
        repo.insert_placeholder_user(cur, email, full_name, _hashed_placeholder_password(), now)
    elif user["verification_status"] != "Verified":
        repo.reset_unverified_user(cur, email, _hashed_placeholder_password())


@enable_bp.route("/admin/contributors", methods=["POST"])
@admin_required
@user_limit("60/hour")
def create_contributor():
    body = _body()
    email = validation.email(body.get("email"))
    full_name = validation.full_name(body.get("fullName"))
    department = validation.optional_text(body.get("department"), "Department")
    manager_name = validation.person_name(body.get("managerName"))
    manager_email = validation.email(body.get("managerEmail"), "Manager email", required=False)
    admin = g.admin_email
    now = _now()

    user = repo.find_user(email)
    email = _stored_email(email, user)
    if email == admin or repo.subscription_products(email, [repo.ADMIN_PRODUCT]):
        raise ApiError(409, "This email belongs to an Enable admin account.")
    owner_of = repo.member_owner(email)
    if owner_of is not None and owner_of != admin:
        raise ApiError(409, "This email is already an Enable contributor of another company.")
    if owner_of == admin:
        member = repo.member_for_owner(admin, email)
        if schemas.status_of(member) != "inactive":
            raise ApiError(409, "This email is already an Enable contributor.")
        return _reactivate(member, department, manager_name, manager_email, now)
    if repo.subscription_products(email, [repo.CONTRIBUTOR_PRODUCT]):
        raise ApiError(409, "This email already has an Enable-Contributor subscription.")

    # Verified accounts keep their password and get a notice. Anything else gets an invite; accepting it sets
    # the password and verifies the account.
    needs_invite = user is None or user["verification_status"] != "Verified"
    token = tokens.new_token() if needs_invite else None
    token_hash = tokens.hash_token(token) if needs_invite else None
    expires = now + datetime.timedelta(days=mail.INVITE_DAYS) if needs_invite else None
    activated = None if needs_invite else now
    try:
        with repo.transaction() as cur:
            if needs_invite:
                _prepare_invite_account(cur, email, user, full_name, now)
            repo.insert_contributor_subscription(cur, email, admin, now)
            repo.insert_member(cur, email, admin, department, manager_name, manager_email,
                               token_hash, expires, activated, now)
    except mysql.connector.IntegrityError:
        raise ApiError(409, "This email is already an Enable contributor.")

    if needs_invite:
        sent = mail.send_invite(email, full_name, token)
    else:
        sent = mail.send_notice(email, user["full_name"] or full_name)
    member = repo.member_for_owner(admin, email)
    return jsonify({"contributor": _contributor_json(member), "emailSent": sent}), 201


def _reactivate(member, department, manager_name, manager_email, now):
    """Same admin re-adds an inactive contributor: subscription back to Active, assessments kept (200)."""
    email, admin = member["user_email"], g.admin_email
    user = repo.find_user(email)
    needs_invite = user is None or user["verification_status"] != "Verified"
    token = tokens.new_token() if needs_invite else None
    name = (user["full_name"] if user else None) or email
    with repo.transaction() as cur:
        if needs_invite:
            _prepare_invite_account(cur, email, user, name, now)
        repo.reactivate_contributor_subscription(cur, email, admin, now)
        repo.update_member_fields(cur, email, admin, department, manager_name, manager_email)
        if needs_invite:
            repo.set_invite(cur, email, admin, tokens.hash_token(token),
                            now + datetime.timedelta(days=mail.INVITE_DAYS))
    if needs_invite:
        sent = mail.send_invite(email, name, token)
    else:
        sent = mail.send_notice(email, name)
    member = repo.member_for_owner(admin, email)
    return jsonify({"contributor": _contributor_json(member), "emailSent": sent}), 200


@enable_bp.route("/admin/contributors/<email>", methods=["PATCH"])
@admin_required
def update_contributor(email):
    member = _member_or_404(email)
    body = _body()
    full_name = validation.full_name(body["fullName"]) if "fullName" in body else None
    if full_name is not None and full_name != (member["full_name"] or "") and _pre_existing(member):
        raise ApiError(409, "This account existed before it was added to Enable, so its name cannot be changed "
                            "here. The person can update their own name.")
    department = validation.optional_text(body["department"], "Department") if "department" in body else member["department"]
    manager_name = validation.person_name(body["managerName"]) if "managerName" in body else member["manager_name"]
    manager_email = validation.email(body["managerEmail"], "Manager email", required=False) if "managerEmail" in body else member["manager_email"]
    with repo.transaction() as cur:
        repo.update_member_fields(cur, member["user_email"], g.admin_email, department, manager_name, manager_email)
        if full_name is not None:
            repo.set_user_full_name(cur, member["user_email"], full_name)
    return jsonify({"contributor": _contributor_json(repo.member_for_owner(g.admin_email, member["user_email"]))}), 200


@enable_bp.route("/admin/contributors/<email>", methods=["DELETE"])
@admin_required
def deactivate_contributor(email):
    """Deactivate, do not delete: subscription -> Terminated, pending invite killed, data kept."""
    member = _member_or_404(email)
    with repo.transaction() as cur:
        repo.terminate_contributor_subscription(cur, member["user_email"], g.admin_email)
        repo.clear_invite(cur, member["user_email"], g.admin_email)
    return jsonify({"message": "Contributor deactivated. Their assessments are kept."}), 200


@enable_bp.route("/admin/contributors/<email>/resend-invite", methods=["POST"])
@admin_required
@user_limit("5/hour")
def resend_invite(email):
    member = _member_or_404(email)
    status = schemas.status_of(member)
    if status == "inactive":
        raise ApiError(409, "This contributor is inactive. Their access is terminated.")
    if status == "active":
        sent = mail.send_notice(member["user_email"], member["full_name"] or member["user_email"])
        return jsonify({"emailSent": sent}), 200
    token = tokens.new_token()
    expires = _now() + datetime.timedelta(days=mail.INVITE_DAYS)
    with repo.transaction() as cur:
        user = repo.find_user(member["user_email"])
        if user is not None and user["verification_status"] != "Verified":
            repo.reset_unverified_user(cur, member["user_email"], _hashed_placeholder_password())
        repo.set_invite(cur, member["user_email"], g.admin_email, tokens.hash_token(token), expires)
    sent = mail.send_invite(member["user_email"], member["full_name"] or member["user_email"], token)
    return jsonify({"emailSent": sent}), 200


@enable_bp.route("/admin/overview", methods=["GET"])
@admin_required
def overview():
    admin = g.admin_email
    now = _now()
    members = [m for m in repo.members_for_owner(admin) if schemas.status_of(m) != "inactive"]
    assessments = repo.assessments_for_owner(admin)
    stats = schemas.stats_by_user(assessments)
    contributors = {
        m["user_email"]: schemas.to_contributor(m, stats.get(m["user_email"], {"assessmentCount": 0, "latestScore": None}))
        for m in members
    }
    scored = [c["latestScore"] for c in contributors.values() if c["latestScore"] is not None]
    # Only reviews of assessments that belong to a listed (active or invited) contributor count.
    owner_of_assessment = {a["id"]: a["user_email"] for a in assessments}
    pending = sum(
        1 for r in repo.reviews_for_owner(admin)
        if r["submitted_at"] is None and r["expires_at"] > now
        and owner_of_assessment.get(r["assessment_id"]) in contributors
    )

    departments = {}
    for m in members:
        c = contributors[m["user_email"]]
        dep = departments.setdefault(c["department"] or "Unassigned", {"contributors": [], "managers": {}})
        dep["contributors"].append(c)
        mgr = dep["managers"].setdefault(c["managerEmail"], {"email": c["managerEmail"], "name": "", "contributors": []})
        mgr["contributors"].append(c)
        mgr["name"] = mgr["name"] or (m["manager_name"] or "")

    dept_out = []
    for name in sorted(departments):
        dep = departments[name]
        dep_scores = [c["latestScore"] for c in dep["contributors"] if c["latestScore"] is not None]
        dept_out.append({
            "name": name,
            "contributors": len(dep["contributors"]),
            "assessed": sum(1 for c in dep["contributors"] if c["assessmentCount"] > 0),
            "averageScore": _avg(dep_scores),
            "managers": [
                {"email": m["email"], "name": m["name"], "contributors": m["contributors"]}
                for m in sorted(dep["managers"].values(), key=lambda x: x["email"])
            ],
        })

    gaps = _skill_gaps([a for a in assessments if a["user_email"] in contributors])
    return jsonify({
        "totals": {
            "contributors": len(contributors),
            "active": sum(1 for c in contributors.values() if c["status"] == "active"),
            "assessed": sum(1 for c in contributors.values() if c["assessmentCount"] > 0),
            "averageScore": _avg(scored),
            "pendingReviews": pending,
        },
        "departments": dept_out,
        "skillGaps": gaps,
    }), 200


def _avg(values):
    return round(sum(values) / len(values), 2) if values else None


def _skill_gaps(assessment_rows):
    """Average skill level (points, 25..100) over current self ratings; N/A excluded. Lowest first."""
    totals = {}
    for row in assessment_rows:
        for item in repo.json_load(row["ratings"]) or []:
            rating = int(item["rating"])
            if rating <= 0:
                continue
            t = totals.setdefault(item["title"], {"sum": 0, "responses": 0})
            t["sum"] += RATING_POINTS[rating]
            t["responses"] += 1
    gaps = [
        {"title": title, "averagePercent": round(t["sum"] / t["responses"], 1), "responses": t["responses"]}
        for title, t in totals.items()
    ]
    gaps.sort(key=lambda g_: (g_["averagePercent"], g_["title"]))
    return gaps[:SKILL_GAP_LIMIT]


@enable_bp.route("/admin/contributors/<email>/assessments", methods=["GET"])
@admin_required
def contributor_assessments(email):
    member = _member_or_404(email)
    now = _now()
    reviews = {}
    for r in repo.reviews_for_owner(g.admin_email):
        reviews.setdefault(r["assessment_id"], []).append(schemas.to_review(r, now))
    rows = repo.assessments_for_user(member["user_email"])
    return jsonify({
        "contributor": _contributor_json(member),
        "assessments": [schemas.to_assessment(a, reviews=reviews.get(a["id"], [])) for a in rows],
    }), 200
