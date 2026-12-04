import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import auth, db
from app.main import app


@pytest.fixture(autouse=True)
def database(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "s" * 40)
    engine = db.configure_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    db.create_all()
    yield
    engine.dispose()
    db._engine = None
    db._session_factory = None


@pytest.fixture
def client():
    return TestClient(app)


def hdr(user_id):
    return {"Authorization": f"Bearer {auth.create_token(str(user_id))}"}


def create_company(client, email="admin@a.test", name="Co A"):
    r = client.post("/auth/register", json={"email": email, "password": "correct horse battery", "company_name": name})
    assert r.status_code == 200, r.text
    return int(auth.verify_token(r.json()["access_token"])), r.json()["join_code"]


def join(client, code, email, employee_id=None):
    body = {"email": email, "password": "member password", "join_code": code}
    if employee_id is not None:
        body["employee_id"] = employee_id
    return client.post("/auth/register", json=body)


def user_id_of(email):
    with db.session_scope() as s:
        return s.scalar(select(db.User.id).where(db.User.email == email))


def emp_id_of(user_id):
    with db.session_scope() as s:
        return s.scalar(select(db.Membership.employee_id).where(db.Membership.user_id == user_id))


def test_company_creator_gets_first_employee_id(client):
    admin, _ = create_company(client)
    assert emp_id_of(admin) == "E001"


def test_pending_member_has_no_id_but_request_is_stored_and_visible(client):
    admin, code = create_company(client)
    assert join(client, code, "m@a.test", "ab-77").json() == {"status": "pending"}
    member = user_id_of("m@a.test")
    assert emp_id_of(member) is None
    row = next(m for m in client.get("/company/members", headers=hdr(admin)).json()["members"]
               if m["user_id"] == member)
    assert row["employee_id"] is None and row["requested_employee_id"] == "AB-77"


def test_approval_without_id_auto_assigns_and_ignores_the_request(client):
    admin, code = create_company(client)
    join(client, code, "m@a.test", "E099")
    member = user_id_of("m@a.test")
    r = client.post(f"/company/members/{member}/approve", headers=hdr(admin), json={})
    assert r.status_code == 200 and r.json()["employee_id"] == "E002"
    assert emp_id_of(member) == "E002"


def test_admin_can_confirm_the_requested_id(client):
    admin, code = create_company(client)
    join(client, code, "m@a.test", "staff-5")
    member = user_id_of("m@a.test")
    r = client.post(f"/company/members/{member}/approve", headers=hdr(admin), json={"employee_id": "staff-5"})
    assert r.status_code == 200 and emp_id_of(member) == "STAFF-5"


def test_duplicate_id_on_approval_is_rejected(client):
    admin, code = create_company(client)
    join(client, code, "m@a.test")
    member = user_id_of("m@a.test")
    r = client.post(f"/company/members/{member}/approve", headers=hdr(admin), json={"employee_id": "E001"})
    assert r.status_code == 409
    assert emp_id_of(member) is None


def test_bad_requested_id_is_rejected_at_registration(client):
    _, code = create_company(client)
    assert join(client, code, "m@a.test", "bad id!").status_code == 422
    assert user_id_of("m@a.test") is None


def test_admin_edits_id_and_duplicates_are_blocked(client):
    admin, code = create_company(client)
    join(client, code, "m@a.test")
    member = user_id_of("m@a.test")
    client.post(f"/company/members/{member}/approve", headers=hdr(admin), json={})
    body = {"annual_total": 20, "sick_total": 10, "manager_user_id": None}
    ok = client.put(f"/company/members/{member}/allowance", headers=hdr(admin), json={**body, "employee_id": "hr-9"})
    assert ok.status_code == 200 and emp_id_of(member) == "HR-9"
    dup = client.put(f"/company/members/{member}/allowance", headers=hdr(admin), json={**body, "employee_id": "E001"})
    assert dup.status_code == 409
    keep = client.put(f"/company/members/{member}/allowance", headers=hdr(admin), json=body)
    assert keep.status_code == 200 and emp_id_of(member) == "HR-9"


def test_same_id_is_allowed_in_different_companies(client):
    admin_a, _ = create_company(client, "a@a.test", "Co A")
    admin_b, _ = create_company(client, "b@b.test", "Co B")
    assert emp_id_of(admin_a) == emp_id_of(admin_b) == "E001"


def test_non_demo_member_with_an_id_gets_no_hr_tools(client, monkeypatch):
    admin, _ = create_company(client)
    seen = []

    async def fake_agent(messages, employee_id, **kwargs):
        seen.append((employee_id, kwargs))
        return {"reply": "ok", "sources": [], "tool_calls": [], "pending_actions": []}

    monkeypatch.setattr("app.main.run_agent", fake_agent)
    r = client.post("/chat", headers=hdr(admin),
                    json={"messages": [{"role": "user", "content": "What is the leave policy?"}]})
    assert r.status_code == 200
    assert seen == [(None, {"hr_tools": False})]