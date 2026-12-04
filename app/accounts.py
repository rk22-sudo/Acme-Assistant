"""Registration and login endpoints for company accounts."""

import re
import secrets

import anyio
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from typing import Literal
from sqlalchemy import delete, select, update

from app import auth, authz, db
from app.passwords import hash_password, verify_password, DUMMY_HASH

router = APIRouter()
_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_EMP_ID = re.compile(r"[A-Za-z0-9_-]{1,20}")
_AUTO_ID = re.compile(r"E(\d+)")


class RegisterRequest(BaseModel):
    email: str
    password: str
    company_name: str | None = None
    join_code: str | None = None
    employee_id: str | None = None  # optional request when joining; the HR admin confirms it


class LoginRequest(BaseModel):
    email: str
    password: str


class ApproveMembershipRequest(BaseModel):
    role: Literal["employee", "manager"] = "employee"
    employee_id: str | None = None  # blank = auto-assign


class AllowanceRequest(BaseModel):
    annual_total: int = Field(ge=0, le=365)
    sick_total: int = Field(ge=0, le=365)
    manager_user_id: int | None = None
    employee_id: str | None = None  # blank/None = leave unchanged


class DuplicateEmail(Exception):
    pass


class InvalidRegistration(Exception):
    pass


def _normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 320 or not _EMAIL.fullmatch(value):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    return value


def _join_code() -> str:
    raw = secrets.token_urlsafe(18)
    return raw.replace("-", "A").replace("_", "B").upper()


# ---- employee IDs (unique per company) ----
def _clean_employee_id(value: str) -> str:
    cleaned = value.strip().upper()
    if not _EMP_ID.fullmatch(cleaned):
        raise HTTPException(status_code=422, detail="Employee ID must be 1-20 letters, digits, - or _")
    return cleaned


def _employee_id_taken(session, company_id: int, employee_id: str, except_user_id: int | None = None) -> bool:
    query = select(db.Membership.id).where(
        db.Membership.company_id == company_id,
        db.Membership.employee_id == employee_id,
    )
    if except_user_id is not None:
        query = query.where(db.Membership.user_id != except_user_id)
    return session.scalar(query) is not None


def _next_employee_id(session, company_id: int) -> str:
    """E001, E002, ... one higher than the largest auto-style ID already used in this company."""
    existing = session.scalars(select(db.Membership.employee_id).where(
        db.Membership.company_id == company_id,
        db.Membership.employee_id.is_not(None),
    )).all()
    numbers = [int(m.group(1)) for i in existing if (m := _AUTO_ID.fullmatch(i))]
    return f"E{max(numbers, default=0) + 1:03d}"

def _reapply(session, user, password: str, join_code: str, requested: str | None):
    """A revoked user asks to join again. Needs the right password and a valid join code; ends as pending."""
    membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user.id))
    if membership is None or membership.status != "revoked" or not verify_password(password, user.password_hash):
        raise DuplicateEmail  # same 409 as any other taken email
    company = session.scalar(select(db.Company).where(db.Company.join_code == join_code))
    if company is None:
        raise InvalidRegistration
    # Drop everything tied to the old membership so nothing leaks into the new company.
    session.execute(delete(db.LeaveAllowance).where(db.LeaveAllowance.user_id == user.id))
    session.execute(update(db.LeaveAllowance).where(db.LeaveAllowance.manager_user_id == user.id).values(manager_user_id=None))
    session.execute(delete(db.EmployeeIdRequest).where(db.EmployeeIdRequest.user_id == user.id))
    membership.company_id = company.id
    membership.role = "employee"
    membership.status = "pending"
    membership.employee_id = None
    membership.decided_at = None
    if requested:
        session.add(db.EmployeeIdRequest(user_id=user.id, requested_id=requested))
    return user.id, "pending", None

