"""Request-body validation. Pure functions: they return clean values or raise ApiError(400).

Identity and score never come from the body: callers take the email from the JWT and compute scores
in scoring.py. Unknown keys in a body are ignored.
"""
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import ApiError

EMAIL_MAX = 255
NAME_MAX = 255
PERSON_NAME_MAX = 80  # full names and manager names
# Names and free-text labels must not carry links: http(s)://, www., or any "://".
URL_RE = re.compile(r"(?i)(https?://|www\.|://)")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 8
MAX_PASSWORD_BYTES = 72  # bcrypt uses at most 72 bytes; longer input would be silently truncated
MAX_YEARS = Decimal("99.9")
MAX_REVIEWERS = 10
MAX_JD_CHARS = 20000


def _text(value, label, max_len, required=False):
    if value is None:
        if required:
            raise ApiError(400, f"{label} is required.")
        return None
    if not isinstance(value, str):
        raise ApiError(400, f"{label} must be text.")
    value = value.strip()
    if not value:
        if required:
            raise ApiError(400, f"{label} is required.")
        return None
    if len(value) > max_len:
        raise ApiError(400, f"{label} must be at most {max_len} characters.")
    return value


def email(value, label="Email", required=True):
    text = _text(value, label, EMAIL_MAX, required=required)
    if text is None:
        return None
    text = text.lower()
    if not EMAIL_RE.match(text):
        raise ApiError(400, f"{label} is not a valid email address.")
    return text


def _no_url(text, label):
    if URL_RE.search(text):
        raise ApiError(400, f"{label} cannot contain a web address.")
    return text


def full_name(value, required=True):
    text = _text(value, "Full name", PERSON_NAME_MAX, required=required)
    return _no_url(text, "Full name") if text else text


def person_name(value, label="Manager name"):
    text = _text(value, label, PERSON_NAME_MAX, required=False)
    return _no_url(text, label) if text else text


def optional_text(value, label, max_len=NAME_MAX):
    text = _text(value, label, max_len, required=False)
    return _no_url(text, label) if text else text


def positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ApiError(400, f"{label} must be a positive integer.")
    return value


def query_int(raw, label):
    try:
        return positive_int(int(raw), label)
    except (TypeError, ValueError):
        raise ApiError(400, f"{label} must be a positive integer.")


def years_experience(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, "yearsExperience must be a number.")
    try:
        years = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ApiError(400, "yearsExperience must be a number.")
    if years < 0 or years > MAX_YEARS:
        raise ApiError(400, f"yearsExperience must be between 0 and {MAX_YEARS}.")
    return years


def password(value):
    if not isinstance(value, str) or len(value) < MIN_PASSWORD:
        raise ApiError(400, f"Password must be at least {MIN_PASSWORD} characters.")
    if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ApiError(400, f"Password must be at most {MAX_PASSWORD_BYTES} bytes.")
    return value


def ratings(value, catalog):
    """Validate client ratings against the catalog of the assessment's job title.

    catalog: {(id, isCore): title}. Returns [{id, isCore, rating, title}] with titles taken from the catalog.
    Skills not sent are treated as not rated (excluded from the mean, like N/A).
    """
    if not isinstance(value, list) or not value:
        raise ApiError(400, "ratings must be a non-empty list.")
    seen, out = set(), []
    for item in value:
        if not isinstance(item, dict):
            raise ApiError(400, "Each rating must be an object.")
        skill_id, is_core, rating = item.get("id"), item.get("isCore"), item.get("rating")
        if isinstance(skill_id, bool) or not isinstance(skill_id, int):
            raise ApiError(400, "Each rating needs an integer id.")
        if not isinstance(is_core, bool):
            raise ApiError(400, "Each rating needs a boolean isCore.")
        if isinstance(rating, bool) or not isinstance(rating, int) or not 0 <= rating <= 5:
            raise ApiError(400, "Each rating must be an integer from 0 to 5.")
        key = (skill_id, is_core)
        if key not in catalog:
            raise ApiError(400, "Rating refers to a skill that is not in this job title's catalog.")
        if key in seen:
            raise ApiError(400, "Each skill may be rated only once.")
        seen.add(key)
        out.append({"id": skill_id, "isCore": is_core, "rating": rating, "title": catalog[key]})
    if not any(r["rating"] > 0 for r in out):
        raise ApiError(400, "At least one skill must be rated above N/A.")
    return out


def reviewer_emails(value, own_email):
    if not isinstance(value, list) or not value:
        raise ApiError(400, "emails must be a non-empty list.")
    if len(value) > MAX_REVIEWERS:
        raise ApiError(400, f"At most {MAX_REVIEWERS} reviewers per request.")
    out = []
    for raw in value:
        addr = email(raw, "Reviewer email")
        if addr == own_email:
            raise ApiError(400, "You cannot ask yourself for a review.")
        if addr not in out:
            out.append(addr)
    return out
