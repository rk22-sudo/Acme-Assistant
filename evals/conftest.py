import pytest

from sqlalchemy import select


@pytest.fixture(autouse=True)
def clear_response_cache():
    from app.main import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant_db(monkeypatch, tmp_path):
    """Seed one isolated SQLite company with the synthetic demo directory and HR data.

    A file database is used (not in-memory) so the MCP tool subprocess in live tests can open it too.
    """
    from app import db
    from app.demo_data import load_employees, seed_hr_data
    from app.passwords import hash_password

    monkeypatch.setenv("JWT_SECRET", "phase9-test-secret-" + "x" * 40)
    url = "sqlite+pysqlite:///" + (tmp_path / "tenant.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", url)  # inherited by the tool subprocess (see agent._server_params)
    engine = db.configure_engine(url, connect_args={"check_same_thread": False})
    db.create_all()
    employees = load_employees()
    user_ids = {}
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
            user_ids[employee["id"]] = user.id
            session.add(db.Membership(
                user_id=user.id,
                company_id=company.id,
                role=employee["role"],
                status="active",
                employee_id=employee["id"],
            ))
        session.flush()
        seed_hr_data(session, company.id, user_ids, employees)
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


@pytest.fixture
def user_id_for(tenant_db):
    """Map a demo employee ID like 'E001' to its users.id."""
    from app import db

    def lookup(employee_id: str) -> int:
        with db.session_scope() as session:
            user_id = session.scalar(select(db.Membership.user_id).where(db.Membership.employee_id == employee_id))
            if user_id is None:
                raise LookupError(f"No demo membership for {employee_id}")
            return user_id

    return lookup