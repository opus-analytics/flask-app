"""All SQL for the Enable feature. Every value is a bound parameter; times are passed in as UTC.

Catalog reads reuse opus_api/repositories/procedures.py (get_assessment) for skills. Job-function
names come from table `job_functionality` (see JOB_FUNCTION_TABLE).
"""
import json
from contextlib import contextmanager

from opus_api.db import get_db
from opus_api.repositories import procedures

ADMIN_PRODUCT = "Enable"
CONTRIBUTOR_PRODUCT = "Enable-Contributor"
JOB_FUNCTION_TABLE = "job_functionality"  # columns Id, title, descr (confirmed against the production schema dump)


def _cursor():
    return get_db().cursor(dictionary=True)


def _one(sql, params=()):
    cur = _cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchone()
    finally:
        cur.close()


def _all(sql, params=()):
    cur = _cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        cur.close()


@contextmanager
def transaction():
    """Yields a dict cursor; commits on success, rolls back on any exception."""
    db = get_db()
    cur = db.cursor(dictionary=True)
    try:
        yield cur
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        cur.close()


def json_load(value):
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    return json.loads(value) if isinstance(value, str) else value


def json_dump(value):
    return json.dumps(value, separators=(",", ":"))


# --- subscriptions and users -------------------------------------------------------------------

def active_subscription(email, product, now):
    """Newest active, unexpired subscription row of this product for the email, or None."""
    return _one(
        "SELECT owner, subscription_expiration_date FROM subscription "
        "WHERE email=%s AND subscription=%s AND LOWER(subscription_status)='active' "
        "AND (subscription_expiration_date IS NULL OR subscription_expiration_date > %s) "
        "ORDER BY my_row_id DESC LIMIT 1",
        (email, product, now),
    )


def subscription_products(email, products):
    """Every subscription row (any status) for the email whose product is in `products`."""
    marks = ", ".join(["%s"] * len(products))
    return _all(
        f"SELECT subscription, subscription_status FROM subscription WHERE email=%s AND subscription IN ({marks})",
        (email, *products),
    )


def find_user(email):
    return _one("SELECT email, full_name, verification_status FROM users WHERE email=%s", (email,))


def insert_placeholder_user(cur, email, full_name, password_hash, now):
    """Account for a new contributor. The password is a random bcrypt hash nobody knows; the invite sets the real one."""
    cur.execute(
        "INSERT INTO users (email, password_hash, full_name, user_type, verification_status, created_at) "
        "VALUES (%s, %s, %s, 'user', 'Pending', %s)",
        (email, password_hash, full_name, now),
    )


def set_user_full_name(cur, email, full_name):
    cur.execute("UPDATE users SET full_name=%s WHERE email=%s", (full_name, email))


def reset_unverified_user(cur, email, placeholder_hash):
    """Before an invite to a non-verified account: its old password and pending verification token are dropped."""
    cur.execute(
        "UPDATE users SET password_hash=%s, verification_token=NULL, token_expiration=NULL "
        "WHERE email=%s AND verification_status <> 'Verified'",
        (placeholder_hash, email),
    )


def set_user_password(cur, email, password_hash):
    """Sets the password and verifies the account (the invite is the verification)."""
    cur.execute(
        "UPDATE users SET password_hash=%s, verification_status='Verified' WHERE email=%s",
        (password_hash, email),
    )


def insert_contributor_subscription(cur, email, owner, now):
    cur.execute(
        "INSERT INTO subscription (email, subscription, subscription_status, subscription_from_date, "
        "subscription_expiration_date, resource_id, owner, tag) "
        "VALUES (%s, %s, 'Active', %s, NULL, NULL, %s, 'enable')",
        (email, CONTRIBUTOR_PRODUCT, now, owner),
    )


def reactivate_contributor_subscription(cur, email, owner, now):
    """Set the contributor's subscription back to Active; insert one if the row was never created."""
    cur.execute(
        "UPDATE subscription SET subscription_status='Active' "
        "WHERE email=%s AND subscription=%s AND owner=%s",
        (email, CONTRIBUTOR_PRODUCT, owner),
    )
    if cur.rowcount == 0 and _has_no_contributor_row(cur, email, owner):
        insert_contributor_subscription(cur, email, owner, now)


def _has_no_contributor_row(cur, email, owner):
    cur.execute("SELECT COUNT(*) AS n FROM subscription WHERE email=%s AND subscription=%s AND owner=%s",
                (email, CONTRIBUTOR_PRODUCT, owner))
    return cur.fetchone()["n"] == 0


def terminate_contributor_subscription(cur, email, owner):
    cur.execute(
        "UPDATE subscription SET subscription_status='Terminated' "
        "WHERE email=%s AND subscription=%s AND owner=%s",
        (email, CONTRIBUTOR_PRODUCT, owner),
    )


# --- outbound mail cap --------------------------------------------------------------------------

