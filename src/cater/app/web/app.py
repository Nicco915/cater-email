"""Loopback-only local administration web UI.

The UI is a thin server-rendered layer over :class:`AppService`. It never
contains business conversion logic and never accepts arbitrary filesystem
paths for download; artifacts are addressed by database id and re-validated
against the runtime task directory.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
# 表单解析产出 starlette.datastructures.UploadFile；fastapi.UploadFile 是其
# 子类，isinstance 反用会漏判，上传校验必须基于 starlette 基类。
from starlette.datastructures import UploadFile
from starlette.templating import Jinja2Templates

from .. import state
from ..application import AppService
from ..errors import CaterError, ValidationError
from ..runner import PollingService
from ..util import is_within, safe_filename, sha256_bytes, utc_now
from .security import (
    COOKIE_NAME,
    CSRF_FIELD,
    SessionSigner,
    ensure_web_secret,
    origin_allowed,
    request_host_allowed,
)

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def _json_pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _short(value: Any, length: int = 80) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= length else text[: length - 1] + "…"


def _epoch(value: Any) -> str:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    except (TypeError, ValueError, OSError, OverflowError):
        return "-"


def create_app(
    service: AppService,
    *,
    poller: PollingService | None = None,
    signer: SessionSigner | None = None,
    a5_context: Any | None = None,
) -> FastAPI:
    """构建本地管理 FastAPI 实例。

    ``a5_context``（可选，默认 ``None``）：A5 集成服务上下文
    （``cater.app.external.trusted_bridge.A5ServiceContext``）。仅当显式
    传入时才挂载 A5 只读/受控变更端点（``attach_a5_routes``）；为
    ``None`` 时行为与既有版本完全一致（对所有既有调用方 100% 向后兼容）。
    """
    secret = ensure_web_secret(service.config.web_secret_path) if signer is None else None
    session_signer = signer or SessionSigner(
        secret or "", max_age_seconds=service.config.web.session_max_age_seconds
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if poller is not None:
            poller.start()
        try:
            yield
        finally:
            if poller is not None:
                poller.stop()

    app = FastAPI(
        title="CATER local admin",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.poller = poller
    app.state.session_signer = session_signer

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["jsonpretty"] = _json_pretty
    templates.env.filters["shorten"] = _short
    templates.env.filters["epoch"] = _epoch
    templates.env.globals["COOKIE_NAME"] = COOKIE_NAME
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ------------------------------------------------------------------
    # middleware
    # ------------------------------------------------------------------
    @app.middleware("http")
    async def session_and_headers(request: Request, call_next):
        if not request_host_allowed(request.headers.get("host")):
            return PlainTextResponse("Invalid Host header", status_code=400)
        session = session_signer.load(request.cookies.get(COOKIE_NAME))
        dirty = False
        if not session.get("csrf"):
            session = SessionSigner.new_session()
            dirty = True
        request.state.session = session
        request.state.session_dirty = dirty
        response = await call_next(request)
        if request.state.session_dirty:
            response.set_cookie(
                COOKIE_NAME,
                session_signer.dump(session),
                max_age=session_signer.max_age_seconds,
                httponly=True,
                samesite="lax",
                path="/",
            )
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'self'; img-src 'self' data:; "
            "script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        return response

    # ------------------------------------------------------------------
    # rendering and form helpers
    # ------------------------------------------------------------------
    def render(request: Request, template: str, **context: Any) -> HTMLResponse:
        payload = {
            "request": request,
            "service": service,
            "csrf_token": request.state.session.get("csrf", ""),
            "error": request.query_params.get("error"),
            "message": request.query_params.get("message"),
            "now": utc_now(),
        }
        payload.update(context)
        return templates.TemplateResponse(request=request, name=template, context=payload)

    def flash_redirect(
        path: str,
        *,
        message: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        params: dict[str, str] = {}
        if message:
            params["message"] = message[:800]
        if error:
            params["error"] = error[:800]
        if params:
            separator = "&" if "?" in path else "?"
            target = f"{path}{separator}{urlencode(params)}"
        else:
            target = path
        return RedirectResponse(target, status_code=303)

    async def form_data(request: Request) -> Any:
        try:
            return await request.form()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid form submission") from exc

    def verify_csrf(request: Request, form: Any) -> None:
        origin = request.headers.get("origin")
        if origin is not None and origin.strip().lower() == "null":
            # Pages cached before the Referrer-Policy fix post with an empty
            # Origin; tell the operator exactly how to recover.
            raise HTTPException(
                status_code=403,
                detail="无法确认请求来源（Origin 为空）：浏览器可能仍使用旧版页面，请刷新页面后重新提交",
            )
        request_origin = f"{request.url.scheme}://{request.url.netloc}"
        if not origin_allowed(origin, request_origin):
            raise HTTPException(
                status_code=403, detail="跨站请求被拒绝：请从本机管理页面重新操作"
            )
        supplied = form.get(CSRF_FIELD) or request.headers.get("x-csrf-token")
        expected = request.state.session.get("csrf")
        if not session_signer.tokens_equal(expected, str(supplied or "")):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")

    def text(form: Any, name: str, default: str = "") -> str:
        value = form.get(name)
        return default if value is None else str(value)

    def checked(form: Any, name: str) -> bool:
        return str(form.get(name) or "").strip().lower() in {"1", "true", "on", "yes"}

    def task_or_404(task_id: str) -> dict[str, Any]:
        task = service.tasks.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    def run_action(
        request: Request,
        path: str,
        action: Callable[[], Any],
        *,
        success: str,
    ) -> RedirectResponse:
        try:
            action()
        except KeyError:
            raise HTTPException(status_code=404, detail="Record not found")
        except HTTPException:
            raise
        except CaterError as exc:
            return flash_redirect(path, error=f"{exc.code}: {exc}")
        except ValueError as exc:
            return flash_redirect(path, error=str(exc))
        except Exception as exc:  # log detail, show a safe summary
            service.logger.exception("web_action_failed", exc, path=path)
            return flash_redirect(path, error=f"{type(exc).__name__}: {exc}")
        return flash_redirect(path, message=success)

    # ------------------------------------------------------------------
    # tasks
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def task_list(request: Request):
        status = (request.query_params.get("status") or "").strip()
        kind = (request.query_params.get("kind") or "").strip()
        search = (request.query_params.get("search") or "").strip()
        lifecycle = (request.query_params.get("lifecycle") or "active").strip()
        if lifecycle not in {"active", "archived", "trashed", "all"}:
            lifecycle = "active"
        try:
            limit = max(1, min(int(request.query_params.get("limit") or 50), 500))
        except ValueError:
            limit = 50
        try:
            page = max(1, int(request.query_params.get("page") or 1))
        except ValueError:
            page = 1
        offset = (page - 1) * limit
        tasks = service.tasks.list(
            status=status or None,
            kind=kind or None,
            search=search or None,
            lifecycle=lifecycle,
            limit=limit,
            offset=offset,
        )
        total_counts = service.tasks.lifecycle_counts()
        total = total_counts.get(lifecycle, 0)
        pages = max(1, (total + limit - 1) // limit)
        return render(
            request,
            "tasks.html",
            tasks=tasks,
            counts=service.tasks.counts(),
            lifecycle_counts=total_counts,
            statuses=sorted(state.ALL_STATUSES),
            status=status,
            kind=kind,
            search=search,
            lifecycle=lifecycle,
            limit=limit,
            page=page,
            pages=pages,
        )

    @app.post("/tasks/batch")
    async def task_batch(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        action = text(form, "action")
        raw_ids = form.getlist("task_ids")
        task_ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        valid = {"archive", "unarchive", "delete", "restore"}
        if action not in valid or not task_ids:
            return flash_redirect(
                "/", error="请选择任务并指定有效操作"
            )
        reason = text(form, "reason") or None
        try:
            if action == "archive":
                service.batch_archive(task_ids, actor="web-admin", reason=reason)
            elif action == "unarchive":
                service.batch_unarchive(task_ids, actor="web-admin")
            elif action == "delete":
                service.batch_delete(task_ids, actor="web-admin", reason=reason)
            else:
                service.batch_restore(task_ids, actor="web-admin")
        except CaterError as exc:
            # BatchDisallowedError carries per-item reasons; show them so the
            # operator can resolve each before retrying. Nothing was applied.
            items = getattr(exc, "items", None)
            if items:
                detail = "；".join(f"{i['task_id']}：{i['reason']}" for i in items)
                return flash_redirect("/", error=f"批量操作已撤销：{detail}")
            return flash_redirect("/", error=f"{exc.code}: {exc}")
        except Exception as exc:
            service.logger.exception("web_batch_failed", exc, action=action)
            return flash_redirect("/", error=f"{type(exc).__name__}: {exc}")
        labels = {
            "archive": "归档",
            "unarchive": "取消归档",
            "delete": "删除到回收站",
            "restore": "从回收站恢复",
        }
        return flash_redirect("/", message=f"已{labels[action]} {len(task_ids)} 个任务")

    @app.get("/tasks/{task_id}", response_class=HTMLResponse)
    def task_detail(request: Request, task_id: str):
        try:
            version = request.query_params.get("version")
            detail = service.task_detail(
                task_id, version=int(version) if version else None
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Task not found")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid version")
        return render(request, "task.html", **detail)

    @app.post("/tasks/{task_id}/retry")
    async def task_retry(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.retry_task(task_id, actor="web-admin"),
            success="任务已重新处理",
        )

    @app.post("/tasks/{task_id}/reprocess")
    async def task_reprocess(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        regenerate_only = text(form, "mode") == "regenerate"
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.reprocess_task(
                task_id, actor="web-admin", regenerate_only=regenerate_only
            ),
            success="已创建新版本并重新生成" if regenerate_only else "已创建新版本并进入交付流程",
        )

    @app.post("/tasks/{task_id}/confirm-reprocess")
    async def task_confirm_reprocess(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.confirm_reprocess(task_id, actor="web-admin"),
            success="已确认重新处理",
        )

    @app.post("/tasks/{task_id}/confirm-layout")
    async def task_confirm_layout(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.confirm_layout(task_id, actor="web-admin"),
            success="已确认该表格布局为基准布局",
        )

    @app.post("/tasks/{task_id}/deliver")
    async def task_deliver(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.deliver_task(task_id, actor="web-admin"),
            success="已创建交付邮件",
        )

    @app.post("/tasks/{task_id}/archive")
    async def task_archive(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.archive_task(task_id, actor="web-admin", reason=text(form, "reason") or None),
            success="任务已归档（仅隐藏，不影响处理与发信）",
        )

    @app.post("/tasks/{task_id}/unarchive")
    async def task_unarchive(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.unarchive_task(task_id, actor="web-admin"),
            success="任务已取消归档",
        )

    @app.post("/tasks/{task_id}/delete")
    async def task_delete(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.delete_task(task_id, actor="web-admin", reason=text(form, "reason") or None),
            success="任务已删除到回收站（暂停后续处理与发送，可恢复）",
        )

    @app.post("/tasks/{task_id}/restore")
    async def task_restore(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        task_or_404(task_id)
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.restore_task(task_id, actor="web-admin"),
            success="任务已从回收站恢复（未自动重发或重算，需显式操作）",
        )

    @app.get("/tasks/{task_id}/purge", response_class=HTMLResponse)
    def task_purge_preview(request: Request, task_id: str):
        try:
            preview = service.purge_task_files_preview(task_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Task not found")
        except CaterError as exc:
            return flash_redirect(f"/tasks/{task_id}", error=f"{exc.code}: {exc}")
        return render(request, "purge.html", purge=preview, task_id=task_id)

    @app.post("/tasks/{task_id}/purge")
    async def task_purge_confirm(request: Request, task_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        if not checked(form, "confirm"):
            return flash_redirect(f"/tasks/{task_id}/purge", error="需勾选确认才能永久清理")
        return run_action(
            request,
            f"/tasks/{task_id}",
            lambda: service.purge_task_files(task_id, actor="web-admin"),
            success="任务文件已永久清理（数据库摘要保留）",
        )

    # ------------------------------------------------------------------
    # outbox
    # ------------------------------------------------------------------
    ACTIONS: dict[str, str] = {
        "release": "release_dry_run",
        "recheck": "recheck_unknown",
        "confirm-sent": "confirm_unknown_sent",
        "confirm-not-sent": "confirm_unknown_not_sent",
        "retry": "retry_failed",
    }

    @app.post("/outbox/{outbox_id}/{action}")
    async def outbox_action(request: Request, outbox_id: str, action: str):
        form = await form_data(request)
        verify_csrf(request, form)
        if action not in ACTIONS:
            raise HTTPException(status_code=404, detail="Unknown outbox action")
        row = service.outbox.get(outbox_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Outbox message not found")
        task_path = f"/tasks/{row['task_id']}" if row["task_id"] else "/"
        if action == "recheck":
            try:
                found = service.recheck_unknown(outbox_id, actor="web-admin")
            except CaterError as exc:
                return flash_redirect(task_path, error=f"{exc.code}: {exc}")
            except Exception as exc:
                service.logger.exception("web_recheck_failed", exc, outbox_id=outbox_id)
                return flash_redirect(task_path, error=f"{type(exc).__name__}: {exc}")
            if not found:
                return flash_redirect(
                    task_path,
                    error="已发送文件夹中未找到该邮件；请人工核对，不要直接重发",
                )
            return flash_redirect(task_path, message="已在已发送文件夹确认该邮件")
        method = getattr(service, ACTIONS[action])
        return run_action(
            request,
            task_path,
            lambda: method(outbox_id, actor="web-admin"),
            success="发件箱操作已完成",
        )

    # ------------------------------------------------------------------
    # logs
    # ------------------------------------------------------------------
    @app.get("/logs", response_class=HTMLResponse)
    def logs(request: Request):
        query = (request.query_params.get("query") or "").strip()
        level = (request.query_params.get("level") or "").strip()
        event = (request.query_params.get("event") or "").strip()
        task_id = (request.query_params.get("task_id") or "").strip()
        mail_id = (request.query_params.get("mail_id") or "").strip()
        try:
            limit = max(1, min(int(request.query_params.get("limit") or 200), 1000))
        except ValueError:
            limit = 200
        records = service.logger.search(
            task_id=task_id or None,
            mail_id=mail_id or None,
            level=level or None,
            event=event or None,
            query=query or None,
            limit=limit,
        )
        return render(
            request,
            "logs.html",
            records=records,
            query=query,
            level=level,
            event=event,
            task_id=task_id,
            mail_id=mail_id,
            limit=limit,
        )

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        effective = service.settings.current()
        return render(
            request,
            "settings.html",
            settings=effective.as_dict(),
            audit=service.settings.audit(limit=100),
            credential_presence=service.credentials.describe(service.config.mail.account),
        )

    @app.post("/settings")
    async def settings_update(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        emails = lambda raw: [
            item
            for item in re.split(r"[,;，；\s]+", raw or "")
            if item.strip()
        ]
        changes = {
            "allowlist.mode": text(form, "mode", "test"),
            "allowlist.test": emails(text(form, "test")),
            "allowlist.production": emails(text(form, "production")),
            "sending.dry_run": checked(form, "dry_run"),
            "sending.enabled": checked(form, "enabled"),
            "scan.poll_interval_seconds": text(form, "poll_interval", "60"),
            # P4：ai.mode 只能在此显式切换（带审计理由），页面/审批流程
            # 绝不静默升级。缺省 = 保持当前值，旧表单兼容。
            "ai.mode": text(form, "ai_mode",
                            service.settings.current().ai_mode),
        }
        reason = text(form, "reason", "web admin").strip() or "web admin"
        return run_action(
            request,
            "/settings",
            lambda: service.update_settings(
                changes,
                actor="web-admin",
                reason=reason,
                production_ack=checked(form, "production_ack"),
            ),
            success="配置已更新并记录审计",
        )

    # ------------------------------------------------------------------
    # references
    # ------------------------------------------------------------------
    @app.get("/references", response_class=HTMLResponse)
    def references_page(request: Request):
        country_search = (request.query_params.get("country_search") or "").strip()
        machine_search = (request.query_params.get("machine_search") or "").strip()

        def paged(key: str) -> tuple[int, int]:
            try:
                page = max(1, int(request.query_params.get(key) or 1))
            except ValueError:
                page = 1
            return page, page

        per_page = 50
        country_page, _ = paged("country_page")
        machine_page, _ = paged("machine_page")
        country_total = service.references.count_countries(
            search=country_search or None
        )
        machine_total = service.references.count_machines(
            search=machine_search or None
        )
        country_pages = max(1, (country_total + per_page - 1) // per_page)
        machine_pages = max(1, (machine_total + per_page - 1) // per_page)
        country_page = min(country_page, country_pages)
        machine_page = min(machine_page, machine_pages)
        return render(
            request,
            "references.html",
            countries=service.references.list_countries(
                search=country_search or None,
                limit=per_page,
                offset=(country_page - 1) * per_page,
            ),
            aliases=service.references.country_aliases(),
            machines=service.references.list_machines(
                search=machine_search or None,
                limit=per_page,
                offset=(machine_page - 1) * per_page,
            ),
            machine_aliases=service.references.list_machine_aliases(),
            country_search=country_search,
            machine_search=machine_search,
            country_total=country_total,
            machine_total=machine_total,
            country_page=country_page,
            machine_page=machine_page,
            country_pages=country_pages,
            machine_pages=machine_pages,
            reference_version=service.references.reference_version(),
            authoritative=True,
        )

    @app.get("/references/machines/{model_norm}/{destination_scope}/edit", response_class=HTMLResponse)
    def references_machine_edit_page(request: Request, model_norm: str, destination_scope: str):
        machine = service.references.get_machine(model_norm, destination_scope)
        if machine is None:
            raise HTTPException(status_code=404, detail="Machine not found")
        return render(request, "machine_edit.html", machine=machine)

    @app.post("/references/machines/{model_norm}/{destination_scope}/edit")
    async def references_machine_edit(request: Request, model_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        # model_norm + destination_scope form the stable key and are never
        # silently changed by the edit; only declaration/metadata are editable.
        return run_action(
            request,
            f"/references/machines/{model_norm}/{destination_scope}/edit",
            lambda: service.references.update_machine(
                model_norm,
                destination_scope,
                english_name=text(form, "english_name"),
                hs_code=text(form, "hs_code"),
                product_name=text(form, "product_name"),
                declaration=text(form, "declaration"),
                notes=text(form, "notes"),
                special=text(form, "special"),
                verification=text(form, "verification"),
                special_rule_confirmed=checked(form, "special_rule_confirmed"),
                actor="web-admin",
                reason=text(form, "reason") or "web edit",
            ),
            success="机型资料已更新并记录审计",
        )

    @app.post("/references/countries")
    async def references_country_create(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        alpha3 = text(form, "alpha3")
        name_zh = text(form, "name_zh")
        name_en = text(form, "name_en")
        return run_action(
            request,
            "/references",
            lambda: service.references.create_country(
                alpha3, name_zh, name_en, actor="web-admin", reason=text(form, "reason") or None
            ),
            success=f"已新增国家 {alpha3.upper()}",
        )

    @app.post("/references/countries/{alpha3}")
    async def references_country_update(request: Request, alpha3: str):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.update_country(
                alpha3,
                name_zh=text(form, "name_zh") or None,
                name_en=text(form, "name_en") or None,
                actor="web-admin",
                reason=text(form, "reason") or None,
            ),
            success=f"已更新国家 {alpha3.upper()}",
        )

    @app.post("/references/countries/{alpha3}/enabled")
    async def references_country_enabled(request: Request, alpha3: str):
        form = await form_data(request)
        verify_csrf(request, form)
        enabled = checked(form, "enabled")
        return run_action(
            request,
            "/references",
            lambda: service.references.set_country_enabled(
                alpha3, enabled, actor="web-admin", reason=text(form, "reason") or None
            ),
            success=f"国家 {alpha3.upper()} 已{'启用' if enabled else '停用'}",
        )

    @app.post("/references/countries/{alpha3}/delete")
    async def references_country_delete(request: Request, alpha3: str):
        form = await form_data(request)
        verify_csrf(request, form)
        force = checked(form, "force")
        return run_action(
            request,
            "/references",
            lambda: service.references.delete_country(
                alpha3, actor="web-admin", reason=text(form, "reason") or None, force=force
            ),
            success=f"国家 {alpha3.upper()} 已{'物理删除' if force else '停用'}",
        )

    @app.post("/references/alias")
    async def references_alias(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        alias = text(form, "alias").strip()
        alpha3 = text(form, "alpha3").strip().upper()
        return run_action(
            request,
            "/references",
            lambda: service.references.add_alias(
                alias, alpha3, actor="web-admin", reason="web admin"
            ),
            success=f"已添加国家别名 {alias} → {alpha3}",
        )

    @app.post("/references/aliases/{alias_norm}/delete")
    async def references_alias_delete(request: Request, alias_norm: str):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.delete_alias(
                alias_norm, actor="web-admin", reason=text(form, "reason") or None
            ),
            success="已删除国家别名",
        )

    @app.post("/references/machines")
    async def references_machine_create(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.create_machine(
                text(form, "model"),
                text(form, "destination_scope"),
                english_name=text(form, "english_name") or None,
                hs_code=text(form, "hs_code") or None,
                product_name=text(form, "product_name") or None,
                declaration=text(form, "declaration") or None,
                notes=text(form, "notes") or None,
                special=text(form, "special") or None,
                verification=text(form, "verification") or None,
                special_rule_confirmed=checked(form, "special_rule_confirmed"),
                actor="web-admin",
                reason=text(form, "reason") or None,
            ),
            success="已新增机型记录",
        )

    @app.post("/references/machines/{model_norm}/{destination_scope}/enabled")
    async def references_machine_enabled(request: Request, model_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        enabled = checked(form, "enabled")
        return run_action(
            request,
            "/references",
            lambda: service.references.set_machine_enabled(
                model_norm, destination_scope, enabled, actor="web-admin", reason=text(form, "reason") or None
            ),
            success=f"机型已{'启用' if enabled else '停用'}",
        )

    @app.post("/references/machines/{model_norm}/{destination_scope}/delete")
    async def references_machine_delete(request: Request, model_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        force = checked(form, "force")
        return run_action(
            request,
            "/references",
            lambda: service.references.delete_machine(
                model_norm, destination_scope, actor="web-admin",
                reason=text(form, "reason") or None, force=force,
            ),
            success=f"机型已{'物理删除' if force else '停用'}",
        )

    @app.post("/references/aliases/{alias_norm}/enabled")
    async def references_alias_enabled(request: Request, alias_norm: str):
        form = await form_data(request)
        verify_csrf(request, form)
        enabled = checked(form, "enabled")
        return run_action(
            request,
            "/references",
            lambda: service.references.set_alias_enabled(
                alias_norm, enabled, actor="web-admin", reason=text(form, "reason") or None
            ),
            success=f"国家别名已{'启用' if enabled else '停用'}",
        )

    @app.post("/references/aliases/{alias_norm}/edit")
    async def references_alias_edit(request: Request, alias_norm: str):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.update_country_alias(
                alias_norm, text(form, "alias"), actor="web-admin", reason=text(form, "reason") or None
            ),
            success="国家别名已更新",
        )

    @app.post("/references/machine-aliases")
    async def references_machine_alias_add(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.add_machine_alias(
                text(form, "model"),
                text(form, "alias"),
                text(form, "destination_scope"),
                actor="web-admin",
                reason=text(form, "reason") or None,
            ),
            success="已新增机型别名",
        )

    @app.post("/references/machine-aliases/{alias_norm}/{destination_scope}/edit")
    async def references_machine_alias_edit(request: Request, alias_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.update_machine_alias(
                alias_norm, destination_scope, text(form, "alias"),
                actor="web-admin", reason=text(form, "reason") or None,
            ),
            success="机型别名已更新",
        )

    @app.post("/references/machine-aliases/{alias_norm}/{destination_scope}/enabled")
    async def references_machine_alias_enabled(request: Request, alias_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        enabled = checked(form, "enabled")
        return run_action(
            request,
            "/references",
            lambda: service.references.set_machine_alias_enabled(
                alias_norm, destination_scope, enabled,
                actor="web-admin", reason=text(form, "reason") or None,
            ),
            success=f"机型别名已{'启用' if enabled else '停用'}",
        )

    @app.post("/references/machine-aliases/{alias_norm}/{destination_scope}/delete")
    async def references_machine_alias_delete(request: Request, alias_norm: str, destination_scope: str):
        form = await form_data(request)
        verify_csrf(request, form)
        return run_action(
            request,
            "/references",
            lambda: service.references.delete_machine_alias(
                alias_norm, destination_scope, actor="web-admin", reason=text(form, "reason") or None
            ),
            success="已删除机型别名",
        )

    @app.post("/references/batch")
    async def references_batch(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        resource = text(form, "resource")
        enabled = checked(form, "enabled")
        if resource == "country":
            keys = [{"alpha3": v} for v in form.getlist("country_alpha3")]
        elif resource == "machine":
            raw = form.getlist("machine_key")
            keys = []
            for item in raw:
                parts = str(item).split("|", 1)
                if len(parts) == 2:
                    keys.append({"model": parts[0], "destination_scope": parts[1]})
        elif resource == "country_alias":
            keys = [{"alias_norm": v} for v in form.getlist("country_alias_key")]
        elif resource == "machine_alias":
            keys = []
            for item in form.getlist("machine_alias_key"):
                parts = str(item).split("|", 1)
                if len(parts) == 2:
                    keys.append({"alias_norm": parts[0], "destination_scope": parts[1]})
        else:
            keys = []
        return run_action(
            request,
            "/references",
            lambda: service.references.batch_set_enabled(
                resource, keys, enabled, actor="web-admin", reason=text(form, "reason") or None
            ),
            success=f"已{'启用' if enabled else '停用'} {len(keys)} 条资料",
        )

    @app.post("/references/machines/import")
    async def references_import_machines(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            return flash_redirect("/references", error="请选择一个 xlsx 机型库文件")
        filename = safe_filename(upload.filename, fallback="machines.xlsx")
        if not filename.lower().endswith(".xlsx"):
            return flash_redirect("/references", error="机型库导入只接受 xlsx 文件")
        maximum = max(1024, int(service.config.mail.max_attachment_bytes))
        data = await upload.read(maximum + 1)
        if len(data) > maximum:
            return flash_redirect("/references", error="机型库文件超过大小限制")
        directory = service.config.paths.runtime_dir / "imports"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{sha256_bytes(data)[:16]}_{filename}"
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        # Preview only: nothing is written until the operator confirms on the
        # preview page with a short-lived token bound to the reference version.
        try:
            preview = service.preview_machine_reference(str(target), actor="web-admin")
        except CaterError as exc:
            return flash_redirect("/references", error=f"{exc.code}: {exc}")
        except Exception as exc:
            service.logger.exception("web_import_preview_failed", exc)
            return flash_redirect("/references", error=f"{type(exc).__name__}: {exc}")
        params = {"token": preview["token"], "message": f"已生成预览：{preview['summary']}"}
        return RedirectResponse(
            f"/references/machines/preview?{urlencode(params)}", status_code=303
        )

    @app.get("/references/machines/preview", response_class=HTMLResponse)
    def references_import_preview_page(request: Request):
        token = (request.query_params.get("token") or "").strip()
        if not token:
            return render(request, "import_preview.html", preview=None)
        preview = service.references.get_preview(token)
        if preview is None:
            return render(
                request,
                "import_preview.html",
                preview=None,
                error="预览不存在或已失效，请重新上传",
            )
        import json as _json
        summary = _json.loads(str(preview["summary_json"]))
        payload = _json.loads(str(preview["rows_json"]))
        return render(
            request,
            "import_preview.html",
            preview=preview,
            summary=summary,
            new_rows=payload.get("new", []) if isinstance(payload, dict) else [],
            unchanged_rows=payload.get("unchanged", []) if isinstance(payload, dict) else [],
            modified_rows=payload.get("modified", []) if isinstance(payload, dict) else [],
            disabled_rows=payload.get("disabled", []) if isinstance(payload, dict) else [],
            token=token,
        )

    @app.post("/references/machines/confirm")
    async def references_import_confirm(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        token = text(form, "token")
        return run_action(
            request,
            "/references",
            lambda: service.confirm_machine_reference(token, actor="web-admin"),
            success="机型库已按预览确认写入",
        )

    # ------------------------------------------------------------------
    # multi-ticket batches (阶段 2：导入/方案/人工确认建票)
    # ------------------------------------------------------------------
    @app.get("/batches", response_class=HTMLResponse)
    def batch_list(request: Request):
        batches = service.batches.list_batches(limit=200)
        return render(request, "batches.html", batches=batches)

    @app.post("/batches/import")
    async def batch_import(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            return flash_redirect("/batches", error="请选择一个本地 .eml 文件")
        filename = safe_filename(upload.filename, fallback="mail.eml")
        if not filename.lower().endswith(".eml"):
            return flash_redirect("/batches", error="批次导入只接受 .eml 邮件文件")
        maximum = max(1024, int(service.config.mail.max_message_bytes))
        data = await upload.read(maximum + 1)
        if len(data) > maximum:
            return flash_redirect("/batches", error="邮件文件超过大小限制")
        try:
            result = service.batches.import_eml_bytes(
                data, filename=filename, actor="web-admin")
        except CaterError as exc:
            return flash_redirect("/batches", error=f"{exc.code}: {exc}")
        except Exception as exc:
            service.logger.exception("web_batch_import_failed", exc)
            return flash_redirect("/batches", error=f"{type(exc).__name__}: {exc}")
        batch = result["batch"]
        if result["created"]:
            return flash_redirect(
                f"/batches/{batch['id']}",
                message="已导入批次并完成首轮识别，请核对候选与未归属项")
        return flash_redirect(
            f"/batches/{batch['id']}",
            message="该邮件已导入过（同一发件人+内容），返回既有批次")

    def _batch_or_404(batch_id: str) -> dict[str, Any]:
        batch = service.batches.get_batch(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        return batch

    def _pending_staged_proposals(batch_id: str, plan_id: Any) -> dict[str, str]:
        """当前方案上 pending 的服务端 staged 提案：candidate_key -> id。

        只列服务端已登记且绑定当前方案版本的提案；确认提交后由
        confirm_and_create 在事务内做全量绑定复核（批次/方案/候选/规则
        状态/pins/资产清单），页面展示不构成授权。
        """
        if getattr(service, "proposal_store", None) is None:
            return {}
        proposals = service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
        return {
            str(row["candidate_key"]): str(row["proposal_id"])
            for row in proposals
            if str(row.get("plan_id") or "") == str(plan_id or "")
            and str(row.get("candidate_key") or "").strip()
        }

    def _reviewable_issues(batch_id: str,
                           detail: dict[str, Any]) -> list[dict[str, Any]]:
        """候选上仍可审查的白名单残留 occurrence（金额/身份冲突绝不出现）。

        仅列仍阻断的 issue；sha256 由批次资产按文件名服务端解析，审查
        提交后 apply_review 会在确认锁与事务内重算实际文件哈希并复核
        plan/fingerprint/occurrence，任何不符零写入。
        """
        from ..batches import issue_effectively_blocking
        from cater.core.residue import REVIEWABLE_CODES

        preview = detail.get("preview") or {}
        if not preview:
            return []
        sha_by_name = {
            str(asset["filename"]): str(asset["sha256"])
            for asset in service.batches.assets(batch_id)
        }
        items: list[dict[str, Any]] = []
        for cand in preview.get("candidates") or []:
            key = str(cand.get("candidate_id") or "")
            for issue in cand.get("issues") or []:
                if issue.get("code") not in REVIEWABLE_CODES:
                    continue
                if not issue_effectively_blocking(issue):
                    continue  # 已有有效审查的 occurrence 不再阻断
                for source in issue.get("sources") or []:
                    filename = str(source.get("filename") or "").strip()
                    sheet = str(source.get("sheet") or "").strip()
                    cell = str(source.get("cell") or "").strip()
                    sha = sha_by_name.get(filename, "")
                    if not (filename and sheet and cell and sha):
                        continue
                    items.append({
                        "code": str(issue["code"]),
                        "candidate_key": key,
                        "filename": filename,
                        "sha256": sha,
                        "sheet": sheet,
                        "cell": cell,
                        "message": str(issue.get("message") or ""),
                    })
        return items

    @app.get("/batches/{batch_id}", response_class=HTMLResponse)
    def batch_detail_page(request: Request, batch_id: str):
        plan_id = (request.query_params.get("plan") or "").strip() or None
        try:
            detail = service.batches.batch_detail(batch_id, plan_id=plan_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch not found")
        plan = detail.get("plan") or {}
        detail["staged_proposals"] = _pending_staged_proposals(
            batch_id, plan.get("id"))
        detail["reviewable_issues"] = _reviewable_issues(batch_id, detail)
        # P4.1：识别状态、规则版本、模型建议/验证与异步作业统一由只读
        # 审核服务给出。页面渲染绝不泵送 provider 作业（异步任务可见、
        # 不阻塞页面）；读取失败只降级该区块，不影响既有批次操作。
        review_overview: dict[str, Any] = {}
        review_error = None
        try:
            review_overview = service.review_trace.batch_overview(
                batch_id, plan_id=plan.get("id"))
        except Exception as exc:
            service.logger.exception("batch_review_overview_failed", exc,
                                     batch_id=batch_id)
            review_error = f"{type(exc).__name__}: {exc}"
        detail["review_overview"] = review_overview
        detail["review_error"] = review_error
        detail["review_by_candidate"] = {
            item["candidate_key"]: item
            for item in (review_overview.get("candidates") or [])
        }
        return render(request, "batch_detail.html", **detail)

    @app.post("/batches/{batch_id}/adjust")
    async def batch_adjust(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        op_type = text(form, "op_type")
        op: dict[str, Any] = {"type": op_type, "action": text(form, "action")}
        if text(form, "reason"):
            op["reason"] = text(form, "reason")
        if text(form, "candidate_id"):
            op["candidate_id"] = text(form, "candidate_id")
        try:
            if op_type == "mail_row":
                op["table_index"] = int(text(form, "table_index"))
                op["row"] = int(text(form, "row"))
            elif op_type == "source":
                op["sha256"] = text(form, "sha256")
        except ValueError:
            return flash_redirect(f"/batches/{batch_id}", error="调整定位参数无效")
        return run_action(
            request,
            f"/batches/{batch_id}",
            lambda: service.batches.adjust_plan(
                batch_id,
                base_plan_id=text(form, "base_plan_id"),
                ops=[op],
                actor="web-admin",
                reason=text(form, "reason") or None,
            ),
            success="已应用调整并生成新方案版本",
        )

    @app.post("/batches/{batch_id}/confirm")
    async def batch_confirm(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        selected = [str(v) for v in form.getlist("selected") if str(v).strip()]
        exclusions: dict[str, str] = {}
        for key, value in form.multi_items():
            name = str(key)
            if name.startswith("excl_"):
                candidate_key = name[len("excl_"):]
                if candidate_key not in selected:
                    exclusions[candidate_key] = str(value).strip()
        # 服务端 staged 映射提案绑定：只接受页面上呈现的 pending 提案 id，
        # 确认事务内对批次/方案/候选/规则状态/pins/资产清单做全量复核，
        # 绝不允许客户端自制冻结块或把未 staged 的提案封入可信根。
        staged_proposals: dict[str, str] = {}
        for candidate_key in selected:
            values = [str(v).strip()
                      for v in form.getlist(f"staged_{candidate_key}")
                      if str(v).strip()]
            if len(values) > 1:
                raise HTTPException(
                    status_code=400,
                    detail=f"候选 {candidate_key} 的 staged 提案重复提交，已拒绝")
            if values:
                staged_proposals[candidate_key] = values[0]
        return run_action(
            request,
            f"/batches/{batch_id}",
            lambda: service.batches.confirm_and_create(
                batch_id,
                plan_id=text(form, "plan_id"),
                fingerprint=text(form, "fingerprint"),
                selected=selected,
                exclusions=exclusions,
                actor="web-admin",
                staged_proposals=staged_proposals or None,
            ),
            success="已确认方案并创建逐票任务（本阶段任务保持挂起，不执行）",
        )

    @app.post("/batches/{batch_id}/reviews")
    async def batch_review_apply(request: Request, batch_id: str):
        """窄范围源审查登记（仅白名单残留类别）：服务端复核 plan/
        fingerprint/candidate/source hash/sheet/cell occurrence，并在
        确认锁内重算实际资产文件哈希；任何不符零写入。生成新的不可变
        方案版本（原 issue 保留 reviewed 元数据）。"""
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        return run_action(
            request,
            f"/batches/{batch_id}",
            lambda: service.source_reviews.apply_review(
                batch_id,
                base_plan_id=text(form, "base_plan_id"),
                code=text(form, "code"),
                candidate_key=text(form, "candidate"),
                source_sha256=text(form, "sha256"),
                sheet=text(form, "sheet"),
                cell=text(form, "cell"),
                actor="web-admin",
                reason=text(form, "reason"),
            ),
            success="已登记审查并生成新方案版本（金额/身份冲突绝不受影响）",
        )

    # ------------------------------------------------------------------
    # per-ticket destination confirmation (阶段 4：每票独立确认)
    # ------------------------------------------------------------------
    def destination_service():
        # lazy import: the service is owned by the F workstream; the web layer
        # only composes the frozen public interface with the existing services.
        from ..batch_destinations import BatchDestinationService

        return BatchDestinationService(
            service.db, service.references, service.tasks, service.logger
        )

    def posted_single(form: Any, name: str) -> str:
        """Read exactly one posted value; duplicates are rejected, never
        silently de-duplicated (that would hide an ambiguous selection)."""
        values = [str(value) for value in form.getlist(name)]
        if len(values) > 1:
            raise ValidationError(f"字段 {name} 重复提交，已拒绝本次确认")
        return values[0] if values else ""

    def _destination_error(
        batch_id: str, exc: Exception, *, form_page: bool = False
    ) -> RedirectResponse:
        message = str(exc)
        # Keep flash messages small and free of unrelated row detail.
        if len(message) > 300:
            message = message[:299] + "…"
        path = (f"/batches/{batch_id}/destinations" if form_page
                else f"/batches/{batch_id}")
        return flash_redirect(path, error=message)

    @app.get("/batches/{batch_id}/destinations", response_class=HTMLResponse)
    def batch_destinations_page(request: Request, batch_id: str):
        batch = _batch_or_404(batch_id)
        try:
            data = destination_service().get_batch_destinations(batch_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch not found")
        except CaterError as exc:
            return _destination_error(batch_id, exc)
        except ValueError as exc:
            return _destination_error(batch_id, exc)
        return render(
            request,
            "batch_destinations.html",
            batch=batch,
            destinations=data,
            rows=data.get("rows") or [],
        )

    @app.post("/batches/{batch_id}/destinations")
    async def batch_destinations_confirm(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        try:
            data = destination_service().get_batch_destinations(batch_id)
            rows = list(data.get("rows") or [])
            by_task = {str(row.get("task_id")): row for row in rows}

            selected = [
                str(value).strip()
                for value in form.getlist("selected")
                if str(value).strip()
            ]
            if not selected:
                raise ValidationError("请至少勾选一张要确认目的国的票")
            if len(selected) != len(set(selected)):
                raise ValidationError("勾选的票有重复，已拒绝本次确认（不会去重后提交）")
            unknown = [task_id for task_id in selected if task_id not in by_task]
            if unknown:
                raise ValidationError(
                    "所选票不属于该批次或已失效：请刷新页面后重新选择，未修改任何票")

            bulk_country = posted_single(form, "bulk_country").strip()
            plan_id = posted_single(form, "plan_id").strip()
            if not plan_id:
                raise ValidationError("确认方案版本缺失：请刷新页面后重试")
            reference_raw = posted_single(form, "reference_version").strip()
            if not re.fullmatch(r"\d+", reference_raw):
                raise ValidationError("参考资料版本标识缺失或无效：请刷新页面后重试")
            reason = posted_single(form, "reason").strip()
            if not reason:
                raise ValidationError("必须填写目的国确认理由（可审计）")
            if len(reason) > 500:
                raise ValidationError("目的国确认理由过长（最多 500 字）")

            updates: list[dict[str, Any]] = []
            for task_id in selected:
                row_country = posted_single(form, f"country_{task_id}").strip()
                if bulk_country:
                    if row_country:
                        raise ValidationError(
                            "同一票同时提交了逐票国家与统一国家，已拒绝；"
                            "请只保留一种选择方式")
                    country = bulk_country
                else:
                    if not row_country:
                        raise ValidationError(
                            "勾选的票必须显式选择国家（不会套用批次默认值）")
                    country = row_country
                revision_raw = posted_single(form, f"revision_{task_id}").strip()
                if not re.fullmatch(r"\d+", revision_raw):
                    raise ValidationError(
                        "所选票的修订标识缺失或无效：请刷新页面后重试，未修改任何票")
                updates.append(
                    {
                        "task_id": task_id,
                        "country": country,
                        "expected_revision": int(revision_raw),
                    }
                )

            destination_service().confirm_destinations(
                batch_id,
                plan_id=plan_id,
                updates=updates,
                actor="web-admin",
                reason=reason,
                expected_reference_version=int(reference_raw),
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch or plan not found")
        except CaterError as exc:
            return _destination_error(batch_id, exc, form_page=True)
        except ValueError as exc:
            return _destination_error(batch_id, exc, form_page=True)
        except HTTPException:
            raise
        except Exception as exc:  # log detail, show a safe summary
            service.logger.exception(
                "web_batch_destinations_failed", exc, batch_id=batch_id)
            return _destination_error(
                batch_id, f"{type(exc).__name__}: 目的国确认失败",
                form_page=True)

        try:
            fresh = destination_service().get_batch_destinations(batch_id)
            latest = {str(row.get("task_id")): row for row in fresh.get("rows") or []}
            labels = []
            for task_id in selected:
                row = latest.get(task_id) or {}
                label = row.get("candidate_key") or task_id
                name = row.get("destination_name") or "未知"
                alpha3 = row.get("destination_alpha3") or "-"
                labels.append(f"{label}→{name}({alpha3})")
            summary = "；".join(labels)
        except Exception:  # confirmation already committed; only the summary is best-effort
            summary = f"{len(selected)} 票"
        return flash_redirect(
            f"/batches/{batch_id}/destinations",
            message=f"已确认所选举票目的国：{summary}",
        )

    @app.get("/batches/{batch_id}/assets/{asset_id}")
    def batch_asset_download(batch_id: str, asset_id: str):
        try:
            asset = service.batches.asset_for_download(batch_id, asset_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Asset not found")
        except CaterError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return FileResponse(
            asset["resolved_path"],
            media_type="application/octet-stream",
            filename=safe_filename(str(asset.get("filename") or "asset.bin")),
        )

    # ------------------------------------------------------------------
    # P4：人工审核准备、模型作业、规则审核与完整追溯
    # ------------------------------------------------------------------
    def review_path(batch_id: str, *, candidate_key: str | None = None,
                    plan_id: str | None = None) -> str:
        params: dict[str, str] = {}
        if plan_id:
            params["plan"] = plan_id
        if candidate_key:
            params["candidate"] = candidate_key
        base = f"/batches/{batch_id}/review"
        return f"{base}?{urlencode(params)}" if params else base

    def review_or_404(batch_id: str, *, candidate_key: str,
                      plan_id: str | None = None) -> dict[str, Any]:
        try:
            return service.review_trace.candidate_review(
                batch_id, candidate_key, plan_id=plan_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch or candidate not found")
        except CaterError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            service.logger.exception("batch_review_detail_failed", exc,
                                     batch_id=batch_id)
            raise HTTPException(
                status_code=400,
                detail=f"审核视图不可用：{type(exc).__name__}") from exc

    @app.get("/batches/{batch_id}/review", response_class=HTMLResponse)
    def batch_review_page(request: Request, batch_id: str):
        _batch_or_404(batch_id)
        plan_id = (request.query_params.get("plan") or "").strip() or None
        candidate_key = (request.query_params.get("candidate") or "").strip() or None
        try:
            overview = service.review_trace.batch_overview(
                batch_id, plan_id=plan_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch not found")
        except CaterError as exc:
            return flash_redirect(f"/batches/{batch_id}", error=f"{exc.code}: {exc}")
        if candidate_key is None and overview.get("candidates"):
            candidate_key = overview["candidates"][0]["candidate_key"]
        review = None
        if candidate_key:
            review = review_or_404(
                batch_id, candidate_key=candidate_key,
                plan_id=(overview.get("plan") or {}).get("id"))
        return render(
            request,
            "batch_review.html",
            overview=overview,
            review=review,
            selected_candidate=candidate_key,
            review_path=review_path,
        )

    def _review_action_redirect(batch_id: str, candidate_key: str,
                                plan_id: str) -> str:
        return review_path(batch_id, candidate_key=candidate_key,
                           plan_id=plan_id)

    @app.post("/batches/{batch_id}/review/analyze")
    async def batch_review_analyze(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        candidate = text(form, "candidate").strip()
        plan_id = text(form, "plan_id").strip()
        reason = text(form, "reason").strip()
        reanalyze = checked(form, "reanalyze")
        if not candidate or not plan_id:
            return flash_redirect(
                f"/batches/{batch_id}/review", error="缺少候选或方案版本，未提交")
        target = _review_action_redirect(batch_id, candidate, plan_id)
        try:
            route = service.review_trace.analyze_candidate(
                batch_id, candidate_key=candidate, plan_id=plan_id,
                actor="web-admin", reason=reason, reanalyze=reanalyze)
        except KeyError:
            raise HTTPException(status_code=404, detail="Batch or candidate not found")
        except CaterError as exc:
            return flash_redirect(target, error=f"{exc.code}: {exc}")
        except ValueError as exc:
            return flash_redirect(target, error=str(exc))
        except Exception as exc:
            service.logger.exception("web_model_analysis_failed", exc,
                                     batch_id=batch_id)
            return flash_redirect(
                target, error=f"{type(exc).__name__}: 提交分析失败")
        if route.get("action") == "rule_matched":
            return flash_redirect(
                target,
                message=f"规则优先命中 {route.get('rule')}：未提交模型作业（零调用）")
        if route.get("action") == "scope_pending":
            return flash_redirect(
                target,
                message="票域白名单为空，未提交模型作业：请先人工确认票域/归属")
        job_id = route.get("job_id")
        return flash_redirect(
            target,
            message=(f"已提交{'重新' if reanalyze else ''}分析作业 {job_id}"
                     f"（{route.get('job_status', 'pending')}，异步运行，不阻塞页面）"
                     if job_id else f"分析路由结果：{route.get('action')}"))

    @app.post("/batches/{batch_id}/review/stage")
    async def batch_review_stage(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        candidate = text(form, "candidate").strip()
        plan_id = text(form, "plan_id").strip()
        proposal_id = text(form, "proposal_id").strip()
        reason = text(form, "reason").strip()
        if not (candidate and plan_id and proposal_id):
            return flash_redirect(
                f"/batches/{batch_id}/review",
                error="缺少候选/方案/提案标识，未做任何 stage")
        target = _review_action_redirect(batch_id, candidate, plan_id)
        try:
            staged = service.review_trace.stage_candidate(
                batch_id, candidate_key=candidate, plan_id=plan_id,
                proposal_id=proposal_id, actor="web-admin", reason=reason)
        except KeyError:
            raise HTTPException(status_code=404, detail="Proposal not found in this batch")
        except CaterError as exc:
            return flash_redirect(target, error=f"{exc.code}: {exc}")
        except ValueError as exc:
            return flash_redirect(target, error=str(exc))
        except Exception as exc:
            service.logger.exception("web_model_stage_failed", exc,
                                     batch_id=batch_id)
            return flash_redirect(
                target, error=f"{type(exc).__name__}: 本票 staging 失败（零采用）")
        digest = str((staged.get("block") or {}).get("mapping_digest") or "")
        if staged.get("idempotent"):
            return flash_redirect(
                target,
                message="该提案已按同一上下文准备过：返回原冻结块（未覆盖、未采用）")
        return flash_redirect(
            target,
            message=(f"已准备本票冻结映射（提案 {proposal_id[:18]}…，"
                     f"摘要 {digest[:16]}…）。stage 只是准备，尚未采用；"
                     "采用只在批次确认建票事务内发生。"))

    @app.post("/batches/{batch_id}/review/reject")
    async def batch_review_reject(request: Request, batch_id: str):
        form = await form_data(request)
        verify_csrf(request, form)
        _batch_or_404(batch_id)
        proposal_id = text(form, "proposal_id").strip()
        candidate = text(form, "candidate").strip()
        plan_id = text(form, "plan_id").strip()
        reason = text(form, "reason").strip()
        if not proposal_id:
            return flash_redirect(
                f"/batches/{batch_id}/review", error="缺少提案标识，未拒绝")
        target = _review_action_redirect(batch_id, candidate, plan_id)
        try:
            result = service.review_trace.reject_candidate_proposal(
                batch_id, proposal_id=proposal_id, actor="web-admin",
                reason=reason)
        except KeyError:
            raise HTTPException(status_code=404, detail="Proposal not found in this batch")
        except CaterError as exc:
            return flash_redirect(target, error=f"{exc.code}: {exc}")
        except Exception as exc:
            service.logger.exception("web_model_reject_failed", exc,
                                     batch_id=batch_id)
            return flash_redirect(
                target, error=f"{type(exc).__name__}: 拒绝提案失败")
        return flash_redirect(
            target,
            message=f"已拒绝提案 {proposal_id[:18]}…（状态 {result.get('status')}，"
                    "审计保留；不影响已确认快照/旧任务）")

    @app.get("/model-jobs", response_class=HTMLResponse)
    def model_jobs_page(request: Request):
        status = (request.query_params.get("status") or "").strip()
        role = (request.query_params.get("role") or "").strip()
        batch_id = (request.query_params.get("batch") or "").strip() or None
        task_id = (request.query_params.get("task") or "").strip() or None
        jobs = service.review_trace.list_jobs(
            status=status or None, role=role or None,
            batch_id=batch_id, task_id=task_id)
        return render(
            request, "model_jobs.html", jobs=jobs,
            status=status, role=role, batch_id=batch_id or "",
            task_id=task_id or "",
            usage=service.model_jobs.usage_summary(),
            ai_mode=service.settings.current().ai_mode,
            statuses=("pending", "running", "succeeded", "failed", "cancelled"),
            roles=("document_understanding", "issue_explanation", "semantic_review"),
        )

    @app.get("/model-jobs/{job_id}", response_class=HTMLResponse)
    def model_job_page(request: Request, job_id: str):
        try:
            detail = service.review_trace.job_detail(job_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Model job not found")
        return render(request, "model_job.html", **detail)

    @app.get("/rules", response_class=HTMLResponse)
    def rules_page(request: Request):
        return render(
            request, "rules.html",
            rules=service.review_trace.list_rules(),
            ai_mode=service.settings.current().ai_mode,
        )

    @app.post("/rules/{rule_key}/{version}/review")
    async def rules_review(request: Request, rule_key: str, version: int):
        form = await form_data(request)
        verify_csrf(request, form)
        action = text(form, "action")
        reason = text(form, "reason").strip()
        if action not in {"enable", "disable"}:
            raise HTTPException(status_code=400, detail="Invalid rule review action")
        if not checked(form, "confirm"):
            return flash_redirect(
                "/rules", error="规则启用/停用需要勾选独立审核确认")
        if not reason:
            return flash_redirect("/rules", error="规则审核必须填写理由")
        return run_action(
            request, "/rules",
            lambda: service.rule_registry.review_rule(
                rule_key=rule_key, version=int(version), action=action,
                actor="web-admin", role="reviewer", reason=reason),
            success=(f"规则 {rule_key}@{version} 已{'启用' if action == 'enable' else '停用'}"
                     "（独立 rule_reviews 审计；不影响已确认快照/旧任务）"),
        )

    @app.get("/tasks/{task_id}/trace", response_class=HTMLResponse)
    def task_trace_page(request: Request, task_id: str):
        from ..review_trace import TraceVersionError

        version_raw = (request.query_params.get("version") or "").strip()
        version = None
        if version_raw:
            if not re.fullmatch(r"\d+", version_raw):
                raise HTTPException(status_code=400, detail="Invalid version")
            version = int(version_raw)
        try:
            overview = service.review_trace.task_overview(task_id, version)
        except KeyError:
            raise HTTPException(status_code=404, detail="Task not found")
        except CaterError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        artifact_id = (request.query_params.get("artifact_id") or "").strip()
        cell = (request.query_params.get("cell") or "").strip()
        record_key = (request.query_params.get("record_key") or "").strip()
        field = (request.query_params.get("field") or "").strip()
        sheet = (request.query_params.get("sheet") or "").strip()
        offline_run_id = (request.query_params.get("run_id") or "").strip()
        offline_artifact = (request.query_params.get("artifact") or "").strip()
        if artifact_id and offline_run_id:
            raise HTTPException(
                status_code=400,
                detail="artifact_id（正式输出）与 run_id（离线未发布）不能混用")
        if offline_run_id and not (offline_artifact or record_key):
            raise HTTPException(
                status_code=400,
                detail="离线运行追溯需要 artifact key 或 record_key")
        if (artifact_id or offline_run_id) and cell and record_key:
            raise HTTPException(
                status_code=400,
                detail="一次只查询一种追溯对象（artifact/cell 或 record/field）")
        if offline_artifact and not cell:
            raise HTTPException(
                status_code=400,
                detail="离线 artifact 追溯需要 cell")
        trace = None
        trace_error = None
        try:
            if offline_run_id and offline_artifact and cell:
                trace = service.review_trace.trace_cell(
                    task_id, None, cell, sheet or None, version=version,
                    offline_run_id=offline_run_id,
                    artifact_key=offline_artifact)
            elif artifact_id and cell:
                trace = service.review_trace.trace_cell(
                    task_id, artifact_id, cell, sheet or None,
                    version=version)
            elif record_key:
                trace = service.review_trace.trace_record(
                    task_id, record_key, field or None, version=version,
                    offline_run_id=offline_run_id or None)
        except TraceVersionError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except KeyError:
            # 跨票/不存在一律 404：不泄露别票是否存在的细节。
            raise HTTPException(
                status_code=404, detail="Trace target not found for this task")
        except CaterError as exc:
            trace_error = f"{exc.code}: {exc}"
        return render(
            request, "trace.html", overview=overview, trace=trace,
            trace_error=trace_error, query={
                "version": version or overview["version"],
                "artifact_id": artifact_id, "cell": cell,
                "record_key": record_key, "field": field, "sheet": sheet,
                "run_id": offline_run_id, "artifact": offline_artifact,
            },
        )

    # ------------------------------------------------------------------
    # health and diagnostics
    # ------------------------------------------------------------------
    @app.get("/health", response_class=HTMLResponse)
    def health_page(request: Request):
        backups = []
        if service.config.backups_dir.exists():
            backups = sorted(
                (
                    {
                        "name": path.name,
                        "size": path.stat().st_size,
                        "modified": path.stat().st_mtime,
                    }
                    for path in service.config.backups_dir.glob("cater-*.sqlite3")
                    if path.is_file()
                ),
                key=lambda item: item["modified"],
                reverse=True,
            )[:10]
        poller_running = bool(poller is not None and poller.running)
        return render(
            request,
            "health.html",
            health=service.health(),
            recovery=service.recovery_report,
            backups=backups,
            test_clear=service.clear_test_data_preview(poller_running=poller_running),
        )

    @app.post("/maintenance/clear-test")
    async def maintenance_clear_test(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        if not checked(form, "confirm"):
            return flash_redirect("/health", error="需勾选二次确认才能清空测试数据")
        poller_running = bool(poller is not None and poller.running)
        if poller_running:
            return flash_redirect(
                "/health", error="邮箱轮询仍在运行：请先停止轮询（--no-poll）后再清空测试数据"
            )
        return run_action(
            request,
            "/health",
            lambda: service.clear_test_data(
                actor="web-admin", confirm=True, poller_running=poller_running
            ),
            success="测试任务数据已清空（参考资料与配置保留，已先备份）",
        )

    @app.get("/api/health")
    def health_json():
        return JSONResponse(service.health())

    @app.get("/diagnostics", response_class=HTMLResponse)
    def diagnostics_page(request: Request):
        files = []
        if service.config.diagnostics_dir.exists():
            files = sorted(
                (
                    {
                        "name": path.name,
                        "size": path.stat().st_size,
                        "modified": path.stat().st_mtime,
                    }
                    for path in service.config.diagnostics_dir.glob("cater-diagnostics-*.zip")
                    if path.is_file()
                ),
                key=lambda item: item["modified"],
                reverse=True,
            )[:10]
        return render(request, "diagnostics.html", files=files)

    @app.post("/diagnostics")
    async def diagnostics_export(request: Request):
        form = await form_data(request)
        verify_csrf(request, form)
        try:
            path = service.maintenance.export_diagnostics()
        except Exception as exc:
            service.logger.exception("web_diagnostics_failed", exc)
            return flash_redirect("/diagnostics", error=f"{type(exc).__name__}: {exc}")
        resolved = path.resolve()
        if not is_within(resolved, service.config.diagnostics_dir.resolve()) or not resolved.is_file():
            raise HTTPException(status_code=500, detail="Diagnostics export produced an unsafe path")
        return FileResponse(
            resolved,
            media_type="application/zip",
            filename=resolved.name,
        )

    @app.get("/diagnostics/files/{filename}")
    def diagnostics_download(filename: str):
        if not re.fullmatch(r"cater-diagnostics-[0-9TZ]+\.zip", filename):
            raise HTTPException(status_code=404, detail="Diagnostics file not found")
        path = (service.config.diagnostics_dir / filename).resolve()
        if (
            not is_within(path, service.config.diagnostics_dir.resolve())
            or not path.is_file()
        ):
            raise HTTPException(status_code=404, detail="Diagnostics file not found")
        return FileResponse(path, media_type="application/zip", filename=filename)

    # ------------------------------------------------------------------
    # controlled artifact download
    # ------------------------------------------------------------------
    @app.get("/artifacts/{artifact_id}")
    def download_artifact(artifact_id: int):
        row = service.db.fetchone(
            "SELECT * FROM task_artifacts WHERE id = ?", (artifact_id,)
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Artifact not found")
        path = Path(str(row["path"])).resolve()
        tasks_root = service.config.tasks_dir.resolve()
        if not is_within(path, tasks_root) or not path.is_file():
            raise HTTPException(status_code=404, detail="Artifact is unavailable")
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=safe_filename(str(row["filename"]), fallback="artifact.xlsx"),
        )

    @app.get("/favicon.ico")
    def favicon():
        return PlainTextResponse("", status_code=204)

    # ------------------------------------------------------------------
    # safety net
    # ------------------------------------------------------------------
    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        service.logger.exception("web_unhandled_error", exc, path=request.url.path)
        return PlainTextResponse(
            "Internal error. See runtime/logs for the matching request id.", status_code=500
        )

    # ------------------------------------------------------------------
    # A5 集成端点（可选挂载：仅显式传入 a5_context 时；默认零行为变化）
    # ------------------------------------------------------------------
    if a5_context is not None:
        from ..external.observability import attach_a5_routes
        attach_a5_routes(app, service, a5_context)

    return app