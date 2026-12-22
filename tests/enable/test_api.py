"""DB-backed API tests (skipped unless ENABLE_TEST_DB_* is set; see conftest).

Two admins (A, B) and two contributors (ann, bob, both under A) cover the isolation rules. Scores are asserted
from the spec formula; the client never supplies a score or an identity.
"""
import hashlib
import io
import json
import re

import bcrypt
import pytest

from types import SimpleNamespace

from enable import mail as mail_mod
from opus_api.services import llm as llm_module

ADMIN_A = "admin-a@corp.test"
ADMIN_B = "admin-b@corp.test"
ANN = "ann@corp.test"
BOB = "bob@corp.test"
PASSWORD = "correct-horse-1"
ADMIN_URL = "/api/enable/admin"


REAL_CAP = mail_mod._cap_allows  # the conftest stub is replaced per test; these tests restore the real one

TOKEN_RE = re.compile(r"/enable/(?:invite|review)/([A-Za-z0-9_\-]+)")


def token_from_mail(mail_log, to, path="invite"):
    """Raw token from the most recent email to `to` that links to /enable/<path>/<token>."""
    for msg in reversed(mail_log):
        if msg["to"] == to and f"/enable/{path}/" in msg["html"]:
            return TOKEN_RE.search(msg["html"]).group(1)
    raise AssertionError(f"no {path} email to {to}")


def create_contributor(client, headers, email, **extra):
    body = {"email": email, "fullName": "Ann Lee", "department": "Engineering",
            "managerName": "Mo Manager", "managerEmail": "mo@corp.test"}
    body.update(extra)
    return client.post(f"{ADMIN_URL}/contributors", json=body, headers=headers)


def accept_invite(client, mail_log, email, password=PASSWORD):
    token = token_from_mail(mail_log, email)
    r = client.post(f"/api/enable/invite/{token}", json={"password": password})
    assert r.status_code == 200, r.get_json()
    return token


def login(client, email, password=PASSWORD):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.get_json()
    return {"Authorization": f"Bearer {r.get_json()['access_token']}"}


def contributor_headers(client, mail_log, email):
    accept_invite(client, mail_log, email)
    return login(client, email)


def one(db, sql, params=()):
    db.commit()  # end the previous read transaction so this read sees the app's latest commit
    cur = db.cursor()
    cur.execute(sql, params)
    return cur.fetchone()


