"""Response shapes (camelCase JSON). Server-only fields (token hashes, owner emails of other admins) never leave here."""
from datetime import datetime

from . import repo

POINTS = {1: 25, 2: 50, 3: 75, 4: 85, 5: 100}


def iso(dt):
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.isoformat(timespec="milliseconds") + "Z"
    return dt


def _num(value):
    return None if value is None else round(float(value), 2)


def status_of(member):
    """'inactive' when the contributor subscription is no longer Active; else 'invited' until activated."""
    sub_status = member.get("subscription_status")
    if sub_status is None or str(sub_status).lower() != "active":
        return "inactive"
    return "invited" if member.get("activated_at") is None else "active"


def stats_by_user(assessment_rows):
    """{user_email: {assessmentCount, latestScore}}; latest = most recently updated assessment."""
    out = {}
    for row in assessment_rows:
        s = out.setdefault(row["user_email"], {"assessmentCount": 0, "latest": None})
        s["assessmentCount"] += 1
        key = (row["updated_at"], row["id"])
        if s["latest"] is None or key > s["latest"][0]:
            s["latest"] = (key, row["score"])
    return {
        email: {"assessmentCount": s["assessmentCount"], "latestScore": _num(s["latest"][1])}
        for email, s in out.items()
    }


def stats_for(assessment_rows):
    stats = stats_by_user(assessment_rows)
    return next(iter(stats.values()), {"assessmentCount": 0, "latestScore": None})


def to_contributor(member, stats):
    return {
        "email": member["user_email"],
        "fullName": member.get("full_name") or "",
        "department": member.get("department") or "",
        "managerName": member.get("manager_name") or "",
        "managerEmail": member.get("manager_email") or "",
        "status": status_of(member),
        "assessmentCount": stats["assessmentCount"],
        "latestScore": stats["latestScore"],
    }


def to_rating(item):
    return {"id": item["id"], "isCore": bool(item["isCore"]), "rating": int(item["rating"]), "title": item.get("title")}


def to_review(row, now):
    if row["submitted_at"] is not None:
        status = "submitted"
    elif row["expires_at"] <= now:
        status = "expired"
    else:
        status = "pending"
    return {
        "id": row["id"],
        "kind": row["kind"],
        "reviewerEmail": row["reviewer_email"],
        "status": status,
        "score": _num(row.get("score")),
        "comment": row.get("comment") or "",
        "createdAt": iso(row["created_at"]),
        "submittedAt": iso(row.get("submitted_at")),
    }


def to_assessment(row, reviews=None):
    out = {
        "id": row["id"],
        "jobFunctionId": row["job_function_id"],
        "jobFunction": row.get("job_function") or "",
        "jobTitleId": row["job_title_id"],
        "jobTitle": row.get("job_title") or "",
        "yearsExperience": float(row["years_experience"]),
        "score": _num(row["score"]),
        "ratings": [to_rating(r) for r in (repo.json_load(row["ratings"]) or [])],
        "createdAt": iso(row["created_at"]),
        "updatedAt": iso(row["updated_at"]),
    }
    if reviews is not None:
        out["reviews"] = reviews
    return out


def to_history(row):
    return {"kind": row["kind"], "score": _num(row["score"]), "note": row.get("note") or "", "createdAt": iso(row["created_at"])}


def review_pending(review_id, kind, reviewer_email, created_at):
    return {
        "id": review_id,
        "kind": kind,
        "reviewerEmail": reviewer_email,
        "status": "pending",
        "score": None,
        "comment": "",
        "createdAt": iso(created_at),
        "submittedAt": None,
    }