def _register(
    email: str, password_hash: str, company_name: str | None, join_code: str | None,
    employee_id: str | None = None, password: str | None = None,
) -> tuple[int, str, str | None]:
    normalized = _normalize_email(email)
    clean_company_name = company_name.strip() if company_name is not None else None
    clean_join_code = join_code.strip().upper() if join_code is not None else None
    if (clean_company_name is None) == (clean_join_code is None):
        raise HTTPException(status_code=422, detail="Provide exactly one of company_name or join_code")
    if clean_company_name is not None and not clean_company_name:
        raise HTTPException(status_code=422, detail="Company name is required")
    if clean_company_name is not None and len(clean_company_name) > 200:
        raise HTTPException(status_code=422, detail="Company name must be at most 200 characters")
    if clean_join_code is not None and not clean_join_code:
        raise HTTPException(status_code=422, detail="Join code is required")
    requested = _clean_employee_id(employee_id) if employee_id and employee_id.strip() else None

    try:
        with db.session_scope() as session:
            existing = session.scalar(select(db.User).where(db.User.email == normalized))
            if existing is not None:
                if clean_join_code is None or password is None:
                    raise DuplicateEmail
                return _reapply(session, existing, password, clean_join_code, requested)
            if clean_join_code is not None:
                company = session.scalar(select(db.Company).where(db.Company.join_code == clean_join_code))
                if company is None:
                    raise InvalidRegistration
                user = db.User(email=normalized, password_hash=password_hash)
                session.add(user)
                session.flush()
                session.add(db.Membership(
                    user_id=user.id,
                    company_id=company.id,
                    role="employee",
                    status="pending",
                ))
                if requested:
                    # Only a request. The HR admin decides the real ID at approval.
                    session.add(db.EmployeeIdRequest(user_id=user.id, requested_id=requested))
                return user.id, "pending", None

            company = db.Company(name=clean_company_name, join_code=_join_code())
            user = db.User(email=normalized, password_hash=password_hash)
            session.add_all([company, user])
            session.flush()
            session.add(db.Membership(
                user_id=user.id,
                company_id=company.id,
                role="hr_admin",
                status="active",
                employee_id=_next_employee_id(session, company.id),
            ))
            return user.id, "active", company.join_code
    except IntegrityError as exc:
        # Handle concurrent attempts without returning a database error to the client.
        with db.session_scope() as session:
            if session.scalar(select(db.User.id).where(db.User.email == normalized)) is not None:
                raise DuplicateEmail from exc
        raise


def _login(email: str, password: str) -> tuple[int, str, str | None] | None:
    normalized = email.strip().lower()
    with db.session_scope() as session:
        user = session.scalar(select(db.User).where(db.User.email == normalized)) if len(normalized) <= 320 else None
        stored_hash = user.password_hash if user is not None else DUMMY_HASH
        valid = verify_password(password, stored_hash)
        if user is None or not valid:
            return None
        membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user.id))
        if membership is None:
            return user.id, "revoked", None
        return user.id, membership.status, None


def _token_user_id(authorization: str | None) -> int:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    try:
        subject = auth.verify_token(authorization[len("Bearer "):])
        return int(subject)
    except auth.AuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail="Authentication is not configured") from exc
    except (auth.AuthError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}) from exc


def _active_caller(session, authorization: str | None):
    user_id = _token_user_id(authorization)
    user = session.get(db.User, user_id)
    membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user_id))
    if user is None or membership is None or membership.status != "active":
        raise HTTPException(status_code=403, detail="An active membership is required")
    return user, membership


def _caller_data(user, membership) -> dict:
    return {
        "user_id": user.id,
        "company_id": membership.company_id,
        "role": membership.role,
        "status": membership.status,
    }


def _list_members(authorization: str | None) -> dict:
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        caller = _caller_data(user, membership)
        if not authz.can_manage_members(caller):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        company = session.get(db.Company, membership.company_id)
        rows = session.execute(
            select(db.User, db.Membership, db.EmployeeIdRequest)
            .join(db.Membership, db.Membership.user_id == db.User.id)
            .outerjoin(db.EmployeeIdRequest, db.EmployeeIdRequest.user_id == db.User.id)
            .where(db.Membership.company_id == membership.company_id)
            .order_by(db.User.id)
        ).all()
        return {
            "join_code": company.join_code,
            "members": [
                {
                    "user_id": member.id, "email": member.email, "role": row.role, "status": row.status,
                    "employee_id": row.employee_id,
                    "requested_employee_id": req.requested_id if req else None,
                }
                for member, row, req in rows
            ],
        }