def set_sql(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    db.commit()


def fake_llm(content):
    """Stands in for opus_api.services.llm.get_client: returns `content` as the model reply."""
    def get_client(**kwargs):
        def create(**kw):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return get_client


def assessment_payload(ratings, years, **extra):
    body = {"jobFunctionId": 1, "jobTitleId": 10, "yearsExperience": years, "ratings": ratings}
    body.update(extra)
    return body


def rating(skill_id, value, is_core=False):
    return {"id": skill_id, "isCore": is_core, "rating": value}


# --- invite lifecycle ----------------------------------------------------------------------------

def test_create_contributor_sends_invite_and_stores_only_the_hash(client, db, admin_a, mail_log):
    r = create_contributor(client, admin_a, ANN)
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["emailSent"] is True
    assert body["contributor"] == {
        "email": ANN, "fullName": "Ann Lee", "department": "Engineering", "managerName": "Mo Manager",
        "managerEmail": "mo@corp.test", "status": "invited", "assessmentCount": 0, "latestScore": None,
    }
    assert "password" not in json.dumps(body).lower()
    invite_mail = mail_log[-1]
    assert invite_mail["to"] == ANN and "/enable/invite/" in invite_mail["html"]
    token = token_from_mail(mail_log, ANN)
    stored = one(db, "SELECT invite_token_hash FROM enable_members WHERE user_email=%s", (ANN,))[0]
    assert stored == hashlib.sha256(token.encode()).hexdigest()
    assert stored != token


def test_invite_is_single_use_and_gets_a_password(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    token = token_from_mail(mail_log, ANN)
    assert client.get(f"/api/enable/invite/{token}").get_json() == {"email": ANN, "fullName": "Ann Lee"}
    assert client.post(f"/api/enable/invite/{token}", json={"password": "short"}).status_code == 400
    assert client.post(f"/api/enable/invite/{token}", json={"password": PASSWORD}).status_code == 200
    assert client.post(f"/api/enable/invite/{token}", json={"password": "another-one-2"}).status_code == 404
    assert client.get(f"/api/enable/invite/{token}").status_code == 404
    pw_hash = one(db, "SELECT password_hash, verification_status FROM users WHERE email=%s", (ANN,))
    assert bcrypt.checkpw(PASSWORD.encode(), pw_hash[0].encode())
    assert pw_hash[1] == "Verified"
    assert login(client, ANN)  # the new contributor can sign in


def test_expired_invite_is_404(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    token = token_from_mail(mail_log, ANN)
    set_sql(db, "UPDATE enable_members SET invite_expires_at = UTC_TIMESTAMP() - INTERVAL 1 MINUTE WHERE user_email=%s", (ANN,))
    assert client.get(f"/api/enable/invite/{token}").status_code == 404
    assert client.post(f"/api/enable/invite/{token}", json={"password": PASSWORD}).status_code == 404


def test_resend_invite_replaces_the_old_token(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    old = token_from_mail(mail_log, ANN)
    r = client.post(f"{ADMIN_URL}/contributors/{ANN}/resend-invite", headers=admin_a)
    assert r.status_code == 200 and r.get_json() == {"emailSent": True}
    new = token_from_mail(mail_log, ANN)
    assert new != old
    assert client.get(f"/api/enable/invite/{old}").status_code == 404
    assert client.get(f"/api/enable/invite/{new}").status_code == 200


def test_existing_account_keeps_its_password_and_gets_a_notice(client, admin_a, mail_log, db):
    original = bcrypt.hashpw(b"their-own-password", bcrypt.gensalt()).decode()
    set_sql(db, "INSERT INTO users (email, password_hash, verification_status, created_at, full_name) "
                "VALUES (%s, %s, 'Verified', UTC_TIMESTAMP(), 'Old Name')", (ANN, original))
    r = create_contributor(client, admin_a, ANN)
    assert r.status_code == 201
    assert r.get_json()["contributor"]["status"] == "active"
    notice = mail_log[-1]
    assert "/enable/invite/" not in notice["html"] and "/auth/sign-in" in notice["html"]
    stored = one(db, "SELECT password_hash FROM users WHERE email=%s", (ANN,))[0]
    assert stored == original


# --- isolation: two admins, two contributors ----------------------------------------------------

def test_admin_cannot_touch_another_admins_contributor(client, admin_a, admin_b, mail_log):
    create_contributor(client, admin_a, ANN)
    assert client.get(f"{ADMIN_URL}/contributors", headers=admin_b).get_json() == {"count": 0, "contributors": []}
    assert client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"department": "X"}, headers=admin_b).status_code == 404
    assert client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_b).status_code == 404
    assert client.post(f"{ADMIN_URL}/contributors/{ANN}/resend-invite", headers=admin_b).status_code == 404
    assert client.get(f"{ADMIN_URL}/contributors/{ANN}/assessments", headers=admin_b).status_code == 404
    assert client.get(f"{ADMIN_URL}/overview", headers=admin_b).get_json()["totals"]["contributors"] == 0
    # ... and cannot re-add an email that already belongs to admin A
    assert create_contributor(client, admin_b, ANN).status_code == 409
    # admin A still sees and controls it
    assert client.get(f"{ADMIN_URL}/contributors", headers=admin_a).get_json()["count"] == 1


def test_contributor_cannot_read_another_contributors_assessment(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    create_contributor(client, admin_a, BOB, fullName="Bob Lee")
    ann_h = contributor_headers(client, mail_log, ANN)
    bob_h = contributor_headers(client, mail_log, BOB)
    created = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 2), headers=ann_h)
    assert created.status_code == 201
    aid = created.get_json()["id"]
    assert client.get(f"/api/enable/assessments/{aid}", headers=bob_h).status_code == 404
    assert client.put(f"/api/enable/assessments/{aid}", json=assessment_payload([rating(101, 1)], 1), headers=bob_h).status_code == 404
    assert client.post(f"/api/enable/assessments/{aid}/share", json={"email": "m@corp.test"}, headers=bob_h).status_code == 404
    assert client.get("/api/enable/assessments", headers=bob_h).get_json() == []
    assert len(client.get("/api/enable/assessments", headers=ann_h).get_json()) == 1


def test_role_gates_and_expired_subscription(client, admin_a, make_headers, db):
    contributor = make_headers("gate-c@corp.test", subscription="Enable-Contributor", owner=ADMIN_A)
    r = client.get("/api/enable/assessments", headers=admin_a)
    assert r.status_code == 403 and "Enable-Contributor" in r.get_json()["message"]
    r = client.get(f"{ADMIN_URL}/contributors", headers=contributor)
    assert r.status_code == 403 and "Enable subscription" in r.get_json()["message"]
    nobody = make_headers("gate-n@corp.test")
    assert client.get(f"{ADMIN_URL}/overview", headers=nobody).status_code == 403
    expired = make_headers("gate-e@corp.test", subscription="Enable", expires_in_days=-1)
    assert client.get(f"{ADMIN_URL}/overview", headers=expired).status_code == 403


def test_missing_or_bad_token_is_401_with_message(client):
    r = client.get(f"{ADMIN_URL}/contributors")
    assert r.status_code == 401 and isinstance(r.get_json()["message"], str)


def test_conflicting_emails_are_409(client, admin_a, make_headers):
    make_headers(ADMIN_B, subscription="Enable")
    assert create_contributor(client, admin_a, ADMIN_B).status_code == 409   # another admin
    assert create_contributor(client, admin_a, ADMIN_A).status_code == 409   # self
    assert create_contributor(client, admin_a, ANN).status_code == 201
    assert create_contributor(client, admin_a, ANN).status_code == 409       # duplicate


