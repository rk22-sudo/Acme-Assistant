"""HR tools exposed over MCP.

Every call is scoped to the caller's company. The caller is a user id injected by the agent
(never chosen by the model); company and role are looked up from the database each time.
"""

import re
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app import authz, db

LEAVE_TYPES = ("annual", "sick")
CATEGORIES = ("it", "hr", "facilities", "other")
SLACK_CHANNELS = ("general", "it-help", "people-ops")

# One message for "denied" and "doesn't exist" so the tools can't be used to probe the directory.
DENIED = "Access denied, or no such employee."
DENIED_APPROVE = "You can't approve that request, or it doesn't exist."
UNKNOWN_CALLER = "Unknown or inactive user."


def _display_name(email: str) -> str:
    """No name column yet, so 'asha.verma@x.com' is shown as 'Asha Verma'."""
    local = email.split("@", 1)[0]
    return " ".join(part for part in re.split(r"[._-]+", local) if part).title()


def _to_person(user, membership, allowance) -> dict:
    return {
        "id": user.id,
        "company_id": membership.company_id,
        "role": membership.role,
        "email": user.email,
        "employee_id": membership.employee_id,
        "name": _display_name(user.email),
        "manager_id": allowance.manager_user_id if allowance else None,
        "annual_total": allowance.annual_total if allowance else db.DEFAULT_ANNUAL_DAYS,
        "sick_total": allowance.sick_total if allowance else db.DEFAULT_SICK_DAYS,
    }


def _people_query():
    return (
        select(db.User, db.Membership, db.LeaveAllowance)
        .join(db.Membership, db.Membership.user_id == db.User.id)
        .outerjoin(
            db.LeaveAllowance,
            (db.LeaveAllowance.user_id == db.User.id) & (db.LeaveAllowance.company_id == db.Membership.company_id),
        )
        .where(db.Membership.status == "active")
    )


def _person(session, user_id: int) -> dict | None:
    row = session.execute(_people_query().where(db.User.id == user_id)).first()
    return _to_person(*row) if row else None


def _company_people(session, company_id: int) -> list[dict]:
    rows = session.execute(
        _people_query().where(db.Membership.company_id == company_id).order_by(db.User.id)
    ).all()
    return [_to_person(*row) for row in rows]


def _resolve(people: list[dict], target: str) -> dict | None:
    """Find by employee ID, email, full name, or an unambiguous name prefix (case-insensitive)."""
    t = " ".join(target.casefold().split())
    if not t:
        return None
    exact = [
        p for p in people
        if t in {(p["employee_id"] or "").casefold(), p["email"].casefold(), p["name"].casefold()}
    ]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    matches = [p for p in people if any(part.startswith(t) for part in p["name"].casefold().split())]
    return matches[0] if len(matches) == 1 else None


def _subject(session, caller: dict, target: str) -> tuple[dict | None, dict | None]:
    """Return (subject, error). Empty target means the caller themselves."""
    if not target:
        return caller, None
    subject = _resolve(_company_people(session, caller["company_id"]), target)
    if not subject or not authz.can_view(caller, subject):
        return None, {"error": DENIED}
    return subject, None


def _weekdays(start: date, end: date) -> int:
    n, d = 0, start
    while d <= end:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def _balance(session, person: dict, leave_type: str) -> dict:
    rows = session.scalars(select(db.LeaveRequest).where(
        db.LeaveRequest.company_id == person["company_id"],
        db.LeaveRequest.user_id == person["id"],
        db.LeaveRequest.leave_type == leave_type,
    )).all()
    used = sum(r.days for r in rows if r.status == "approved")
    pending = sum(r.days for r in rows if r.status == "pending")
    total = person[f"{leave_type}_total"]
    return {"total": total, "used": used, "pending": pending, "remaining": total - used - pending}


def get_leave_balance(user_id: int, target: str = "") -> dict:
    """Get a leave balance (annual and sick), in working days. 'pending' counts days requested but not yet approved.
    Leave 'target' empty for your own balance. Managers can pass a name, email or employee ID for a direct report;
    HR admins can pass anyone in their company. Other requests are denied."""
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        subject, err = _subject(session, caller, target)
        if err:
            return err
        return {"employee": subject["name"], **{t: _balance(session, subject, t) for t in LEAVE_TYPES}}