def _approve_member(authorization: str | None, target_user_id: int, role: str, employee_id: str | None = None) -> dict:
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        caller = _caller_data(user, membership)
        if not authz.can_manage_members(caller):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        target = session.scalar(select(db.Membership).where(
            db.Membership.user_id == target_user_id,
            db.Membership.company_id == membership.company_id,
        ))
        if target is None:
            raise HTTPException(status_code=404, detail="Member not found")
        target_data = {
            "user_id": target.user_id,
            "company_id": target.company_id,
            "role": target.role,
            "status": target.status,
        }
        if target.status == "revoked":
            raise HTTPException(status_code=409, detail="Revoked memberships cannot be re-approved")
        if not authz.can_approve_membership(caller, target_data):
            raise HTTPException(status_code=409, detail="Membership is not pending")
        if employee_id and employee_id.strip():
            chosen = _clean_employee_id(employee_id)
            if _employee_id_taken(session, membership.company_id, chosen, target_user_id):
                raise HTTPException(status_code=409, detail="That employee ID is already used in your company")
        else:
            chosen = _next_employee_id(session, membership.company_id)
        target.role = role
        target.status = "active"
        target.employee_id = chosen
        target.decided_at = db._utcnow_naive()
        return {"user_id": target_user_id, "role": target.role, "status": target.status, "employee_id": chosen}


def _revoke_member(authorization: str | None, target_user_id: int) -> dict:
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        caller = _caller_data(user, membership)
        if not authz.can_manage_members(caller):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        target = session.scalar(select(db.Membership).where(
            db.Membership.user_id == target_user_id,
            db.Membership.company_id == membership.company_id,
        ))
        if target is None:
            raise HTTPException(status_code=404, detail="Member not found")
        admin_count = len(session.scalars(select(db.Membership.id).where(
            db.Membership.company_id == membership.company_id,
            db.Membership.role == "hr_admin",
            db.Membership.status == "active",
        )).all())
        target_data = {
            "user_id": target.user_id,
            "company_id": target.company_id,
            "role": target.role,
            "status": target.status,
        }
        if caller["user_id"] == target.user_id:
            raise HTTPException(status_code=409, detail="You cannot revoke your own membership")
        if not authz.can_revoke_membership(caller, target_data, admin_count):
            if target.role == "hr_admin" and target.status == "active" and admin_count <= 1:
                raise HTTPException(status_code=409, detail="Cannot revoke the last active HR admin")
            raise HTTPException(status_code=409, detail="Membership cannot be revoked")
        target.status = "revoked"
        target.decided_at = db._utcnow_naive()
        return {"user_id": target_user_id, "status": target.status}


def _list_allowances(authorization: str | None) -> dict:
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        if not authz.can_manage_members(_caller_data(user, membership)):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        rows = session.execute(
            select(db.User, db.Membership, db.LeaveAllowance)
            .join(db.Membership, db.Membership.user_id == db.User.id)
            .outerjoin(db.LeaveAllowance, db.LeaveAllowance.user_id == db.User.id)
            .where(db.Membership.company_id == membership.company_id, db.Membership.status == "active")
            .order_by(db.User.id)
        ).all()
        return {
            "defaults": {"annual_total": db.DEFAULT_ANNUAL_DAYS, "sick_total": db.DEFAULT_SICK_DAYS},
            "members": [
                {
                    "user_id": u.id, "email": u.email, "role": m.role, "employee_id": m.employee_id,
                    "annual_total": a.annual_total if a else db.DEFAULT_ANNUAL_DAYS,
                    "sick_total": a.sick_total if a else db.DEFAULT_SICK_DAYS,
                    "manager_user_id": a.manager_user_id if a else None,
                    "is_default": a is None,
                }
                for u, m, a in rows
            ],
        }