def mail_sent_since(cap_key, since):
    row = _one("SELECT COUNT(*) AS n FROM enable_mail_log WHERE cap_key=%s AND created_at > %s", (cap_key, since))
    return row["n"]


def record_mail(cur, cap_key, now):
    cur.execute("INSERT INTO enable_mail_log (cap_key, created_at) VALUES (%s, %s)", (cap_key, now))


# --- contributor members -------------------------------------------------------------------------

_MEMBER_SELECT = (
    "SELECT m.user_email, m.owner_email, m.department, m.manager_name, m.manager_email, "
    "m.invite_token_hash, m.invite_expires_at, m.activated_at, m.created_at, u.full_name, "
    "(SELECT s.subscription_status FROM subscription s WHERE s.email=m.user_email "
    " AND s.subscription=%s AND s.owner=m.owner_email ORDER BY s.my_row_id DESC LIMIT 1) AS subscription_status "
    "FROM enable_members m LEFT JOIN users u ON u.email=m.user_email "
)


def member_for_owner(owner, email):
    return _one(_MEMBER_SELECT + "WHERE m.user_email=%s AND m.owner_email=%s", (CONTRIBUTOR_PRODUCT, email, owner))


def member_owner(email):
    """Owner of the contributor row for this email under any owner, or None."""
    row = _one("SELECT owner_email FROM enable_members WHERE user_email=%s", (email,))
    return row["owner_email"] if row else None


def members_for_owner(owner):
    return _all(_MEMBER_SELECT + "WHERE m.owner_email=%s ORDER BY m.created_at, m.user_email",
                (CONTRIBUTOR_PRODUCT, owner))


def insert_member(cur, email, owner, department, manager_name, manager_email, token_hash, expires_at, activated_at, now):
    cur.execute(
        "INSERT INTO enable_members (user_email, owner_email, department, manager_name, manager_email, "
        "invite_token_hash, invite_expires_at, activated_at, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (email, owner, department, manager_name, manager_email, token_hash, expires_at, activated_at, now),
    )


def update_member_fields(cur, email, owner, department, manager_name, manager_email):
    cur.execute(
        "UPDATE enable_members SET department=%s, manager_name=%s, manager_email=%s "
        "WHERE user_email=%s AND owner_email=%s",
        (department, manager_name, manager_email, email, owner),
    )


def set_invite(cur, email, owner, token_hash, expires_at):
    cur.execute(
        "UPDATE enable_members SET invite_token_hash=%s, invite_expires_at=%s "
        "WHERE user_email=%s AND owner_email=%s",
        (token_hash, expires_at, email, owner),
    )


def clear_invite(cur, email, owner):
    cur.execute(
        "UPDATE enable_members SET invite_token_hash=NULL, invite_expires_at=NULL "
        "WHERE user_email=%s AND owner_email=%s",
        (email, owner),
    )


def member_for_invite_hash(token_hash):
    """Member row whose pending invite matches the hash (no expiry check here; the claim checks it)."""
    return _one(
        "SELECT user_email, owner_email, invite_expires_at FROM enable_members WHERE invite_token_hash=%s",
        (token_hash,),
    )


def claim_invite(cur, email, token_hash, now):
    """Single use: clears the hash only if it still matches and has not expired. Returns rowcount (1 = claimed)."""
    cur.execute(
        "UPDATE enable_members SET invite_token_hash=NULL, invite_expires_at=NULL, activated_at=%s "
        "WHERE user_email=%s AND invite_token_hash=%s AND invite_expires_at > %s",
        (now, email, token_hash, now),
    )
    return cur.rowcount


# --- catalog -------------------------------------------------------------------------------------

def job_functions():
    return _all(f"SELECT Id AS id, title, descr FROM {JOB_FUNCTION_TABLE} ORDER BY title")


def job_function(job_function_id):
    return _one(f"SELECT Id AS id, title, descr FROM {JOB_FUNCTION_TABLE} WHERE Id=%s", (job_function_id,))


def job_titles(job_function_id):
    return _all("SELECT Id AS id, title FROM job_title WHERE job_functionality_id=%s ORDER BY title",
                (job_function_id,))


def job_title(job_title_id):
    return _one("SELECT Id AS id, title, job_functionality_id FROM job_title WHERE Id=%s", (job_title_id,))


def skills(job_function_id, job_title_id):
    """[{id, isCore, title, descr}] for the job title (falls back to job function), plus core competencies."""
    cur = _cursor()
    try:
        rows = procedures.get_assessment(cur, job_function_id, job_title_id)
    finally:
        cur.close()
    return [
        {"id": r["Id"], "isCore": bool(r["isCore"]), "title": r["Title"], "descr": r["descr"]}
        for r in rows
    ]


# --- assessments ---------------------------------------------------------------------------------