def test_deactivation_blocks_access_and_keeps_data(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    client.post("/api/enable/assessments", json=assessment_payload([rating(101, 4)], 5), headers=ann_h)
    r = client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    assert r.status_code == 200
    assert one(db, "SELECT subscription_status FROM subscription WHERE email=%s AND subscription='Enable-Contributor'", (ANN,))[0] == "Terminated"
    assert client.get("/api/enable/assessments", headers=ann_h).status_code == 403
    assert client.post(f"{ADMIN_URL}/contributors/{ANN}/resend-invite", headers=admin_a).status_code == 409
    listing = client.get(f"{ADMIN_URL}/contributors", headers=admin_a).get_json()
    assert listing["count"] == 0 and listing["contributors"][0]["status"] == "inactive"
    assert one(db, "SELECT COUNT(*) FROM enable_assessments WHERE user_email=%s", (ANN,))[0] == 1


def test_patch_updates_fields_and_clears_manager_email(client, admin_a):
    create_contributor(client, admin_a, ANN)
    r = client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"fullName": "Ann Q. Lee", "managerEmail": ""}, headers=admin_a)
    assert r.status_code == 200
    c = r.get_json()["contributor"]
    assert c["fullName"] == "Ann Q. Lee" and c["managerEmail"] == "" and c["department"] == "Engineering"
    assert client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"managerEmail": "not-an-email"}, headers=admin_a).status_code == 400


# --- assessments and scoring ---------------------------------------------------------------------

def test_client_cannot_set_score_or_identity(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    create_contributor(client, admin_a, BOB, fullName="Bob Lee")
    ann_h = contributor_headers(client, mail_log, ANN)
    body = assessment_payload([rating(101, 3)], 2, score=100, userEmail=BOB, owner=ADMIN_B, owner_email=ADMIN_B)
    r = client.post("/api/enable/assessments", json=body, headers=ann_h)
    assert r.status_code == 201
    assert r.get_json()["score"] == 56.25            # 75 x 0.75 (24 months), not the client's 100
    row = one(db, "SELECT user_email, owner_email, score FROM enable_assessments WHERE id=%s", (r.get_json()["id"],))
    assert row[0] == ANN and row[1] == ADMIN_A and float(row[2]) == 56.25
    bob_h = contributor_headers(client, mail_log, BOB)
    assert client.get("/api/enable/assessments", headers=bob_h).get_json() == []


def test_reassess_appends_history_and_recomputes(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 5), rating(102, 5)], 5), headers=ann_h).get_json()["id"]
    assert client.get(f"/api/enable/assessments/{aid}", headers=ann_h).get_json()["history"][0]["score"] == 100.0
    r = client.put(f"/api/enable/assessments/{aid}", json={"yearsExperience": 2, "ratings": [rating(102, 1)]}, headers=ann_h)
    assert r.status_code == 200 and r.get_json()["score"] == 18.75   # 25 x 0.75
    detail = client.get(f"/api/enable/assessments/{aid}", headers=ann_h).get_json()
    assert [h["kind"] for h in detail["history"]] == ["self", "reassess"]
    assert [h["score"] for h in detail["history"]] == [100.0, 18.75]


def test_catalog_keys_skills_by_id_and_kind_and_checks_title(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    r = client.get("/api/enable/catalog/skills?jobFunctionId=1&jobTitleId=10", headers=ann_h)
    keys = {(s["id"], s["isCore"]) for s in r.get_json()}
    assert {(101, False), (101, True), (102, False), (1, True)} <= keys
    fallback = client.get("/api/enable/catalog/skills?jobFunctionId=1&jobTitleId=11", headers=ann_h).get_json()
    assert {s["id"] for s in fallback if not s["isCore"]} == {103}
    assert client.get("/api/enable/catalog/skills?jobFunctionId=1&jobTitleId=20", headers=ann_h).status_code == 400
    assert client.get("/api/enable/catalog/skills?jobFunctionId=abc&jobTitleId=10", headers=ann_h).status_code == 400
    jobs = client.get("/api/enable/catalog/job-functions", headers=ann_h).get_json()
    assert {"id": 1, "title": "Engineering", "descr": "Builds things"} in jobs
    assert {t["id"] for t in client.get("/api/enable/catalog/job-titles?jobFunctionId=1", headers=ann_h).get_json()} == {10, 11}


def test_endpoint_analysis_uses_ai_score_and_keeps_self_score(client, admin_a, mail_log, db, monkeypatch):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 2), headers=ann_h).get_json()["id"]

    reply = json.dumps({"ratings": [{"index": 1, "rating": 5}, {"index": 99, "rating": 5}], "summary": "Strong API work"})
    monkeypatch.setattr(llm_module, "get_client", fake_llm(reply))
    r = client.post(f"/api/enable/assessments/{aid}/endpoints", data={"jobDescription": "We need APIs"}, headers=ann_h)
    assert r.status_code == 200
    body = r.get_json()
    assert body["summary"] == "Strong API work" and body["score"] == 75.0   # one skill at 5 = 100, x0.75 (24 months)
    detail = client.get(f"/api/enable/assessments/{aid}", headers=ann_h).get_json()
    assert detail["score"] == 56.25
    assert [h["kind"] for h in detail["history"]] == ["self", "endpoint"]

    monkeypatch.setattr(llm_module, "get_client", fake_llm("not json at all"))
    assert client.post(f"/api/enable/assessments/{aid}/endpoints", data={"jobDescription": "x"}, headers=ann_h).status_code == 502
    assert client.post(f"/api/enable/assessments/{aid}/endpoints", data={}, headers=ann_h).status_code == 400
    bad_type = {"file": (io.BytesIO(b"hello"), "cv.txt")}
    assert client.post(f"/api/enable/assessments/{aid}/endpoints", data=bad_type, headers=ann_h).status_code == 400
    big = {"file": (io.BytesIO(b"%PDF-" + b"0" * (5 * 1024 * 1024 + 10)), "cv.pdf")}
    assert client.post(f"/api/enable/assessments/{aid}/endpoints", data=big, headers=ann_h).status_code == 413


