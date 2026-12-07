import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import anyio
from google.genai import types
from sqlalchemy import select
from mcp import ClientSession, MCPError, StdioServerParameters
from mcp.client.stdio import stdio_client

from app import db
from app import observability as obs
from app.llm import MODEL, _get_client
from app.guardrails import detect_injection
from app.prompts import AGENT_RULES, HANDBOOK_ONLY_RULES, SYSTEM_PROMPT, company_rules, safe_company_name
from app.retrieval import search
from app.resilience import acall, model_chain
from app.router import pick_model

ROOT = Path(__file__).resolve().parent.parent
MAX_ROUNDS = 5  # one extra round lets the model synthesize after a multi-query search
TOP_K = 5
IDENTITY_ARG = "user_id"  # injected by us, never chosen by the model
WRITE_TOOLS = {"request_leave", "approve_leave", "create_ticket", "send_slack_message"}
logger = logging.getLogger(__name__)


def _server_params() -> StdioServerParameters:
    """The tool server is a separate process, so it must be told which database to use."""
    url = os.getenv("DATABASE_URL")
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        cwd=str(ROOT),
        env={"DATABASE_URL": url} if url else None,
    )


@asynccontextmanager
async def _optional_stdio(params, enabled: bool):
    if not enabled:
        yield None, None
        return
    async with stdio_client(params) as streams:
        yield streams


@asynccontextmanager
async def _optional_session(read, write, enabled: bool):
    if not enabled:
        yield None
        return
    async with ClientSession(read, write) as session:
        yield session

SEARCH_TOOL = types.FunctionDeclaration(
    name="search_handbook",
    description="Search the public GitLab handbook and the company's own uploaded documents. Use for any question about policy, process or how things work.",
    parameters=types.Schema(
        type="OBJECT",
        properties={"query": types.Schema(type="STRING", description="What to look up, in plain words")},
        required=["query"],
    ),
)


def _schema(prop: dict) -> types.Schema:
    kind = prop.get("type")
    if kind not in ("string", "integer", "number", "boolean"):
        raise ValueError(f"Unsupported tool argument type: {prop}")
    return types.Schema(type=kind.upper(), description=prop.get("description"))


def to_declaration(tool) -> types.FunctionDeclaration:
    """MCP tool -> Gemini function declaration, with the identity argument hidden."""
    schema = tool.input_schema
    props = {k: _schema(v) for k, v in schema.get("properties", {}).items() if k != IDENTITY_ARG}
    required = [r for r in schema.get("required", []) if r != IDENTITY_ARG]
    return types.FunctionDeclaration(
        name=tool.name,
        description=tool.description,
        parameters=types.Schema(type="OBJECT", properties=props, required=required or None) if props else None,
    )


def build_args(name: str, args: dict, takes_identity: set[str], identity: int) -> dict:
    """Drop anything the model supplied for identity, then inject the real one."""
    clean = {k: v for k, v in args.items() if k != IDENTITY_ARG}
    if name in takes_identity:
        clean[IDENTITY_ARG] = identity
    return clean


def _parse(result) -> dict:
    text = "".join(b.text for b in result.content if getattr(b, "type", None) == "text")
    if result.is_error:
        return {"error": text}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}
    return parsed if isinstance(parsed, dict) else {"result": parsed}


def _company_id_for(user_id: int) -> int | None:
    with db.session_scope() as session:
        return session.scalar(select(db.Membership.company_id).where(
            db.Membership.user_id == user_id, db.Membership.status == "active"))


def _company_name_for(company_id: int) -> str | None:
    with db.session_scope() as session:
        return session.scalar(select(db.Company.name).where(db.Company.id == company_id))


async def _search_handbook(
    query: str, sources: list[dict], company_id: int | None = None, company_name: str | None = None
) -> dict:
    args = (query, TOP_K) if company_id is None else (query, TOP_K, company_id)
    hits = await anyio.to_thread.run_sync(search, *args)  # embedding call blocks, keep it off the loop
    out = []
    for h in hits:
        patterns = detect_injection(h["text"])
        if patterns:
            logger.warning(
                "Skipped poisoned handbook chunk id=%s; patterns=%s",
                h["id"],
                patterns,
            )
            continue
        n = next((i for i, s in enumerate(sources, 1) if s["id"] == h["id"]), None)
        if n is None:
            sources.append(h)
            n = len(sources)
        label = f"{safe_company_name(company_name) or 'Company'} document" if h.get("source", "").startswith("company/") else "GitLab public handbook"
        out.append(f"[{n}] ({label}) {h['title']} > {h['heading']}\n{h['text']}")
    return {"sources": "\n\n".join(out)}


