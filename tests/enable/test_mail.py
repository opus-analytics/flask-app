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
    mail.send_review_request("m@corp.test", '"><img src=x>', "<b>Lead</b>", "TOK")
    html = _capture(mail_log)["html"]
    assert "<img src=x>" not in html and "<b>Lead</b>" not in html


def test_invite_link_uses_frontend_origin_and_token(app_ctx, mail_log):
    mail.send_invite("x@corp.test", "Ann", "RAW_TOKEN_abc-_9")
    msg = _capture(mail_log)
    assert "https://app.test/enable/invite/RAW_TOKEN_abc-_9" in msg["html"]
    assert msg["to"] == "x@corp.test"


def test_review_link_points_at_review_page(app_ctx, mail_log):
    mail.send_review_request("m@corp.test", "Ann", "Engineer", "REVTOK")
    assert "https://app.test/enable/review/REVTOK" in _capture(mail_log)["html"]


def test_only_the_invite_asks_for_a_password_and_no_body_carries_a_secret(app_ctx, mail_log):
    mail.send_invite("x@corp.test", "Ann", "INVITE_TOKEN")
    mail.send_notice("y@corp.test", "Bob")
    mail.send_review_request("m@corp.test", "Ann", "Engineer", "REVIEW_TOKEN")
    invite, notice, review = mail_log[-3:]
    assert "set your password" in invite["html"].lower()          # the invite is how a password gets set
    assert "password" not in notice["html"].lower().replace("existing password", "")
    assert "password" not in review["html"].lower()
    assert "temporary" not in invite["html"].lower()
