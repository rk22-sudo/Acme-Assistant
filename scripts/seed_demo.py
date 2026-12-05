"""Create or update the synthetic GitLab handbook demo tenant (accounts plus HR data)."""

import os
from pathlib import Path
import secrets
import sys

from sqlalchemy import select

from app import db
from app.demo_data import load_employees, seed_hr_data
from app.passwords import hash_password

COMPANY_NAME = "GitLab Handbook Demo"


def main() -> int:
    password = os.getenv("DEMO_PASSWORD", "")
    if len(password) < 10:
        print("Set DEMO_PASSWORD to a value of at least 10 characters.", file=sys.stderr)
        return 2

    employees = load_employees()
    user_ids: dict[str, int] = {}
    with db.session_scope() as session:
        companies = session.scalars(select(db.Company).where(db.Company.name == COMPANY_NAME)).all()
        if len(companies) > 1:
            raise RuntimeError("Multiple demo companies exist; refusing to choose one")
        company = companies[0] if companies else db.Company(
            name=COMPANY_NAME,
            join_code=secrets.token_urlsafe(18).replace("-", "A").replace("_", "B").upper(),
        )
        if not companies:
            session.add(company)
            session.flush()

        for employee in employees:
            email = employee["email"].strip().lower()
            user = session.scalar(select(db.User).where(db.User.email == email))
            if user is None:
                user = db.User(email=email, password_hash=hash_password(password))
                session.add(user)
                session.flush()
            membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user.id))
            if membership is not None and membership.company_id != company.id:
                raise RuntimeError(f"{email} already belongs to another company; refusing to change it")
            if membership is None:
                membership = db.Membership(user_id=user.id, company_id=company.id)
                session.add(membership)
            membership.role = employee["role"]
            membership.status = "active"
            membership.employee_id = employee["id"]
            user_ids[employee["id"]] = user.id

        session.flush()
        seed_hr_data(session, company.id, user_ids, employees)
        join_code = company.join_code

    print(f"Demo company: {COMPANY_NAME}")
    print(f"Join code: {join_code}")
    print(f"HR data seeded for {len(user_ids)} employees")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())