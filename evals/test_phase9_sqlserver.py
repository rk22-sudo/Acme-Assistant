"""Opt-in end-to-end smoke test for a disposable SQL Server database."""

import os
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import db
from app.main import app

pytestmark = pytest.mark.sqlserver


def test_sqlserver_register_login_approve_flow(monkeypatch):
    database_url = os.getenv("DATABASE_URL", "")
    if os.getenv("RUN_SQLSERVER_TESTS") != "1" or not database_url.lower().startswith("mssql"):
        pytest.skip("requires RUN_SQLSERVER_TESTS=1 and a disposable SQL Server DATABASE_URL")

    monkeypatch.setenv("JWT_SECRET", "sqlserver-smoke-secret-" + "x" * 40)
    engine = db.configure_engine(database_url, pool_pre_ping=True)
    db.create_all()
    suffix = secrets.token_hex(8)
    admin_email = f"phase9-admin-{suffix}@example.test"
    member_email = f"phase9-member-{suffix}@example.test"
    join_code = None
    try:
        with TestClient(app) as client:
            created = client.post("/auth/register", json={
                "email": admin_email,
                "password": "sqlserver admin password",
                "company_name": f"Phase9 SQL smoke {suffix}",
            })
            assert created.status_code == 200, created.text
            admin_token = created.json()["access_token"]
            join_code = created.json()["join_code"]
            pending = client.post("/auth/register", json={
                "email": member_email,
                "password": "sqlserver member password",
                "join_code": join_code,
            })
            assert pending.status_code == 200 and pending.json() == {"status": "pending"}
            admin_login = client.post("/auth/login", json={
                "email": admin_email,
                "password": "sqlserver admin password",
            })
            assert admin_login.status_code == 200
            members = client.get("/company/members", headers={"Authorization": f"Bearer {admin_token}"})
            assert members.status_code == 200
            member = next(row for row in members.json()["members"] if row["email"] == member_email)
            approved = client.post(
                f"/company/members/{member['user_id']}/approve",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert approved.status_code == 200 and approved.json()["status"] == "active"
            member_login = client.post("/auth/login", json={
                "email": member_email,
                "password": "sqlserver member password",
            })
            assert member_login.status_code == 200
    finally:
        with db.session_scope() as session:
            users = session.scalars(select(db.User).where(db.User.email.in_([admin_email, member_email]))).all()
            user_ids = [user.id for user in users]
            if user_ids:
                session.execute(delete(db.Membership).where(db.Membership.user_id.in_(user_ids)))
                session.execute(delete(db.User).where(db.User.id.in_(user_ids)))
            if join_code:
                session.execute(delete(db.Company).where(db.Company.join_code == join_code))
        engine.dispose()
        db._engine = None
        db._session_factory = None
