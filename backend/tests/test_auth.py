import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.models import AuditLog, Merchant

PASSWORD = "correct horse battery"
PUBLIC_FIELDS = {"business_name", "created_at", "email", "id", "is_active"}


def unique_email(prefix: str = "m") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}@test-demo.in"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register(client, email: str | None = None, password: str = PASSWORD):
    """Register a merchant. Returns (email, merchant_id, access_token)."""
    email = email or unique_email()
    resp = client.post(
        "/api/auth/register",
        json={"business_name": "Test Co", "email": email, "password": password},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return email, body["merchant"]["id"], body["access_token"]


def audit_rows(db, merchant_id: str, action: str | None = None) -> list[AuditLog]:
    query = select(AuditLog).where(AuditLog.merchant_id == uuid.UUID(merchant_id))
    if action:
        query = query.where(AuditLog.action == action)
    return list(db.scalars(query))


# ------------------------------------------------------------- registration


def test_register_success_normalizes_and_hides_secrets(client, db_session):
    email = unique_email("mixed")
    resp = client.post(
        "/api/auth/register",
        json={
            "business_name": "  Reg Co  ",
            "email": f"  {email.upper()} ",
            "password": PASSWORD,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == get_settings().ACCESS_TOKEN_EXPIRE_MINUTES * 60
    assert set(body["merchant"]) == PUBLIC_FIELDS
    assert body["merchant"]["email"] == email
    assert body["merchant"]["business_name"] == "Reg Co"
    assert PASSWORD not in resp.text
    assert "password_hash" not in resp.text

    stored = db_session.scalar(select(Merchant).where(Merchant.email == email))
    assert stored is not None
    assert stored.password_hash.startswith("$2b$")
    assert stored.password_hash != PASSWORD


def test_register_duplicate_email_is_409_case_insensitive(client):
    email, _, _ = register(client)
    resp = client.post(
        "/api/auth/register",
        json={"business_name": "Other", "email": email.upper(), "password": PASSWORD},
    )
    assert resp.status_code == 409


def test_register_weak_password_is_422_and_not_echoed(client, db_session):
    email = unique_email("weak")
    resp = client.post(
        "/api/auth/register",
        json={"business_name": "Weak Co", "email": email, "password": "abc123"},
    )
    assert resp.status_code == 422
    assert "abc123" not in resp.text
    assert "input" not in resp.text
    assert db_session.scalar(select(Merchant).where(Merchant.email == email)) is None


def test_register_rejects_unexpected_fields(client):
    resp = client.post(
        "/api/auth/register",
        json={
            "business_name": "Extra Co",
            "email": unique_email("extra"),
            "password": PASSWORD,
            "is_active": False,
        },
    )
    assert resp.status_code == 422


def test_register_writes_audit_row(client, db_session):
    email, merchant_id, _ = register(client)
    rows = audit_rows(db_session, merchant_id, "auth.registered")
    assert len(rows) == 1
    assert rows[0].actor_id == email
    assert rows[0].details == {"business_name": "Test Co"}


# ------------------------------------------------------------------- login


def test_login_success_returns_token_and_audits(client, db_session):
    email, merchant_id, _ = register(client)
    resp = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200
    assert resp.json()["merchant"]["id"] == merchant_id
    assert len(audit_rows(db_session, merchant_id, "auth.login_succeeded")) == 1


def test_login_wrong_password_and_unknown_email_look_identical(client):
    email, _, _ = register(client)
    wrong = client.post(
        "/api/auth/login", json={"email": email, "password": "wrong password!!"}
    )
    unknown = client.post(
        "/api/auth/login", json={"email": unique_email("nobody"), "password": PASSWORD}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "Invalid email or password."}
    assert wrong.headers.get("www-authenticate") == "Bearer"


def test_failed_login_audit_row_survives_the_401(client, db_session):
    email, merchant_id, _ = register(client)
    resp = client.post(
        "/api/auth/login", json={"email": email, "password": "wrong password!!"}
    )
    assert resp.status_code == 401
    rows = audit_rows(db_session, merchant_id, "auth.login_failed")
    assert len(rows) == 1
    assert rows[0].details == {"reason": "bad_credentials"}


def test_login_inactive_account_is_401_and_audited_distinctly(client, db_session):
    email, merchant_id, _ = register(client)
    merchant = db_session.get(Merchant, uuid.UUID(merchant_id))
    merchant.is_active = False
    db_session.flush()

    resp = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid email or password."}
    rows = audit_rows(db_session, merchant_id, "auth.login_failed")
    assert [r.details for r in rows] == [{"reason": "inactive_account"}]


# ---------------------------------------------------------------------- /me


def test_me_returns_the_current_merchant(client):
    email, merchant_id, token = register(client)
    resp = client.get("/api/auth/me", headers=auth(token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == merchant_id
    assert body["email"] == email
    assert set(body) == PUBLIC_FIELDS


@pytest.mark.parametrize(
    "kind", ["none", "garbage", "basic_scheme", "forged_signature", "expired"]
)
def test_me_rejects_bad_credentials(client, kind):
    _, merchant_id, _ = register(client)
    headers: dict[str, str] = {}
    if kind == "garbage":
        headers = auth("not.a.jwt")
    elif kind == "basic_scheme":
        headers = {"Authorization": "Basic abc"}
    elif kind == "forged_signature":
        now = datetime.now(timezone.utc)
        forged = jwt.encode(
            {
                "sub": merchant_id,
                "iat": now,
                "exp": now + timedelta(hours=1),
                "type": "access",
            },
            "not-the-real-secret-" + "x" * 30,
            algorithm=get_settings().JWT_ALGORITHM,
        )
        headers = auth(forged)
    elif kind == "expired":
        headers = auth(create_access_token(merchant_id, expires_minutes=-1))

    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Not authenticated."}


def test_deactivated_merchant_token_stops_working_immediately(client, db_session):
    _, merchant_id, token = register(client)
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 200

    merchant = db_session.get(Merchant, uuid.UUID(merchant_id))
    merchant.is_active = False
    db_session.flush()

    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401


# ------------------------------------------------------- tenant isolation


def test_tokens_and_audit_rows_are_tenant_scoped(client, db_session):
    email_a, id_a, token_a = register(client)
    email_b, id_b, token_b = register(client)

    assert client.get("/api/auth/me", headers=auth(token_a)).json()["id"] == id_a
    assert client.get("/api/auth/me", headers=auth(token_b)).json()["id"] == id_b

    before_b = len(audit_rows(db_session, id_b))
    client.post("/api/auth/login", json={"email": email_a, "password": PASSWORD})
    client.post("/api/auth/login", json={"email": email_a, "password": "wrong password!!"})
    assert len(audit_rows(db_session, id_b)) == before_b

    for row in audit_rows(db_session, id_a):
        assert row.actor_id == email_a
        assert str(row.merchant_id) == id_a


def test_audit_rows_never_contain_passwords(client, db_session):
    email, merchant_id, _ = register(client)
    client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    client.post("/api/auth/login", json={"email": email, "password": "wrong password!!"})

    rows = audit_rows(db_session, merchant_id)
    assert len(rows) >= 3
    for row in rows:
        blob = f"{row.actor_id} {row.action} {row.details}"
        assert PASSWORD not in blob
        assert "wrong password!!" not in blob


# ------------------------------------------------------------ security unit


def test_password_hashing_rules():
    hashed = hash_password(PASSWORD)
    assert hashed.startswith("$2b$12$")
    assert verify_password(PASSWORD, hashed) is True
    assert verify_password("wrong", hashed) is False
    assert verify_password(PASSWORD, None) is False
    assert verify_password("a" * 73, hashed) is False
    with pytest.raises(ValueError):
        hash_password("a" * 73)