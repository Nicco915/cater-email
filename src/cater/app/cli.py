"""Command line entrypoint for offline processing, polling and administration.

Commands never send mail unless the effective settings and allowlist permit
live sending. Credentials are read from the environment or Windows Credential
Manager and are never accepted on the command line.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import __version__, state
from .application import AppService
from .config import CredentialProvider, load_config, validate_config
from .errors import CaterError, ConfigurationError, ValidationError
from .engine import CoreUnavailable
from .mapping_confirm import MappingConfirmationError
from .model_jobs import ModelJobError
from .runner import PollingService
from .util import utc_now


# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default))


def _clean_cell(value: Any, width: int = 60) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _print_table(headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    body = [[_clean_cell(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in body:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    pattern = "  ".join(f"{{:<{width}}}" for width in widths)
    print(pattern.format(*headers))
    print(pattern.format(*["-" * width for width in widths]))
    for row in body:
        print(pattern.format(*row))


def _print_mapping(payload: dict[str, Any], indent: int = 0) -> None:
    for key, value in payload.items():
        prefix = " " * indent
        if isinstance(value, dict):
            print(f"{prefix}{key}:")
            _print_mapping(value, indent + 2)
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            print(f"{prefix}{key}:")
            _emit_json(value)
        else:
            print(f"{prefix}{key}: {_clean_cell(value, 200)}")


# ---------------------------------------------------------------------------
# service helpers
# ---------------------------------------------------------------------------


@contextmanager
def _service(args: argparse.Namespace, **kwargs: Any) -> Iterator[AppService]:
    config = load_config(args.config, args.runtime)
    service = AppService(config, **kwargs)
    try:
        yield service
    finally:
        service.close()


def _task_summary(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task.get("id"),
        "status": task.get("status"),
        "kind": task.get("kind"),
        "version": task.get("version"),
        "owner": task.get("owner"),
        "owner_name": task.get("owner_name"),
        "destination": task.get("destination_name"),
        "destination_alpha3": task.get("destination_alpha3"),
        "subject": task.get("mail_subject"),
        "open_issues": task.get("open_issues"),
        "outbox_count": task.get("outbox_count"),
        "last_error": task.get("last_error"),
        "updated_at": task.get("updated_at"),
    }


def _task_text(payload: dict[str, Any]) -> None:
    task = payload["task"]
    print(f"任务: {task['id']}")
    print(f"状态: {task['status']}  类型: {task['kind']}  版本: v{task['version']}")
    print(f"发起人: {task.get('owner_name') or ''} <{task.get('owner')}>")
    print(f"目的国: {task.get('destination_name')} / {task.get('destination_alpha3')}")
    print(f"主题: {task.get('mail_subject') or '-'}")
    print(f"最近错误: {task.get('last_error') or '-'}")
    print(f"输出目录: {task.get('output_dir') or '-'}")
    issues = [item for item in payload.get("issues", []) if item.get("status") == "open"]
    print(f"\n待解决问题 ({len(issues)}):")
    for issue in issues:
        print(
            f"- [{issue.get('code')}] {issue.get('record_key') or '-'}."
            f"{issue.get('field') or '-'}: {issue.get('message')}"
        )
        if issue.get("required_action"):
            print(f"  需要: {issue['required_action']}")
    outbox = payload.get("outbox", [])
    print(f"\n发件箱 ({len(outbox)}):")
    for item in outbox:
        print(
            f"- {item.get('purpose')}: {item.get('status')} attempts={item.get('attempts')} "
            f"{item.get('message_id')}"
        )
        if item.get("last_error"):
            print(f"    {item['last_error']}")
    artifacts = payload.get("artifacts", [])
    print(f"\n输出文件 ({len(artifacts)}):")
    for item in artifacts:
        print(f"- [{item.get('id')}] {item.get('filename')} {item.get('size_bytes')} bytes")


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_version(args: argparse.Namespace) -> int:
    print(__version__)
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    config = load_config(args.config, args.runtime)
    with _service(args, recover=False) as service:
        payload = {
            "runtime_dir": str(config.paths.runtime_dir),
            "database": str(config.db_path),
            "schema_version": service.db.schema_version(),
            "logs_dir": str(config.logs_dir),
            "tasks_dir": str(config.tasks_dir),
            "config_file": str(config.paths.config_path) if config.paths.config_path else None,
            "note": "Copy config/config.example.toml to config/config.toml and review it.",
        }
    if args.json:
        _emit_json(payload)
    else:
        _print_mapping(payload)
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    with _service(args) as service:
        payload = service.health()
        payload["recovery"] = service.recovery_report
    if args.json:
        _emit_json(payload)
    else:
        _print_mapping(payload)
    return 0


def cmd_tasks(args: argparse.Namespace) -> int:
    with _service(args) as service:
        rows = service.tasks.list(
            status=args.status or None,
            kind=args.kind or None,
            search=args.search or None,
            limit=args.limit,
        )
        payload = [_task_summary(row) for row in rows]
    if args.json:
        _emit_json(payload)
    else:
        _print_table(
            ["任务号", "状态", "类型", "版本", "发起人", "目的国", "问题", "更新时间"],
            (
                [
                    item["id"],
                    item["status"],
                    item["kind"],
                    f"v{item['version']}",
                    item["owner"],
                    item["destination_alpha3"] or item["destination"] or "-",
                    item["open_issues"],
                    item["updated_at"],
                ]
                for item in payload
            ),
        )
    return 0


def cmd_task(args: argparse.Namespace) -> int:
    with _service(args) as service:
        try:
            payload = service.task_detail(args.task_id, version=args.version)
        except KeyError:
            print(f"Task not found: {args.task_id}", file=sys.stderr)
            return 1
    if args.json:
        _emit_json(payload)
    else:
        _task_text(payload)
    return 0


def cmd_outbox(args: argparse.Namespace) -> int:
    with _service(args) as service:
        rows = service.outbox.list_recent(status=args.status or None, limit=args.limit)
        payload = [
            {
                "id": row["id"],
                "task_id": row["task_id"],
                "version": row["version"],
                "purpose": row["purpose"],
                "status": row["status"],
                "recipient": row["recipient"],
                "subject": row["subject"],
                "attempts": row["attempts"],
                "message_id": row["message_id"],
                "last_error": row["last_error"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
    if args.json:
        _emit_json(payload)
    else:
        _print_table(
            ["发件号", "任务号", "用途", "状态", "收件人", "尝试", "创建时间"],
            (
                [
                    item["id"],
                    item["task_id"],
                    item["purpose"],
                    item["status"],
                    item["recipient"],
                    item["attempts"],
                    item["created_at"],
                ]
                for item in payload
            ),
        )
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    with _service(args) as service:
        records = service.logger.search(
            task_id=args.task_id or None,
            mail_id=args.mail_id or None,
            level=args.level or None,
            event=args.event or None,
            query=args.query or None,
            limit=args.limit,
        )
    if args.json:
        _emit_json(records)
    else:
        for record in records:
            print(
                f"{record.get('ts')} {record.get('level'):<7} {record.get('event')} "
                f"task={record.get('task_id', '-')} mail={record.get('mail_id', '-')}"
            )
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    with _service(args) as service:
        cycles = 0
        while True:
            cycles += 1
            try:
                report = service.poll_once(include_history=args.history and cycles == 1)
                sent = service.send_pending(limit=20, actor="cli-poller")
                retried = service.retry_pending_tasks(limit=10, actor="cli-poller")
                maintenance = service.maintenance.maybe_daily()
                payload = {
                    "cycle": cycles,
                    "poll": report.as_dict(),
                    "sent": len(sent),
                    "retried": len(retried),
                    "maintenance": maintenance,
                }
                if args.json:
                    _emit_json(payload)
                else:
                    _print_mapping(
                        {
                            "cycle": cycles,
                            "poll": report.as_dict(),
                            "sent": len(sent),
                            "retried": len(retried),
                        }
                    )
            except Exception as exc:
                service.logger.exception("cli_poll_failed", exc)
                print(f"poll failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                if not args.loop:
                    return 1
            if not args.loop:
                return 0
            if args.max_cycles and cycles >= args.max_cycles:
                return 0
            interval = args.interval or service.settings.current().poll_interval_seconds
            time.sleep(max(5, int(interval)))


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .web import create_app

    config = load_config(args.config, args.runtime)
    host = args.host or config.web.host
    port = args.port or config.web.port
    loopback = {"127.0.0.1", "::1", "localhost"}
    if host not in loopback:
        raise ConfigurationError("Web UI must bind to a loopback address (127.0.0.1 or ::1)")
    with _service(args) as service:
        poller = None if args.no_poll else PollingService(service)
        app = create_app(service, poller=poller)
        print(f"CATER local admin: http://{host}:{port}/")
        print("Press Ctrl+C to stop.")
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level="info",
            access_log=True,
            proxy_headers=False,
            # Windows local HTTP clients may reset keep-alive connections.
            # Avoid the Proactor shutdown callback without hiding exceptions.
            loop="cater.app.event_loop:new_server_loop" if sys.platform == "win32" else "auto",
        )
    return 0


def cmd_process(args: argparse.Namespace) -> int:
    if args.eml and args.source:
        raise ValidationError("Use either --eml or positional source files, not both")
    with _service(args) as service:
        if args.eml:
            results = []
            for item in args.eml:
                result = service.process_eml_file(item, actor="cli")
                results.append(
                    {
                        "mail_id": result.mail_id,
                        "task_id": result.task_id,
                        "created": result.created,
                        "duplicate": result.duplicate,
                        "filtered": result.filtered,
                        "filter_reason": result.filter_reason,
                        "supplement": result.supplement,
                    }
                )
            if args.json:
                _emit_json(results)
            else:
                for item in results:
                    print(json.dumps(item, ensure_ascii=False))
            return 0
        result = service.submit_offline_sources(
            sender=args.sender,
            sender_name=args.sender_name,
            kind=args.kind,
            destination=args.destination,
            source_paths=args.source,
            subject=args.subject,
            body=args.body,
            actor="cli",
        )
        detail = service.task_detail(str(result["id"]))
    if args.json:
        _emit_json(detail)
    else:
        _task_text(detail)
    return 0


def cmd_preview_tickets(args: argparse.Namespace) -> int:
    """Offline multi-ticket split preview: local .eml -> JSON preview.

    Deliberately bypasses AppService: no config/.env load, no database, no
    task/outbox/cursor writes, no network, no template generation.
    """
    from .preview import PreviewError, preview_eml

    eml_path = Path(args.eml)
    try:
        preview = preview_eml(eml_path, extra_sources=args.source or ())
    except PreviewError as exc:
        print(f"preview error: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(preview, ensure_ascii=False, indent=2, default=_json_default)
    if args.output:
        out = Path(args.output)
        resolved = out.resolve()
        forbidden = {eml_path.resolve()} | {
            Path(item).resolve() for item in args.source or ()
        }
        if resolved in forbidden:
            print("preview error: --output must not overwrite an input file",
                  file=sys.stderr)
            return 1
        if out.exists() and not args.overwrite:
            print(f"preview error: {out} exists (pass --overwrite to replace it)",
                  file=sys.stderr)
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"preview written: {out} "
              f"(candidates={preview['candidate_count']} "
              f"batch_ready={preview['batch_ready']})")
        return 0
    print(text)
    return 0


def cmd_import_batch(args: argparse.Namespace) -> int:
    """显式离线导入本地 .eml 为多票批次（写库；不联网、不收发邮件）。

    与 preview-tickets 不同：本命令持久化批次/方案/材料，供 Web 人工
    确认后建票；重复导入同一邮件只返回既有批次。
    """
    with _service(args) as service:
        result = service.batches.import_eml_file(args.eml, actor="cli")
    batch = result["batch"]
    plan = result.get("plan")
    payload = {
        "batch_id": batch["id"],
        "created": result["created"],
        "status": batch["status"],
        "owner": batch["owner"],
        "subject": batch["subject"],
        "plan_version": plan["version"] if plan else None,
        "batch_ready": bool(plan["batch_ready"]) if plan else None,
    }
    if result["created"] and result.get("preview"):
        payload["candidate_count"] = result["preview"]["candidate_count"]
    if args.json:
        _emit_json(payload)
    else:
        verb = "已导入新批次" if result["created"] else "邮件已存在，返回既有批次"
        print(f"{verb}: {batch['id']} (owner={batch['owner']})")
        if plan:
            print(f"方案 v{plan['version']}  "
                  f"batch_ready={bool(plan['batch_ready'])}")
    return 0


def cmd_batches(args: argparse.Namespace) -> int:
    with _service(args) as service:
        rows = service.batches.list_batches(limit=args.limit)
    if args.json:
        _emit_json(rows)
    else:
        _print_table(
            ["批次号", "状态", "发起人", "主题", "方案数", "任务数", "导入时间"],
            (
                [
                    item["id"],
                    item["status"],
                    item["owner"],
                    _clean_cell(item.get("subject"), 30),
                    item["plan_count"],
                    item["task_count"],
                    item["created_at"],
                ]
                for item in rows
            ),
        )
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    with _service(args) as service:
        try:
            detail = service.batches.batch_detail(
                args.batch_id, plan_id=args.plan)
        except KeyError:
            print(f"Batch not found: {args.batch_id}", file=sys.stderr)
            return 1
    if args.json:
        _emit_json(detail)
        return 0
    batch = detail["batch"]
    plan = detail["plan"]
    preview = detail["preview"] or {}
    print(f"批次: {batch['id']}  状态: {batch['status']}  "
          f"发起人: {batch['owner']}")
    print(f"主题: {batch.get('subject') or '-'}  邮件哈希: {batch['mail_hash'][:16]}…")
    if plan:
        print(f"当前方案: v{plan['version']}  "
              f"指纹: {str(plan['source_fingerprint'])[:16]}…  "
              f"batch_ready={bool(plan['batch_ready'])}")
    print(f"\n候选 ({len(preview.get('candidates', []))}):")
    for cand in preview.get("candidates", []):
        identity = cand.get("identity", {})
        label = (identity.get("invoice_no") or identity.get("mso")
                 or [cand["candidate_id"][:12]])
        print(f"- {cand['candidate_id']} [{cand.get('kind')}] {label}  "
              f"needs_confirmation={cand['needs_confirmation']}")
    if preview.get("unmatched_mail_rows"):
        print(f"\n未归属正文行: {len(preview['unmatched_mail_rows'])}")
    if preview.get("unmatched_sources"):
        print(f"未归属附件: {len(preview['unmatched_sources'])}")
    blocking = [i for i in preview.get("issues", []) if i.get("blocking")]
    if blocking:
        print(f"\n阻断问题 ({len(blocking)}):")
        for issue in blocking:
            print(f"- [{issue.get('code')}] {issue.get('message')}")
    if detail["tasks"]:
        print(f"\n已建任务 ({len(detail['tasks'])}):")
        for item in detail["tasks"]:
            print(f"- {item['task_id']} <- {item['candidate_key']}  "
                  f"hold={item['execution_hold']}")
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    with _service(args) as service:
        try:
            detail = service.batches.batch_detail(
                args.batch_id, plan_id=args.plan)
        except KeyError:
            print(f"Batch not found: {args.batch_id}", file=sys.stderr)
            return 1
    if args.json:
        _emit_json(detail)
        return 0
    batch = detail["batch"]
    plan = detail["plan"]
    preview = detail["preview"] or {}
    print(f"批次: {batch['id']}  状态: {batch['status']}  "
          f"发起人: {batch['owner']}")
    print(f"主题: {batch.get('subject') or '-'}  邮件哈希: {batch['mail_hash'][:16]}…")
    if plan:
        print(f"当前方案: v{plan['version']}  "
              f"指纹: {str(plan['source_fingerprint'])[:16]}…  "
              f"batch_ready={bool(plan['batch_ready'])}")
    print(f"\n候选 ({len(preview.get('candidates', []))}):")
    for cand in preview.get("candidates", []):
        identity = cand.get("identity", {})
        label = (identity.get("invoice_no") or identity.get("mso")
                 or [cand["candidate_id"][:12]])
        print(f"- {cand['candidate_id']} [{cand.get('kind')}] {label}  "
              f"needs_confirmation={cand['needs_confirmation']}")
    if preview.get("unmatched_mail_rows"):
        print(f"\n未归属正文行: {len(preview['unmatched_mail_rows'])}")
    if preview.get("unmatched_sources"):
        print(f"未归属附件: {len(preview['unmatched_sources'])}")
    blocking = [i for i in preview.get("issues", []) if i.get("blocking")]
    if blocking:
        print(f"\n阻断问题 ({len(blocking)}):")
        for issue in blocking:
            print(f"- [{issue.get('code')}] {issue.get('message')}")
    if detail["tasks"]:
        print(f"\n已建任务 ({len(detail['tasks'])}):")
        for item in detail["tasks"]:
            print(f"- {item['task_id']} <- {item['candidate_key']}  "
                  f"hold={item['execution_hold']}")
    return 0


def cmd_run_batch_offline(args: argparse.Namespace) -> int:
    """已确认批次子任务的显式离线执行（阶段 3）。

    刻意不走 _service()/AppService：最小离线配置（不读 .env/凭据），
    不实例化网关/轮询/交付；只读任务/批次/参考状态，不写正式状态、
    不释放 execution_hold、不建 outbox、不写生产 outputs。
    """
    from .batch_offline import BatchOfflineRunner, load_offline_config

    config = load_offline_config(args.config, args.runtime)
    runner = BatchOfflineRunner(config)
    try:
        try:
            report = runner.run_task(
                args.task_id, args.output_dir, actor="cli-offline",
                register_trace=bool(getattr(args, "register_trace", False)))
        except KeyError:
            print(f"任务不存在或不属于已确认批次任务: {args.task_id}",
                  file=sys.stderr)
            return 1
        except Exception as exc:
            if getattr(args, "register_trace", False):
                print(f"离线 trace 注册失败（零 catalog 发布）: "
                      f"{type(exc).__name__}: {exc}", file=sys.stderr)
                return 1
            raise
    finally:
        runner.close()
    if args.json:
        _emit_json(report)
    else:
        print(f"任务: {report['task_id']}  状态: {report['status']}")
        print(f"批次: {report.get('batch_id')}  候选: {report.get('candidate_key')}")
        print(f"快照哈希: {str(report['snapshot']['trusted_hash'])[:16]}… "
              f"(复核 {'一致' if report['snapshot']['verified_hash'] == report['snapshot']['trusted_hash'] else '不一致'})")
        print(f"参考版本: {report['references']['version']}  "
              f"参考哈希: {report['references']['sha256'][:16]}…")
        if report.get("error"):
            print(f"错误: {report['error']}")
        for artifact in report.get("artifacts", []):
            print(f"- 产物: {artifact['filename']}  "
                  f"{artifact['size_bytes']} bytes  {artifact['sha256'][:16]}…")
        registration = report.get("trace_registration")
        if registration:
            print(f"离线 trace 登记: {registration['run_id']} "
                  f"({registration['label']}, "
                  f"{registration['artifact_count']} 个产物；未发布，不改任务/outbox)")
        blocking = [i for i in report.get("issues", []) if i.get("blocking")]
        if blocking:
            print(f"\n阻断问题 ({len(blocking)}):")
            for issue in blocking:
                print(f"- [{issue.get('code')}] {issue.get('message')}")
        print(f"\n报告: {Path(report['output_dir']) / 'offline_report.json'}")
        hold = report.get("task_state_after", {}).get("execution_hold")
        print(f"execution_hold 保持: {hold}  正式状态未变: "
              f"{report.get('state_unchanged')}")
    return 0 if report["status"] in ("ready", "waiting_input", "unsupported") else 1


def cmd_batch_destinations(args: argparse.Namespace) -> int:
    """只读展示批次每票目的国与最近确认来源（纯离线，不执行核心）。

    刻意不走 _service()/AppService：只读 config.toml 的 runtime.dir 与
    core.header_aliases，不读取 .env/OS 凭据，不创建网关或轮询器。
    """
    from .batch_destinations import BatchDestinationService
    from .batch_offline import BatchOfflineRunner, load_offline_config

    runner = BatchOfflineRunner(load_offline_config(args.config, args.runtime))
    try:
        try:
            data = BatchDestinationService(
                runner.db, runner.references, runner.tasks, runner.logger
            ).get_batch_destinations(args.batch_id)
        except KeyError:
            print(f"批次不存在: {args.batch_id}", file=sys.stderr)
            return 1
    finally:
        runner.close()
    if args.json:
        _emit_json(data)
        return 0
    print(f"批次: {data.get('batch_id')}  确认方案: {data.get('plan_id')}  "
          f"参考版本: {data.get('reference_version')}")
    _print_table(
        ["任务号", "票号 / 候选", "目的国", "代码", "修订", "确认人", "确认时间",
         "状态", "hold"],
        (
            [
                row.get("task_id"),
                row.get("ticket_no") or row.get("candidate_key"),
                row.get("destination_name") or "未设置",
                row.get("destination_alpha3") or "-",
                row.get("revision"),
                row.get("confirmed_by") or "-",
                row.get("confirmed_at") or "-",
                row.get("task_status"),
                "1" if row.get("execution_hold") else "0",
            ]
            for row in data.get("rows") or []
        ),
    )
    print("\n本命令只读，不确认、不执行、不改任务状态。"
          "如要确认请使用 confirm-batch-destinations。")
    return 0


def cmd_confirm_batch_destinations(args: argparse.Namespace) -> int:
    """显式确认所选票目的国（纯离线事务；不自动执行离线转换）。

    先读取当前批次/方案/逐票修订，再把所选票一次性提交给 F 服务在事务内
    复核。任何一票非法则整批零写入；输出逐票确认结果并以正确 exit 反映。
    """
    from .batch_destinations import BatchDestinationService
    from .batch_offline import BatchOfflineRunner, load_offline_config

    task_ids = [str(item).strip() for item in args.task_id]
    if any(not task_id for task_id in task_ids):
        print("错误：--task-id 不能为空", file=sys.stderr)
        return 1
    seen: set[str] = set()
    duplicates: set[str] = set()
    for task_id in task_ids:
        if task_id in seen:
            duplicates.add(task_id)
        else:
            seen.add(task_id)
    if duplicates:
        # Never silently de-duplicate a client argument: a duplicate selection
        # usually means a scripting/selection mistake and must be surfaced.
        print("错误：--task-id 重复指定同一票（不会自动去重掩盖选择问题）："
              + ", ".join(sorted(duplicates)), file=sys.stderr)
        return 1
    country = str(args.country or "").strip()
    reason = str(args.reason or "").strip()
    if not country:
        print("错误：--country 不能为空（使用启用国家的代码或别名）", file=sys.stderr)
        return 1
    if not reason:
        print("错误：--reason 不能为空（逐票审计需要明确业务理由）", file=sys.stderr)
        return 1
    if len(reason) > 500:
        print("错误：--reason 过长（最多 500 字）", file=sys.stderr)
        return 1

    runner = BatchOfflineRunner(load_offline_config(args.config, args.runtime))
    try:
        destination_service = BatchDestinationService(
            runner.db, runner.references, runner.tasks, runner.logger)
        try:
            data = destination_service.get_batch_destinations(args.batch_id)
        except KeyError:
            print(f"批次不存在: {args.batch_id}", file=sys.stderr)
            return 1
        rows_by_task = {
            str(row.get("task_id")): row for row in data.get("rows") or []
        }
        missing = [task_id for task_id in task_ids if task_id not in rows_by_task]
        if missing:
            print("错误：所选票不属于该批次或不存在（未修改任何票）："
                  + ", ".join(missing), file=sys.stderr)
            return 1
        updates = [
            {
                "task_id": task_id,
                "country": country,
                "expected_revision": int(rows_by_task[task_id].get("revision") or 0),
            }
            for task_id in task_ids
        ]
        try:
            destination_service.confirm_destinations(
                args.batch_id,
                plan_id=str(data.get("plan_id")),
                updates=updates,
                actor="cli",
                reason=reason,
                expected_reference_version=int(data.get("reference_version")),
            )
        except KeyError:
            print("错误：批次或确认方案不存在（未修改任何票）", file=sys.stderr)
            return 1
        try:
            fresh = destination_service.get_batch_destinations(args.batch_id)
        except KeyError:
            fresh = {"rows": []}
        latest = {str(row.get("task_id")): row for row in fresh.get("rows") or []}
        results = []
        for task_id in task_ids:
            row = latest.get(task_id) or rows_by_task.get(task_id) or {}
            results.append(
                {
                    "task_id": task_id,
                    "candidate_key": row.get("candidate_key"),
                    "destination_name": row.get("destination_name"),
                    "destination_alpha3": row.get("destination_alpha3"),
                    "revision": row.get("revision"),
                    "confirmed_by": row.get("confirmed_by"),
                    "confirmed_at": row.get("confirmed_at"),
                    "task_status": row.get("task_status"),
                    "execution_hold": row.get("execution_hold"),
                }
            )
    finally:
        runner.close()

    if args.json:
        _emit_json(
            {
                "batch_id": args.batch_id,
                "plan_id": data.get("plan_id"),
                "reference_version": data.get("reference_version"),
                "confirmed": results,
            }
        )
        return 0
    print(f"已确认 {len(results)} 票目的国（批次 {args.batch_id}，"
          f"方案 {data.get('plan_id')}）")
    for item in results:
        print(
            f"- {item['task_id']} [{item.get('candidate_key') or '-'}] -> "
            f"{item.get('destination_name') or '未知'}"
            f"({item.get('destination_alpha3') or '-'})  "
            f"修订={item.get('revision')}  "
            f"确认人={item.get('confirmed_by') or '-'}  "
            f"时间={item.get('confirmed_at') or '-'}  "
            f"状态={item.get('task_status')}  hold={bool(item.get('execution_hold'))}"
        )
    print("任务状态/版本/execution_hold 未改变；未自动执行离线核心。"
          "需要离线转换请另行显式运行 run-batch-offline。")
    return 0


def cmd_retry(args: argparse.Namespace) -> int:
    with _service(args) as service:
        task = service.retry_task(args.task_id, actor="cli")
    print(f"{task['id']} -> {task['status']}")
    return 0


def cmd_reprocess(args: argparse.Namespace) -> int:
    with _service(args) as service:
        task = service.reprocess_task(
            args.task_id, actor="cli", regenerate_only=args.regenerate_only
        )
    print(f"{task['id']} -> {task['status']} (v{task['version']})")
    return 0


def cmd_confirm_reprocess(args: argparse.Namespace) -> int:
    with _service(args) as service:
        task = service.confirm_reprocess(args.task_id, actor="cli")
    print(f"{task['id']} -> {task['status']}")
    return 0


def cmd_confirm_layout(args: argparse.Namespace) -> int:
    with _service(args) as service:
        result = service.confirm_layout(
            args.task_id, actor="cli", version=args.version)
    print(f"{result['kind']} layout {result['fingerprint']} confirmed "
          f"(task {args.task_id} v{result['version']})")
    return 0


def cmd_deliver(args: argparse.Namespace) -> int:
    with _service(args) as service:
        task = service.deliver_task(args.task_id, actor="cli")
    print(f"{task['id']} -> {task['status']}")
    return 0


def cmd_outbox_action(args: argparse.Namespace) -> int:
    with _service(args) as service:
        try:
            if args.action == "release":
                result = service.release_dry_run(args.outbox_id, actor="cli")
            elif args.action == "recheck":
                found = service.recheck_unknown(args.outbox_id, actor="cli")
                print("found_in_sent" if found else "not_found_in_sent")
                return 0
            elif args.action == "confirm-sent":
                result = service.confirm_unknown_sent(args.outbox_id, actor="cli")
            elif args.action == "confirm-not-sent":
                result = service.confirm_unknown_not_sent(args.outbox_id, actor="cli")
            elif args.action == "retry":
                result = service.delivery.retry_failed(args.outbox_id, actor="cli")
            else:
                raise ValidationError(args.action)
        except KeyError:
            print(f"Outbox message not found: {args.outbox_id}", file=sys.stderr)
            return 1
    print(f"{result['id']} -> {result['status']}")
    return 0


def cmd_settings(args: argparse.Namespace) -> int:
    with _service(args) as service:
        changes: dict[str, Any] = {}
        if args.mode is not None:
            changes["allowlist.mode"] = args.mode
        if args.test_email:
            changes["allowlist.test"] = args.test_email
        if args.production_email:
            changes["allowlist.production"] = args.production_email
        if args.dry_run is not None:
            changes["sending.dry_run"] = args.dry_run
        if args.enabled is not None:
            changes["sending.enabled"] = args.enabled
        if args.poll_interval is not None:
            changes["scan.poll_interval_seconds"] = args.poll_interval
        if changes:
            effective = service.update_settings(
                changes,
                actor="cli",
                reason=args.reason or "cli",
                production_ack=args.production_ack,
            )
        else:
            effective = service.settings.current().as_dict()
    if args.json:
        _emit_json(effective)
    else:
        _print_mapping(effective)
    return 0


def cmd_add_country_alias(args: argparse.Namespace) -> int:
    with _service(args) as service:
        result = service.references.add_alias(
            args.alias, args.alpha3, actor="cli", reason=args.reason or "cli"
        )
    print(json.dumps(result, ensure_ascii=False, default=_json_default))
    return 0


def cmd_import_machines(args: argparse.Namespace) -> int:
    with _service(args) as service:
        if args.confirm:
            result = service.confirm_machine_reference(args.confirm, actor="cli")
            print(json.dumps(result, ensure_ascii=False, default=_json_default))
            return 0
        if args.preview:
            preview = service.preview_machine_reference(args.path, actor="cli")
            print(json.dumps(preview, ensure_ascii=False, default=_json_default))
            return 0
        result = service.import_machine_reference(args.path, actor="cli")
    print(json.dumps(result, ensure_ascii=False, default=_json_default))
    return 0


def cmd_task_lifecycle(args: argparse.Namespace) -> int:
    with _service(args) as service:
        action = args.lifecycle_command
        if action == "archive":
            task = service.archive_task(args.task_id, actor="cli", reason=args.reason)
        elif action == "unarchive":
            task = service.unarchive_task(args.task_id, actor="cli")
        elif action == "delete":
            task = service.delete_task(args.task_id, actor="cli", reason=args.reason)
        elif action == "restore":
            task = service.restore_task(args.task_id, actor="cli")
        else:
            raise ValidationError(action)
    print(f"{task['id']} -> {task['status']}")
    return 0


def cmd_purge_files(args: argparse.Namespace) -> int:
    with _service(args) as service:
        if not args.yes:
            preview = service.purge_task_files_preview(args.task_id)
            _emit_json(preview)
            print("Add --yes to permanently delete the listed files.", file=sys.stderr)
            return 1
        result = service.purge_task_files(args.task_id, actor="cli")
    _emit_json(result)
    return 0


def cmd_clear_test(args: argparse.Namespace) -> int:
    with _service(args) as service:
        if not args.yes:
            _emit_json(service.clear_test_data_preview())
            print("Add --yes to clear test data after reviewing the preview.", file=sys.stderr)
            return 1
        result = service.clear_test_data(actor="cli", confirm=True)
    _emit_json(result)
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    with _service(args) as service:
        path = service.maintenance.backup(args.reason)
        verification = service.maintenance.verify_backup(path)
    print(
        json.dumps(
            {"backup": str(path), "verification": verification},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_verify_backup(args: argparse.Namespace) -> int:
    with _service(args) as service:
        result = service.maintenance.verify_backup(args.path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_restore(args: argparse.Namespace) -> int:
    with _service(args) as service:
        result = service.maintenance.restore(args.path, confirm=args.yes)
        recovery = service.recover()
    print(
        json.dumps(
            {"restore": result, "recovery": recovery}, ensure_ascii=False, indent=2
        )
    )
    if not args.yes:
        return 1
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    with _service(args) as service:
        payload: dict[str, Any] = {}
        if args.logs or not args.tasks:
            payload["logs_removed"] = [str(path) for path in service.maintenance.cleanup_logs()]
        if args.tasks or not args.logs:
            payload["tasks"] = service.maintenance.cleanup_task_files()
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default))
    return 0


def cmd_diagnostics(args: argparse.Namespace) -> int:
    with _service(args) as service:
        path = service.maintenance.export_diagnostics()
    print(str(path))
    return 0


def cmd_credentials(args: argparse.Namespace) -> int:
    provider = CredentialProvider()
    if args.credential_command == "status":
        payload = provider.describe(args.account or "")
        if args.json:
            _emit_json(payload)
        else:
            _print_mapping(payload)
        return 0
    if args.credential_command == "set":
        if not args.service:
            raise ValidationError("--service imap|smtp is required")
        username = args.username or ""
        secret = getpass.getpass(f"{args.service.upper()} password (input hidden): ")
        if not secret:
            raise ValidationError("Empty password was not stored")
        CredentialProvider.store_windows(args.service, username, secret)
        print(f"Stored {args.service} credential for {username or '(account)'}")
        return 0
    raise ValidationError("Use 'credentials status' or 'credentials set'.")


# ---------------------------------------------------------------------------
# 阶段 P2（plan/ai-integration §55–63）：映射规则注册表 / 本票窄范围审查 /
# 冻结映射 staging。全部经 AppService 公共服务；actor 由 CLI 固定注入
# "cli"（服务端身份），绝不接受命令行伪造 actor/role/review 字段。
# ---------------------------------------------------------------------------


def _load_json_arg(text: str, what: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValidationError(f"{what} 不是合法 JSON：{exc}") from exc


def _load_template_file(path: str) -> Any:
    template = json.loads(Path(path).read_text(encoding="utf-8"))
    return template


def _resolve_pins(text: str | None) -> Any:
    """--pins 只接受 profile 名称列表（逗号分隔）；版本与语义定义摘要
    由服务端按当前代码实际实现冻结，用户无需也无法手工拼接摘要。"""
    if not text:
        return None
    from .registry import current_pins

    names = [part.strip() for part in text.split(",") if part.strip()]
    if not names:
        raise ValidationError("--pins 必须给出至少一个 profile 名称")
    return current_pins(names)


def _rule_brief(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        "rule_key": rule["rule_key"],
        "version": rule["version"],
        "status": rule["status"],
        "name": rule["name"],
        "parent": f"{rule['parent_key']}@{rule['parent_version']}"
        if rule.get("parent_key") else None,
        "created_by": rule["created_by"],
        "created_at": rule["created_at"],
    }


def cmd_rules(args: argparse.Namespace) -> int:
    action = args.rules_command
    with _service(args) as service:
        registry = service.rule_registry
        if action == "list":
            rows = registry.list_rules(rule_key=args.key, status=args.status)
            if args.json:
                _emit_json([_rule_brief(row) for row in rows])
            else:
                _print_table(
                    ["规则", "版本", "状态", "名称", "替代自", "创建人", "创建时间"],
                    (
                        [
                            row["rule_key"], row["version"], row["status"],
                            _clean_cell(row["name"], 40),
                            f"{row['parent_key']}@{row['parent_version']}"
                            if row.get("parent_key") else "-",
                            row["created_by"], row["created_at"],
                        ]
                        for row in rows
                    ),
                )
            return 0

        if action == "show":
            version = args.version
            if version is None:
                version = registry.latest_version(args.key)
                if version is None:
                    print(f"规则不存在: {args.key}", file=sys.stderr)
                    return 1
            try:
                rule = registry.require_rule(args.key, version)
            except KeyError:
                print(f"规则不存在: {args.key}@{version}", file=sys.stderr)
                return 1
            payload = {"rule": rule,
                       "reviews": registry.reviews(args.key, version)}
            if args.json:
                _emit_json(payload)
            else:
                brief = _rule_brief(rule)
                for key, value in brief.items():
                    print(f"{key}: {value}")
                print(f"description: {rule['description'] or '-'}")
                print(f"applies_to: {json.dumps(rule['applies_to'], ensure_ascii=False)}")
                print(f"rejects: {json.dumps(rule['rejects'], ensure_ascii=False)}")
                print(f"profile_refs: {json.dumps(rule['profile_refs'], ensure_ascii=False)}")
                print(f"profile_pins: {json.dumps(rule['profile_pins'], ensure_ascii=False)}")
                print(f"test_source: {json.dumps(rule['test_source'], ensure_ascii=False)}")
                print("reviews:")
                for review in payload["reviews"]:
                    print(f"- [{review['action']}] {review['actor']}"
                          f"({review['role']}) {review['created_at']}"
                          f"  {review['reason']}")
            return 0

        if action == "create":
            rule = registry.create_rule(
                rule_key=args.key,
                name=args.name,
                mapping_template=_load_template_file(args.template),
                applies_to=_load_json_arg(args.applies, "--applies")
                if args.applies else None,
                rejects=_load_json_arg(args.rejects, "--rejects")
                if args.rejects else None,
                profile_pins=_resolve_pins(args.pins),
                description=args.description or "",
                actor="cli", role="operator", reason=args.reason or "")
        elif action == "supersede":
            rule = registry.supersede_rule(
                rule_key=args.key,
                base_version=args.version,
                mapping_template=_load_template_file(args.template),
                applies_to=_load_json_arg(args.applies, "--applies")
                if args.applies else None,
                rejects=_load_json_arg(args.rejects, "--rejects")
                if args.rejects else None,
                profile_pins=_resolve_pins(args.pins),
                actor="cli", role="operator", reason=args.reason)
        elif action in ("enable", "disable"):
            rule = registry.review_rule(
                rule_key=args.key, version=args.version, action=action,
                actor="cli", role="operator", reason=args.reason)
        else:
            raise ValidationError(f"未知 rules 子命令: {action}")
    if args.json:
        _emit_json(_rule_brief(rule))
    else:
        print(f"{rule['rule_key']}@{rule['version']} -> {rule['status']}"
              f"（操作人 cli，已留痕）")
    return 0


def cmd_reviews(args: argparse.Namespace) -> int:
    action = args.reviews_command
    with _service(args) as service:
        reviews = service.source_reviews
        if action == "list":
            try:
                service.batches.require_batch(args.batch_id)
            except KeyError:
                print(f"批次不存在: {args.batch_id}", file=sys.stderr)
                return 1
            rows = reviews.reviews(args.batch_id, candidate_key=args.candidate)
            if args.json:
                _emit_json(rows)
            else:
                _print_table(
                    ["审查号", "类别", "批准类型", "候选", "来源哈希", "位置",
                     "方案版本", "actor", "时间"],
                    (
                        [
                            review["id"], review["code"],
                            review["approval_type"],
                            _clean_cell(review["candidate_key"], 24),
                            str(review["source_sha256"])[:16] + "…",
                            f"{review['region_sheet']}!{review['cell']}",
                            review["plan_version"], review["actor"],
                            review["created_at"],
                        ]
                        for review in rows
                    ),
                )
            return 0

        if action == "apply":
            try:
                batch = service.batches.require_batch(args.batch_id)
            except KeyError:
                print(f"批次不存在: {args.batch_id}", file=sys.stderr)
                return 1
            plan_id = batch.get("current_plan_id")
            if not plan_id:
                print(f"批次 {args.batch_id} 没有当前方案，不能登记审查",
                      file=sys.stderr)
                return 1
            try:
                outcome = reviews.apply_review(
                    args.batch_id,
                    base_plan_id=str(plan_id),
                    code=args.code,
                    candidate_key=args.candidate,
                    source_sha256=args.sha256,
                    sheet=args.sheet,
                    cell=args.cell,
                    actor="cli",
                    reason=args.reason,
                )
            except KeyError:
                print("批次或方案不存在（未做任何写入）", file=sys.stderr)
                return 1
            plan = outcome["plan"]
            review = outcome["review"]
            if args.json:
                _emit_json({"review": review,
                            "plan": {"id": plan["id"],
                                     "version": plan["version"]}})
            else:
                print(f"已登记审查 {review['id']}（{review['code']} "
                      f"{review['region_sheet']}!{review['cell']}），"
                      f"生成新方案 v{plan['version']}（{plan['id']}）")
            return 0
        raise ValidationError(f"未知 reviews 子命令: {action}")


def cmd_mapping(args: argparse.Namespace) -> int:
    if args.mapping_command != "stage":
        raise ValidationError(f"未知 mapping 子命令: {args.mapping_command}")
    with _service(args) as service:
        try:
            batch = service.batches.require_batch(args.batch_id)
        except KeyError:
            print(f"批次不存在: {args.batch_id}", file=sys.stderr)
            return 1
        plan_id = batch.get("current_plan_id")
        if not plan_id:
            print(f"批次 {args.batch_id} 没有当前方案，不能 staging",
                  file=sys.stderr)
            return 1
        try:
            staged = service.mapping_confirm.stage(
                args.batch_id,
                plan_id=str(plan_id),
                candidate_key=args.candidate,
                rule_key=args.rule_key,
                rule_version=args.rule_version,
                actor="cli",
                reason=args.reason,
            )
        except KeyError:
            print("批次/方案/候选/规则不存在（未做任何写入）",
                  file=sys.stderr)
            return 1
    if args.json:
        _emit_json({
            "proposal_id": staged["proposal_id"],
            "filename": staged["filename"],
            "mapping_digest": staged["block"]["mapping_digest"],
            "rule": staged["block"]["rule"],
            "profile": staged["block"]["profile"],
            "validation": staged["validation"],
            "block": staged["block"],
        })
    else:
        block = staged["block"]
        checks = staged["validation"]["checks"]
        failed = [c for c in checks if c.get("status") != "pass"]
        print(f"候选 {args.candidate}（{staged['filename']}）映射 staging 通过：")
        print(f"规则: {block['rule']['key']}@{block['rule']['version']}  "
              f"profile: {block['profile']['name']}@{block['profile']['version']}")
        print(f"提案: {staged['proposal_id']}（pending，待确认时采用/拒绝）")
        print(f"映射摘要: {block['mapping_digest']}")
        print(f"验证: {len(checks) - len(failed)}/{len(checks)} 项通过")
        print("冻结块未写入快照；确认建票时用 batch-confirm --staged "
              f"{args.candidate}=<proposal_id> 随快照发布（schema=2），服务端"
              " 在确认事务内复核全部绑定后原子采用。")
    return 0


def _kv_pairs(values: list[str], what: str) -> dict[str, str]:
    """解析 repeatable 的 key=value 参数（如 --exclude CAND=理由）。

    缺 '='、空键或空值即拒绝（排除理由/staged 绑定绝不允许空值混过）。
    """
    pairs: dict[str, str] = {}
    for raw in values or []:
        text = str(raw)
        if "=" not in text:
            raise ValidationError(
                f"{what} 必须是 键=值 形式（收到 {text!r}）")
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValidationError(f"{what} 的键与值都必须非空（收到 {text!r}）")
        if key in pairs:
            raise ValidationError(f"{what} 键重复：{key}")
        pairs[key] = value
    return pairs


def cmd_batch_confirm(args: argparse.Namespace) -> int:
    """确认批次方案并创建逐票任务（P2 公共确认入口）。

    选票/排除理由/staged 映射提案绑定全部经本命令进入服务端
    BatchService.confirm_and_create：stale plan/fingerprint 由服务端
    复核，冻结映射只接受服务端 staged 提案 ID（绝不接受自制块），
    排除理由必填可审计。重复/并发请求幂等返回既有任务。
    """
    excludes = _kv_pairs(list(args.exclude or []), "--exclude")
    staged = _kv_pairs(list(args.staged or []), "--staged")
    selected = sorted({str(key).strip()
                       for key in (args.select or []) if str(key).strip()})
    if not selected:
        print("至少需要一个 --select 候选", file=sys.stderr)
        return 1
    with _service(args) as service:
        try:
            result = service.batches.confirm_and_create(
                args.batch_id,
                plan_id=str(args.plan),
                fingerprint=str(args.fingerprint),
                selected=selected,
                exclusions=excludes,
                actor="cli",
                staged_proposals=staged or None,
            )
        except KeyError:
            print("批次/方案不存在（未做任何写入）", file=sys.stderr)
            return 1
    if args.json:
        _emit_json(result)
    else:
        batch = result["batch"]
        print(f"批次 {batch['id']} 已确认（幂等={result['idempotent']}），"
              f"任务 {len(result['tasks'])} 个（保持挂起，本阶段不执行）：")
        for item in result["tasks"]:
            print(f"- {item['task_id']} <- {item['candidate_key']}")
    return 0


def cmd_proposals(args: argparse.Namespace) -> int:
    with _service(args) as service:
        rows = service.proposal_store.list_proposals(
            batch_id=args.batch_id, status=args.status)
    if args.json:
        _emit_json(rows)
    else:
        _print_table(
            ["提案号", "批次", "候选", "状态", "创建人", "创建时间", "决定人"],
            (
                [
                    row["proposal_id"], row.get("batch_id") or "-",
                    _clean_cell(row.get("candidate_key") or "-", 24),
                    row["status"], row["created_by"], row["created_at"],
                    row.get("decided_by") or "-",
                ]
                for row in rows
            ),
        )
    return 0


def cmd_ai(args: argparse.Namespace) -> int:
    """阶段 P3：模型作业公共入口（只读查询 + 显式 submit/cancel/stage）。

    三层权限分离：模型提案 → 本票 stage/confirm → 通用规则启用是三个
    独立可信动作；本命令组只允许前两层入口，绝不自动启用注册表规则。
    ai.mode=off 时 submit 与执行均为零调用；shadow/assisted 变化全部
    经 settings 审计（config_versions）。
    """
    sub = args.ai_command
    with _service(args) as service:
        jobs = service.model_jobs
        if sub == "status":
            summary = jobs.usage_summary()
            by_status = summary.get("jobs", {})
            if args.json:
                _emit_json({
                    "ai_mode": service.settings.current().ai_mode,
                    "provider_configured": jobs.provider is not None,
                    "jobs": summary,
                })
            else:
                print(f"ai.mode: {service.settings.current().ai_mode} "
                      f"(off=零调用 / shadow=建议不落业务 / assisted=可本票采用)")
                print(f"provider: {'configured' if jobs.provider else 'not configured (离线 fake 测试可注入)'}")
                print("作业: " + " ".join(
                    f"{status}={by_status.get(status, 0)}"
                    for status in ("pending", "running", "succeeded",
                                   "failed", "cancelled"))
                    + f"  tokens={summary.get('tokens_total', 0)}")
            return 0
        if sub == "set-mode":
            try:
                settings = service.settings.update(
                    {"ai.mode": args.mode}, actor="cli",
                    reason=args.reason, production_ack=args.production_ack)
            except ValidationError as exc:
                print(f"设置无效（未做任何写入）: {exc}", file=sys.stderr)
                return 1
            if args.json:
                _emit_json({"ai_mode": settings.ai_mode})
            else:
                print(f"ai.mode 已更新为 {settings.ai_mode}（审计记录 actor=cli）")
            return 0
        if sub == "jobs":
            rows = jobs.list_jobs(status=args.status, batch_id=args.batch_id,
                                  role=args.role)
            if args.json:
                _emit_json(rows)
            else:
                _print_table(
                    ["作业号", "角色", "模式", "状态", "建议", "提案",
                     "重试", "创建时间"],
                    (
                        [
                            row["id"], row["role"], row["mode"],
                            row["status"],
                            row.get("suggestion_status") or "-",
                            _clean_cell(row.get("proposal_id") or "-", 18),
                            f"{row.get('attempts', 0)}/{row.get('max_attempts', 0)}",
                            row["created_at"],
                        ]
                        for row in rows
                    ),
                )
            return 0
        if sub == "job":
            job = jobs.maybe_get(args.job_id)
            if job is None:
                print(f"作业不存在: {args.job_id}", file=sys.stderr)
                return 1
            events = jobs.events(args.job_id)
            # §6：CLI 出口与入库同标准——存储输入/结果/事件明细统一过
            # 服务端脱敏（stored 已扫，这里是出口第二道，防历史数据）。
            from cater.core.model.output import redact_tree
            job, _jr = redact_tree(job)
            events, _er = redact_tree(events)
            if args.json:
                _emit_json({"job": job, "events": events})
            else:
                print(f"作业: {job['id']}  role={job['role']}  "
                      f"mode={job['mode']}  status={job['status']}")
                print(f"建议状态: {job.get('suggestion_status') or '-'}  "
                      f"尝试: {job.get('attempts', 0)}/{job.get('max_attempts', 0)}  "
                      f"提案: {job.get('proposal_id') or '-'}")
                if job.get("reject_reasons_json"):
                    print(f"拒绝理由: {job['reject_reasons_json']}")
                for event in events:
                    print(f"- [{event['created_at']}] {event['action']} "
                          f"by {event['actor']} {event.get('detail') or ''}")
            return 0
        if sub == "run-once":
            # provider 缺省为离线 FakeModelProvider（零网络）；真实
            # provider 适配属 Gate A 待决项。
            report = jobs.pump(owner="cli", limit=args.limit)
            if args.json:
                _emit_json(report)
            else:
                print(f"泵送完成: mode={report.get('mode')} "
                      f"processed={len(report.get('processed', []))} "
                      f"provider_calls={report.get('provider_calls', 0)}")
                for job_id in report.get("processed", []):
                    job = jobs.maybe_get(job_id)
                    state = (job or {}).get("status", "?")
                    suggestion = (job or {}).get("suggestion_status")
                    print(f"- {job_id}: {state}"
                          + (f"（建议 {suggestion}）" if suggestion else ""))
            return 0
        if sub == "cancel":
            try:
                result = jobs.cancel(args.job_id, actor="cli",
                                     reason=args.reason)
            except ModelJobError as exc:
                print(f"取消失败（未做任何写入）: {exc}", file=sys.stderr)
                return 1
            if args.json:
                _emit_json(result)
            else:
                print(f"作业 {args.job_id} 已取消（reason={args.reason}）")
            return 0
        if sub == "suggest-mapping":
            batch = service.batches.get_batch(args.batch_id)
            if batch is None or not batch.get("current_plan_id"):
                print("批次不存在或无当前方案（未做任何写入）",
                      file=sys.stderr)
                return 1
            if args.route:
                try:
                    route = jobs.route_candidate(
                        batch_id=args.batch_id,
                        candidate_key=args.candidate, actor="cli")
                except (KeyError, ModelJobError) as exc:
                    print(f"路由失败（未做任何写入）: {exc}", file=sys.stderr)
                    return 1
                if args.json:
                    _emit_json(route)
                else:
                    print(f"路由结果: {route['action']}"
                          + (f"（规则 {route['rule']}，零模型调用）"
                             if route.get("rule") else "")
                          + (f"（作业 {route['job_id']}）"
                             if route.get("job_id") else "")
                          + (f"  说明: {route['reason']}"
                             if route.get("reason") else ""))
                return 0
            try:
                # 应用绑定提交：bundle/票域由服务端从当前 plan/候选推导，
                # CLI 不携带证据或授权参数（P3 初审§4 入口权威）。
                job = jobs.submit_document_understanding(
                    batch_id=args.batch_id,
                    plan_id=str(batch["current_plan_id"]),
                    candidate_key=args.candidate, actor="cli")
            except (KeyError, ModelJobError) as exc:
                print(f"候选证据不可用（未做任何写入）: {exc}",
                      file=sys.stderr)
                return 1
            if args.json:
                _emit_json(job)
            else:
                scope = job.get("evidence_index") or {}
                print(f"已提交文档理解作业 {job['id']}（模式 {job['mode']}，"
                      f"授权 region {len(scope.get('region_ids') or [])} 个），"
                      "结果仅供人工参考；采用必须经 stage-proposal "
                      "本票确认。")
            return 0
        if sub == "explain-issues":
            task = service.tasks.require(args.task_id)
            issues = task.get("open_issues") or []
            if not issues:
                print(f"任务 {args.task_id} 无待解释问题", file=sys.stderr)
                return 1
            job = jobs.submit_issue_explanation(
                task_id=args.task_id, issues=issues, actor="cli")
            if args.json:
                _emit_json(job)
            else:
                print(f"已提交问题解释作业 {job['id']}（advisory，绝不自动"
                      "改票/改快照）。")
            return 0
        if sub == "stage-proposal":
            try:
                staged = service.mapping_confirm.stage_proposal(
                    args.proposal_id, batch_id=args.batch_id,
                    plan_id=args.plan, candidate_key=args.candidate,
                    actor="cli", reason=args.reason)
            except KeyError:
                print("批次/方案/候选不存在（未做任何写入）",
                      file=sys.stderr)
                return 1
            except (MappingConfirmationError, ModelJobError) as exc:
                print(f"stage 拒绝（未做任何写入）: {exc}", file=sys.stderr)
                return 1
            if args.json:
                _emit_json(staged)
            else:
                block = staged["block"]
                print(f"提案 {args.proposal_id} 已本票 staging：")
                print(f"origin: {block['origin']['kind']}  "
                      f"profile: {block['profile']['name']}@"
                      f"{block['profile']['version']}")
                print(f"映射摘要: {block['mapping_digest']}")
                print("冻结块未写入快照；确认建票时用 batch-confirm "
                      f"--staged {args.candidate}={args.proposal_id} 随快照"
                      "发布（schema=3），服务端在确认事务内复核 scope/"
                      "版本/作业/pending/当前 plan 后原子采用。")
            return 0
    raise ValidationError(f"未知 ai 子命令: {sub}")


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def _add_globals(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument(
        "--config",
        default=default,
        help="Path to config.toml (default: config/config.toml or CATER_CONFIG)",
    )
    parser.add_argument(
        "--runtime",
        default=default,
        help="Runtime directory (default: runtime or CATER_RUNTIME_DIR)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json",
        default=argparse.SUPPRESS if suppress else False,
        help="Emit JSON instead of tables",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cater-app",
        description="CATER local mail-driven export document application",
    )
    _add_globals(parser)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def command(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        child = subparsers.add_parser(name, help=help_text)
        _add_globals(child, suppress=True)
        child.set_defaults(handler=handler)
        return child

    command("version", cmd_version, "Print the application version")
    command("init", cmd_init, "Create runtime directories, database and reference seed")
    command("health", cmd_health, "Show database, task and credential-presence health")

    p = command("tasks", cmd_tasks, "List tasks")
    p.add_argument("--status", choices=sorted(state.ALL_STATUSES))
    p.add_argument("--kind", choices=["parts", "machine", "auto"])
    p.add_argument("--search")
    p.add_argument("--limit", type=int, default=100)

    p = command("task", cmd_task, "Show task detail by task id")
    p.add_argument("task_id")
    p.add_argument("--version", type=int)

    p = command("outbox", cmd_outbox, "List outbox messages")
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=100)

    p = command("logs", cmd_logs, "Search redacted JSONL logs")
    p.add_argument("--task-id", dest="task_id")
    p.add_argument("--mail-id", dest="mail_id")
    p.add_argument("--level")
    p.add_argument("--event")
    p.add_argument("--query")
    p.add_argument("--limit", type=int, default=200)

    p = command("poll", cmd_poll, "Scan the mailbox and dispatch due outbox rows")
    p.add_argument("--once", action="store_true", help="Run one cycle (default)")
    p.add_argument("--loop", action="store_true", help="Run continuously")
    p.add_argument("--history", action="store_true", help="Process existing history on the first cycle")
    p.add_argument("--interval", type=int)
    p.add_argument("--max-cycles", type=int)

    p = command("serve", cmd_serve, "Run the local admin web UI")
    p.add_argument("--no-poll", action="store_true", help="Do not start the mailbox poller")
    p.add_argument("--host")
    p.add_argument("--port", type=int)

    p = command("process", cmd_process, "Process an .eml file or create an offline task")
    p.add_argument("--eml", action="append", default=[], help="Read an .eml file (repeatable)")
    p.add_argument("--sender", help="Offline task sender (must be allowlisted)")
    p.add_argument("--sender-name")
    p.add_argument("--kind", default="auto", choices=["auto", "parts", "machine"])
    p.add_argument("--destination")
    p.add_argument("--subject")
    p.add_argument("--body", default="")
    p.add_argument("--source", action="append", default=[], help="xlsx/msg/eml input (repeatable)")

    p = command("preview-tickets", cmd_preview_tickets,
                "Preview multi-ticket split from a local .eml (offline, no DB)")
    p.add_argument("--eml", required=True, help="Local .eml file to inspect")
    p.add_argument("--source", action="append", default=[],
                   help="Extra workbook path to include (repeatable)")
    p.add_argument("--output", help="Also write the preview JSON to this file")
    p.add_argument("--overwrite", action="store_true",
                   help="Allow replacing an existing --output file")

    p = command("import-batch", cmd_import_batch,
                "Import a local .eml as a persisted multi-ticket batch (offline)")
    p.add_argument("--eml", required=True, help="Local .eml file to import")

    p = command("batches", cmd_batches, "List multi-ticket batches")
    p.add_argument("--limit", type=int, default=100)

    p = command("batch", cmd_batch, "Show multi-ticket batch detail")
    p.add_argument("batch_id")
    p.add_argument("--plan", help="Show a specific plan version id")

    p = command("batch-destinations", cmd_batch_destinations,
                "Show per-ticket destination confirmations (offline, read-only)")
    p.add_argument("batch_id")

    p = command("confirm-batch-destinations", cmd_confirm_batch_destinations,
                "Explicitly confirm selected tickets' destination (offline)")
    p.add_argument("batch_id")
    p.add_argument("--task-id", dest="task_id", action="append", required=True,
                   help="Ticket task id to confirm (repeatable; duplicates rejected)")
    p.add_argument("--country", required=True,
                   help="Enabled country code or resolvable alias (e.g. FRA)")
    p.add_argument("--reason", required=True,
                   help="Auditable business reason (required, max 500 chars)")

    p = command("batch-confirm", cmd_batch_confirm,
                "Confirm a batch plan and create per-ticket tasks (explicit, audited)")
    p.add_argument("batch_id")
    p.add_argument("--plan", required=True, help="Current plan version id")
    p.add_argument("--fingerprint", required=True,
                   help="Plan source fingerprint (stale plans rejected server-side)")
    p.add_argument("--select", action="append", required=True,
                   help="Candidate key to include (repeatable)")
    p.add_argument("--exclude", action="append", metavar="CAND=REASON",
                   help="Exclude candidate with an auditable reason (repeatable)")
    p.add_argument("--staged", action="append", metavar="CAND=PROPOSAL_ID",
                   help="Adopt server-staged mapping proposal for the candidate "
                        "(repeatable; server re-verifies all bindings in-transaction)")

    p = command("run-batch-offline", cmd_run_batch_offline,
                "Run one confirmed batch task offline (explicit, isolated output)")
    p.add_argument("task_id")
    p.add_argument("--output-dir", required=True,
                   help="New empty directory for the isolated outputs (never overwritten)")
    p.add_argument(
        "--register-trace", action="store_true",
        help="Opt-in: publish the validated offline run as a read-only, "
             "explicitly UNRELEASED trace run (separate catalog; task status, "
             "hold, outbox, mail and production outputs unchanged)")

    p = command("retry", cmd_retry, "Retry a RETRY_PENDING or FAILED task")
    p.add_argument("task_id")

    p = command("reprocess", cmd_reprocess, "Create a new task version and reprocess")
    p.add_argument("task_id")
    p.add_argument("--regenerate-only", action="store_true")

    p = command("confirm-reprocess", cmd_confirm_reprocess, "Confirm a required reprocess")
    p.add_argument("task_id")

    p = command("confirm-layout", cmd_confirm_layout,
                "Confirm the layout used by a task version as the baseline")
    p.add_argument("task_id")
    p.add_argument("--version", type=int, default=None)

    p = command("deliver", cmd_deliver, "Create and dispatch delivery for a READY_TO_SEND task")
    p.add_argument("task_id")

    p = command("outbox-action", cmd_outbox_action, "Release/recheck/confirm/retry an outbox row")
    p.add_argument("outbox_id")
    p.add_argument(
        "action",
        choices=["release", "recheck", "confirm-sent", "confirm-not-sent", "retry"],
    )

    p = command("settings", cmd_settings, "Show or update audited runtime settings")
    p.add_argument("--mode", choices=["test", "production"])
    p.add_argument("--test-email", action="append")
    p.add_argument("--production-email", action="append")
    p.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--enable", action=argparse.BooleanOptionalAction, default=None, dest="enabled")
    p.add_argument("--poll-interval", type=int, dest="poll_interval")
    p.add_argument("--production-ack", action="store_true")
    p.add_argument("--reason")

    p = command("add-country-alias", cmd_add_country_alias, "Add an explicit country alias")
    p.add_argument("alias")
    p.add_argument("alpha3")
    p.add_argument("--reason")

    p = command("import-machines", cmd_import_machines, "Import Sheet1 machine references via core")
    p.add_argument("path", nargs="?", help="xlsx path (for direct import or --preview)")
    p.add_argument("--preview", action="store_true", help="Preview the import without writing")
    p.add_argument("--confirm", metavar="TOKEN", help="Confirm a previewed import by token")

    p = command("task-lifecycle", cmd_task_lifecycle, "Archive/delete/restore a task")
    lifecycle_sub = p.add_subparsers(dest="lifecycle_command", required=True)
    for action_name in ["archive", "unarchive", "delete", "restore"]:
        sub = lifecycle_sub.add_parser(action_name)
        _add_globals(sub, suppress=True)
        sub.add_argument("task_id")
        sub.add_argument("--reason")
        sub.set_defaults(handler=cmd_task_lifecycle)

    p = command("purge-files", cmd_purge_files, "Permanently purge files of a trashed terminal task")
    p.add_argument("task_id")
    p.add_argument("--yes", action="store_true")

    p = command("clear-test", cmd_clear_test, "Clear test task data (test identity required)")
    p.add_argument("--yes", action="store_true")

    p = command("backup", cmd_backup, "Create and verify a consistent SQLite backup")
    p.add_argument("--reason", default="manual")

    p = command("verify-backup", cmd_verify_backup, "Verify a backup file")
    p.add_argument("path")

    p = command("restore", cmd_restore, "Restore a verified backup (requires --yes)")
    p.add_argument("path")
    p.add_argument("--yes", action="store_true")

    p = command("cleanup", cmd_cleanup, "Apply retention to logs and terminal task files")
    p.add_argument("--logs", action="store_true")
    p.add_argument("--tasks", action="store_true")

    command("diagnostics", cmd_diagnostics, "Export a redacted diagnostics zip")

    p = command("credentials", cmd_credentials, "Show or store mail credentials")
    credential_sub = p.add_subparsers(dest="credential_command", required=True)
    status = credential_sub.add_parser("status", help="Show credential presence (booleans)")
    _add_globals(status, suppress=True)
    status.add_argument("--account")
    status.set_defaults(handler=cmd_credentials)
    store = credential_sub.add_parser("set", help="Store a credential in Windows Credential Manager")
    _add_globals(store, suppress=True)
    store.add_argument("--service", choices=["imap", "smtp"], required=True)
    store.add_argument("--username")
    store.set_defaults(handler=cmd_credentials)

    # 阶段 P2：映射规则注册表（版本化不可变模板 + 显式审核）。
    p = command("rules", cmd_rules,
                "Mapping rule registry (versioned, immutable, audited)")
    rules_sub = p.add_subparsers(dest="rules_command", required=True)

    sub = rules_sub.add_parser("list", help="List rules (optionally filtered)")
    _add_globals(sub, suppress=True)
    sub.add_argument("--key", help="Only this rule key")
    sub.add_argument("--status", choices=["draft", "enabled", "disabled"])
    sub.set_defaults(handler=cmd_rules)

    sub = rules_sub.add_parser("show", help="Show one rule version with reviews")
    _add_globals(sub, suppress=True)
    sub.add_argument("key")
    sub.add_argument("--version", type=int, default=None,
                     help="Defaults to the latest version")
    sub.set_defaults(handler=cmd_rules)

    sub = rules_sub.add_parser("create", help="Create a new rule as draft (v1)")
    _add_globals(sub, suppress=True)
    sub.add_argument("--key", required=True,
                     help="Rule key (lowercase snake_case)")
    sub.add_argument("--name", required=True)
    sub.add_argument("--template", required=True,
                     help="Path to the rule template JSON (no per-ticket refs)")
    sub.add_argument("--applies", help="applies_to JSON, e.g. "
                    "'{\"kind\": \"parts\", \"profile\": \"parts_invoice_v1\"}'")
    sub.add_argument("--rejects", help="rejects JSON array")
    sub.add_argument("--pins", help="profile 名称列表（逗号分隔），服务端按"
                    "当前代码定义冻结版本与语义摘要，如 "
                    "'parts_invoice_v1'")
    sub.add_argument("--description", default="")
    sub.add_argument("--reason", default="")
    sub.set_defaults(handler=cmd_rules)

    sub = rules_sub.add_parser("supersede",
                               help="Create a new version replacing an old one")
    _add_globals(sub, suppress=True)
    sub.add_argument("--key", required=True)
    sub.add_argument("--version", type=int, required=True,
                     help="Base version to supersede")
    sub.add_argument("--template", required=True)
    sub.add_argument("--applies")
    sub.add_argument("--rejects")
    sub.add_argument("--pins")
    sub.add_argument("--reason", required=True)
    sub.set_defaults(handler=cmd_rules)

    for action_name in ("enable", "disable"):
        sub = rules_sub.add_parser(
            action_name, help=f"Explicitly {action_name} a draft rule")
        _add_globals(sub, suppress=True)
        sub.add_argument("--key", required=True)
        sub.add_argument("--version", type=int, required=True)
        sub.add_argument("--reason", required=True)
        sub.set_defaults(handler=cmd_rules)

    # 阶段 P2：本票窄范围审查（仅 STALE_BL_INVOICE / TEMPLATE_RESIDUE_ROWS，
    # 金额/身份冲突绝不可审查放行）。
    p = command("reviews", cmd_reviews,
                "Per-ticket narrow source reviews (residue whitelist only)")
    reviews_sub = p.add_subparsers(dest="reviews_command", required=True)

    sub = reviews_sub.add_parser("list", help="List reviews of a batch")
    _add_globals(sub, suppress=True)
    sub.add_argument("batch_id")
    sub.add_argument("--candidate")
    sub.set_defaults(handler=cmd_reviews)

    sub = reviews_sub.add_parser("apply",
                                 help="Review one exact issue occurrence "
                                      "(generates a new plan version)")
    _add_globals(sub, suppress=True)
    sub.add_argument("batch_id")
    sub.add_argument("--code", required=True,
                     choices=["STALE_BL_INVOICE", "TEMPLATE_RESIDUE_ROWS"])
    sub.add_argument("--candidate", required=True)
    sub.add_argument("--sha256", required=True,
                     help="Source asset sha256 the issue belongs to")
    sub.add_argument("--sheet", required=True)
    sub.add_argument("--cell", required=True)
    sub.add_argument("--reason", required=True)
    sub.set_defaults(handler=cmd_reviews)

    # 阶段 P2：冻结映射 staging（走 AppService 公共服务；确认建票用
    # batch-confirm --staged 绑定服务端 staged 提案 ID）。
    p = command("mapping", cmd_mapping,
                "Frozen mapping confirmation staging")
    mapping_sub = p.add_subparsers(dest="mapping_command", required=True)

    sub = mapping_sub.add_parser("stage", help="Stage a rule against a candidate")
    _add_globals(sub, suppress=True)
    sub.add_argument("batch_id")
    sub.add_argument("--candidate", required=True)
    sub.add_argument("--rule-key", dest="rule_key", required=True)
    sub.add_argument("--rule-version", dest="rule_version", type=int,
                     required=True)
    sub.add_argument("--reason", required=True)
    sub.set_defaults(handler=cmd_mapping)

    p = command("proposals", cmd_proposals,
                "List recorded mapping proposals (advice, never approval)")
    p.add_argument("--batch", dest="batch_id")
    p.add_argument("--status", choices=["pending", "adopted", "rejected"])

    # 阶段 P3：模型作业公共入口（只读 + 显式 submit/cancel/stage；
    # 真实 provider 适配待 Gate A，本阶段全部离线 fake 可注入）。
    p = command("ai", cmd_ai, "Model job queries and explicit submissions")
    ai_sub = p.add_subparsers(dest="ai_command", required=True)

    sub = ai_sub.add_parser("status", help="Show ai.mode, provider presence, job counts")
    _add_globals(sub, suppress=True)

    sub = ai_sub.add_parser("set-mode", help="Set ai.mode (off/shadow/assisted, audited)")
    _add_globals(sub, suppress=True)
    sub.add_argument("mode", choices=["off", "shadow", "assisted"])
    sub.add_argument("--reason", required=True)
    sub.add_argument("--production-ack", action="store_true",
                     help="Acknowledge production-affecting settings change")

    sub = ai_sub.add_parser("jobs", help="List model jobs (read-only)")
    _add_globals(sub, suppress=True)
    sub.add_argument("--status", choices=["pending", "running", "succeeded",
                                          "failed", "cancelled"])
    sub.add_argument("--batch", dest="batch_id")
    sub.add_argument("--role", choices=["document_understanding",
                                        "issue_explanation",
                                        "semantic_review"])

    sub = ai_sub.add_parser("job", help="Show one model job with its event log")
    _add_globals(sub, suppress=True)
    sub.add_argument("job_id")

    sub = ai_sub.add_parser("run-once", help="Pump the model job queue once (offline fake/test only)")
    _add_globals(sub, suppress=True)
    sub.add_argument("--limit", type=int, default=None)

    sub = ai_sub.add_parser("cancel", help="Cancel a pending/running model job")
    _add_globals(sub, suppress=True)
    sub.add_argument("job_id")
    sub.add_argument("--reason", required=True)

    sub = ai_sub.add_parser("suggest-mapping",
                            help="Submit a document-understanding job for a candidate")
    _add_globals(sub, suppress=True)
    sub.add_argument("batch_id")
    sub.add_argument("--candidate", required=True)
    sub.add_argument("--route", action="store_true",
                     help="Rules-first routing check without submitting")

    sub = ai_sub.add_parser("explain-issues",
                            help="Submit an advisory issue-explanation job for a task")
    _add_globals(sub, suppress=True)
    sub.add_argument("task_id")

    sub = ai_sub.add_parser("stage-proposal",
                            help="Per-ticket staging of a server-recorded model proposal")
    _add_globals(sub, suppress=True)
    sub.add_argument("proposal_id")
    sub.add_argument("batch_id")
    sub.add_argument("--plan", required=True)
    sub.add_argument("--candidate", required=True)
    sub.add_argument("--reason", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args) or 0)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except CoreUnavailable as exc:
        print(f"core unavailable: {exc}", file=sys.stderr)
        return 3
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except CaterError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"file not found: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"invalid value: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
