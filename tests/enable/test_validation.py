"""Request validation and token helpers. Pure; no DB."""
import hashlib

import pytest

from enable import tokens, validation
from enable.errors import ApiError

CATALOG = {(101, False): "APIs", (102, False): "SQL", (101, True): "Ownership"}


def test_email_is_lowercased_and_checked():
    assert validation.email("  Ann@Corp.TEST ") == "ann@corp.test"
    with pytest.raises(ApiError) as e:
        validation.email("not-an-email")
    assert e.value.status == 400
    assert validation.email(None, required=False) is None


def test_password_length_rules():
    assert validation.password("12345678") == "12345678"
    with pytest.raises(ApiError):
        validation.password("1234567")
    with pytest.raises(ApiError):
        validation.password("é" * 40)  # 80 bytes > bcrypt's 72-byte limit


def test_ratings_take_titles_from_catalog_and_ignore_client_extras():
    body = [{"id": 101, "isCore": False, "rating": 4, "title": "client-made-up", "score": 100}]
    out = validation.ratings(body, CATALOG)
    assert out == [{"id": 101, "isCore": False, "rating": 4, "title": "APIs"}]


def test_same_id_in_core_and_functional_are_different_skills():
    out = validation.ratings(
        [{"id": 101, "isCore": True, "rating": 2}, {"id": 101, "isCore": False, "rating": 3}], CATALOG
    )
    assert {(r["id"], r["isCore"]) for r in out} == {(101, True), (101, False)}


@pytest.mark.parametrize("bad", [
    [],
    [{"id": 999, "isCore": False, "rating": 3}],          # not in catalog
    [{"id": 101, "isCore": False, "rating": 6}],           # out of range
    [{"id": 101, "isCore": False, "rating": True}],        # bool is not a rating
    [{"id": 101, "isCore": False, "rating": 2.0}],         # float is not a rating
    [{"id": "101", "isCore": False, "rating": 2}],         # string id
    [{"id": 101, "isCore": 1, "rating": 2}],               # isCore must be a bool
    [{"id": 101, "isCore": False, "rating": 2}, {"id": 101, "isCore": False, "rating": 3}],  # duplicate
    [{"id": 101, "isCore": False, "rating": 0}],           # nothing above N/A
    "not-a-list",
])
def test_bad_ratings_are_400(bad):
    with pytest.raises(ApiError) as e:
        validation.ratings(bad, CATALOG)
    assert e.value.status == 400


def test_years_bounds_and_types():
    assert str(validation.years_experience(4.25)) == "4.3"  # one decimal, half up
    for bad in (-0.1, 100, "5", True, None):
        with pytest.raises(ApiError):
            validation.years_experience(bad)


def test_reviewer_list_limits_and_self_check():
    assert validation.reviewer_emails(["A@x.test", "a@x.test", "b@x.test"], "me@x.test") == ["a@x.test", "b@x.test"]
    with pytest.raises(ApiError):
        validation.reviewer_emails(["me@x.test"], "me@x.test")
    with pytest.raises(ApiError):
        validation.reviewer_emails([f"u{i}@x.test" for i in range(11)], "me@x.test")


def test_token_is_random_and_only_its_hash_is_predictable():
    raw = tokens.new_token()
    assert len(raw) >= 43 and raw != tokens.new_token()
    assert tokens.hash_token(raw) == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in tokens.hash_token(raw)