_ASSESSMENT_SELECT = (
    "SELECT a.id, a.user_email, a.owner_email, a.job_function_id, a.job_title_id, a.years_experience, "
    "a.ratings, a.score, a.created_at, a.updated_at, jf.title AS job_function, jt.title AS job_title "
    f"FROM enable_assessments a LEFT JOIN {JOB_FUNCTION_TABLE} jf ON jf.Id=a.job_function_id "
    "LEFT JOIN job_title jt ON jt.Id=a.job_title_id "
)


def assessment_for_user(assessment_id, user_email):
    return _one(_ASSESSMENT_SELECT + "WHERE a.id=%s AND a.user_email=%s", (assessment_id, user_email))


def assessments_for_user(user_email):
    return _all(_ASSESSMENT_SELECT + "WHERE a.user_email=%s ORDER BY a.created_at, a.id", (user_email,))


def assessments_for_owner(owner):
    return _all(_ASSESSMENT_SELECT + "WHERE a.owner_email=%s ORDER BY a.created_at, a.id", (owner,))


def insert_assessment(cur, user_email, owner, job_function_id, job_title_id, years, ratings_json, score, now):
    cur.execute(
        "INSERT INTO enable_assessments (user_email, owner_email, job_function_id, job_title_id, "
        "years_experience, ratings, score, created_at, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (user_email, owner, job_function_id, job_title_id, years, ratings_json, score, now, now),
    )
    return cur.lastrowid


def update_assessment(cur, assessment_id, user_email, years, ratings_json, score, now):
    cur.execute(
        "UPDATE enable_assessments SET years_experience=%s, ratings=%s, score=%s, updated_at=%s "
        "WHERE id=%s AND user_email=%s",
        (years, ratings_json, score, now, assessment_id, user_email),
    )


def insert_history(cur, assessment_id, kind, ratings_json, score, note, now):
    cur.execute(
        "INSERT INTO enable_assessment_history (assessment_id, kind, ratings, score, note, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (assessment_id, kind, ratings_json, score, note, now),
    )


def history_for(assessment_id):
    return _all(
        "SELECT kind, score, note, created_at FROM enable_assessment_history "
        "WHERE assessment_id=%s ORDER BY created_at, id",
        (assessment_id,),
    )


# --- reviews -------------------------------------------------------------------------------------

_REVIEW_COLS = (
    "id, assessment_id, kind, reviewer_email, expires_at, submitted_at, score, comment, created_at"
)


def insert_review(cur, assessment_id, kind, reviewer_email, token_hash, expires_at, now):
    cur.execute(
        "INSERT INTO enable_reviews (assessment_id, kind, reviewer_email, token_hash, expires_at, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (assessment_id, kind, reviewer_email, token_hash, expires_at, now),
    )
    return cur.lastrowid


def reviews_requested_since(user_email, since):
    """Review recipients this contributor has asked for since the given time (all their assessments)."""
    row = _one(
        "SELECT COUNT(*) AS n FROM enable_reviews r JOIN enable_assessments a ON a.id=r.assessment_id "
        "WHERE a.user_email=%s AND r.created_at > %s",
        (user_email, since),
    )
    return row["n"]


def reviews_for_assessment(assessment_id):
    return _all(f"SELECT {_REVIEW_COLS} FROM enable_reviews WHERE assessment_id=%s ORDER BY created_at, id",
                (assessment_id,))


def reviews_for_owner(owner):
    return _all(
        "SELECT r.id, r.assessment_id, r.kind, r.reviewer_email, r.expires_at, r.submitted_at, "
        "r.score, r.comment, r.created_at FROM enable_reviews r "
        "JOIN enable_assessments a ON a.id=r.assessment_id WHERE a.owner_email=%s",
        (owner,),
    )


def review_by_token_hash(token_hash):
    """Review plus the assessment context a reviewer needs. Ratings of the contributor are read by the caller."""
    return _one(
        "SELECT r.id, r.assessment_id, r.kind, r.reviewer_email, r.expires_at, r.submitted_at, "
        "a.user_email, a.owner_email, a.years_experience, a.ratings AS self_ratings, a.job_function_id, "
        "a.job_title_id, jt.title AS job_title, u.full_name AS contributor_name "
        "FROM enable_reviews r JOIN enable_assessments a ON a.id=r.assessment_id "
        "LEFT JOIN job_title jt ON jt.Id=a.job_title_id LEFT JOIN users u ON u.email=a.user_email "
        "WHERE r.token_hash=%s",
        (token_hash,),
    )


def submit_review(cur, review_id, ratings_json, score, comment, now):
    """Single use: only a pending, unexpired review is written. Returns rowcount (1 = submitted)."""
    cur.execute(
        "UPDATE enable_reviews SET submitted_at=%s, ratings=%s, score=%s, comment=%s "
        "WHERE id=%s AND submitted_at IS NULL AND expires_at > %s",
        (now, ratings_json, score, comment, review_id, now),
    )
    return cur.rowcount
