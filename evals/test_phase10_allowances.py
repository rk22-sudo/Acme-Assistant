import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool

from app import auth, db
from app.main import app
from app.passwords import hash_password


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


def add_company(name, code):
    with db.session_scope() as s:
        c = db.Company(name=name, join_code=code)
        s.add(c)
        s.flush()
        return c.id


def add_member(company_id, email, role, status="active"):
    with db.session_scope() as s:
        u = db.User(email=email, password_hash=hash_password("member password"))
        s.add(u)
        s.flush()
        s.add(db.Membership(user_id=u.id, company_id=company_id, role=role, status=status))
        s.flush()
        return u.id


def hdr(user_id):
    return {"Authorization": f"Bearer {auth.create_token(str(user_id))}"}


def body(**over):
    return {"annual_total": 25, "sick_total": 12, "manager_user_id": None, **over}


@pytest.fixture
def team():
    co = add_company("Co A", "CODE-A")
    return {
        "co": co,
        "admin": add_member(co, "admin@a.test", "hr_admin"),
        "boss": add_member(co, "boss@a.test", "manager"),
        "emp": add_member(co, "emp@a.test", "employee"),
        "pending": add_member(co, "pending@a.test", "employee", "pending"),
    }


def test_list_shows_defaults_for_active_members_only(client, team):
    r = client.get("/company/allowances", headers=hdr(team["admin"]))
    assert r.status_code == 200
    ids = {m["user_id"] for m in r.json()["members"]}
    assert team["pending"] not in ids and team["emp"] in ids
    emp = next(m for m in r.json()["members"] if m["user_id"] == team["emp"])
    assert (emp["annual_total"], emp["sick_total"], emp["is_default"]) == (20, 10, True)


def test_admin_sets_allowance_and_manager(client, team):
    r = client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                   json=body(manager_user_id=team["boss"]))
    assert r.status_code == 200
    emp = next(m for m in client.get("/company/allowances", headers=hdr(team["admin"])).json()["members"]
               if m["user_id"] == team["emp"])
    assert (emp["annual_total"], emp["sick_total"], emp["manager_user_id"], emp["is_default"]) == (
        25, 12, team["boss"], False)


def test_second_save_updates_instead_of_duplicating(client, team):
    for days in (25, 30):
        assert client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                          json=body(annual_total=days)).status_code == 200
    with db.session_scope() as s:
        assert s.query(db.LeaveAllowance).count() == 1


def test_non_admins_are_forbidden(client, team):
    for who in ("emp", "boss"):
        assert client.get("/company/allowances", headers=hdr(team[who])).status_code == 403
        assert client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team[who]),
                          json=body()).status_code == 403


def test_cross_company_target_is_404(client, team):
    other = add_company("Co B", "CODE-B")
    outsider = add_member(other, "x@b.test", "employee")
    r = client.put(f"/company/members/{outsider}/allowance", headers=hdr(team["admin"]), json=body())
    assert r.status_code == 404


def test_manager_from_another_company_is_rejected(client, team):
    other = add_company("Co B", "CODE-B")
    foreign_boss = add_member(other, "boss@b.test", "manager")
    r = client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                   json=body(manager_user_id=foreign_boss))
    assert r.status_code == 422


def test_manager_must_be_manager_or_admin_and_not_self(client, team):
    other_emp = add_member(team["co"], "e2@a.test", "employee")
    for bad in (other_emp, team["emp"]):
        r = client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                       json=body(manager_user_id=bad))
        assert r.status_code == 422


def test_out_of_range_and_pending_targets_rejected(client, team):
    assert client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                      json=body(annual_total=-1)).status_code == 422
    assert client.put(f"/company/members/{team['emp']}/allowance", headers=hdr(team["admin"]),
                      json=body(sick_total=366)).status_code == 422
    assert client.put(f"/company/members/{team['pending']}/allowance", headers=hdr(team["admin"]),
                      json=body()).status_code == 409