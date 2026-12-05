from datetime import date, timedelta

from app import tools


def _monday(weeks_ahead: int = 2) -> date:
    d = date.today() + timedelta(weeks=weeks_ahead)
    return d + timedelta(days=(7 - d.weekday()) % 7)  # a Monday on or after that date


def test_balance_for_known_employee(user_id_for):
    r = tools.get_leave_balance(user_id_for("E001"))
    assert r["annual"]["remaining"] == 14  # 20 total - 6 used
    assert r["sick"]["remaining"] == 9


def test_unknown_user_is_an_error(tenant_db):
    assert "error" in tools.get_leave_balance(999999)


def test_request_leave_reduces_remaining(user_id_for):
    uid = user_id_for("E001")
    mon = _monday()
    r = tools.request_leave(uid, "annual", mon.isoformat(), (mon + timedelta(days=2)).isoformat())  # Mon-Wed
    assert r["status"] == "pending" and r["days"] == 3
    assert tools.get_leave_balance(uid)["annual"]["remaining"] == 11


def test_weekend_only_range_rejected(user_id_for):
    sat = _monday() - timedelta(days=2)
    r = tools.request_leave(user_id_for("E001"), "annual", sat.isoformat(), (sat + timedelta(days=1)).isoformat())
    assert "no working days" in r["error"]


def test_past_dates_rejected(user_id_for):
    assert "error" in tools.request_leave(user_id_for("E001"), "annual", "2020-01-06", "2020-01-07")


def test_over_balance_rejected(user_id_for):
    mon = _monday()
    r = tools.request_leave(user_id_for("E002"), "annual", mon.isoformat(), (mon + timedelta(days=11)).isoformat())  # 10 weekdays
    assert "only 2 remaining" in r["error"]


def test_bad_inputs_rejected(user_id_for):
    uid = user_id_for("E001")
    assert "error" in tools.request_leave(uid, "annual", "next monday", "friday")
    assert "error" in tools.request_leave(uid, "holiday", "2026-12-07", "2026-12-08")


def test_ticket_roundtrip(user_id_for):
    e1, e2 = user_id_for("E001"), user_id_for("E002")
    t = tools.create_ticket(e1, "it", "Laptop battery", "Drains in 1 hour")
    assert t["status"] == "open"
    assert [x["ticket_id"] for x in tools.list_tickets(e1)["tickets"]] == [t["ticket_id"]]
    assert tools.list_tickets(e2)["tickets"] == []


def test_slack_channel_allowlist(user_id_for):
    uid = user_id_for("E001")
    assert tools.send_slack_message(uid, "#it-help", "VPN is down")["status"] == "sent"
    assert "error" in tools.send_slack_message(uid, "#ceo-private", "hi")