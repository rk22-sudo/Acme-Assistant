import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import auth, db
from app.main import app

PASSWORD = "member password"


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


def create_company(client, email, name):
    r = client.post("/auth/register", json={"email": email, "password": "correct horse battery", "company_name": name})
    assert r.status_code == 200, r.text
    return int(auth.verify_token(r.json()["access_token"])), r.json()["join_code"]


def join(client, code, email, password=PASSWORD):
    return client.post("/auth/register", json={"email": email, "password": password, "join_code": code})


def uid(email):
    with db.session_scope() as s:
        return s.scalar(select(db.User.id).where(db.User.email == email))


def membership(user_id):
    with db.session_scope() as s:
        m = s.scalar(select(db.Membership).where(db.Membership.user_id == user_id))
        return m.company_id, m.role, m.status, m.employee_id


@pytest.fixture
def revoked(client):
    admin, code = create_company(client, "admin@a.test", "Co A")
    join(client, code, "m@a.test")
    member = uid("m@a.test")
    assert client.post(f"/company/members/{member}/approve", headers=hdr(admin), json={"role": "manager"}).status_code == 200
    assert client.put(f"/company/members/{member}/allowance", headers=hdr(admin),
                      json={"annual_total": 30, "sick_total": 15, "manager_user_id": None}).status_code == 200
    assert client.post(f"/company/members/{member}/revoke", headers=hdr(admin)).status_code == 200
    return {"admin": admin, "code": code, "member": member}


def test_revoked_user_can_reapply_and_goes_pending(client, revoked):
    r = join(client, revoked["code"], "m@a.test")
    assert r.status_code == 200 and r.json() == {"status": "pending"}
    company, role, status, emp = membership(revoked["member"])
    assert (role, status, emp) == ("employee", "pending", None)
    login = client.post("/auth/login", json={"email": "m@a.test", "password": PASSWORD})
    assert login.status_code == 403 and login.json() == {"detail": "Your membership is awaiting approval"}


def test_admin_approves_the_reapplication_with_fresh_data(client, revoked):
    join(client, revoked["code"], "m@a.test")
    ok = client.post(f"/company/members/{revoked['member']}/approve", headers=hdr(revoked["admin"]), json={})
    assert ok.status_code == 200
    assert client.post("/auth/login", json={"email": "m@a.test", "password": PASSWORD}).status_code == 200
    row = next(m for m in client.get("/company/allowances", headers=hdr(revoked["admin"])).json()["members"]
               if m["user_id"] == revoked["member"])
    assert (row["annual_total"], row["sick_total"], row["is_default"], row["role"]) == (20, 10, True, "employee")


def test_wrong_password_cannot_reapply(client, revoked):
    r = join(client, revoked["code"], "m@a.test", password="another password")
    assert r.status_code == 409
    assert membership(revoked["member"])[2] == "revoked"


def test_bad_join_code_leaves_user_revoked(client, revoked):
    r = join(client, "WRONG-CODE", "m@a.test")
    assert r.status_code == 400
    assert membership(revoked["member"])[2] == "revoked"


def test_active_and_pending_users_still_get_409(client):
    admin, code = create_company(client, "admin@a.test", "Co A")
    join(client, code, "p@a.test")
    assert join(client, code, "p@a.test").status_code == 409
    assert join(client, code, "admin@a.test", password="correct horse battery").status_code == 409


def test_revoked_user_cannot_create_a_company_by_reregistering(client, revoked):
    r = client.post("/auth/register", json={"email": "m@a.test", "password": PASSWORD, "company_name": "Sneaky Co"})
    assert r.status_code == 409
    assert membership(revoked["member"])[2] == "revoked"


def test_revoked_user_can_apply_to_another_company(client, revoked):
    admin_b, code_b = create_company(client, "admin@b.test", "Co B")
    assert join(client, code_b, "m@a.test").status_code == 200
    company, _, status, _ = membership(revoked["member"])
    with db.session_scope() as s:
        assert company == s.scalar(select(db.Membership.company_id).where(db.Membership.user_id == admin_b))
    assert status == "pending"
    old_members = client.get("/company/members", headers=hdr(revoked["admin"])).json()["members"]
    assert revoked["member"] not in {m["user_id"] for m in old_members}