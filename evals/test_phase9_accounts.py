import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import auth, db
from app.main import app


@pytest.fixture(autouse=True)
def account_database(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "s" * 40)
    engine = db.configure_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    db.create_all()
    yield
    engine.dispose()
    db._engine = None
    db._session_factory = None


@pytest.fixture
def client():
    return TestClient(app)


def register_company(client, email="owner@example.test", password="correct horse battery"):
    return client.post("/auth/register", json={
        "email": email,
        "password": password,
        "company_name": "Example Co",
    })


def test_register_requires_exactly_one_company_option(client):
    assert client.post("/auth/register", json={"email": "a@b.test", "password": "correct horse battery"}).status_code == 422
    assert client.post("/auth/register", json={
        "email": "a@b.test", "password": "correct horse battery",
        "company_name": "Example Co", "join_code": "JOIN",
    }).status_code == 422


def test_register_rejects_invalid_email(client):
    response = client.post("/auth/register", json={
        "email": "not-an-email", "password": "correct horse battery", "company_name": "Example Co",
    })
    assert response.status_code == 422


def test_create_company_registers_active_hr_admin_and_returns_join_code(client):
    response = register_company(client, " OWNER@Example.Test ")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "active" and body["token_type"] == "bearer"
    assert len(body["join_code"]) >= 12 and body["join_code"].isalnum() and body["join_code"].upper() == body["join_code"]
    user_id = int(auth.verify_token(body["access_token"]))
    with db.session_scope() as session:
        user = session.get(db.User, user_id)
        membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user_id))
        assert user.email == "owner@example.test"
        assert (membership.role, membership.status) == ("hr_admin", "active")


def test_join_code_registration_is_pending_and_has_no_token(client):
    owner = register_company(client)
    response = client.post("/auth/register", json={
        "email": "member@example.test", "password": "member password", "join_code": owner.json()["join_code"].lower(),
    })
    assert response.status_code == 200
    assert response.json() == {"status": "pending"}
    login = client.post("/auth/login", json={"email": "member@example.test", "password": "member password"})
    assert login.status_code == 403 and login.json() == {"detail": "Your membership is awaiting approval"}


def test_invalid_join_code_creates_no_user(client):
    response = client.post("/auth/register", json={
        "email": "member@example.test", "password": "member password", "join_code": "INVALID-CODE",
    })
    assert response.status_code == 400 and response.json() == {"detail": "Invalid registration details"}
    with db.session_scope() as session:
        assert session.scalar(select(db.User).where(db.User.email == "member@example.test")) is None


def test_duplicate_email_returns_conflict(client):
    assert register_company(client).status_code == 200
    response = client.post("/auth/register", json={
        "email": "OWNER@example.test", "password": "another password", "company_name": "Other Co",
    })
    assert response.status_code == 409


def test_unknown_email_and_wrong_password_responses_are_identical(client):
    register_company(client)
    wrong = client.post("/auth/login", json={"email": "owner@example.test", "password": "wrong password"})
    unknown = client.post("/auth/login", json={"email": "nobody@example.test", "password": "wrong password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.content == unknown.content == b'{"detail":"Invalid email or password"}'


def test_active_member_can_log_in(client):
    register = register_company(client)
    response = client.post("/auth/login", json={"email": "owner@example.test", "password": "correct horse battery"})
    assert response.status_code == 200 and response.json()["status"] == "active"
    assert auth.verify_token(response.json()["access_token"]) == auth.verify_token(register.json()["access_token"])
