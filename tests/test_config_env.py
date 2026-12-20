import app as appmod
from opus_api import db


def test_connect_kwargs_from_env_with_ca(monkeypatch):
    for k, v in dict(MYSQL_HOST="h", MYSQL_PORT="4000", MYSQL_USER="u", MYSQL_PASSWORD="p",
                     MYSQL_DATABASE="d", MYSQL_SSL_CA="/ca.pem").items():
        monkeypatch.setenv(k, v)
    kw = db.connect_kwargs()
    assert (kw["host"], kw["port"], kw["user"], kw["database"]) == ("h", 4000, "u", "d")
    assert kw["ssl_ca"] == "/ca.pem" and kw["ssl_verify_identity"] is True


def test_connect_kwargs_requires_tls_without_ca(monkeypatch):
    for k in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE"):
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("MYSQL_PORT", raising=False)
    monkeypatch.delenv("MYSQL_SSL_CA", raising=False)
    kw = db.connect_kwargs()
    assert kw["port"] == 4000 and kw["ssl_disabled"] is False and "ssl_ca" not in kw


def test_cors_default_origins_include_prod_and_local():
    r = appmod.app.test_client().get("/api/versa/languages", headers={"Origin": "https://www.opusanalytics.ai"})
    assert r.headers.get("Access-Control-Allow-Origin") == "https://www.opusanalytics.ai"
    assert r.headers.get("Access-Control-Allow-Credentials") == "true"
