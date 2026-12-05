from datetime import date, timedelta

from app import tools


def _monday(weeks_ahead: int = 2) -> date:
    d = date.today() + timedelta(weeks=weeks_ahead)
    return d + timedelta(days=(7 - d.weekday()) % 7)


def test_employee_cannot_view_a_peer(user_id_for):
    assert "error" in tools.get_leave_balance(user_id_for("E001"), "E002")


def test_denied_and_nonexistent_look_identical(user_id_for):
    uid = user_id_for("E001")
    assert tools.get_leave_balance(uid, "E002") == tools.get_leave_balance(uid, "E999")


def test_employee_can_view_self_by_name(user_id_for):
    assert tools.get_leave_balance(user_id_for("E001"), "Asha Verma")["employee"] == "Asha Verma"


def test_manager_views_direct_report(user_id_for):
    assert tools.get_leave_balance(user_id_for("E003"), "Ben Carter")["annual"]["remaining"] == 2


def test_manager_cannot_view_non_report(user_id_for):
    assert "error" in tools.get_leave_balance(user_id_for("E003"), "E004")


def test_hr_admin_views_anyone(user_id_for):
    assert tools.get_leave_balance(user_id_for("E004"), "E002")["employee"] == "Ben Carter"


def test_employee_cannot_list_a_peers_tickets(user_id_for):
    tools.create_ticket(user_id_for("E002"), "it", "Laptop", "Broken")
    assert "error" in tools.list_tickets(user_id_for("E001"), "E002")
    assert len(tools.list_tickets(user_id_for("E003"), "E002")["tickets"]) == 1


def test_manager_approves_a_direct_report(user_id_for):
    e1, boss = user_id_for("E001"), user_id_for("E003")
    mon = _monday()
    r = tools.request_leave(e1, "annual", mon.isoformat(), mon.isoformat())
    assert tools.approve_leave(boss, r["request_id"])["status"] == "approved"
    bal = tools.get_leave_balance(e1)["annual"]
    assert (bal["used"], bal["pending"], bal["remaining"]) == (7, 0, 13)


def test_employee_cannot_approve_even_their_own(user_id_for):
    e1 = user_id_for("E001")
    mon = _monday()
    r = tools.request_leave(e1, "annual", mon.isoformat(), mon.isoformat())
    assert "error" in tools.approve_leave(e1, r["request_id"])
    assert tools.get_leave_balance(e1)["annual"]["pending"] == 1


def test_manager_cannot_approve_their_own_request(user_id_for):
    boss = user_id_for("E003")
    mon = _monday()
    r = tools.request_leave(boss, "annual", mon.isoformat(), mon.isoformat())
    assert "error" in tools.approve_leave(boss, r["request_id"])


def test_cannot_approve_twice(user_id_for):
    e1, boss = user_id_for("E001"), user_id_for("E003")
    mon = _monday()
    r = tools.request_leave(e1, "annual", mon.isoformat(), mon.isoformat())
    tools.approve_leave(boss, r["request_id"])
    assert "already approved" in tools.approve_leave(boss, r["request_id"])["error"]


def test_pending_list_is_scoped_to_the_caller(user_id_for):
    mon = _monday()
    tools.request_leave(user_id_for("E001"), "annual", mon.isoformat(), mon.isoformat())
    tools.request_leave(user_id_for("E002"), "annual", mon.isoformat(), mon.isoformat())
    assert len(tools.list_pending_approvals(user_id_for("E003"))["requests"]) == 2
    assert tools.list_pending_approvals(user_id_for("E001"))["requests"] == []