def test_docx_upload_is_read_in_memory(client, admin_a, mail_log, monkeypatch):
    from docx import Document

    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 2), headers=ann_h).get_json()["id"]
    doc = Document()
    doc.add_paragraph("Five years building APIs in Flask")
    buf = io.BytesIO()
    doc.save(buf)
    seen = {}

    def fake_analyse(skills, years, text):
        seen["text"] = text
        from decimal import Decimal
        return Decimal("42.00"), "ok"

    monkeypatch.setattr("enable.routes_contributor.analysis.analyse", fake_analyse)
    buf.seek(0)
    r = client.post(f"/api/enable/assessments/{aid}/endpoints",
                    data={"file": (buf, "cv.docx")}, headers=ann_h)
    assert r.status_code == 200 and r.get_json()["score"] == 42.0
    assert "Flask" in seen["text"]


# --- sharing and single-use reviews --------------------------------------------------------------

def test_manager_review_is_single_use_and_scored_server_side(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    r = client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h)
    assert r.status_code == 201
    assert r.get_json()["review"]["status"] == "pending" and r.get_json()["emailSent"] is True
    token = token_from_mail(mail_log, "mo@corp.test", "review")
    page = client.get(f"/api/enable/review/{token}").get_json()
    assert page["kind"] == "manager" and page["contributorName"] == "Ann Lee" and page["jobTitle"] == "Backend Engineer"
    self_rated = {(s["id"], s["isCore"]): s["selfRating"] for s in page["skills"]}
    assert self_rated[(101, False)] == 3 and self_rated[(102, False)] is None
    body = {"ratings": [rating(101, 4)], "comment": "Good", "score": 100}   # client score is ignored
    r = client.post(f"/api/enable/review/{token}", json=body)
    assert r.status_code == 200
    assert client.post(f"/api/enable/review/{token}", json=body).status_code == 409
    assert client.get(f"/api/enable/review/{token}").status_code == 409
    reviews = client.get(f"/api/enable/assessments/{aid}", headers=ann_h).get_json()["reviews"]
    assert reviews[0]["status"] == "submitted" and reviews[0]["score"] == 85.0   # 85 x 1.0 (60 months)
    assert reviews[0]["comment"] == "Good"


def test_expired_review_is_410(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h)
    token = token_from_mail(mail_log, "mo@corp.test", "review")
    set_sql(db, "UPDATE enable_reviews SET expires_at = UTC_TIMESTAMP() - INTERVAL 1 MINUTE")
    assert client.get(f"/api/enable/review/{token}").status_code == 410
    assert client.post(f"/api/enable/review/{token}", json={"ratings": [rating(101, 2)]}).status_code == 410


def test_unknown_review_token_is_404(client):
    assert client.get("/api/enable/review/not-a-real-token").status_code == 404


