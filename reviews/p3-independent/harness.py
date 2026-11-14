"""P3 独立审核共享脚手架（reviews/p3-independent，只读审核资产）。

环境纪律（协调者审核任务约束）：
- 启动时清除全部 CATER_* 环境变量，并把 CATER_ENV_FILE 显式指向
  一个**不存在**的合成 env 路径（杜绝隐式读取主树 .env/keychain）；
- 每个 case 在独立临时目录内运行（cwd 隔离），config/runtime 全部合成；
- AppService 只配 FakeModelProvider（离线、零网络）+ Simulator 网关 +
  假转换引擎；不触碰任何真实模型/邮箱/网络；
- tests/ 下的合成 builder 仅作脚手架导入（与既有测试同一批合成数据），
  全部预期由本审核独立推导。

每个 case 脚本输出一行 JSON verdict（前缀 ``VERDICT``），由 run_all.sh
汇总成可重放证据。
"""
from __future__ import annotations

import inspect
import io
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
TESTS_APP = REPO_ROOT / "tests" / "app"

# 被测 checkout 选择（工具契约，run_audit.py 传入）：
# 设置 P3_AUDIT_CHECKOUT=<checkout 根> 后，cater 源码与 tests 合成
# builder 均从该 checkout 导入，head() 也记录该 checkout 的真实 HEAD——
# 默认（未设置）= 本审核资产树，行为与首轮一致。
CHECKOUT = Path(os.environ.get("P3_AUDIT_CHECKOUT") or REPO_ROOT).resolve()
CHECKOUT_SRC = CHECKOUT / "src"
CHECKOUT_TESTS_APP = CHECKOUT / "tests" / "app"

