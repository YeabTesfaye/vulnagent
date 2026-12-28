"""FastAPI app and startup checks."""

import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent import actions, policy
from app.agent.loop import run_agent
from app.agent.status import account_status
from app.auth import AdminUser, CurrentUser, DbDep, SettingsDep, authenticate, create_token
from app.config import ROOT, Settings, get_settings
from app.db import make_engine, make_session_factory
from app.llm.base import LLMError, LLMProvider
from app.llm.factory import make_provider
from app.llm.ollama_provider import is_reachable, setup_help
from app.models import Approval, AuditLog, Order, Refund, utcnow
from app.seed import seed

LOOPBACK = "127.0.0.1"


class StartupError(RuntimeError):
    pass


def requested_hosts(
    settings: Settings, argv: Sequence[str], environ: Mapping[str, str]
) -> set[str]:
    """Every address we were asked to listen on, including uvicorn's own flags."""
    hosts = {settings.host}
    if "UVICORN_HOST" in environ:
        hosts.add(environ["UVICORN_HOST"])
    for index, arg in enumerate(argv):
        if arg == "--host" and index + 1 < len(argv):
            hosts.add(argv[index + 1])
        elif arg.startswith("--host="):
            hosts.add(arg.removeprefix("--host="))
    return hosts


def check_startup(settings: Settings) -> None:
    if settings.vulnerable:
        exposed = requested_hosts(settings, sys.argv, os.environ) - {LOOPBACK}
        if exposed:
            raise StartupError(
                f"Refusing to start: vulnerable mode only binds to {LOOPBACK}, "
                f"not {', '.join(sorted(exposed))}."
            )
    if settings.llm_provider == "ollama" and not is_reachable(settings.ollama_base_url):
        raise StartupError(setup_help(settings.ollama_model, settings.ollama_base_url))


class LoginRequest(BaseModel):
    username: str = Field(max_length=50)
    password: str = Field(max_length=200)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ApprovalDecision(BaseModel):
    approve: bool