def test_360_request_dedupes_limits_and_refuses_self(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    url = f"/api/enable/assessments/{aid}/360"
    r = client.post(url, json={"emails": ["p1@corp.test", "P1@corp.test", "p2@corp.test"]}, headers=ann_h)
    assert r.status_code == 201 and len(r.get_json()["reviews"]) == 2 and r.get_json()["emailsSent"] == 2
    assert client.post(url, json={"emails": [f"u{i}@corp.test" for i in range(11)]}, headers=ann_h).status_code == 400
    assert client.post(url, json={"emails": [ANN]}, headers=ann_h).status_code == 400


# --- admin overview ------------------------------------------------------------------------------

def test_overview_totals_departments_and_gaps(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    create_contributor(client, admin_a, BOB, fullName="Bob Lee", department="", managerName="", managerEmail="")
    ann_h = contributor_headers(client, mail_log, ANN)
    client.post("/api/enable/assessments", json=assessment_payload([rating(101, 2), rating(102, 1)], 5), headers=ann_h)
    ov = client.get(f"{ADMIN_URL}/overview", headers=admin_a).get_json()
    assert ov["totals"]["contributors"] == 2 and ov["totals"]["assessed"] == 1
    assert ov["totals"]["averageScore"] == 37.5         # ann: mean(50, 25) x 1.0 (60 months)
    names = [d["name"] for d in ov["departments"]]
    assert names == ["Engineering", "Unassigned"]
    eng = ov["departments"][0]
    assert eng["managers"][0]["email"] == "mo@corp.test" and eng["managers"][0]["contributors"][0]["email"] == ANN
    assert ov["skillGaps"][0] == {"title": "SQL", "averagePercent": 25.0, "responses": 1}


# --- atomic single-use gates (the conditional UPDATE itself, not just the lookup in front of it) ----

def test_claim_invite_is_atomic_single_use(app_ctx, client, admin_a, mail_log, db):
    from enable import repo, tokens

    create_contributor(client, admin_a, ANN)
    token_hash = tokens.hash_token(token_from_mail(mail_log, ANN))
    now = __import__("datetime").datetime.utcnow()
    with repo.transaction() as cur:
        assert repo.claim_invite(cur, ANN, token_hash, now) == 1
    with repo.transaction() as cur:
        assert repo.claim_invite(cur, ANN, token_hash, now) == 0   # the same hash cannot claim twice


def test_submit_review_is_atomic_single_use(app_ctx, client, admin_a, mail_log, db):
    from enable import repo

    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h)
    review_id = one(db, "SELECT id FROM enable_reviews WHERE assessment_id=%s", (aid,))[0]
    now = __import__("datetime").datetime.utcnow()
    ratings_json = repo.json_dump([{"id": 101, "isCore": False, "rating": 2, "title": "APIs"}])
    with repo.transaction() as cur:
        assert repo.submit_review(cur, review_id, ratings_json, 50, None, now) == 1
    with repo.transaction() as cur:
        assert repo.submit_review(cur, review_id, ratings_json, 50, None, now) == 0


# --- coordinator follow-up: unverified accounts, reactivation, rate limits, PATCH guard, auth rules ----

def _set_user(db, email, password_hash, status, name):
    set_sql(db, "INSERT INTO users (email, password_hash, verification_status, created_at, full_name) "
                "VALUES (%s, %s, %s, UTC_TIMESTAMP(), %s)", (email, password_hash, status, name))


def test_existing_unverified_account_gets_an_invite_and_its_password_is_replaced(client, admin_a, mail_log, db):
    original = bcrypt.hashpw(b"never-verified-pw", bcrypt.gensalt()).decode()
    _set_user(db, ANN, original, "Pending", "Ann Old")
    set_sql(db, "UPDATE users SET verification_token='old-verify-token', token_expiration=UTC_TIMESTAMP() + INTERVAL 1 DAY WHERE email=%s", (ANN,))
    r = create_contributor(client, admin_a, ANN)
    assert r.status_code == 201
    assert r.get_json()["contributor"]["status"] == "invited" and r.get_json()["emailSent"] is True
    assert "/enable/invite/" in mail_log[-1]["html"]
    stored, token_col, exp_col = one(db, "SELECT password_hash, verification_token, token_expiration FROM users WHERE email=%s", (ANN,))
    assert stored != original and not bcrypt.checkpw(b"never-verified-pw", stored.encode())   # replaced by a placeholder
    assert token_col is None and exp_col is None                                              # old verification token gone
    accept_invite(client, mail_log, ANN, password="brand-new-pass-1")
    assert one(db, "SELECT verification_status FROM users WHERE email=%s", (ANN,))[0] == "Verified"
    assert login(client, ANN, password="brand-new-pass-1")


def test_verified_existing_account_password_is_never_touched(client, admin_a, mail_log, db):
    original = bcrypt.hashpw(b"their-own-password", bcrypt.gensalt()).decode()
    _set_user(db, ANN, original, "Verified", "Ann Old")
    assert create_contributor(client, admin_a, ANN).status_code == 201
    assert one(db, "SELECT password_hash FROM users WHERE email=%s", (ANN,))[0] == original


def test_stored_email_spelling_is_used_and_accent_collision_is_refused(client, admin_a, mail_log, db):
    _set_user(db, "Ann.Stored@Corp.test", bcrypt.hashpw(b"x-pass-12", bcrypt.gensalt()).decode(), "Verified", "Ann")
    r = create_contributor(client, admin_a, "ann.stored@corp.test")       # same address, different case
    assert r.status_code == 201
    assert r.get_json()["contributor"]["email"] == "Ann.Stored@Corp.test"
    assert one(db, "SELECT user_email FROM enable_members WHERE owner_email=%s", (ADMIN_A,))[0] == "Ann.Stored@Corp.test"
    assert one(db, "SELECT COUNT(*) FROM subscription WHERE email=%s AND subscription='Enable-Contributor'", ("Ann.Stored@Corp.test",))[0] == 1
    # an accent-insensitive collation would match this to josé@ when asked for jose@; refuse it
    _set_user(db, "josé@corp.test", bcrypt.hashpw(b"x-pass-12", bcrypt.gensalt()).decode(), "Verified", "Jo")
    r = create_contributor(client, admin_a, "jose@corp.test")
    assert r.status_code == 409 and "different spelling" in r.get_json()["message"]


def test_same_admin_reactivates_inactive_contributor_and_keeps_assessments(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 4)], 5), headers=ann_h).get_json()["id"]
    assert client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a).status_code == 200
    r = create_contributor(client, admin_a, ANN, department="Operations", managerName="Ria", managerEmail="ria@corp.test")
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["emailSent"] is True and body["contributor"]["status"] == "active"
    assert body["contributor"]["department"] == "Operations" and body["contributor"]["managerEmail"] == "ria@corp.test"
    assert "/auth/sign-in" in mail_log[-1]["html"] and "/enable/invite/" not in mail_log[-1]["html"]
    assert one(db, "SELECT subscription_status FROM subscription WHERE email=%s AND subscription='Enable-Contributor'", (ANN,))[0] == "Active"
    assert client.get("/api/enable/assessments", headers=ann_h).get_json()[0]["id"] == aid


