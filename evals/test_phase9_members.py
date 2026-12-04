import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import auth, authz, db
from app.main import app
from app.passwords import hash_password


@pytest.fixture(autouse=True)
def members_database(monkeypatch):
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


def add_company(name, code):
    with db.session_scope() as session:
        company = db.Company(name=name, join_code=code)
        session.add(company)
        session.flush()
        return company.id


def add_member(company_id, email, role, status, employee_id=None, password="member password"):
    with db.session_scope() as session:
        user = db.User(email=email, password_hash=hash_password(password))
        session.add(user)
        session.flush()
        membership = db.Membership(
            user_id=user.id, company_id=company_id, role=role, status=status, employee_id=employee_id,
        )
        session.add(membership)
        session.flush()
        return user.id


def headers(user_id):
    return {"Authorization": f"Bearer {auth.create_token(str(user_id))}"}


def test_employee_and_manager_cannot_list_or_approve_members(client):
    company = add_company("Example Co", "EXAMPLE-JOIN-CODE")
    admin = add_member(company, "admin@example.test", "hr_admin", "active")
    employee = add_member(company, "employee@example.test", "employee", "active")
    manager = add_member(company, "manager@example.test", "manager", "active")
    pending = add_member(company, "pending@example.test", "employee", "pending")
    for user_id in (employee, manager):
        assert client.get("/company/members", headers=headers(user_id)).status_code == 403
        assert client.post(f"/company/members/{pending}/approve", headers=headers(user_id)).status_code == 403
    result = client.get("/company/members", headers=headers(admin))
    assert result.status_code == 200 and result.json()["join_code"] == "EXAMPLE-JOIN-CODE"
    assert len(result.json()["members"]) == 4


def test_hr_admin_cannot_manage_members_in_another_company(client):
    company_a = add_company("Company A", "COMPANY-A-CODE")
    company_b = add_company("Company B", "COMPANY-B-CODE")
    admin_a = add_member(company_a, "admin-a@example.test", "hr_admin", "active")
    admin_b = add_member(company_b, "admin-b@example.test", "hr_admin", "active")
    pending_b = add_member(company_b, "pending-b@example.test", "employee", "pending")
    assert client.post(f"/company/members/{pending_b}/approve", headers=headers(admin_a)).status_code == 404
    assert client.post(f"/company/members/{admin_b}/revoke", headers=headers(admin_a)).status_code == 404
    assert client.post("/company/members/999999/revoke", headers=headers(admin_a)).status_code == 404


def test_admin_cannot_revoke_self(client):
    company = add_company("Example Co", "EXAMPLE-JOIN-CODE")
    admin = add_member(company, "admin@example.test", "hr_admin", "active")
    response = client.post(f"/company/members/{admin}/revoke", headers=headers(admin))
    assert response.status_code == 409


def test_last_active_hr_admin_cannot_be_revoked():
    caller = {"user_id": 1, "company_id": 1, "role": "hr_admin", "status": "active"}
    target = {"user_id": 2, "company_id": 1, "role": "hr_admin", "status": "active"}
    assert authz.can_revoke_membership(caller, target, active_admin_count=1) is False


def test_approved_member_can_log_in(client):
    company = add_company("Example Co", "EXAMPLE-JOIN-CODE")
    admin = add_member(company, "admin@example.test", "hr_admin", "active")
    pending = add_member(company, "pending@example.test", "employee", "pending")
    approved = client.post(
        f"/company/members/{pending}/approve", headers=headers(admin), json={"role": "manager"},
    )
    assert approved.status_code == 200
    assert approved.json() == {"user_id": pending, "role": "manager", "status": "active", "employee_id": "E001"}
    login = client.post("/auth/login", json={"email": "pending@example.test", "password": "member password"})
    assert login.status_code == 200 and auth.verify_token(login.json()["access_token"]) == str(pending)


def test_revoked_member_existing_token_is_rejected_on_next_membership_request(client):
    company = add_company("Example Co", "EXAMPLE-JOIN-CODE")
    admin = add_member(company, "admin@example.test", "hr_admin", "active")
    employee = add_member(company, "employee@example.test", "employee", "active")
    existing_token = headers(employee)
    revoked = client.post(f"/company/members/{employee}/revoke", headers=headers(admin))
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    response = client.get("/company/members", headers=existing_token)
    assert response.status_code == 403
    assert response.json() == {"detail": "An active membership is required"}
    principal_response = client.get("/auth/me", headers=existing_token)
    assert principal_response.status_code == 403
    assert principal_response.json() == {"detail": "An active membership is required"}


def test_revoked_membership_cannot_be_reapproved(client):
    company = add_company("Example Co", "EXAMPLE-JOIN-CODE")
    admin = add_member(company, "admin@example.test", "hr_admin", "active")
    target = add_member(company, "member@example.test", "employee", "revoked")
    response = client.post(f"/company/members/{target}/approve", headers=headers(admin))
    assert response.status_code == 409
    assert response.json() == {"detail": "Revoked memberships cannot be re-approved"}
