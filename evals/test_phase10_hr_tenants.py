from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from app import db, tools
from app.passwords import hash_password


@pytest.fixture(autouse=True)
def database():
    engine = db.configure_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    db.create_all()
    yield
    engine.dispose()
    db._engine = None
    db._session_factory = None


def add_company(name, code):
    with db.session_scope() as s:
        c = db.Company(name=name, join_code=code)
        s.add(c)
        s.flush()
        return c.id


def add_member(company_id, email, role="employee", status="active", employee_id=None):
    with db.session_scope() as s:
        u = db.User(email=email, password_hash=hash_password("member password"))
        s.add(u)
        s.flush()
        s.add(db.Membership(user_id=u.id, company_id=company_id, role=role, status=status, employee_id=employee_id))
        s.flush()
        return u.id


def set_allowance(user_id, company_id, annual=20, sick=10, manager=None):
    with db.session_scope() as s:
        row = s.scalar(select(db.LeaveAllowance).where(db.LeaveAllowance.user_id == user_id))
        if row is None:
            row = db.LeaveAllowance(user_id=user_id, company_id=company_id)
            s.add(row)
        row.annual_total, row.sick_total, row.manager_user_id = annual, sick, manager


def _monday(weeks_ahead: int = 2) -> date:
    d = date.today() + timedelta(weeks=weeks_ahead)
    return d + timedelta(days=(7 - d.weekday()) % 7)


@pytest.fixture
def world():
    a = add_company("Co A", "CODE-A")
    b = add_company("Co B", "CODE-B")
    w = {
        "a": a, "b": b,
        "a_admin": add_member(a, "admin@a.test", "hr_admin", employee_id="E001"),
        "a_boss": add_member(a, "boss.one@a.test", "manager", employee_id="E002"),
        "a_emp": add_member(a, "emp.one@a.test", "employee", employee_id="E003"),
        "b_admin": add_member(b, "admin@b.test", "hr_admin", employee_id="E001"),
        "b_emp": add_member(b, "emp.two@b.test", "employee", employee_id="E002"),
    }
    set_allowance(w["a_emp"], a, manager=w["a_boss"])
    return w


def test_new_company_member_has_default_balance(world):
    r = tools.get_leave_balance(world["a_emp"])
    assert (r["annual"]["total"], r["annual"]["remaining"], r["sick"]["remaining"]) == (20, 20, 10)


def test_leave_flow_works_without_any_demo_data(world):
    mon = _monday()
    r = tools.request_leave(world["a_emp"], "annual", mon.isoformat(), mon.isoformat())
    assert r["status"] == "pending"
    assert tools.approve_leave(world["a_boss"], r["request_id"])["status"] == "approved"
    assert tools.get_leave_balance(world["a_emp"])["annual"]["remaining"] == 19


def test_employee_cannot_approve(world):
    mon = _monday()
    r = tools.request_leave(world["a_emp"], "annual", mon.isoformat(), mon.isoformat())
    assert "error" in tools.approve_leave(world["a_emp"], r["request_id"])


def test_admin_set_allowance_is_respected(world):
    set_allowance(world["a_emp"], world["a"], annual=2, manager=world["a_boss"])
    mon = _monday()
    r = tools.request_leave(world["a_emp"], "annual", mon.isoformat(), (mon + timedelta(days=4)).isoformat())
    assert "only 2 remaining" in r["error"]


def test_cannot_view_a_member_of_another_company(world):
    r = tools.get_leave_balance(world["a_admin"], "emp.two@b.test")
    assert r == {"error": tools.DENIED}


def test_employee_id_resolves_inside_own_company_only(world):
    assert tools.get_leave_balance(world["a_admin"], "E002")["employee"] == "Boss One"
    assert tools.get_leave_balance(world["b_admin"], "E002")["employee"] == "Emp Two"


def test_cannot_approve_another_companys_request(world):
    mon = _monday()
    r = tools.request_leave(world["a_emp"], "annual", mon.isoformat(), mon.isoformat())
    assert tools.approve_leave(world["b_admin"], r["request_id"]) == {"error": tools.DENIED_APPROVE}
    assert tools.list_pending_approvals(world["b_admin"])["requests"] == []
    assert len(tools.list_pending_approvals(world["a_boss"])["requests"]) == 1


def test_tickets_are_company_scoped(world):
    tools.create_ticket(world["a_emp"], "it", "Laptop", "Broken")
    assert "error" in tools.list_tickets(world["b_admin"], "emp.one@a.test")
    assert len(tools.list_tickets(world["a_admin"], "emp.one@a.test")["tickets"]) == 1


def test_revoked_member_cannot_use_tools(world):
    with db.session_scope() as s:
        m = s.scalar(select(db.Membership).where(db.Membership.user_id == world["a_emp"]))
        m.status = "revoked"
    assert "error" in tools.get_leave_balance(world["a_emp"])


def test_name_prefix_lookup_and_ambiguity(world):
    assert tools.get_leave_balance(world["a_admin"], "emp")["employee"] == "Emp One"
    assert "error" in tools.get_leave_balance(world["a_admin"], "one")  # matches Boss One and Emp One


def test_slack_message_is_stored_with_the_company(world):
    assert tools.send_slack_message(world["a_emp"], "general", "hello")["status"] == "sent"
    with db.session_scope() as s:
        rows = s.scalars(select(db.SlackMessage)).all()
        assert [(r.company_id, r.channel) for r in rows] == [(world["a"], "general")]