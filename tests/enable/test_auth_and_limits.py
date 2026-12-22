"""Authentication on every protected route, and JSON 429s on the public token routes."""
import pytest

PROTECTED = [
    ("GET", "/api/enable/admin/contributors"),
    ("POST", "/api/enable/admin/contributors"),
    ("PATCH", "/api/enable/admin/contributors/ann@corp.test"),
    ("DELETE", "/api/enable/admin/contributors/ann@corp.test"),
    ("POST", "/api/enable/admin/contributors/ann@corp.test/resend-invite"),
    ("GET", "/api/enable/admin/overview"),
    ("GET", "/api/enable/admin/contributors/ann@corp.test/assessments"),
    ("GET", "/api/enable/catalog/job-functions"),
    ("GET", "/api/enable/catalog/job-titles?jobFunctionId=1"),
    ("GET", "/api/enable/catalog/skills?jobFunctionId=1&jobTitleId=10"),
    ("GET", "/api/enable/assessments"),
    ("POST", "/api/enable/assessments"),
    ("GET", "/api/enable/assessments/1"),
    ("PUT", "/api/enable/assessments/1"),
    ("POST", "/api/enable/assessments/1/endpoints"),
    ("POST", "/api/enable/assessments/1/share"),
    ("POST", "/api/enable/assessments/1/360"),
]


@pytest.mark.parametrize("method,url", PROTECTED)
def test_no_token_is_401_before_any_db_access(anon_client, method, url):
    r = anon_client.open(url, method=method, json={})
    assert r.status_code == 401
    assert isinstance(r.get_json()["message"], str)


@pytest.mark.parametrize("header", ["Bearer nope", "Bearer a.b.c"])
def test_garbage_token_is_401(anon_client, header):
    r = anon_client.get("/api/enable/assessments", headers={"Authorization": header})
    assert r.status_code == 401


def test_public_invite_route_is_rate_limited_with_json_429(client):
    statuses = [client.get("/api/enable/invite/not-a-token").status_code for _ in range(61)]
    assert statuses[:60] == [404] * 60
    last = client.get("/api/enable/invite/not-a-token")
    assert last.status_code == 429
    assert last.get_json() == {"message": "Too many requests. Please try again shortly."}