for _p in (str(CHECKOUT_SRC), str(CHECKOUT_TESTS_APP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HEAD: str | None = None


def head() -> str:
    """实际被执行代码的 commit（默认审核树；选中 checkout 时为其 HEAD）。"""
    global _HEAD
    if _HEAD is None:
        import subprocess
        _HEAD = subprocess.run(
            ["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
    return _HEAD


class CaseDir:
    """独立 case 工作目录：cwd 隔离 + env 清理 + 合成 runtime 根。"""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="p3-audit-")
        self.path = Path(self._tmp.name)
        self._old_env = dict(os.environ)
        self._old_cwd = Path.cwd()

    def __enter__(self) -> "CaseDir":
        for key in [k for k in os.environ if k.startswith("CATER_")]:
            del os.environ[key]
        # 显式指向不存在的合成 env：任何隐式 env 加载都必须落空。
        os.environ["CATER_ENV_FILE"] = str(self.path / "missing-audit.env")
        os.chdir(self.path)
        return self

    def __exit__(self, *exc) -> None:
        os.chdir(self._old_cwd)
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()


def make_service(model_provider=None, **kwargs):
    """合成 AppService：Simulator 网关 + FakeEngine + 临时 runtime。"""
    from cater.app.application import AppService
    from cater.app.mail.simulator import SimulatorMailGateway
    from helpers import FakeEngine, make_config as _make_config

    config = _make_config(Path.cwd())
    kwargs.setdefault("engine", FakeEngine())
    kwargs.setdefault("gateway", SimulatorMailGateway())
    if model_provider is not None:
        kwargs["model_provider"] = model_provider
    return AppService(config, **kwargs)


def set_mode(service, mode: str) -> None:
    service.settings.update({"ai.mode": mode}, actor="auditor",
                            reason=f"审核用模式切换 {mode}")


def import_kit(service):
    """导入单票 kit 批次（合成脚手架），返回 (batch_id, plan, key)。"""
    from test_mapping_freeze import kit_mail

    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="auditor")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    return batch_id, plan, key


def proposal_from_packet(request, *, extra=None):
    """从 provider 请求 packet 推导严格 schema 提案（只用 packet 内真引用）。

    与 tests 的构造器同思路但独立实现：表头单元格按文本在 packet 内定位，
    任何引用都来自给定闭包；extra 允许审核 case 注入越界引用（对抗用）。
    """
    packet = request.input
    source_ids = [s["source_id"] for s in packet.get("sources", [])]

    def sheet_header(text: str):
        for region in packet.get("regions", []):
            if region.get("kind") != "sheet":
                continue
            for cell in region.get("cells", []):
                if str(cell.get("raw_value") or "").strip() == text:
                    ref = str((cell.get("locator") or {}).get("cell") or "")
                    row = int("".join(ch for ch in ref if ch.isdigit()))
                    return region["region_id"], row
        raise AssertionError(f"packet 内缺表头 {text!r}")

    mappings = []
    for field, text in (("part_code", "Part Code"),
                        ("qty", "Qty"),
                        ("unit_price", "Unit Price")):
        region_id, header_row = sheet_header(text)
        mappings.append({
            "field": field, "role": "detail",
            "op": {"op": "column", "region": region_id,
                   "column": {"kind": "header", "text": text,
                              "header_row": header_row},
                   "rows": {"kind": "after_header",
                            "header_row": header_row,
                            "stop_at": "total"}}})
    proposal = {
        "schema_version": 1,
        "proposal_id": "prop_audit_model",
        "bundle_id": request.constraints["bundle_id"],
        "bundle_digest": request.constraints["bundle_digest"],
        "candidate_scope": {"kind": "parts", "source_ids": source_ids},
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": mappings,
    }
    if extra:
        for key, value in extra.items():
            if key in proposal and isinstance(proposal[key], list) \
                    and isinstance(value, list):
                proposal[key] = proposal[key] + value
            else:
                proposal[key] = value
    return proposal


def kit_mail_with_long_cell(long_text: str):
    """kit 工作簿 + 一个超长单元格（>200 字符，触发 minimizer 裁剪）。

    直接复用合成 kit builder 生成工作簿字节，再用 openpyxl 在明细行
    的描述列注入长值；业务结构（身份/金额/表头）不变。
    """
    import openpyxl
    from helpers import make_mail
    from test_mapping_freeze import kit_workbook_bytes

    wb = openpyxl.load_workbook(io.BytesIO(kit_workbook_bytes()))
    ws = wb["Invoice"]
    ws.cell(12, 5, long_text)  # 明细行描述列（非映射表头）
    buffer = io.BytesIO()
    wb.save(buffer)
    return make_mail(
        sender="tester@example.com",
        subject="配件发票",
        text="见附件配件发票与箱单。",
        html="<html><body><p>一套配件票，请见附件。</p></body></html>",
        attachments=(("kit.xlsx", buffer.getvalue()),),
    )


def out_of_scope_workbook_bytes(sentinel: str) -> bytes:
    """另一票工作簿（越权数据载体）：结构合法、含哨兵字符串。"""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws.cell(1, 1, "INVOICE NO.: SYN-OTHER-999")
    ws.cell(3, 1, "MODEL")
    ws.cell(3, 4, "Part Code")
    ws.cell(3, 5, "Qty")
    ws.cell(3, 6, "Unit Price")
    ws.cell(4, 1, "OTHERMODEL")
    ws.cell(4, 4, "SYN-OTHER-PART")
    ws.cell(4, 5, 7)
    ws.cell(4, 6, 3.5)
    ws.cell(4, 8, sentinel)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


FORBIDDEN_SCOPE_PARAMS = ("bundle", "allowed_source_ids",
                        "allowed_region_ids", "plan_fingerprint",
                        "plan_version")


def import_two_sheet_kit(service, sentinel_a: str, sentinel_b: str):
    """合成双 sheet kit 票：Invoice 授权票 + TicketB 越票哨兵。

    真实 ``import_eml_bytes`` 入口；TicketB 真实进入 bundle，但服务端
    plan/candidate 的授权对由后续 persisted-plan seed 控制。返回
    ``(batch_id, plan, candidate_key)``。
    """
    import openpyxl
    from helpers import make_mail
    from test_mapping_freeze import kit_workbook_bytes

    wb = openpyxl.load_workbook(io.BytesIO(kit_workbook_bytes()))
    wb["Invoice"].cell(12, 20, sentinel_a)
    ws_b = wb.create_sheet("TicketB")
    ws_b.cell(1, 1, sentinel_b)
    buffer = io.BytesIO()
    wb.save(buffer)
    mail = make_mail(
        sender="tester@example.com", subject="双sheet配件票",
        text="见附件配件发票与箱单。",
        attachments=(("two.xlsx", buffer.getvalue()),))
    result = service.batches.import_eml_bytes(
        mail, filename="two.eml", actor="auditor")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    return batch_id, plan, key


def _refs_summary(candidate: dict) -> list[dict]:
    return [{
        "sha256": str(ref.get("sha256") or ""),
        "sheets": sorted({str(r.get("sheet") or "") for r in
                          (ref.get("regions") or []) if r.get("sheet")}),
    } for ref in candidate.get("source_refs") or []]


def seed_persisted_plan_regions(service, plan: dict, candidate_key: str, *,
                                keep_sheets=None, empty: bool = False) -> dict:
    """测试 fixture：把**已持久化** ``batch_plan_versions.preview_json``
    的候选 (sha,sheet) 授权对收窄或清空，作为服务端权威 plan seed。

    不修改 src/tests，不 mock ``authorized_ticket_scope``：后续 public
    ID 入口仍从该持久 plan 走生产推导代码。返回 seed 描述（含 before/
    after source_refs），供 verdict/报告复核来源范围。
    """
    plan_id = str(plan["id"])
    row = service.batches.require_plan(plan_id)
    preview = json.loads(str(row["preview_json"]))
    candidate = next(
        (c for c in preview.get("candidates", [])
         if str(c.get("candidate_id")) == str(candidate_key)), None)
    if candidate is None:
        raise AssertionError(f"plan {plan_id} 缺候选 {candidate_key}")
    before = _refs_summary(candidate)
    keep = set(keep_sheets or ())
    for ref in candidate.get("source_refs") or []:
        if empty:
            ref["regions"] = []
        elif keep:
            ref["regions"] = [r for r in (ref.get("regions") or [])
                              if str(r.get("sheet") or "") in keep]
    with service.db.transaction() as conn:
        conn.execute(
            "UPDATE batch_plan_versions SET preview_json = ? WHERE id = ?",
            (json.dumps(preview, ensure_ascii=False, sort_keys=True), plan_id))
    return {
        "kind": "persisted_plan_empty" if empty
        else "persisted_plan_narrowed",
        "authority_source": "batch_plan_versions.preview_json (synthetic "
                            "test fixture server-plan seed; production "
                            "authorized_ticket_scope unchanged)",
        "plan_id": plan_id, "candidate_key": str(candidate_key),
        "keep_sheets": sorted(keep) if keep else [],
        "refs_before": before, "refs_after": _refs_summary(candidate),
    }


def out_of_scope_ref(bundle, scope: dict, sheet: str) -> dict:
    """从真实 bundle 取票域外指定 sheet 的 region/evidence 引用。"""
    in_scope = set(scope.get("region_ids") or [])
    for region in bundle.regions:
        if region.region_id in in_scope:
            continue
        if str((region.locator or {}).get("sheet") or "") == sheet:
            return {
                "region_id": region.region_id,
                "source_id": region.source_id,
                "evidence_id": (region.cells[0].evidence_id
                                if region.cells else None),
                "sheet": sheet,
            }
    return {}


def public_signature_info(method, forbidden=FORBIDDEN_SCOPE_PARAMS) -> dict:
    """核对公共方法实际签名：禁用参数/任意 **kwargs 都不能接纳旧注入面。"""
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError) as exc:
        return {"checkable": False, "params": [], "var_kwargs": False,
                "forbidden_present": [], "ok": False,
                "error": f"{type(exc).__name__}: {exc}"[:300]}
    params = list(sig.parameters)
    var_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD
                     for p in sig.parameters.values())
    forbidden_present = [name for name in params if name in set(forbidden)]
    return {"checkable": True, "params": params, "var_kwargs": var_kwargs,
            "forbidden_present": forbidden_present,
            "ok": not var_kwargs and not forbidden_present, "error": None}


def verdict(case_id: str, **fields) -> dict:
    result = {"case": case_id, "audit_head": head(),
              "script": Path(__file__).name}
    result.update(fields)
    print("VERDICT " + json.dumps(result, ensure_ascii=False, default=str))
    return result


def error_fields(prefix: str, exc: BaseException) -> dict:
    """记录目标 checkout 的真实异常类/模块（判定器据此核对继承体系）。"""
    return {
        f"{prefix}_error": f"{type(exc).__name__}: {exc}"[:300],
        f"{prefix}_error_type": type(exc).__name__,
        f"{prefix}_error_module": type(exc).__module__,
    }


def no_error_fields(prefix: str) -> dict:
    return {f"{prefix}_error": None, f"{prefix}_error_type": None,
            f"{prefix}_error_module": None}


def extract_bundle(path: Path, filename: str):
    from cater.core.evidence import extract_workbook
    return extract_workbook(str(path), filename=filename)