def test_reactivating_a_never_activated_contributor_sends_a_fresh_invite(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    old = token_from_mail(mail_log, ANN)
    client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    r = create_contributor(client, admin_a, ANN)
    assert r.status_code == 200 and r.get_json()["contributor"]["status"] == "invited"
    new = token_from_mail(mail_log, ANN)
    assert new != old
    assert client.get(f"/api/enable/invite/{old}").status_code == 404
    assert client.get(f"/api/enable/invite/{new}").status_code == 200


def test_reactivation_is_only_for_the_same_admins_inactive_contributor(client, admin_a, admin_b, mail_log):
    create_contributor(client, admin_a, ANN)
    assert create_contributor(client, admin_a, ANN).status_code == 409          # active: 409
    assert create_contributor(client, admin_b, ANN).status_code == 409          # other admin's: 409
    client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    assert create_contributor(client, admin_b, ANN).status_code == 409          # still other admin's: 409
    assert create_contributor(client, admin_a, ANN).status_code == 200          # same admin: reactivates


def test_share_is_limited_to_ten_an_hour_per_user(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    create_contributor(client, admin_a, BOB, fullName="Bob Lee")
    ann_h = contributor_headers(client, mail_log, ANN)
    bob_h = contributor_headers(client, mail_log, BOB)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    bid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=bob_h).get_json()["id"]
    for i in range(10):
        assert client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h).status_code == 201
    r = client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h)
    assert r.status_code == 429 and r.get_json()["message"].startswith("Too many requests")
    # the limit is per user, so Bob is unaffected
    assert client.post(f"/api/enable/assessments/{bid}/share", json={"email": "mo@corp.test"}, headers=bob_h).status_code == 201


def test_360_is_limited_to_ten_an_hour_per_user(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    for i in range(10):
        assert client.post(f"/api/enable/assessments/{aid}/360", json={"emails": [f"p{i}@corp.test"]}, headers=ann_h).status_code == 201
    assert client.post(f"/api/enable/assessments/{aid}/360", json={"emails": ["x@corp.test"]}, headers=ann_h).status_code == 429


def test_endpoint_analysis_is_limited_to_twenty_an_hour(client, admin_a, mail_log, monkeypatch):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    reply = json.dumps({"ratings": [{"index": 1, "rating": 2}], "summary": "ok"})
    monkeypatch.setattr(llm_module, "get_client", fake_llm(reply))
    for _ in range(20):
        assert client.post(f"/api/enable/assessments/{aid}/endpoints", data={"jobDescription": "x"}, headers=ann_h).status_code == 200
    assert client.post(f"/api/enable/assessments/{aid}/endpoints", data={"jobDescription": "x"}, headers=ann_h).status_code == 429


def test_resend_invite_is_limited_to_five_an_hour_per_admin(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    for _ in range(5):
        assert client.post(f"{ADMIN_URL}/contributors/{ANN}/resend-invite", headers=admin_a).status_code == 200
    assert client.post(f"{ADMIN_URL}/contributors/{ANN}/resend-invite", headers=admin_a).status_code == 429


def test_patch_cannot_rename_a_pre_existing_account(client, admin_a, db):
    _set_user(db, ANN, bcrypt.hashpw(b"pw-existing-1", bcrypt.gensalt()).decode(), "Verified", "Ann Old")
    create_contributor(client, admin_a, ANN)
    r = client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"fullName": "Someone Else"}, headers=admin_a)
    assert r.status_code == 409 and "existed before" in r.get_json()["message"]
    assert client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"fullName": "Ann Old"}, headers=admin_a).status_code == 200
    assert client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"department": "Ops"}, headers=admin_a).status_code == 200


def test_managed_contributor_loses_access_when_admin_is_inactive(client, admin_a, mail_log, db):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    assert client.get("/api/enable/assessments", headers=ann_h).status_code == 200
    set_sql(db, "UPDATE subscription SET subscription_status='Terminated' WHERE email=%s AND subscription='Enable'", (ADMIN_A,))
    r = client.get("/api/enable/assessments", headers=ann_h)
    assert r.status_code == 403 and "manages you" in r.get_json()["message"]
    set_sql(db, "UPDATE subscription SET subscription_status='Active' WHERE email=%s AND subscription='Enable'", (ADMIN_A,))
    assert client.get("/api/enable/assessments", headers=ann_h).status_code == 200


