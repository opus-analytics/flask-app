"""Email content: escaping of user text, links from FRONTEND_ORIGIN, and no password in any body."""
from enable import mail


def _capture(mail_log):
    return mail_log[-1]


def test_user_text_is_escaped_in_invite(app_ctx, mail_log):
    mail.send_invite("x@corp.test", "<script>alert(1)</script>", "TOKEN123")
    html = _capture(mail_log)["html"]
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_review_request_escapes_contributor_and_job_title(app_ctx, mail_log):
    mail.send_review_request("m@corp.test", "ann@corp.test", '"><img src=x>', "<b>Lead</b>", "TOK")
    html = _capture(mail_log)["html"]
    assert "<img src=x>" not in html and "<b>Lead</b>" not in html


def test_invite_link_uses_frontend_origin_and_token(app_ctx, mail_log):
    mail.send_invite("x@corp.test", "Ann", "RAW_TOKEN_abc-_9")
    msg = _capture(mail_log)
    assert "https://app.test/enable/invite/RAW_TOKEN_abc-_9" in msg["html"]
    assert msg["to"] == "x@corp.test"


def test_review_link_points_at_review_page(app_ctx, mail_log):
    mail.send_review_request("m@corp.test", "ann@corp.test", "Ann", "Engineer", "REVTOK")
    assert "https://app.test/enable/review/REVTOK" in _capture(mail_log)["html"]


def test_only_the_invite_asks_for_a_password_and_no_body_carries_a_secret(app_ctx, mail_log):
    mail.send_invite("x@corp.test", "Ann", "INVITE_TOKEN")
    mail.send_notice("y@corp.test", "Bob")
    mail.send_review_request("m@corp.test", "ann@corp.test", "Ann", "Engineer", "REVIEW_TOKEN")
    invite, notice, review = mail_log[-3:]
    assert "set your password" in invite["html"].lower()          # the invite is how a password gets set
    assert "password" not in notice["html"].lower().replace("existing password", "")
    assert "password" not in review["html"].lower()
    assert "temporary" not in invite["html"].lower()


def test_frontend_base_url_wins_over_origin_list(monkeypatch):
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://base.test/")
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://a.test,https://b.test")
    assert mail.frontend_origin() == "https://base.test"


def test_origin_list_uses_first_non_empty_entry(monkeypatch):
    monkeypatch.delenv("FRONTEND_BASE_URL", raising=False)
    monkeypatch.setenv("FRONTEND_ORIGIN", " , https://a.test/ , https://b.test")
    assert mail.frontend_origin() == "https://a.test"


def test_default_origin_when_nothing_is_set(monkeypatch):
    monkeypatch.delenv("FRONTEND_BASE_URL", raising=False)
    monkeypatch.delenv("FRONTEND_ORIGIN", raising=False)
    assert mail.frontend_origin() == "https://opusanalytics.ai"


def test_invite_link_never_contains_a_comma(app_ctx, mail_log, monkeypatch):
    monkeypatch.delenv("FRONTEND_BASE_URL", raising=False)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:5173,https://app.test")
    mail.send_invite("x@corp.test", "Ann", "TOK")
    assert "http://localhost:5173/enable/invite/TOK" in mail_log[-1]["html"]
    assert "," not in mail_log[-1]["html"].split("/enable/invite/")[0].rsplit("href=", 1)[-1]
