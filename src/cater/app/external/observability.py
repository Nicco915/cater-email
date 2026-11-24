"""审核/追溯界面、权限与可观测性集成。

- :class:`IntegratedTraceView`：联合查询既有 ``ReviewTraceService`` /
  ``OfflineTraceRegistry`` 与 ``external_task_links`` / ``skill_packages``
  / ``external_integration_events``；严格按 task_id / batch_id / link_id
  作用域隔离（跨票/不存在返回 ``KeyError``），不暴露宿主绝对路径或凭据；
- :func:`attach_a5_routes`：挂载到既有 ``cater.app.web`` FastAPI 实例；
  只读端点 ``GET /external-tasks``、``GET /external-tasks/{link_id}``、
  ``GET /skills``、``GET /api/a5/health``；状态变更端点
  ``POST /skills/{package_id}/{version}/review`` 与 ``POST
  /integration/toggle`` 复用既有 ``web/security.py`` 的
  ``request_host_allowed`` + ``origin_allowed`` + ``SessionSigner`` CSRF
  校验（无合法 Host / Origin / CSRF 一律 403 拒绝）；
- :func:`export_a5_diagnostics`：基于 ``MaintenanceService.
  export_diagnostics()`` 扩展脱敏诊断摘要（schema_version、
  external_integration_enabled、5 项红线状态、skill 包计数、外部关联
  计数、脱敏事件摘要），零密钥/零商业原件。
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from cater.app.external import A5_PHASE
from cater.app.web.security import (COOKIE_NAME, CSRF_FIELD,
                                    SessionSigner, origin_allowed,
                                    request_host_allowed)


# ---------------------------------------------------------------------------
# 联合追溯视图（作用域严格隔离，不暴露绝对路径）
# ---------------------------------------------------------------------------

class IntegratedTraceView:
    def __init__(self, *, db, review_trace, offline_registry,
                 skill_registry=None, integration_config=None):
        self.db = db
        self.review_trace = review_trace
        self.offline_registry = offline_registry
        self.skill_registry = skill_registry
        self.integration_config = integration_config

    # ---- 外部任务关联 ----

    def _decode_link(self, row: dict) -> dict:
        return {k: row.get(k) for k in (
            "link_id", "external_task_id", "external_rev_no",
            "external_source_sha256", "source_channel", "batch_id",
            "plan_id", "candidate_key", "prod_task_id", "offline_run_id",
            "link_status", "created_at", "updated_at")}

    def external_tasks(self) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM external_task_links ORDER BY created_at, link_id")
        return [self._decode_link(dict(r)) for r in rows]

    def external_task(self, link_id: str) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM external_task_links WHERE link_id = ?",
            (str(link_id),))
        if row is None:
            raise KeyError(str(link_id))
        return self._decode_link(dict(row))

    def external_links_for_task(self, prod_task_id: str) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM external_task_links WHERE prod_task_id = ?"
            " ORDER BY created_at, link_id", (str(prod_task_id),))
        return [self._decode_link(dict(r)) for r in rows]

    # ---- 受控 Skill 包 ----

    def skills(self) -> list:
        if self.skill_registry is None:
            return []
        return [
            {k: p.get(k) for k in (
                "package_id", "version", "package_sha256", "entrypoint",
                "status", "disable_reason", "replay_policy", "created_by",
                "created_at", "updated_at")}
            for p in self.skill_registry.list()]

    # ---- 任务联合追溯（本票作用域）----

    def task_trace(self, task_id: str) -> dict:
        try:
            overview = self.review_trace.task_overview(task_id)
        except KeyError:
            raise KeyError(str(task_id))
        runs = []
        try:
            runs = self.offline_registry.list_runs(task_id)
        except Exception:
            runs = []
        runs = [{k: r.get(k) for k in (
            "id", "task_id", "task_version", "batch_id", "plan_id",
            "candidate_key", "status", "label", "records_count",
            "artifact_count", "created_at")} for r in runs]
        return {"task_id": str(task_id), "overview": overview,
                "offline_runs": runs,
                "external_links": self.external_links_for_task(task_id)}

    # ---- 事件 ----

    def events(self, *, external_task_id=None, limit: int = 200) -> list:
        if external_task_id is not None:
            rows = self.db.fetchall(
                "SELECT * FROM external_integration_events"
                " WHERE external_task_id = ? ORDER BY id DESC LIMIT ?",
                (str(external_task_id), int(limit)))
        else:
            rows = self.db.fetchall(
                "SELECT * FROM external_integration_events"
                " ORDER BY id DESC LIMIT ?", (int(limit),))
        out = []
        for row in rows:
            item = {k: row[k] for k in row.keys()
                    if k not in ("detail_json",)}
            detail_raw = row["detail_json"]
            item["detail"] = json.loads(detail_raw) if detail_raw else None
            out.append(item)
        return out


# ---------------------------------------------------------------------------
# Web 路由挂载（复用既有 loopback + CSRF 安全护栏）
# ---------------------------------------------------------------------------

def attach_a5_routes(app, service, a5_ctx) -> None:
    """把 A5 只读/受控变更端点挂载到既有 create_web_app 返回的实例。

    ``service``：既有 AppService（提供 review_trace 等）；
    ``a5_ctx``：A5ServiceContext（integration_config / db / skill_registry /
    view 等）。
    """
    view: IntegratedTraceView = getattr(a5_ctx, "view", None)
    if view is None:
        view = IntegratedTraceView(
            db=a5_ctx.db, review_trace=service.review_trace,
            offline_registry=service.offline_trace,
            skill_registry=getattr(a5_ctx, "skill_registry", None),
            integration_config=a5_ctx.integration_config)
        a5_ctx.view = view

    def _verify_csrf(request: Request, form) -> None:
        host = request.headers.get("host")
        if not request_host_allowed(host):
            raise HTTPException(status_code=403, detail="Invalid Host header")
        origin = request.headers.get("origin")
        if origin is not None and origin.strip().lower() == "null":
            raise HTTPException(status_code=403,
                                detail="无法确认请求来源（Origin 为空）")
        request_origin = f"{request.url.scheme}://{request.url.netloc}"
        if not origin_allowed(origin, request_origin):
            raise HTTPException(status_code=403,
                                detail="跨站请求被拒绝（Origin 不符）")
        supplied = (form.get(CSRF_FIELD)
                    if hasattr(form, "get") else None) \
            or request.headers.get("x-csrf-token")
        session = getattr(request.state, "session", {}) or {}
        signer: SessionSigner = app.state.session_signer
        if not signer.tokens_equal(session.get("csrf"), str(supplied or "")):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")

    def _audit(event_type: str, *, actor=None, status=None, code=None,
               detail=None):
        if getattr(a5_ctx, "events", None) is not None:
            a5_ctx.events.write(event_type=event_type, actor=actor,
                                status=status, code=code, detail=detail)

    @app.get("/external-tasks")
    def a5_external_tasks(request: Request):
        if not request_host_allowed(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="Invalid Host header")
        return JSONResponse({"items": view.external_tasks()})

    @app.get("/external-tasks/{link_id}")
    def a5_external_task(request: Request, link_id: str):
        if not request_host_allowed(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="Invalid Host header")
        try:
            link = view.external_task(link_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="link not found")
        events = view.events(external_task_id=link["external_task_id"],
                             limit=50)
        return JSONResponse({"link": link, "events": events})

    @app.get("/skills")
    def a5_skills(request: Request):
        if not request_host_allowed(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="Invalid Host header")
        return JSONResponse({"items": view.skills()})

    @app.get("/api/a5/health")
    def a5_health(request: Request):
        if not request_host_allowed(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="Invalid Host header")
        cfg = a5_ctx.integration_config
        return JSONResponse({
            "ok": True,
            "a5_phase": A5_PHASE,
            "schema_version": a5_ctx.db.schema_version(),
            "external_integration_enabled":
                bool(cfg.external_integration_enabled),
            "permission_redlines": {
                name: bool(getattr(cfg, name)) for name in (
                    "production_authorized", "upload_authorized",
                    "amount_exception_authorized", "parts_draft_promoted",
                    "live_platform_authorized")},
            "skill_packages": len(view.skills()),
            "external_task_links": len(view.external_tasks()),
        })

    @app.post("/skills/{package_id}/{version}/review")
    async def a5_skill_review(request: Request, package_id: str,
                              version: int):
        form = await request.form()
        _verify_csrf(request, form)
        action = str(form.get("action") or "")
        actor = str(form.get("actor") or "")
        reason = str(form.get("reason") or "")
        replay_policy = form.get("replay_policy") or None
        disable_reason = form.get("disable_reason") or None
        try:
            package = a5_ctx.skill_registry.review(
                package_id=package_id, version=version, action=action,
                actor=actor, reason=reason, replay_policy=replay_policy,
                disable_reason=disable_reason)
        except KeyError:
            raise HTTPException(status_code=404, detail="skill not found")
        except Exception as exc:
            code = getattr(exc, "code", type(exc).__name__)
            _audit("skill_review_rejected", actor=actor, status="rejected",
                   code=str(code),
                   detail={"package_id": package_id, "version": version})
            raise HTTPException(status_code=400, detail=str(exc))
        _audit("skill_reviewed", actor=actor, status="ok",
               detail={"package_id": package_id, "version": version,
                       "action": action,
                       "new_status": package.get("status")})
        return JSONResponse({"ok": True, "package": {
            k: package.get(k) for k in ("package_id", "version", "status",
                                        "disable_reason", "replay_policy")}})

    @app.post("/integration/toggle")
    async def a5_integration_toggle(request: Request):
        form = await request.form()
        _verify_csrf(request, form)
        actor = str(form.get("actor") or "")
        reason = str(form.get("reason") or "")
        enabled_raw = str(form.get("enabled") or "").strip().lower()
        if enabled_raw not in ("true", "false", "1", "0"):
            raise HTTPException(status_code=400,
                                detail="enabled 必须是 true/false")
        cfg = a5_ctx.integration_config
        if enabled_raw in ("true", "1"):
            cfg.enable(actor=actor, reason=reason)
        else:
            cfg.disable(reason or f"by {actor}")
        for change in cfg.collect_changes():
            _audit("integration_config_changed", actor=actor, status="ok",
                   detail={"change": change})
        return JSONResponse({"ok": True,
                             "external_integration_enabled":
                                 bool(cfg.external_integration_enabled),
                             "version": cfg.version})


# ---------------------------------------------------------------------------
# 诊断导出（脱敏扩展）
# ---------------------------------------------------------------------------

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(secret|token|password|api[_-]?key)\s*[=:]\s*\S+"),
)


def export_a5_diagnostics(maintenance, db, config, *, skill_registry=None,
                          path=None) -> Path:
    """基于 MaintenanceService.export_diagnostics() 扩展 A5 脱敏摘要。

    输出 zip = 既有脱敏诊断（manifest/config-summary/tasks/issues/logs）
    + ``a5-summary.json``（schema_version、external_integration_enabled、
    5 项红线状态、skill 包计数、外部关联计数、脱敏事件摘要）。
    零密钥/零商业原件/零宿主绝对路径泄露：任何命中密钥模式的字节都使
    导出失败（O1）；zip 内 ``config-summary.json`` 的 ``runtime_dir`` 等
    宿主绝对路径字段一律替换为 ``<REDACTED_RUNTIME_DIR>``，边界布尔字段
    与红线口径统一从 ``config`` 动态读取（消除常量与配置两套口径）。
    """
    base_path = Path(maintenance.export_diagnostics())
    runtime_dir = str(getattr(maintenance.config.paths, "runtime_dir", ""))
    summary = {
        "a5_phase": A5_PHASE,
        "schema_version": db.schema_version(),
        "quick_check": db.quick_check(),
        "external_integration_enabled":
            bool(getattr(config, "external_integration_enabled")),
        "permission_redlines": {
            name: bool(getattr(config, name)) for name in (
                "production_authorized", "upload_authorized",
                "amount_exception_authorized", "parts_draft_promoted",
                "live_platform_authorized")},
        "skill_packages": {
            "total": int(db.scalar(
                "SELECT COUNT(*) FROM skill_packages") or 0),
            "enabled": int(db.scalar(
                "SELECT COUNT(*) FROM skill_packages WHERE status='enabled'")
                or 0),
            "disabled": int(db.scalar(
                "SELECT COUNT(*) FROM skill_packages"
                " WHERE status='disabled'") or 0),
        },
        "external_task_links": int(db.scalar(
            "SELECT COUNT(*) FROM external_task_links") or 0),
        "external_integration_events": int(db.scalar(
            "SELECT COUNT(*) FROM external_integration_events") or 0),
        "recent_events": [
            {"event_type": r[0], "status": r[1], "code": r[2],
             "created_at": r[3]}
            for r in db.fetchall(
                "SELECT event_type, status, code, created_at"
                " FROM external_integration_events ORDER BY id DESC LIMIT 50")
        ],
        # 边界字段统一从 config 动态读取（O1：消除常量与配置两套口径）。
        "touch_production_database":
            bool(getattr(config, "production_authorized")),
        "production_authorized":
            bool(getattr(config, "production_authorized")),
        "upload_authorized":
            bool(getattr(config, "upload_authorized")),
    }
    target = Path(path) if path is not None else base_path.with_name(
        base_path.name.replace("cater-diagnostics-", "cater-a5-diagnostics-"))
    with zipfile.ZipFile(base_path) as zin, \
            zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if runtime_dir:
                # O1：任何条目中的宿主绝对路径一律替换为占位符
                # （覆盖 config-summary.json 的 runtime_dir 与日志行内路径）。
                data = data.replace(runtime_dir.encode("utf-8"),
                                    b"<REDACTED_RUNTIME_DIR>")
            _assert_no_secrets(data, name)
            zout.writestr(name, data)
        payload = json.dumps(summary, ensure_ascii=False, indent=2,
                             default=str).encode("utf-8")
        _assert_no_secrets(payload, "a5-summary.json")
        zout.writestr("a5-summary.json", payload)
    try:
        import os
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def _assert_no_secrets(data: bytes, name: str) -> None:
    try:
        text = data.decode("utf-8", errors="ignore")
    except Exception:
        return
    for pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            raise ValueError(f"诊断导出含疑似密钥内容：{name}")
