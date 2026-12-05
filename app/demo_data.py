"""Synthetic HR data for the demo company, loaded from data/synthetic/employees.json into the database."""

import json
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app import db

EMPLOYEES_PATH = Path(__file__).resolve().parent.parent / "data" / "synthetic" / "employees.json"
OPENING_NOTE = "opening balance"


def load_employees() -> list[dict]:
    return json.loads(EMPLOYEES_PATH.read_text(encoding="utf-8"))


def seed_hr_data(session, company_id: int, user_ids: dict[str, int], employees: list[dict] | None = None) -> None:
    """Create allowances, manager links and 'opening balance' approved leave for each demo employee.

    user_ids maps an employee ID such as 'E001' to users.id. Safe to run again.
    """
    employees = employees or load_employees()
    jan_first = date(date.today().year, 1, 1)
    for e in employees:
        uid = user_ids[e["id"]]
        manager = user_ids.get(e["manager_id"]) if e.get("manager_id") else None
        row = session.scalar(select(db.LeaveAllowance).where(db.LeaveAllowance.user_id == uid))
        if row is None:
            row = db.LeaveAllowance(user_id=uid, company_id=company_id)
            session.add(row)
        row.company_id = company_id
        row.annual_total = e["leave"]["annual"]["total"]
        row.sick_total = e["leave"]["sick"]["total"]
        row.manager_user_id = manager
        row.updated_at = db._utcnow_naive()
        for leave_type in ("annual", "sick"):
            used = e["leave"][leave_type]["used"]
            exists = session.scalar(select(db.LeaveRequest.id).where(
                db.LeaveRequest.user_id == uid,
                db.LeaveRequest.leave_type == leave_type,
                db.LeaveRequest.note == OPENING_NOTE,
            ))
            if used and exists is None:
                session.add(db.LeaveRequest(
                    request_id=f"O-{uid}-{leave_type[0]}", company_id=company_id, user_id=uid,
                    leave_type=leave_type, start_date=jan_first, end_date=jan_first, days=used,
                    status="approved", note=OPENING_NOTE,
                ))