def _set_allowance(authorization: str | None, target_user_id: int, body: AllowanceRequest) -> dict:
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        if not authz.can_manage_members(_caller_data(user, membership)):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        target = session.scalar(select(db.Membership).where(
            db.Membership.user_id == target_user_id,
            db.Membership.company_id == membership.company_id,
        ))
        if target is None:
            raise HTTPException(status_code=404, detail="Member not found")
        if target.status != "active":
            raise HTTPException(status_code=409, detail="Only active members have leave allowances")
        if body.manager_user_id is not None:
            if body.manager_user_id == target_user_id:
                raise HTTPException(status_code=422, detail="A person cannot be their own manager")
            boss = session.scalar(select(db.Membership).where(
                db.Membership.user_id == body.manager_user_id,
                db.Membership.company_id == membership.company_id,
                db.Membership.status == "active",
                db.Membership.role.in_(("manager", "hr_admin")),
            ))
            if boss is None:
                raise HTTPException(
                    status_code=422,
                    detail="Manager must be an active manager or HR admin in your company",
                )
        if body.employee_id is not None and body.employee_id.strip():
            new_id = _clean_employee_id(body.employee_id)
            if _employee_id_taken(session, membership.company_id, new_id, target_user_id):
                raise HTTPException(status_code=409, detail="That employee ID is already used in your company")
            target.employee_id = new_id
        row = session.scalar(select(db.LeaveAllowance).where(db.LeaveAllowance.user_id == target_user_id))
        if row is None:
            row = db.LeaveAllowance(user_id=target_user_id, company_id=membership.company_id)
            session.add(row)
        row.annual_total = body.annual_total
        row.sick_total = body.sick_total
        row.manager_user_id = body.manager_user_id
        row.updated_at = db._utcnow_naive()
        return {
            "user_id": target_user_id, "annual_total": row.annual_total,
            "sick_total": row.sick_total, "manager_user_id": row.manager_user_id,
            "employee_id": target.employee_id,
        }


@router.post("/auth/register")
async def register(req: RegisterRequest):
    if not 10 <= len(req.password) <= 128:
        raise HTTPException(status_code=422, detail="Password must be between 10 and 128 characters")
    try:
        password_hash = await anyio.to_thread.run_sync(hash_password, req.password)
        user_id, status, join_code = await anyio.to_thread.run_sync(
            _register, req.email, password_hash, req.company_name, req.join_code, req.employee_id, req.password
        )
    except DuplicateEmail as exc:
        raise HTTPException(status_code=409, detail="Email already registered") from exc
    except InvalidRegistration as exc:
        raise HTTPException(status_code=400, detail="Invalid registration details") from exc
    if status == "pending":
        return {"status": "pending"}
    return {
        "status": "active",
        "access_token": auth.create_token(str(user_id)),
        "token_type": "bearer",
        "join_code": join_code,
    }


@router.post("/auth/login")
async def login(req: LoginRequest):
    result = await anyio.to_thread.run_sync(_login, req.email, req.password)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    user_id, status, _ = result
    if status == "pending":
        raise HTTPException(status_code=403, detail="Your membership is awaiting approval")
    if status == "revoked":
        raise HTTPException(status_code=403, detail="Your access was revoked")
    return {
        "status": "active",
        "access_token": auth.create_token(str(user_id)),
        "token_type": "bearer",
    }


@router.get("/company/members")
async def list_company_members(authorization: str | None = Header(default=None)):
    return await anyio.to_thread.run_sync(_list_members, authorization)


@router.post("/company/members/{user_id}/approve")
async def approve_company_member(
    user_id: int,
    body: ApproveMembershipRequest | None = None,
    authorization: str | None = Header(default=None),
):
    role = body.role if body is not None else "employee"
    employee_id = body.employee_id if body is not None else None
    return await anyio.to_thread.run_sync(_approve_member, authorization, user_id, role, employee_id)


@router.post("/company/members/{user_id}/revoke")
async def revoke_company_member(user_id: int, authorization: str | None = Header(default=None)):
    return await anyio.to_thread.run_sync(_revoke_member, authorization, user_id)


@router.get("/company/allowances")
async def list_allowances(authorization: str | None = Header(default=None)):
    return await anyio.to_thread.run_sync(_list_allowances, authorization)


@router.put("/company/members/{user_id}/allowance")
async def set_allowance(user_id: int, body: AllowanceRequest, authorization: str | None = Header(default=None)):
    return await anyio.to_thread.run_sync(_set_allowance, authorization, user_id, body)