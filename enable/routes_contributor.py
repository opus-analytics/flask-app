"""Contributor (Enable-Contributor subscription) endpoints: catalog, assessments, sharing.
Every query is scoped to g.user_email; another person's assessment id is a 404. The owner comes from the
subscription, the score from scoring.py. Body fields 'score', 'userEmail' and 'owner' are ignored."""
import datetime

from flask import g, jsonify, request

from . import analysis, enable_bp, mail, repo, schemas, tokens, validation
from .auth import contributor_required
from .limits import user_limit
from .errors import ApiError
from .scoring import compute_score

ENDPOINT_JD_MAX = validation.MAX_JD_CHARS


def _now():
    return datetime.datetime.utcnow()


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    return body


def _catalog(job_function_id, job_title_id):
    """Validated catalog for a job function + title: (catalog {(id,isCore): title}, skill list)."""
    title = repo.job_title(job_title_id)
    if title is None or title["job_functionality_id"] != job_function_id:
        raise ApiError(400, "The job title does not belong to this job function.")
    skills = repo.skills(job_function_id, job_title_id)
    return {(s["id"], s["isCore"]): s["title"] for s in skills}, skills


def _assessment_or_404(assessment_id):
    row = repo.assessment_for_user(assessment_id, g.user_email)
    if row is None:
        raise ApiError(404, "Assessment not found.")
    return row


def _assessment_json(row):
    return schemas.to_assessment(row)


DAILY_REVIEW_RECIPIENTS = 30


def _check_daily_reviewers(user_email, count, now):
    """At most 30 review recipients per contributor per 24 hours (share and 360 together)."""
    used = repo.reviews_requested_since(user_email, now - datetime.timedelta(hours=24))
    if used + count > DAILY_REVIEW_RECIPIENTS:
        raise ApiError(429, f"You can ask for at most {DAILY_REVIEW_RECIPIENTS} reviews per day. "
                            f"You have {max(DAILY_REVIEW_RECIPIENTS - used, 0)} left today.")


def _score_or_400(ratings, years):
    try:
        return compute_score([r["rating"] for r in ratings], years)
    except ValueError as e:
        raise ApiError(400, str(e))


# --- catalog ------------------------------------------------------------------------------------

@enable_bp.route("/catalog/job-functions", methods=["GET"])
@contributor_required
def job_functions():
    return jsonify([
        {"id": r["id"], "title": r["title"], "descr": r["descr"] or ""} for r in repo.job_functions()
    ]), 200


@enable_bp.route("/catalog/job-titles", methods=["GET"])
@contributor_required
def job_titles():
    jf = validation.query_int(request.args.get("jobFunctionId"), "jobFunctionId")
    return jsonify([{"id": r["id"], "title": r["title"]} for r in repo.job_titles(jf)]), 200


@enable_bp.route("/catalog/skills", methods=["GET"])
@contributor_required
def skills():
    jf = validation.query_int(request.args.get("jobFunctionId"), "jobFunctionId")
    jt = validation.query_int(request.args.get("jobTitleId"), "jobTitleId")
    _, rows = _catalog(jf, jt)
    return jsonify([
        {"id": s["id"], "isCore": s["isCore"], "title": s["title"], "descr": s["descr"] or ""} for s in rows
    ]), 200


# --- assessments ---------------------------------------------------------------------------------

@enable_bp.route("/assessments", methods=["GET"])
@contributor_required
def list_assessments():
    return jsonify([_assessment_json(r) for r in repo.assessments_for_user(g.user_email)]), 200


@enable_bp.route("/assessments", methods=["POST"])
@contributor_required
def create_assessment():
    body = _body()
    jf = validation.positive_int(body.get("jobFunctionId"), "jobFunctionId")
    jt = validation.positive_int(body.get("jobTitleId"), "jobTitleId")
    years = validation.years_experience(body.get("yearsExperience"))
    catalog, _ = _catalog(jf, jt)
    ratings = validation.ratings(body.get("ratings"), catalog)
    score = _score_or_400(ratings, years)
    now = _now()
    with repo.transaction() as cur:
        new_id = repo.insert_assessment(cur, g.user_email, g.owner_email, jf, jt, years,
                                        repo.json_dump(ratings), score, now)
        repo.insert_history(cur, new_id, "self", repo.json_dump(ratings), score, None, now)
    return jsonify(_assessment_json(repo.assessment_for_user(new_id, g.user_email))), 201


@enable_bp.route("/assessments/<int:assessment_id>", methods=["GET"])
@contributor_required
def get_assessment(assessment_id):
    row = _assessment_or_404(assessment_id)
    now = _now()
    out = _assessment_json(row)
    out["history"] = [schemas.to_history(h) for h in repo.history_for(assessment_id)]
    out["reviews"] = [schemas.to_review(r, now) for r in repo.reviews_for_assessment(assessment_id)]
    return jsonify(out), 200