def test_legacy_contributor_without_owner_keeps_access_owned_by_itself(client, make_headers, db):
    legacy = "legacy@corp.test"
    h = make_headers(legacy, subscription="Enable-Contributor")
    set_sql(db, "UPDATE subscription SET owner=NULL WHERE email=%s AND subscription='Enable-Contributor'", (legacy,))
    assert client.get("/api/enable/assessments", headers=h).status_code == 200
    r = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 2), headers=h)
    assert r.status_code == 201
    assert one(db, "SELECT owner_email FROM enable_assessments WHERE user_email=%s", (legacy,))[0] == legacy


# --- B2: create rate limit and per-recipient mail cap ---------------------------------------------

def test_create_is_limited_to_sixty_an_hour_per_admin(client, admin_a):
    for _ in range(60):
        assert client.post(f"{ADMIN_URL}/contributors", json={}, headers=admin_a).status_code == 400
    assert client.post(f"{ADMIN_URL}/contributors", json={}, headers=admin_a).status_code == 429


def test_add_deactivate_add_cannot_mail_one_address_more_than_three_times(client, admin_a, mail_log, monkeypatch):
    monkeypatch.setattr(mail_mod, "_cap_allows", REAL_CAP)
    assert create_contributor(client, admin_a, ANN).get_json()["emailSent"] is True          # mail 1
    for _ in range(2):                                                                        # mails 2 and 3
        client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
        assert create_contributor(client, admin_a, ANN).get_json()["emailSent"] is True
    client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    r = create_contributor(client, admin_a, ANN)                                              # mail 4: capped
    assert r.status_code == 200 and r.get_json()["emailSent"] is False
    assert sum(1 for m in mail_log if m["to"] == ANN) == 3


def test_mail_cap_is_per_recipient_and_rolls_over_after_24_hours(app_ctx, client, db, mail_log, monkeypatch):
    from enable import repo

    monkeypatch.setattr(mail_mod, "_cap_allows", REAL_CAP)
    for _ in range(3):
        assert mail_mod.send_notice(BOB, "Bob") is True
    assert mail_mod.send_notice(BOB, "Bob") is False
    assert mail_mod.send_notice(ANN, "Ann") is True                                           # other recipients unaffected
    set_sql(db, "UPDATE enable_mail_log SET created_at = UTC_TIMESTAMP() - INTERVAL 25 HOUR WHERE cap_key=%s", (BOB,))
    assert mail_mod.send_notice(BOB, "Bob") is True                                           # window has rolled over
    assert repo.mail_sent_since(BOB, __import__("datetime").datetime.utcnow() - __import__("datetime").timedelta(hours=24)) == 1


# --- B3: name rules and daily reviewer cap ----------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("fullName", "Ann https://evil.test"),
    ("fullName", "www.ann.test"),
    ("fullName", "Ann ://x"),
    ("fullName", "a" * 81),
    ("managerName", "Mo www.mo.test"),
    ("managerName", "m" * 81),
    ("department", "See http://x.test"),
])
def test_names_reject_links_and_overlong_person_names(client, admin_a, field, value):
    body = {"email": "new@corp.test", "fullName": "Ann Lee", "department": "Eng", "managerName": "Mo"}
    body[field] = value
    r = client.post(f"{ADMIN_URL}/contributors", json=body, headers=admin_a)
    assert r.status_code == 400, r.get_json()


def test_full_name_of_exactly_eighty_characters_is_accepted(client, admin_a):
    r = create_contributor(client, admin_a, ANN, fullName="a" * 80)
    assert r.status_code == 201
    assert client.patch(f"{ADMIN_URL}/contributors/{ANN}", json={"managerName": "https://x.test"}, headers=admin_a).status_code == 400


