"""Enable test harness.

Pure tests (scoring, validation, tokens, mail rendering) need no DB. DB-backed tests are opt-in: they read
ENABLE_TEST_DB_HOST / _PORT (default 3306) / _USER / _PASSWORD / _NAME, skip when HOST/USER/PASSWORD/NAME is
missing, and refuse any database whose name does not end in `_test`. Credentials come from the environment
only; nothing is written to disk.

Every test: the mailer is replaced by an in-memory log (no network), and the rate limiter is reset.
"""
import datetime
import os
from pathlib import Path

import jwt
import mysql.connector
import pytest

os.environ.setdefault("SECRET_KEY", "enable-test-secret-not-real")  # app.py needs it at import
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-not-real")

MIGRATION = Path(__file__).resolve().parents[2] / "enable" / "migrations" / "001_enable.sql"

# Stand-ins for pre-existing tables, created IF NOT EXISTS in the test DB only.
_USERS_DDL = """
CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  full_name VARCHAR(255) NULL,
  company_name VARCHAR(255) NULL,
  user_type VARCHAR(50) NOT NULL DEFAULT 'Standard',
  verification_status VARCHAR(20) NOT NULL DEFAULT 'Pending',
  created_at DATETIME NULL,
  login_count INT NOT NULL DEFAULT 0,
  phoneNo VARCHAR(50) NULL,
  verification_token VARCHAR(255) NULL,
  token_expiration DATETIME NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_SUBSCRIPTION_DDL = """