@enable_bp.route("/assessments/<int:assessment_id>", methods=["PUT"])
@contributor_required
def reassess(assessment_id):
    row = _assessment_or_404(assessment_id)
    body = _body()
    years = validation.years_experience(body.get("yearsExperience"))
    catalog, _ = _catalog(row["job_function_id"], row["job_title_id"])
    ratings = validation.ratings(body.get("ratings"), catalog)
    score = _score_or_400(ratings, years)
    now = _now()
    with repo.transaction() as cur:
        repo.update_assessment(cur, assessment_id, g.user_email, years, repo.json_dump(ratings), score, now)
        repo.insert_history(cur, assessment_id, "reassess", repo.json_dump(ratings), score, None, now)
    return jsonify(_assessment_json(repo.assessment_for_user(assessment_id, g.user_email))), 200


@enable_bp.route("/assessments/<int:assessment_id>/endpoints", methods=["POST"])
@contributor_required
@user_limit("20/hour")
def analyse_endpoint(assessment_id):
    """AI analysis of an uploaded CV/JD and/or pasted job description. Adds a history row; never overwrites the self score."""
    row = _assessment_or_404(assessment_id)
    # Reject oversized bodies before werkzeug buffers them; read_upload enforces the exact file limit.
    if request.content_length and request.content_length > analysis.MAX_FILE_BYTES + 1024 * 1024:
        raise ApiError(413, "The upload must be 5 MB or smaller.")
    upload = request.files.get("file")
    jd_text = (request.form.get("jobDescription") or "").strip()
    if len(jd_text) > ENDPOINT_JD_MAX:
        raise ApiError(400, f"jobDescription must be at most {ENDPOINT_JD_MAX} characters.")
    if (upload is None or not upload.filename) and not jd_text:
        raise ApiError(400, "Upload a PDF or DOCX file, or paste a job description.")
    parts = []
    if upload is not None and upload.filename:
        parts.append(analysis.read_upload(upload))
    if jd_text:
        parts.append(jd_text)
    _, skills = _catalog(row["job_function_id"], row["job_title_id"])
    score, summary = analysis.analyse(skills, row["years_experience"], "\n\n".join(parts))
    now = _now()
    with repo.transaction() as cur:
        repo.insert_history(cur, assessment_id, "endpoint", None, score, summary, now)
    return jsonify({"score": float(score), "summary": summary}), 200


# --- sharing: manager (one email) and 360 (up to 10) ---------------------------------------------

@enable_bp.route("/assessments/<int:assessment_id>/share", methods=["POST"])
@contributor_required
@user_limit("10/hour")
def share_with_manager(assessment_id):
    row = _assessment_or_404(assessment_id)
    body = _body()
    reviewer = validation.email(body.get("email"), "Manager email")
    if reviewer == g.user_email:
        raise ApiError(400, "You cannot ask yourself for a review.")
    member = repo.member_for_owner(g.owner_email, g.user_email)
    if member is not None and member["manager_email"] and reviewer != member["manager_email"].lower():
        raise ApiError(400, f"Share this assessment with your manager, {member['manager_email']}.")
    now = _now()
    _check_daily_reviewers(g.user_email, 1, now)
    token = tokens.new_token()
    expires = now + datetime.timedelta(days=mail.REVIEW_DAYS)
    with repo.transaction() as cur:
        review_id = repo.insert_review(cur, assessment_id, "manager", reviewer, tokens.hash_token(token), expires, now)
    sent = mail.send_review_request(reviewer, g.user_email, _contributor_name(), row.get("job_title") or "", token)
    return jsonify({"review": schemas.review_pending(review_id, "manager", reviewer, now), "emailSent": sent}), 201


@enable_bp.route("/assessments/<int:assessment_id>/360", methods=["POST"])
@contributor_required
@user_limit("10/hour")
def request_360(assessment_id):
    row = _assessment_or_404(assessment_id)
    body = _body()
    reviewers = validation.reviewer_emails(body.get("emails"), g.user_email)
    now = _now()
    _check_daily_reviewers(g.user_email, len(reviewers), now)
    expires = now + datetime.timedelta(days=mail.REVIEW_DAYS)
    issued = []
    with repo.transaction() as cur:
        for addr in reviewers:
            token = tokens.new_token()
            review_id = repo.insert_review(cur, assessment_id, "360", addr, tokens.hash_token(token), expires, now)
            issued.append((review_id, addr, token))
    name, title = _contributor_name(), row.get("job_title") or ""
    reviews = []
    sent_count = 0
    for review_id, addr, token in issued:
        if mail.send_review_request(addr, g.user_email, name, title, token):
            sent_count += 1
        reviews.append(schemas.review_pending(review_id, "360", addr, now))
    return jsonify({"reviews": reviews, "emailsSent": sent_count}), 201


def _contributor_name():
    user = repo.find_user(g.user_email)
    return (user["full_name"] if user else "") or ""
