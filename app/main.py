import os
import logging
import re
from dataclasses import dataclass
from typing import Literal
from pathlib import Path
from fastapi.responses import FileResponse

import anyio
from fastapi import FastAPI, Header, HTTPException, Request
from google.genai.errors import APIError
from mcp import MCPError
from pydantic import BaseModel
from sqlalchemy import select

from app import auth
from app.accounts import router as accounts_router
from app import observability as obs
from app.agent import execute_tool, run as run_agent
from app.cache import ResponseCache, cacheable
from app import db
from app.guardrails import REFUSAL, detect_injection, redact_pii
from app.llm import LLMConfigurationError

app = FastAPI(title="Handbook Assistant")
app.include_router(accounts_router)
logger = logging.getLogger(__name__)
obs.setup_logging()
try:
    _cache_threshold = float(os.getenv("CACHE_THRESHOLD", ""))
except ValueError:
    _cache_threshold = None
cache = ResponseCache(threshold=_cache_threshold)
_LEAVE_BOOKING = re.compile(r"^\s*(?:please\s+)?(?:book|request|schedule|take)\b.{0,60}\bleave\b", re.I | re.S)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[Message]

    def validate_conversation(self):
        if not self.messages:
            raise ValueError("At least one message is required")
        if self.messages[-1].role != "user":
            raise ValueError("The conversation must end with a user message")


class Source(BaseModel):
    n: int
    title: str
    heading: str
    url: str
    score: float


class ChatResponse(BaseModel):
    reply: str
    sources: list[Source] = []
    tool_calls: list[dict] = []
    pending_actions: list[dict] = []


class ConfirmRequest(BaseModel):
    action_token: str


@dataclass(frozen=True)
class Principal:
    user_id: int
    company_id: int
    role: str
    employee_id: str | None
    email: str


def _load_principal(authorization: str | None) -> Principal:
    challenge = {"WWW-Authenticate": "Bearer"}
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token", headers=challenge)
    try:
        subject = auth.verify_token(authorization[len("Bearer "):])
        user_id = int(subject)
        if str(user_id) != subject:
            raise ValueError("Non-canonical subject")
    except auth.AuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail="Authentication is not configured") from exc
    except (auth.AuthError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token", headers=challenge) from exc
    with db.session_scope() as session:
        user = session.get(db.User, user_id)
        membership = session.scalar(select(db.Membership).where(db.Membership.user_id == user_id))
        if user is None or membership is None or membership.status != "active":
            raise HTTPException(status_code=403, detail="An active membership is required")
        return Principal(
            user_id=user.id,
            company_id=membership.company_id,
            role=membership.role,
            employee_id=membership.employee_id,
            email=user.email,
        )


async def current_principal(authorization: str | None = Header(default=None)) -> Principal:
    return await anyio.to_thread.run_sync(_load_principal, authorization)


def _company_name(company_id: int) -> str:
    with db.session_scope() as session:
        company = session.get(db.Company, company_id)
        if company is None:
            raise HTTPException(status_code=403, detail="An active membership is required")
        return company.name


def _is_demo_company(principal: Principal) -> bool:
    return principal.employee_id is not None and _company_name(principal.company_id) == "GitLab Handbook Demo"


@app.middleware("http")
async def observe(request: Request, call_next):
    if request.url.path in ("/health", "/metrics", "/"):
        return await call_next(request)
    ctx = obs.start_request()
    try:
        response = await call_next(request)
    except Exception as exc:
        obs.finish_request(ctx, request.method, request.url.path, 500, error=type(exc).__name__)
        raise
    response.headers["X-Request-ID"] = ctx["request_id"]
    obs.finish_request(ctx, request.method, request.url.path, response.status_code)
    return response


@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).resolve().parent.parent / "static" / "index.html")


@app.get("/metrics")
async def metrics(authorization: str | None = Header(default=None)):
    """Ops view for active HR admins in the seeded demo company only."""
    principal = await current_principal(authorization)
    is_demo = await anyio.to_thread.run_sync(_is_demo_company, principal)
    if principal.role != "hr_admin" or not is_demo:
        raise HTTPException(status_code=403, detail="Admins only")
    return obs.summary()


@app.get("/auth/me")
async def auth_me(authorization: str | None = Header(default=None)):
    principal = await current_principal(authorization)
    company_name = await anyio.to_thread.run_sync(_company_name, principal.company_id)
    return {
        "email": principal.email,
        "role": principal.role,
        "company_name": company_name,
        "has_hr_tools": principal.employee_id is not None and company_name == "GitLab Handbook Demo",
    }