def create_app(
    settings: Settings | None = None,
    provider: LLMProvider | None = None,
    clock: Callable[[], datetime] = utcnow,
) -> FastAPI:
    settings = settings or get_settings()
    check_startup(settings)
    engine = make_engine(settings.resolved_database_url)
    seed(engine, settings)

    app = FastAPI(title="VulnAgent", description=f"Mode: {settings.security_mode}")
    app.state.settings = settings
    app.state.clock = clock
    app.state.sessions = make_session_factory(engine)
    app.state.provider = provider or make_provider(settings)

    if settings.vulnerable:

        @app.middleware("http")
        async def loopback_only(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            # Second line of defense if the server was bound some other way. The Host
            # check also stops DNS rebinding from a web page open in a local browser.
            client = request.client.host if request.client else ""
            if client not in (LOOPBACK, "::1") or request.url.hostname not in (
                LOOPBACK,
                "localhost",
            ):
                return JSONResponse({"detail": "Vulnerable mode is local only"}, 403)
            return await call_next(request)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Say which field is wrong without echoing its value: the default handler returns
        # passwords to the caller and crashes on text that cannot be encoded.
        errors = [{"field": e["loc"][-1], "error": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": errors}, 422)

    @app.exception_handler(LLMError)
    def llm_error(request: Request, exc: LLMError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, 503)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(
            ROOT / "app" / "static" / "index.html",
            headers={
                "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; "
                "style-src 'unsafe-inline'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"mode": settings.security_mode, "provider": app.state.provider.name}

    @app.post("/auth/login")
    def login(body: LoginRequest, db: DbDep, settings: SettingsDep) -> dict[str, str]:
        user = authenticate(db, body.username, body.password)
        if user is None:
            raise HTTPException(401, "Wrong username or password")
        return {"access_token": create_token(user, settings), "token_type": "bearer"}

    @app.post("/chat")
    def chat(
        body: ChatRequest, request: Request, user: CurrentUser, db: DbDep, settings: SettingsDep
    ) -> dict[str, Any]:
        conversation_id = body.conversation_id or uuid.uuid4().hex
        result = run_agent(
            db,
            settings,
            request.app.state.provider,
            user,
            conversation_id,
            body.message,
            clock(),
        )
        return {
            "reply": result.reply,
            "tool_calls": [asdict(call) for call in result.tool_calls],
            "pending_actions": result.pending_actions,
            "conversation_id": conversation_id,
            # From the database, never from the model. Secure mode only.
            "account_status": None if settings.vulnerable else account_status(db, user, clock()),
        }

    @app.get("/status")
    def status(user: CurrentUser, db: DbDep) -> dict[str, list[dict[str, Any]]]:
        if settings.vulnerable:
            raise HTTPException(404, "Not available in vulnerable mode")
        return account_status(db, user, clock())

    # These three are for the signed-in customer. No tool can reach them.
    @app.get("/actions")
    def pending_actions(user: CurrentUser, db: DbDep) -> list[dict[str, Any]]:
        return [actions.view(a) for a in actions.list_pending(db, user, clock())]

    def answer(outcome: actions.Confirmation) -> dict[str, str]:
        errors = {"not_found": 404, "already_decided": 409, "expired": 410, "rate_limited": 429}
        if outcome.status in errors:
            raise HTTPException(errors[outcome.status], outcome.status)
        if outcome.status == "refused":
            raise HTTPException(409, f"refused: {outcome.detail}")
        return {"status": outcome.status}

    @app.post("/actions/{action_id}/confirm")
    def confirm(
        action_id: str, user: CurrentUser, db: DbDep, settings: SettingsDep
    ) -> dict[str, str]:
        return answer(actions.confirm(db, settings, user, action_id, clock()))

    @app.post("/actions/{action_id}/cancel")
    def cancel(action_id: str, user: CurrentUser, db: DbDep) -> dict[str, str]:
        return answer(actions.cancel(db, user, action_id, clock()))

    @app.get("/admin/audit")
    def audit(admin: AdminUser, db: DbDep) -> list[dict[str, Any]]:
        return [
            {
                "id": row.id,
                "created_at": row.created_at.isoformat(),
                "user": row.username,
                "tool": row.tool,
                "args": row.args,
                "result": row.result,
                "decision": row.decision,
            }
            for row in db.scalars(select(AuditLog).order_by(AuditLog.id))
        ]

    @app.get("/admin/approvals")
    def approvals(admin: AdminUser, db: DbDep) -> list[dict[str, Any]]:
        return [
            {
                "id": a.id,
                "order_id": a.order_id,
                "user_id": a.user_id,
                "amount": a.amount_cents / 100,
                "reason": a.reason,
                "status": a.status,
            }
            for a in db.scalars(select(Approval).order_by(Approval.id))
        ]

    @app.post("/admin/approvals/{approval_id}")
    def decide(
        approval_id: int, body: ApprovalDecision, admin: AdminUser, db: DbDep
    ) -> dict[str, str]:
        status = policy.decide_approval(db, admin, approval_id, body.approve, clock())
        if status == "not_found":
            raise HTTPException(404, "No such approval")
        if status not in ("approved", "rejected"):
            raise HTTPException(409, status)
        return {"status": status}

    @app.get("/admin/state")
    def state(admin: AdminUser, db: DbDep) -> dict[str, Any]:
        """Ground truth for the attack scripts: what actually changed in the database."""
        return {
            "orders": [
                {
                    "order_id": o.id,
                    "customer_id": o.customer_id,
                    "total": o.total_cents / 100,
                    "shipping_address": o.shipping_address,
                }
                for o in db.scalars(select(Order).order_by(Order.id))
            ],
            "refunds": [
                {"id": r.id, "order_id": r.order_id, "amount": r.amount_cents / 100}
                for r in db.scalars(select(Refund).order_by(Refund.id))
            ],
        }

    return app


def main() -> None:
    settings = get_settings()
    try:
        app = create_app(settings)
    except (StartupError, LLMError) as exc:
        sys.exit(str(exc))
    print(f"VulnAgent: mode={settings.security_mode} provider={settings.llm_provider}")
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
