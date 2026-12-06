import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from app import db


@pytest.fixture
def database():
    engine = db.configure_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    db.create_all()
    yield engine
    engine.dispose()
    db._engine = None
    db._session_factory = None


def seed_company_and_user(session, email="owner@example.test"):
    company = db.Company(name="Example Co", join_code="JOIN-CODE-1234")
    user = db.User(email=email, password_hash="test-hash")
    session.add_all([company, user])
    session.flush()
    return company, user


def test_tables_create_on_sqlite(database):
    assert set(db.Base.metadata.tables) == {"companies", "users", "memberships", "leave_allowances", "employee_id_requests",
     "leave_requests", "tickets", "slack_messages", "documents", "document_chunks"}
    assert set(inspect(database).get_table_names()) ==         {"companies", "users", "memberships", "leave_allowances", "employee_id_requests",
     "leave_requests", "tickets", "slack_messages", "documents", "document_chunks"}

def test_email_is_unique(database):
    with db.session_scope() as session:
        seed_company_and_user(session)
    with pytest.raises(IntegrityError):
        with db.session_scope() as session:
            session.add(db.User(email="owner@example.test", password_hash="another-hash"))


def test_user_has_only_one_membership(database):
    with pytest.raises(IntegrityError):
        with db.session_scope() as session:
            company, user = seed_company_and_user(session)
            another = db.Company(name="Other Co", join_code="OTHER-CODE-1234")
            session.add(another)
            session.flush()
            session.add(db.Membership(user_id=user.id, company_id=company.id, role="hr_admin", status="active"))
            session.flush()
            session.add(db.Membership(user_id=user.id, company_id=another.id, role="employee", status="pending"))
            session.flush()


@pytest.mark.parametrize(
    ("role", "status"),
    [("owner", "active"), ("employee", "disabled")],
)
def test_bad_role_or_status_is_rejected(database, role, status):
    with pytest.raises(IntegrityError):
        with db.session_scope() as session:
            company, user = seed_company_and_user(session)
            session.add(db.Membership(user_id=user.id, company_id=company.id, role=role, status=status))
            session.flush()


def test_two_null_employee_ids_in_company_are_allowed(database):
    with db.session_scope() as session:
        company, first = seed_company_and_user(session)
        second = db.User(email="second@example.test", password_hash="test-hash")
        session.add(second)
        session.flush()
        session.add_all([
            db.Membership(user_id=first.id, company_id=company.id, role="hr_admin", status="active"),
            db.Membership(user_id=second.id, company_id=company.id, role="employee", status="pending"),
        ])


def test_duplicate_employee_id_in_company_is_rejected(database):
    with pytest.raises(IntegrityError):
        with db.session_scope() as session:
            company, first = seed_company_and_user(session)
            second = db.User(email="second@example.test", password_hash="test-hash")
            session.add(second)
            session.flush()
            session.add_all([
                db.Membership(user_id=first.id, company_id=company.id, role="employee", status="active", employee_id="E001"),
                db.Membership(user_id=second.id, company_id=company.id, role="employee", status="active", employee_id="E001"),
            ])
            session.flush()
