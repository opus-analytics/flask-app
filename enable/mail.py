"""Enable emails. Never contains a password. Every user-supplied value goes through Jinja autoescaping
(email_template.html uses {{ }} everywhere), so names and job titles cannot inject markup.
Links are built from FRONTEND_ORIGIN; the raw token is only ever in these links.
"""
import datetime
import os

from flask import current_app, render_template

from opus_api.services.graph_mailer import AzureGraphMailer

from . import repo

DEFAULT_ORIGIN = "https://opusanalytics.ai"
INVITE_DAYS = 7
REVIEW_DAYS = 14
DAILY_CAP_PER_RECIPIENT = 3  # no more than this many Enable emails to one address in any 24 hours


def frontend_origin() -> str:
    """Public site origin for links. FRONTEND_ORIGIN is a CORS list (comma separated), so it is never used whole.

    Order: FRONTEND_BASE_URL (the same setting app.py uses for its emails), then the first non-empty entry of
    FRONTEND_ORIGIN, then the default.
    """
    base = (os.environ.get("FRONTEND_BASE_URL") or "").strip()
    if base:
        return base.rstrip("/")
    for item in (os.environ.get("FRONTEND_ORIGIN") or "").split(","):
        origin = item.strip().rstrip("/")
        if origin:
            return origin
    return DEFAULT_ORIGIN


def _send(subject: str, to_email: str, html: str) -> bool:
    try:
        return bool(AzureGraphMailer().send_email(subject=subject, to_email=to_email, body_content=html, is_html=True))
    except Exception as e:  # mailer config or network failure: report it, never raise into the request
        current_app.logger.error(f"Enable email failed ({type(e).__name__})")
        return False


def _cap_allows(cap_key: str, now=None) -> bool:
    """Counts and records one outbound mail under this key. False when the 24-hour cap is already used up."""
    now = now or datetime.datetime.utcnow()
    if repo.mail_sent_since(cap_key, now - datetime.timedelta(hours=24)) >= DAILY_CAP_PER_RECIPIENT:
        return False
    with repo.transaction() as cur:
        repo.record_mail(cur, cap_key, now)
    return True


def _gated_send(to_email: str, subject: str, html: str, cap_key: str = None) -> bool:
    """Invite and notice mail are capped per recipient address; review requests pass their own cap_key."""
    if not _cap_allows(cap_key or to_email.lower()):
        current_app.logger.warning("Enable mail skipped: daily cap reached for one recipient")
        return False
    return _send(subject, to_email, html)


def _render(title, sub_title, message, button, link):
    return render_template(
        "email_template.html",
        link=link,
        title=title,
        subTitle=sub_title,
        message=message,
        btnText=button,
    )


def send_invite(to_email: str, full_name: str, token: str) -> bool:
    link = f"{frontend_origin()}/enable/invite/{token}"
    html = _render(
        title=f"Welcome, {full_name}",
        sub_title="Your Enable contributor account is ready",
        message=(
            "Your company has added you as a contributor on Enable. "
            f"Set your password with the button below. The link is valid for {INVITE_DAYS} days."
        ),
        button="Set Your Password",
        link=link,
    )
    return _gated_send(to_email, "Opus Analytics - Set up your Enable account", html)


def send_notice(to_email: str, full_name: str) -> bool:
    link = f"{frontend_origin()}/auth/sign-in"
    html = _render(
        title=f"Hello, {full_name}",
        sub_title="Enable access added to your account",
        message="Your company has added you as a contributor on Enable. Sign in with your existing password to start.",
        button="Sign In",
        link=link,
    )
    return _gated_send(to_email, "Opus Analytics - Enable access added", html)


def send_review_request(to_email: str, contributor_email: str, contributor_name: str, job_title: str, token: str) -> bool:
    link = f"{frontend_origin()}/enable/review/{token}"
    who = contributor_name or "A contributor"
    role = f" for {job_title}" if job_title else ""
    html = _render(
        title="Feedback requested",
        sub_title=f"{who} asked for your assessment of their skills{role}",
        message=(
            "Please rate the skills below using the link. "
            f"The link is valid for {REVIEW_DAYS} days and can be used once."
        ),
        button="Give Feedback",
        link=link,
    )
    cap_key = f"review:{contributor_email.lower()}:{to_email.lower()}"  # per contributor and manager, not per manager
    return _gated_send(to_email, "Opus Analytics - Feedback requested on skills", html, cap_key=cap_key)
