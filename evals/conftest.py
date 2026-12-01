import pytest
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.pool import StaticPool


@pytest.fixture(autouse=True)
def clear_response_cache():
    from app.main import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant_db(monkeypatch):
    """Seed one isolated SQLite company with the synthetic demo directory."""
    from app import db
    from app.passwords import hash_password

    monkeypatch.setenv("JWT_SECRET", "phase9-test-secret-" + "x" * 40)
    engine = db.configure_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    db.create_all()
    employee_path = Path(__file__).resolve().parent.parent / "data" / "synthetic" / "employees.json"
    employees = json.loads(employee_path.read_text(encoding="utf-8"))
    with db.session_scope() as session:
        company = db.Company(name="GitLab Handbook Demo", join_code="PHASE9-DEMO-JOIN-CODE")
        session.add(company)
        session.flush()
        for employee in employees:
            user = db.User(
                email=employee["email"].strip().lower(),
                password_hash=hash_password("phase9-test-password"),
            )
            session.add(user)
            session.flush()
            session.add(db.Membership(
                user_id=user.id,
                company_id=company.id,
                role=employee["role"],
                status="active",
                employee_id=employee["id"],
            ))
    yield
    engine.dispose()
    db._engine = None
    db._session_factory = None


@pytest.fixture
def token_for(tenant_db):
    from app import auth, db

    def create(employee_id: str) -> str:
        with db.session_scope() as session:
            membership = session.scalar(select(db.Membership).where(db.Membership.employee_id == employee_id))
            if membership is None:
                raise LookupError(f"No demo membership for {employee_id}")
            return auth.create_token(str(membership.user_id))

    return create