def test_reviewer_requests_are_capped_at_thirty_per_contributor_per_day(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    for batch in range(3):
        emails = [f"peer{batch}-{i}@corp.test" for i in range(10)]
        assert client.post(f"/api/enable/assessments/{aid}/360", json={"emails": emails}, headers=ann_h).status_code == 201
    r = client.post(f"/api/enable/assessments/{aid}/360", json={"emails": ["late@corp.test"]}, headers=ann_h)
    assert r.status_code == 429 and "30 reviews per day" in r.get_json()["message"]


# --- B4: review pages need the contributor and the managing admin to be active -------------------

def _shared_review(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    assert client.post(f"/api/enable/assessments/{aid}/share", json={"email": "mo@corp.test"}, headers=ann_h).status_code == 201
    return ann_h, token_from_mail(mail_log, "mo@corp.test", "review")


def test_review_pages_are_404_once_the_contributor_is_deactivated(client, admin_a, mail_log):
    _, token = _shared_review(client, admin_a, mail_log)
    client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    assert client.get(f"/api/enable/review/{token}").status_code == 404
    assert client.post(f"/api/enable/review/{token}", json={"ratings": [rating(101, 2)]}).status_code == 404


def test_review_pages_are_404_once_the_managing_admin_is_inactive(client, admin_a, mail_log, db):
    _, token = _shared_review(client, admin_a, mail_log)
    set_sql(db, "UPDATE subscription SET subscription_status='Terminated' WHERE email=%s AND subscription='Enable'", (ADMIN_A,))
    assert client.get(f"/api/enable/review/{token}").status_code == 404
    set_sql(db, "UPDATE subscription SET subscription_status='Active' WHERE email=%s AND subscription='Enable'", (ADMIN_A,))
    assert client.get(f"/api/enable/review/{token}").status_code == 200


# --- B5: share goes to the manager on the member row ----------------------------------------------

def test_share_must_target_the_manager_on_the_member_row(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)                                                  # managerEmail mo@corp.test
    ann_h = contributor_headers(client, mail_log, ANN)
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    r = client.post(f"/api/enable/assessments/{aid}/share", json={"email": "someone@corp.test"}, headers=ann_h)
    assert r.status_code == 400 and "mo@corp.test" in r.get_json()["message"]
    assert client.post(f"/api/enable/assessments/{aid}/share", json={"email": "MO@corp.test"}, headers=ann_h).status_code == 201


def test_legacy_contributor_without_member_row_can_share_with_anyone(client, make_headers, mail_log, db):
    legacy = "legacy-share@corp.test"
    h = make_headers(legacy, subscription="Enable-Contributor")
    aid = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=h).get_json()["id"]
    assert client.post(f"/api/enable/assessments/{aid}/share", json={"email": "anyone@corp.test"}, headers=h).status_code == 201


def test_reactivating_a_non_verified_existing_account_also_replaces_its_password(client, admin_a, mail_log, db):
    original = bcrypt.hashpw(b"stale-pass-12", bcrypt.gensalt()).decode()
    _set_user(db, ANN, original, "Pending", "Ann Old")
    create_contributor(client, admin_a, ANN)
    client.delete(f"{ADMIN_URL}/contributors/{ANN}", headers=admin_a)
    assert create_contributor(client, admin_a, ANN).status_code == 200
    stored, token_col = one(db, "SELECT password_hash, verification_token FROM users WHERE email=%s", (ANN,))
    assert stored != original and token_col is None
    assert "/enable/invite/" in mail_log[-1]["html"]


def test_review_requests_are_capped_per_contributor_and_manager_not_per_manager(client, admin_a, mail_log, monkeypatch):
    monkeypatch.setattr(mail_mod, "_cap_allows", REAL_CAP)
    people = [ANN, BOB, "c3@corp.test", "c4@corp.test", "c5@corp.test"]
    for email in people:
        create_contributor(client, admin_a, email, fullName=email.split("@")[0].title())   # default manager mo@corp.test
    headers = {}
    for email in people:
        headers[email] = contributor_headers(client, mail_log, email)
    aids = {}
    for email in people:
        aids[email] = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5),
                                  headers=headers[email]).get_json()["id"]
    # five different contributors all reach the same manager
    for email in people:
        r = client.post(f"/api/enable/assessments/{aids[email]}/share", json={"email": "mo@corp.test"}, headers=headers[email])
        assert r.status_code == 201 and r.get_json()["emailSent"] is True, email
    # one contributor repeating: three mails in total go out, then the cap holds it back
    flags = [client.post(f"/api/enable/assessments/{aids[ANN]}/share", json={"email": "mo@corp.test"},
                         headers=headers[ANN]).get_json()["emailSent"] for _ in range(3)]
    assert flags == [True, True, False]   # ANN already used one of its three above


def test_overview_pending_reviews_count_only_listed_contributors(client, admin_a, mail_log):
    create_contributor(client, admin_a, ANN)
    create_contributor(client, admin_a, BOB, fullName="Bob Lee")
    ann_h = contributor_headers(client, mail_log, ANN)
    bob_h = contributor_headers(client, mail_log, BOB)
    ann_a = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=ann_h).get_json()["id"]
    bob_a = client.post("/api/enable/assessments", json=assessment_payload([rating(101, 3)], 5), headers=bob_h).get_json()["id"]
    assert client.post(f"/api/enable/assessments/{ann_a}/share", json={"email": "mo@corp.test"}, headers=ann_h).status_code == 201
    assert client.post(f"/api/enable/assessments/{bob_a}/share", json={"email": "mo@corp.test"}, headers=bob_h).status_code == 201
    assert client.get(f"{ADMIN_URL}/overview", headers=admin_a).get_json()["totals"]["pendingReviews"] == 2
    # Bob is deactivated: his pending review no longer counts, Ann's still does
    client.delete(f"{ADMIN_URL}/contributors/{BOB}", headers=admin_a)
    assert client.get(f"{ADMIN_URL}/overview", headers=admin_a).get_json()["totals"]["pendingReviews"] == 1
