"""Loopback-only dashboard for the Lite daemon's on-disk state.

Server-rendered FastAPI/Jinja app. Business state lives in the intake root
written by the single Lite worker process; this app only reads it and turns
operator actions into the small state files in :mod:`cater.lite.ops`.
Security helpers (signed session cookie, CSRF, loopback host/origin checks)
are reused from the old local admin UI unchanged.
"""
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from cater.app.web.security import (
    COOKIE_NAME,
    CSRF_FIELD,
    SessionSigner,
    ensure_web_secret,
    origin_allowed,
    request_host_allowed,
)

from .. import archive as lite_archive
from .. import ops
from . import state

DASHBOARD_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = DASHBOARD_DIR / "templates"


def create_app(root, *, overdue_days=3, signer=None, secret_path=None):
    root = Path(root).resolve()
    if signer is None:
        secret = ensure_web_secret(secret_path or (root / "web-secret"))
        signer = SessionSigner(secret)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    app = FastAPI(title="CATER Lite 看板", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.root = root
    app.state.session_signer = signer
    app.state.overdue_days = overdue_days

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not request_host_allowed(request.headers.get("host")):
            return JSONResponse({"error": "loopback host only"}, status_code=400)
        response = await call_next(request)
        response.headers["x-frame-options"] = "DENY"
        response.headers["referrer-policy"] = "same-origin"
        response.headers["content-security-policy"] = (
            "default-src 'self'; frame-ancestors 'none'")
        return response

    def session_from(request: Request):
        session = signer.load(request.cookies.get(COOKIE_NAME))
        return session or signer.new_session()

    def require_csrf(request: Request, form: dict):
        session = session_from(request)
        supplied = str(form.get(CSRF_FIELD) or "")
        if not secrets.compare_digest(str(session.get("csrf") or ""), supplied):
            raise HTTPException(status_code=403, detail="CSRF 校验失败")
        origin = request.headers.get("origin")
        request_origin = f"{request.url.scheme}://{request.headers.get('host') or ''}"
        if not origin_allowed(origin, request_origin):
            raise HTTPException(status_code=403, detail="跨源请求被拒绝")

    def render(request: Request, template: str, context: dict, status_code: int = 200):
        session = session_from(request)
        response = templates.TemplateResponse(request, template, {
            "csrf_token": session.get("csrf"),
            "now": state._epoch(time.time()), **context})
        response.status_code = status_code
        response.set_cookie(COOKIE_NAME, signer.dump(session), httponly=True, samesite="lax")
        return response

    def counts(records):
        states = {}
        for record in records:
            states[record["state"]] = states.get(record["state"], 0) + 1
        for child_state in ("pending", "processing", "waiting_reply"):
            states["child_" + child_state] = sum(
                1 for record in records
                for child in record.get("children", [])
                if child["state"] == child_state)
        return states

    def filtered(request: Request, records):
        state_filter = request.query_params.get("state", "")
        source_filter = request.query_params.get("source", "")
        query = request.query_params.get("q", "").strip().lower()
        show_overdue = request.query_params.get("overdue") == "1"
        kept = []
        for record in records:
            if state_filter and record["state"] != state_filter:
                continue
            if source_filter and record["source"] != source_filter:
                continue
            if query:
                haystack = " ".join(filter(None, [record["name"], record["subject"],
                                                  record["key"], record["detail"],
                                                  record.get("from") or ""])).lower()
                tickets = " ".join(str(child.get("ticket") or "") for child in
                                   record.get("children", [])).lower()
                if query not in haystack and query not in tickets:
                    continue
            if show_overdue and not (record.get("overdue") or any(
                    child.get("overdue") for child in record.get("children", []))):
                continue
            kept.append(record)
        return kept, state_filter, source_filter, query, show_overdue

    def view(request: Request, message="", error="", status_code=200):
        days = request.app.state.overdue_days
        records = state.collect(root, days)
        kept, state_filter, source_filter, query, show_overdue = filtered(request, records)
        archived_q = request.query_params.get("archived_q", "").strip()
        return render(request, "index.html", {
            "records": kept, "state_names": state.STATE_NAMES, "states": counts(records),
            "status": state.daemon_status(root), "overdue_days": days,
            "archived": state.archived_records(root, query=archived_q or None),
            "archived_q": archived_q,
            "filter_state": state_filter, "filter_source": source_filter,
            "filter_q": query, "show_overdue": show_overdue,
            "message": message, "error": error}, status_code=status_code)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return view(request)

    def detail_context(request: Request, name: str):
        record = next((item for item in state.collect(
            root, request.app.state.overdue_days) if item["name"] == name), None)
        if record is None:
            record = state.archived_record(root, name)  # 已交付归档任务的只读查阅
        if record is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"record": record, "timeline": state.timeline(root, name), "name": name,
                "state_names": state.STATE_NAMES,
                "overdue_days": request.app.state.overdue_days,
                "log": None if record.get("auto_archived")
                else state.ticket_log(root, record)}

    @app.get("/task/{name}", response_class=HTMLResponse)
    def task_detail(request: Request, name: str):
        return render(request, "group.html", detail_context(request, name))

    async def operate(request: Request, name: str, action: str):
        form = dict(await request.form())
        require_csrf(request, form)
        subtask = str(form.get("subtask") or "") or None
        reason = str(form.get("reason") or "")
        try:
            if action == "cancel":
                ops.cancel(root, name, subtask, reason=reason)
            elif action == "archive":
                ops.archive(root, name, subtask, reason=reason)
            elif action == "restore":
                ops.restore(root, name, subtask, reason=reason)
            elif action == "delete":
                ops.delete(root, name, confirm=str(form.get("confirm") or ""),
                           subtask_name=subtask)
                return RedirectResponse("/", status_code=303)
            else:  # pragma: no cover - 路由层已限定
                raise HTTPException(status_code=404)
        except ops.OpRefused as exc:
            return render(request, "group.html",
                          {**detail_context(request, name), "error": str(exc)},
                          status_code=409)
        return RedirectResponse(f"/task/{name}", status_code=303)

    @app.post("/task/{name}/cancel")
    async def do_cancel(request: Request, name: str):
        return await operate(request, name, "cancel")

    @app.post("/task/{name}/archive")
    async def do_archive(request: Request, name: str):
        return await operate(request, name, "archive")

    @app.post("/task/{name}/restore")
    async def do_restore(request: Request, name: str):
        return await operate(request, name, "restore")

    @app.post("/task/{name}/delete")
    async def do_delete(request: Request, name: str):
        return await operate(request, name, "delete")

    @app.post("/task/{name}/unarchive")
    async def do_unarchive(request: Request, name: str):
        form = dict(await request.form())
        require_csrf(request, form)
        try:
            lite_archive.unarchive(root, name, reason="看板取消自动归档")
        except ops.OpRefused as exc:
            return render(request, "group.html",
                          {**detail_context(request, name), "error": str(exc)},
                          status_code=409)
        return RedirectResponse(f"/task/{name}", status_code=303)

    @app.post("/tasks/batch-delete")
    async def do_batch_delete(request: Request):
        form = await request.form()
        require_csrf(request, dict(form))
        names = [str(value) for value in form.getlist("task")]
        try:
            # 浏览器 confirm() 弹窗已完成用户确认，无需再输入 DELETE
            ops.batch_delete(root, names, confirm="DELETE")
        except ops.OpRefused as exc:
            return view(request, error=str(exc), status_code=409)
        return RedirectResponse("/", status_code=303)

    app.mount("/static", StaticFiles(directory=str(DASHBOARD_DIR / "static")), name="static")
    return app
