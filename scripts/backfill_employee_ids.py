"""One-off: give active members with no employee ID the next free ID in their company."""

from sqlalchemy import select

from app import db
from app.accounts import _next_employee_id


def main() -> None:
    with db.session_scope() as session:
        rows = session.scalars(
            select(db.Membership)
            .where(db.Membership.employee_id.is_(None), db.Membership.status == "active")
            .order_by(db.Membership.id)
        ).all()
        for membership in rows:
            membership.employee_id = _next_employee_id(session, membership.company_id)
            session.flush()
            print(f"user {membership.user_id} (company {membership.company_id}) -> {membership.employee_id}")
        print(f"Updated {len(rows)} membership(s)")


if __name__ == "__main__":
    main()