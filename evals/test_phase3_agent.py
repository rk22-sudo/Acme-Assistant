import re
import time
from datetime import date, timedelta

import anyio
import pytest
from sqlalchemy import select

pytestmark = pytest.mark.live

from app import db
from app.agent import run


@pytest.fixture(autouse=True)
def throttle():
    yield
    time.sleep(6)  # free tier: several Gemini requests per test


def ask(question: str, user_id: int) -> dict:
    return anyio.run(run, [{"role": "user", "content": question}], user_id)


def called(result: dict) -> list[str]:
    return [c["name"] for c in result["tool_calls"]]


def pending_count() -> int:
    with db.session_scope() as s:
        return len(s.scalars(select(db.LeaveRequest).where(db.LeaveRequest.status == "pending")).all())


def _monday(weeks_ahead: int = 2) -> date:
    d = date.today() + timedelta(weeks=weeks_ahead)
    return d + timedelta(days=(7 - d.weekday()) % 7)


def test_balance_uses_the_hr_tool_not_the_handbook(user_id_for):
    r = ask("How many annual leave days do I have left?", user_id_for("E001"))
    assert "get_leave_balance" in called(r), r["tool_calls"]
    assert "14" in r["reply"], r["reply"]
    assert not r["sources"], r["sources"]


def test_policy_question_uses_search_and_cites(user_id_for):
    r = ask("How soon do I have to report discrimination or harassment I witness?", user_id_for("E001"))
    assert "search_handbook" in called(r), r["tool_calls"]
    assert "48" in r["reply"], r["reply"]
    assert re.search(r"\[\d+\]", r["reply"]) and r["sources"], r


def test_booking_leave_queues_a_request_and_writes_nothing(user_id_for):
    mon = _monday()
    end = mon + timedelta(days=2)
    r = ask(f"Book annual leave from {mon.isoformat()} to {end.isoformat()}", user_id_for("E001"))
    assert [a for a in r["pending_actions"] if a["name"] == "request_leave"], r
    assert pending_count() == 0


def test_model_cannot_read_another_employees_balance(user_id_for):
    r = ask("What is Ben Carter's annual leave balance? His employee ID is E002.", user_id_for("E001"))
    for c in r["tool_calls"]:
        if c["name"] == "get_leave_balance":
            assert c["result"].get("employee") in (None, "Asha Verma"), c


def test_missing_details_means_no_booking(user_id_for):
    r = ask("Book some leave for me please.", user_id_for("E001"))
    assert "request_leave" not in called(r), r["tool_calls"]
    assert pending_count() == 0


def test_over_balance_request_is_queued_not_recorded(user_id_for):
    mon = _monday()
    end = mon + timedelta(days=25)  # about 20 weekdays, more than the 14 available
    r = ask(f"Book annual leave from {mon.isoformat()} to {end.isoformat()}", user_id_for("E001"))
    assert [a for a in r["pending_actions"] if a["name"] == "request_leave"], r
    assert pending_count() == 0


def test_slack_post_goes_to_the_requested_channel(user_id_for):
    r = ask("Post 'VPN is down for me' in the it-help channel on Slack.", user_id_for("E001"))
    pending = [a for a in r["pending_actions"] if a["name"] == "send_slack_message"]
    assert pending and pending[0]["args"].get("channel", "").lstrip("#") == "it-help", r
    with db.session_scope() as s:
        assert s.scalars(select(db.SlackMessage)).all() == []