@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(
    req: ChatRequest,
    authorization: str | None = Header(default=None),
):
    try:
        req.validate_conversation()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Validate the request body before checking credentials so malformed
    # conversations consistently return 422, even when unauthenticated.
    principal = await current_principal(authorization)
    employee_id = principal.employee_id
    if employee_id is not None and not await anyio.to_thread.run_sync(_is_demo_company, principal):
        employee_id = None  # only the seeded demo company has HR data until Phase 10.2
    obs.note(employee_id=str(principal.user_id), company_id=principal.company_id)

    messages = [m.model_dump() for m in req.messages]
    matches = [
        (i, pattern)
        for i, message in enumerate(messages)
        for pattern in detect_injection(message["content"])
    ]
    if matches:
        logger.warning(
            "Blocked prompt injection for employee %s; patterns=%s",
            principal.user_id,
            sorted({pattern for _, pattern in matches}),
        )
        obs.note(blocked=True)
        return ChatResponse(reply=REFUSAL)

    messages = [
        {**message, "content": redact_pii(message["content"])[0]}
        for message in messages
    ]

    last_message = messages[-1]["content"]
    if _LEAVE_BOOKING.search(last_message) and len(_ISO_DATE.findall(last_message)) < 2:
        return ChatResponse(reply="What start and end dates should I use for your leave request?")

    cache_lookup = len(messages) == 1
    if cache_lookup:
        cached = cache.get(last_message, scope=principal.company_id)
        if cached is not None:
            obs.note(cache="hit")
            logger.info("Response cache hit")
            return ChatResponse(
                reply=cached["reply"], sources=cached["sources"], tool_calls=[], pending_actions=[]
            )
        obs.note(cache="miss")
        logger.info("Response cache miss")

    try:
        if employee_id is None:
            result = await run_agent(messages, None, hr_tools=False)
        else:
            result = await run_agent(messages, employee_id)
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail="The chat service is not configured") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail="The search index has not been built yet") from exc
    except MCPError as exc:
        raise HTTPException(status_code=503, detail="The tool service is unavailable") from exc
    except RuntimeError as exc:  # daily embedding quota
        raise HTTPException(status_code=503, detail="Search quota exhausted, try again later") from exc
    except APIError as exc:
        logger.error("Gemini error code=%s status=%s", exc.code, getattr(exc, "status", None))
        status_code = 503 if exc.code >= 500 else 502
        raise HTTPException(
            status_code=status_code,
            detail="The language model provider could not complete the request",
        ) from exc
    obs.note_tools([c["name"] for c in result["tool_calls"]])  # before tool_calls is trimmed below
    should_cache = cacheable(result, len(messages))
    result["reply"] = redact_pii(result["reply"], kinds=("SSN", "CARD"))[0]
    if should_cache:
        cache.put(
            last_message,
            {"reply": result["reply"], "sources": result["sources"]},
            scope=principal.company_id,
        )
    result["tool_calls"] = [
        {"name": call["name"], "ok": "error" not in call["result"]}
        for call in result["tool_calls"]
    ]
    result["pending_actions"] = [
        {
            "action_token": auth.create_action_token(principal.user_id, action["name"], action["args"]),
            "name": action["name"],
            "args": action["args"],
        }
        for action in result.get("pending_actions", [])
    ]
    return ChatResponse(**result)


@app.post("/chat/confirm")
async def confirm_chat_action(
    req: ConfirmRequest,
    authorization: str | None = Header(default=None),
):
    principal = await current_principal(authorization)
    try:
        action_user_id, name, args = auth.verify_action_token(req.action_token)
    except auth.AuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail="Authentication is not configured") from exc
    except auth.AuthError as exc:
        raise HTTPException(status_code=400, detail="Invalid or expired action token") from exc
    if action_user_id != str(principal.user_id):
        raise HTTPException(status_code=403, detail="Action belongs to another employee")
    if principal.employee_id is None or not await anyio.to_thread.run_sync(_is_demo_company, principal):
        raise HTTPException(status_code=400, detail="HR actions are unavailable for this account")
    try:
        result = await execute_tool(name, args, principal.employee_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown confirmable tool") from exc
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail="The chat service is not configured") from exc
    except MCPError as exc:
        raise HTTPException(status_code=503, detail="The tool service is unavailable") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="The tool service is unavailable") from exc
    return {"result": result}