CREATE TABLE IF NOT EXISTS subscription (
  my_row_id INT AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NOT NULL,
  subscription VARCHAR(100) NOT NULL,
  subscription_status VARCHAR(20) NOT NULL,
  subscription_from_date DATETIME NULL,
  subscription_expiration_date DATETIME NULL,
  resource_id VARCHAR(255) NULL,
  owner VARCHAR(255) NULL,
  tag VARCHAR(50) NOT NULL DEFAULT 'user'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_CATALOG_DDL = [
    "CREATE TABLE IF NOT EXISTS job_functionality (Id INT PRIMARY KEY, title VARCHAR(255) NOT NULL, descr TEXT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS job_title (Id INT PRIMARY KEY, title VARCHAR(255) NOT NULL, job_functionality_id INT NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS functional_competency_by_jobtitle (Id INT PRIMARY KEY, title VARCHAR(255) NOT NULL, descr TEXT NULL, job_title_id INT NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS functional_competency_by_jobfunctionality (Id INT PRIMARY KEY, title VARCHAR(255) NOT NULL, descr TEXT NULL, job_functionality_id INT NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
    "CREATE TABLE IF NOT EXISTS core_competency (Id INT PRIMARY KEY, title VARCHAR(255) NOT NULL, `desc` TEXT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
]
# Catalog: function 1 has title 10 (own skills 101, 102) and title 11 (no own skills, falls back to 103).
# Core ids 101 and 1 deliberately collide with functional id 101, so skills must be keyed by (id, isCore).
_CATALOG_SEED = [
    "INSERT IGNORE INTO job_functionality (Id, title, descr) VALUES (1, 'Engineering', 'Builds things'), (2, 'Finance', 'Money')",
    "INSERT IGNORE INTO job_title (Id, title, job_functionality_id) VALUES (10, 'Backend Engineer', 1), (11, 'Platform Engineer', 1), (20, 'Accountant', 2)",
    "INSERT IGNORE INTO functional_competency_by_jobtitle (Id, title, descr, job_title_id) VALUES (101, 'APIs', 'Designs APIs', 10), (102, 'SQL', 'Writes SQL', 10)",
    "INSERT IGNORE INTO functional_competency_by_jobfunctionality (Id, title, descr, job_functionality_id) VALUES (103, 'Delivery', 'Ships work', 1)",
    "INSERT IGNORE INTO core_competency (Id, title, `desc`) VALUES (1, 'Communication', 'Speaks clearly'), (101, 'Ownership', 'Owns outcomes')",
]
_TABLES_TO_CLEAR = (
    "enable_mail_log", "enable_reviews", "enable_assessment_history", "enable_assessments", "enable_members",
    "users", "subscription",
)


def _db_settings():
    keys = ("HOST", "USER", "PASSWORD", "NAME")
    env = {k: os.environ.get(f"ENABLE_TEST_DB_{k}") for k in keys}
    if not all(env.values()):
        pytest.skip("set ENABLE_TEST_DB_HOST/_USER/_PASSWORD/_NAME (and optional _PORT) to run DB tests")
    if not env["NAME"].endswith("_test"):
        raise RuntimeError("ENABLE_TEST_DB_NAME must end with '_test' (refusing to touch a non-test database)")
    env["PORT"] = int(os.environ.get("ENABLE_TEST_DB_PORT") or 3306)
    return env


def _split_sql(text):
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def _connect(s):
    return mysql.connector.connect(
        host=s["HOST"], port=s["PORT"], user=s["USER"], password=s["PASSWORD"],
        database=s["NAME"], use_pure=True,
    )


# --- autouse: no network mail, fresh rate limits, fixed frontend origin ---------------------------

@pytest.fixture(autouse=True)
def mail_log(monkeypatch):
    from enable import mail

    sent = []

    def fake_send(subject, to_email, html):
        sent.append({"subject": subject, "to": to_email, "html": html})
        return True

    monkeypatch.setattr(mail, "_send", fake_send)
    # The per-recipient cap needs the DB; tests that exercise it restore the real function themselves.
    monkeypatch.setattr(mail, "_cap_allows", lambda recipient, now=None: True)
    return sent


@pytest.fixture(autouse=True)
def _fresh_limits():
    from app import app  # noqa: F401  (init_app has run, so reset() is valid)
    from enable.limits import limiter

    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture(autouse=True)
def _origin(monkeypatch):
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.test/")


# --- pure fixtures -------------------------------------------------------------------------------

@pytest.fixture
def app_ctx():
    """Application context for helpers that call render_template / current_app (no request, no DB)."""
    from app import app

    with app.app_context():
        yield


@pytest.fixture
def anon_client():
    """Flask test client with no DB reachable (401 / handler-only paths)."""
    from app import app

    saved = {k: app.config.get(k) for k in ("TESTING",)}
    app.config.update(TESTING=True)
    yield app.test_client()
    app.config.update(saved)


# --- DB fixtures ---------------------------------------------------------------------------------

@pytest.fixture(scope="session")
def db_settings():
    return _db_settings()


@pytest.fixture(scope="session")
def _db_schema(db_settings):
    conn = _connect(db_settings)
    cur = conn.cursor()
    cur.execute(_USERS_DDL)
    cur.execute(_SUBSCRIPTION_DDL)
    for ddl in _CATALOG_DDL:
        cur.execute(ddl)
    for stmt in _CATALOG_SEED:
        cur.execute(stmt)
    for stmt in _split_sql(MIGRATION.read_text(encoding="utf-8")):
        cur.execute(stmt)
    conn.commit()
    conn.close()


@pytest.fixture
def db(db_settings, _db_schema):
    conn = _connect(db_settings)
    cur = conn.cursor()
    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for name in _TABLES_TO_CLEAR:
        cur.execute(f"TRUNCATE TABLE `{name}`")
    cur.execute("SET FOREIGN_KEY_CHECKS=1")
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def client(db, db_settings, monkeypatch):
    """Test client whose handlers reach the TEST database (opus_api.db.connect_kwargs reads os.environ)."""
    from app import app

    monkeypatch.setenv("MYSQL_HOST", db_settings["HOST"])
    monkeypatch.setenv("MYSQL_PORT", str(db_settings["PORT"]))
    monkeypatch.setenv("MYSQL_USER", db_settings["USER"])
    monkeypatch.setenv("MYSQL_PASSWORD", db_settings["PASSWORD"])
    monkeypatch.setenv("MYSQL_DATABASE", db_settings["NAME"])
    app.config.update(TESTING=True)
    return app.test_client()


@pytest.fixture
def make_headers(db):
    """make_headers(email, subscription=None, owner=None, status='Active', expires_in_days=365) -> Bearer headers.

    Creates a verified user and, when `subscription` is given, one subscription row for it.
    """
    from app import app

    def make(email, subscription=None, owner=None, status="Active", expires_in_days=365):
        email = email.lower()
        cur = db.cursor()
        cur.execute(
            "INSERT INTO users (email, password_hash, verification_status, created_at, full_name) "
            "VALUES (%s, 'x', 'Verified', UTC_TIMESTAMP(), %s) "
            "ON DUPLICATE KEY UPDATE verification_status='Verified'",
            (email, email.split("@")[0].title()),
        )
        cur.execute("SELECT user_id FROM users WHERE email=%s", (email,))
        user_id = cur.fetchone()[0]
        if subscription is not None:
            cur.execute(
                "INSERT INTO subscription (email, subscription, subscription_status, subscription_from_date, "
                "subscription_expiration_date, resource_id, owner) "
                "VALUES (%s, %s, %s, UTC_TIMESTAMP(), DATE_ADD(UTC_TIMESTAMP(), INTERVAL %s DAY), NULL, %s)",
                (email, subscription, status, expires_in_days, owner or email),
            )
        db.commit()
        token = jwt.encode(
            {"user_id": user_id, "user_email": email,
             "exp": datetime.datetime.utcnow() + datetime.timedelta(hours=1)},
            app.config["JWT_SECRET_KEY"],
            algorithm=app.config["JWT_ALGORITHM"],
        )
        return {"Authorization": f"Bearer {token}"}

    return make


@pytest.fixture
def admin_a(make_headers):
    return make_headers("admin-a@corp.test", subscription="Enable")


@pytest.fixture
def admin_b(make_headers):
    return make_headers("admin-b@corp.test", subscription="Enable")