def _leaf(exc: BaseException) -> BaseException:
    """anyio/MCP task groups wrap errors in ExceptionGroups; dig out the real one."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return exc


async def run(messages: list[dict], user_id: int | None, *, hr_tools: bool = True) -> dict:
    if hr_tools and user_id is None:
        raise ValueError("user_id is required when HR tools are enabled")
    try:
        return await _run(messages, user_id, hr_tools)
    except BaseExceptionGroup as group:
        raise _leaf(group) from group


async def execute_tool(name: str, args: dict, user_id: int) -> dict:
    """Execute a confirmed write tool as the authenticated user."""
    if name not in WRITE_TOOLS:
        raise ValueError(f"Tool is not a confirmable write: {name}")
    try:
        async with stdio_client(_server_params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                mcp_tools = (await session.list_tools()).tools
                takes_identity = {
                    tool.name for tool in mcp_tools
                    if IDENTITY_ARG in tool.input_schema.get("properties", {})
                }
                raw = await session.call_tool(name, build_args(name, args, takes_identity, user_id))
                return _parse(raw)
    except BaseExceptionGroup as group:
        raise _leaf(group) from group


async def _run(messages: list[dict], user_id: int | None, hr_tools: bool = True) -> dict:
    sources: list[dict] = []
    tool_calls: list[dict] = []
    pending: list[dict] = []

    contents = [
        types.Content(
            role="model" if m["role"] == "assistant" else "user",
            parts=[types.Part(text=m["content"])],
        )
        for m in messages
    ]

    company_id = await anyio.to_thread.run_sync(_company_id_for, user_id) if user_id is not None else None
    company_name = await anyio.to_thread.run_sync(_company_name_for, company_id) if company_id is not None else None
    params = _server_params()
    async with _optional_stdio(params, hr_tools) as (read, write):
        async with _optional_session(read, write, hr_tools) as session:
            mcp_tools = []
            if hr_tools:
                assert session is not None and user_id is not None
                await session.initialize()
                mcp_tools = (await session.list_tools()).tools
            takes_identity = {t.name for t in mcp_tools if IDENTITY_ARG in t.input_schema.get("properties", {})}

            config = types.GenerateContentConfig(
                system_instruction=(
                    f"{SYSTEM_PROMPT}\n{AGENT_RULES if hr_tools else HANDBOOK_ONLY_RULES}\n{company_rules(company_name)}\n"
                    f"Today's date: {date.today().isoformat()}."
                ),
                temperature=0.3,
                tools=[types.Tool(function_declarations=[SEARCH_TOOL] + [to_declaration(t) for t in mcp_tools])],
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            )

            reply = ""
            chosen_model = pick_model(messages)
            logger.info("Selected model=%s", chosen_model)
            if chosen_model == MODEL:
                models = model_chain(MODEL)
            else:
                models = [chosen_model] + [m for m in model_chain(MODEL) if m != chosen_model]
            for _ in range(MAX_ROUNDS):
                resp = await acall(
                    lambda m: _get_client().aio.models.generate_content(
                        model=m, contents=contents, config=config
                    ),
                    models,
                )
                obs.add_usage(resp, chosen_model)
                actual_model = getattr(resp, "model_version", None)
                if chosen_model != MODEL and actual_model and actual_model != chosen_model:
                    models = model_chain(MODEL)
                calls = resp.function_calls
                if not calls:
                    reply = resp.text or ""
                    break

                contents.append(resp.candidates[0].content)  # keep the model's turn exactly as returned
                parts = []
                for call in calls:
                    args = dict(call.args or {})
                    if call.name == "search_handbook":
                        result = await _search_handbook(str(args.get("query", "")), sources, company_id, company_name)
                    elif call.name in WRITE_TOOLS and hr_tools:
                        pending.append({
                            "name": call.name,
                            "args": {k: v for k, v in args.items() if k != IDENTITY_ARG},
                        })
                        result = {"status": "awaiting_user_confirmation"}
                    else:
                        if not hr_tools or session is None or user_id is None:
                            result = {"error": "HR tools are not available for this account"}
                            tool_calls.append({"name": call.name, "args": args, "result": result})
                            parts.append(types.Part.from_function_response(name=call.name, response=result))
                            continue
                        try:
                            raw = await session.call_tool(call.name, build_args(call.name, args, takes_identity, user_id))
                            result = _parse(raw)
                        except MCPError as exc:
                            result = {"error": str(exc)}
                    tool_calls.append({"name": call.name, "args": args, "result": result})
                    parts.append(types.Part.from_function_response(name=call.name, response=result))
                contents.append(types.Content(role="user", parts=parts))
            else:
                reply = "I couldn't finish that request. Please try rephrasing it."

    cited = {int(n) for n in re.findall(r"\[(\d+)\]", reply)}
    cited_sources = [
        {"n": i, "title": s["title"], "heading": s["heading"], "url": s["url"], "score": round(s["score"], 3)}
        for i, s in enumerate(sources, 1)
        if i in cited
    ]
    return {
        "reply": reply,
        "sources": cited_sources,
        "tool_calls": tool_calls,
        "pending_actions": pending,
    }