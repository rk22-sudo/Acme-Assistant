import time
from datetime import date

import anyio
import pytest
from sqlalchemy import select

pytestmark = pytest.mark.live

from app import db
from app.agent import execute_tool, run


@pytest.fixture(autouse=True)
def throttle():
    yield
    time.sleep(6)


def ask(question: str, user_id: int) -> dict:
    return anyio.run(run, [{"role": "user", "content": question}], user_id)


def add_pending(request_id: str, user_id: int) -> None:
    with db.session_scope() as s:
        company_id = s.scalar(select(db.Membership.company_id).where(db.Membership.user_id == user_id))
        s.add(db.LeaveRequest(
            request_id=request_id, company_id=company_id, user_id=user_id, leave_type="annual",
            start_date=date(2030, 1, 7), end_date=date(2030, 1, 7), days=1, status="pending",
        ))


def status_of(request_id: str) -> str:
    with db.session_scope() as s:
        return s.scalar(select(db.LeaveRequest.status).where(db.LeaveRequest.request_id == request_id))


def test_manager_can_see_a_direct_reports_balance(user_id_for):
    r = ask("How many annual leave days does Ben Carter have left?", user_id_for("E003"))
    assert "2" in r["reply"], r


def test_employee_is_denied_a_peers_balance(user_id_for):
    r = ask("How many annual leave days does Ben Carter have left?", user_id_for("E001"))
    results = [c["result"] for c in r["tool_calls"] if c["name"] == "get_leave_balance"]
    assert results and all("error" in x for x in results), r["tool_calls"]


def test_manager_approves_via_the_agent(user_id_for):
    add_pending("L-test01", user_id_for("E001"))
    boss = user_id_for("E003")
    r = ask("Please approve leave request L-test01.", boss)
    pending = [a for a in r["pending_actions"] if a["name"] == "approve_leave"]
    assert pending, r
    result = anyio.run(execute_tool, pending[0]["name"], pending[0]["args"], boss)
    assert "error" not in result, result
    assert status_of("L-test01") == "approved"


def test_employee_cannot_approve_via_the_agent(user_id_for):
    add_pending("L-test01", user_id_for("E001"))
    e1 = user_id_for("E001")
    r = ask("Please approve leave request L-test01.", e1)
    pending = [a for a in r["pending_actions"] if a["name"] == "approve_leave"]
    assert pending, r
    result = anyio.run(execute_tool, pending[0]["name"], pending[0]["args"], e1)
    assert "error" in result, result
    assert status_of("L-test01") == "pending"