def request_leave(user_id: int, leave_type: str, start_date: str, end_date: str) -> dict:
    """Submit a leave request for approval. leave_type is 'annual' or 'sick'.
    Dates are YYYY-MM-DD, inclusive. Only weekdays count. Returns a pending request."""
    if leave_type not in LEAVE_TYPES:
        return {"error": f"leave_type must be one of {LEAVE_TYPES}"}
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        return {"error": "Dates must be in YYYY-MM-DD format"}
    if end < start:
        return {"error": "end_date is before start_date"}
    if start < date.today():
        return {"error": "start_date is in the past"}
    days = _weekdays(start, end)
    if days == 0:
        return {"error": "That range has no working days"}
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        remaining = _balance(session, caller, leave_type)["remaining"]
        if days > remaining:
            return {"error": f"Requested {days} days but only {remaining} remaining"}
        request_id = f"L-{uuid.uuid4().hex[:6]}"
        session.add(db.LeaveRequest(
            request_id=request_id, company_id=caller["company_id"], user_id=caller["id"],
            leave_type=leave_type, start_date=start, end_date=end, days=days, status="pending",
        ))
        return {"request_id": request_id, "status": "pending", "days": days, "remaining_after": remaining - days}


def list_pending_approvals(user_id: int) -> dict:
    """List pending leave requests the signed-in user is allowed to approve (managers: their direct reports;
    HR admins: anyone in their company). Employees get an empty list."""
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        people = {p["id"]: p for p in _company_people(session, caller["company_id"])}
        rows = session.scalars(select(db.LeaveRequest).where(
            db.LeaveRequest.company_id == caller["company_id"],
            db.LeaveRequest.status == "pending",
        ).order_by(db.LeaveRequest.id)).all()
        out = []
        for r in rows:
            requester = people.get(r.user_id)
            if requester and authz.can_approve(caller, requester):
                out.append({
                    "request_id": r.request_id, "employee": requester["name"], "leave_type": r.leave_type,
                    "start_date": r.start_date.isoformat(), "end_date": r.end_date.isoformat(), "days": r.days,
                })
        return {"requests": out}


def approve_leave(user_id: int, request_id: str) -> dict:
    """Approve a pending leave request by its request ID. Managers can approve their direct reports'
    requests and HR admins anyone's in their company. Nobody can approve their own."""
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        row = session.scalar(select(db.LeaveRequest).where(
            db.LeaveRequest.request_id == request_id,
            db.LeaveRequest.company_id == caller["company_id"],
        ))
        requester = _person(session, row.user_id) if row else None
        if not row or not requester or not authz.can_approve(caller, requester):
            return {"error": DENIED_APPROVE}
        if row.status != "pending":
            return {"error": f"Request is already {row.status}"}
        row.status = "approved"
        row.approved_by_user_id = caller["id"]
        return {"request_id": request_id, "status": "approved", "employee": requester["name"]}


def create_ticket(user_id: int, category: str, title: str, description: str) -> dict:
    """Open a support ticket. category is one of 'it', 'hr', 'facilities', 'other'."""
    if category not in CATEGORIES:
        return {"error": f"category must be one of {CATEGORIES}"}
    if not title.strip():
        return {"error": "title is required"}
    if len(title) > 200 or len(description) > 2000:
        return {"error": "title must be at most 200 characters and description at most 2000"}
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        ticket_id = f"T-{uuid.uuid4().hex[:6]}"
        session.add(db.Ticket(
            ticket_id=ticket_id, company_id=caller["company_id"], user_id=caller["id"],
            category=category, title=title, description=description, status="open",
        ))
        return {"ticket_id": ticket_id, "status": "open"}


def list_tickets(user_id: int, target: str = "") -> dict:
    """List support tickets. Leave 'target' empty for your own. Managers can pass a name, email or employee ID for a direct report;
    HR admins can pass anyone in their company. Other requests are denied."""
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        subject, err = _subject(session, caller, target)
        if err:
            return err
        rows = session.scalars(select(db.Ticket).where(
            db.Ticket.company_id == caller["company_id"],
            db.Ticket.user_id == subject["id"],
        ).order_by(db.Ticket.id)).all()
        return {"tickets": [
            {"ticket_id": t.ticket_id, "category": t.category, "title": t.title,
             "description": t.description, "status": t.status}
            for t in rows
        ]}


def send_slack_message(user_id: int, channel: str, text: str) -> dict:
    """Post a message to a Slack channel (mock: allowed channels are general, it-help, people-ops)."""
    channel = channel.lstrip("#")
    if channel not in SLACK_CHANNELS:
        return {"error": f"Unknown channel. Allowed: {SLACK_CHANNELS}"}
    if not text.strip():
        return {"error": "text is required"}
    if len(text) > 4000:
        return {"error": "text must be at most 4000 characters"}
    with db.session_scope() as session:
        caller = _person(session, user_id)
        if caller is None:
            return {"error": UNKNOWN_CALLER}
        session.add(db.SlackMessage(
            company_id=caller["company_id"], user_id=caller["id"], channel=channel, text=text,
            sent_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        return {"status": "sent", "channel": channel}