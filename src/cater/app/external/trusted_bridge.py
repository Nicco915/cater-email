"""TrustedProductionBridge：外部任务 → 服务端重读/验证 → a13 用户答复绑定 →
本票确认事务（快照回退保护）→ 可信快照 → 执行边界追溯。

信任边界（对应任务书 §三.1 与 PLAN §A5）：
  - 外部（a13 状态层）任务/修订/答复/资产清单仅作为**不可信候选输入**；
  - 入口首步检查 ``config.external_integration_enabled``（关闭即
    fail-closed），并立即调用 ``config.validate()`` **权限红线热路径校验**
    （拦截直接赋值篡改 5 项红线为 True 的配置，O2）；
  - **不可信外部证据严格拦截（全归一化扫描，F2）**：递归检查外部请求载荷
    所有 dict 键（``NFKC → strip → lower`` 归一化后匹配，拦截任意大小写 /
    全角 / 前后空白变体）——``provenance``/``approval``/``approved``/
    ``ready``/``release_authorization``/``trusted_hash``/``actor_override``/
    ``ignore_blocking``/``final_output``/``value_override``/
    ``historical_simulation`` 出现即拒绝；外部请求体中出现 ``simulated`` 键
    （无论值为何）一律拒绝（可信状态字段绝不允许外部提交）；
  - **服务端强制绑定 a13 用户答复（F2 核心修复）**：从 a13 ``decision``
    表重读权威答复（``structured`` JSON 中的 ``option`` 优先，其次
    ``raw_answer``），并按服务端权威答复**推导**价格页/申报页绑定：
    选项 → 工作表名映射取自 a13 ``question.proposal_summary`` 中记录的
    提案（如 ``A='Invoice ' 为价格页；B='Invoice  (2)'…``），工作表名
    合法性对照受控归档中已验真工作簿（从内存字节直接读取 sheetnames，
    O4 单次读取）；例如 A → ``Invoice `` 为价格页、``Invoice  (2)`` 为
    申报页；B → ``Invoice  (2)`` 为价格页、``Invoice `` 为申报页；
    外部请求传入的 ``candidate_source`` 与权威推导矛盾时，**在任何
    DB 写入前**以 ``DECISION_BINDING_MISMATCH`` 拒绝；
  - **服务端重读与验真**：核验 decision.state=='active'、
    decision.simulated==0、decision_mode=='user_confirmed'（拒绝
    historical_simulation / simulated=1 / 过期 / 错票 / 错 rev_no /
    错 source_sha256）；并服务端直接从受控本地归档重读原始附件字节重算
    SHA-256，与 a13 asset_manifest 逐文件精确一致（篡改立即拒绝）；
  - **单次读取消除 TOCTOU（O4）**：
    ``verify_archive_against_manifest`` 读取并验证 SHA-256 后直接返回
    ``{filename: verified_bytes}`` 内存字节字典，
    ``_build_synthetic_upload_envelope`` 直接消费该字典，**严禁二次按
    路径读盘**；
  - **失败路径零写入残留（F2）**：全部前置校验（配置/红线、不可信声明、
    a13 决策绑定、归档字节哈希、residues/historical_bl 单元格格式基本
    校验）全部在调用 ``BatchService.import_eml_bytes`` 之前完成；在
    import 之前对隔离库做一致性快照（SQLite online backup），其后任何
    步骤（import / apply_review / apply_invoice_source_roles /
    confirm_and_create / confirm_destinations / 离线执行 /
    ``status != "ready"``）失败时立即回滚恢复快照，使
    ``mail_batches`` / ``mail_messages`` / ``tasks`` /
    ``offline_trace_runs`` / ``external_task_links`` 严格保持零新增
    残留，再写入 1 条失败审计事件并抛 ``A5BridgeReject``；
  - **本票确认事务与可信快照**：包装为显式标记 synthetic-upload（保留
    原资产 SHA-256，不伪造真实邮件）的批次输入，调用既有 BatchService
    （import_eml_bytes → SourceReviewService 本票审查 → confirm_and_create）
    与 BatchDestinationService.confirm_destinations 生成服务端可信快照；
  - **执行边界内登记追溯**：经 BatchOfflineRunner.run_task(
    register_trace=True) 在真实执行边界内由 OfflineTraceRegistry 登记
    不可变追溯，并验证 status=='ready' 与 boundary() 确认生产
    tasks/outbox/mail_messages 零越权变更（execution_hold 保持、
    outbox==0）；在 external_task_links 登记
    external_task_id ↔ batch_id/plan_id/candidate_key/prod_task_id/
    offline_run_id 关联，全程写 external_integration_events。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from cater.app.external.config import IntegrationConfig, IntegrationConfigError
from cater.app.external.rule_vs_skill import EventSink, full_hierarchy_symlink

# 外部声称可信字段：出现即拒绝（键级递归扫描，全部经 NFKC/strip/lower
# 归一化后匹配，拦截任意大小写/全角/前后空白变体，F2）。
UNTRUSTED_CLAIM_KEYS = frozenset({
    "provenance", "approval", "approved", "ready", "release_authorization",
    "trusted_hash", "actor_override", "ignore_blocking", "final_output",
    "value_override", "historical_simulation",
})
# 可信状态字段：外部请求体中出现 simulated 键（无论值为何）一律拒绝。
SIMULATED_STATE_KEY = "simulated"

_ENVELOPE_SENDER = "synthetic-upload@a5-prod-bridge.invalid"
_ENVELOPE_SUBJECT = (
    "SYNTHETIC UPLOAD TRANSPORT ENVELOPE (NOT THE ORIGINAL MAIL) — "
    "A5 production integration")
_ENVELOPE_TEXT = (
    "本邮件为 A5 生产集成桥接的合成上传封套（synthetic-upload）：\n"
    "仅用于把受控归档中的原始附件字节送入既有确认事务。\n"
    "它不是原始商业邮件：不伪造真实发件人/时间或邮件来源；\n"
    "附件字节与附件名保持原始值并保留原资产 SHA-256，仅封套本身为合成。\n")

# residues / historical_bl 单元格引用基本格式（前置校验，F2）。
_CELL_REF_RE = re.compile(r"^[A-Za-z]{1,3}[0-9]{1,7}$")


class A5BridgeReject(IntegrationConfigError):
    """外部任务接入被拒绝（含结构化错误码）。"""


def _normalize_key(key) -> str:
    return _nfkc(str(key)).strip().lower()


def _nfkc(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKC", text)


def scan_untrusted_claims(payload, *, path: str = "") -> list:
    """递归扫描外部请求载荷，返回命中的可信字段路径（空 = 干净）。

    所有 dict 键先经 ``NFKC → strip → lower`` 归一化：任意大小写、全角、
    前后空白变体一律命中（F2）；外部请求体中出现 ``simulated`` 键（无论
    值为 1/True/0/False）同样以 ``UNTRUSTED_CLAIM_REJECTED`` 拒绝——可信
    状态字段绝不允许外部提交。
    """
    hits: list = []
    if isinstance(payload, dict):
        for key, item in payload.items():
            key_norm = _normalize_key(key)
            here = f"{path}.{key}" if path else str(key)
            if key_norm in UNTRUSTED_CLAIM_KEYS:
                hits.append(here)
                continue
            if key_norm == SIMULATED_STATE_KEY:
                hits.append(here)
                continue
            hits.extend(scan_untrusted_claims(item, path=here))
    elif isinstance(payload, (list, tuple)):
        for index, item in enumerate(payload):
            hits.extend(scan_untrusted_claims(
                item, path=f"{path}[{index}]"))
    return hits


@dataclass
class A5ServiceContext:
    """桥接/观测共用的服务端服务上下文（全部既有服务，由受信宿主组装）。"""

    integration_config: IntegrationConfig
    app_config: object
    db: object
    batches: object
    source_reviews: object
    references: object
    tasks_repo: object
    logger: object = None
    skill_registry: object = None
    events: EventSink = None

    def __post_init__(self):
        if self.events is None:
            self.events = EventSink(self.db)


class TrustedProductionBridge:
    def __init__(self, config: IntegrationConfig, a13_store, *,
                 ctx: A5ServiceContext, source_channel: str = "a13"):
        self.config = config
        self.a13 = a13_store
        self.ctx = ctx
        self.source_channel = source_channel

    # ---- 审计 ----

    def _event(self, event_type: str, *, external_task_id=None,
               prod_task_id=None, actor=None, status=None, code=None,
               detail=None):
        return self.ctx.events.write(
            event_type=event_type, external_task_id=external_task_id,
            prod_task_id=prod_task_id, actor=actor, status=status,
            code=code, detail=detail)

    def _reject(self, code: str, *, external_task_id=None, actor=None,
                message: str, **detail):
        self._event("external_task_rejected", external_task_id=external_task_id,
                    actor=actor, status="rejected", code=code,
                    detail={"reason": message, **detail})
        raise A5BridgeReject(code, message)

    # ---- 服务端重读与验真（绝不信任外部载荷中的证据）----

    def server_reread_decision(self, *, external_task_id: str, rev_no: int,
                               source_sha256: str, actor: str) -> dict:
        """直接读 a13 状态库重读 revision/decision 并强校验。"""
        task = self.a13.one("SELECT * FROM task WHERE task_id=?",
                            (str(external_task_id),))
        if task is None:
            self._reject("EXTERNAL_TASK_NOT_FOUND",
                         external_task_id=external_task_id, actor=actor,
                         message="a13 任务不存在（服务端重读）")
        if int(task["current_revision"]) != int(rev_no):
            self._reject("REV_NOT_CURRENT", external_task_id=external_task_id,
                         actor=actor,
                         message=f"a13 当前修订为 {task['current_revision']}，"
                                 f"请求 rev_no={rev_no} 已过期/超前")
        rev = self.a13.one(
            "SELECT * FROM revision WHERE task_id=? AND rev_no=?",
            (str(external_task_id), int(rev_no)))
        if rev is None:
            self._reject("REV_MISMATCH", external_task_id=external_task_id,
                         actor=actor, message="修订不存在")
        if str(rev["state"]) != "active":
            self._reject("REV_NOT_ACTIVE", external_task_id=external_task_id,
                         actor=actor,
                         message=f"修订状态 {rev['state']} 非 active（过期）")
        if str(rev["source_hash"]) != str(source_sha256):
            self._reject("SOURCE_SHA_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message="revision.source_hash 与请求 source_sha256"
                                 " 不符")
        decision = self.a13.one(
            "SELECT d.* FROM decision d JOIN question q"
            " ON q.question_id=d.question_id"
            " WHERE q.task_id=? AND q.rev_no=? AND d.state='active'",
            (str(external_task_id), int(rev_no)))
        if decision is None:
            self._reject("DECISION_NOT_FOUND",
                         external_task_id=external_task_id, actor=actor,
                         message="本修订无 active 决定（本票确认不存在）")
        if int(decision["simulated"]) != 0:
            self._reject("DECISION_SIMULATED",
                         external_task_id=external_task_id, actor=actor,
                         message="simulated=1 决定绝不作为正式批准")
        structured = json.loads(decision["structured"] or "{}")
        if str(structured.get("decision_mode") or "") != "user_confirmed":
            self._reject("DECISION_MODE_INVALID",
                         external_task_id=external_task_id, actor=actor,
                         message=f"decision_mode="
                                 f"{structured.get('decision_mode')!r} 非法"
                                 "（仅 user_confirmed；historical_simulation"
                                 " 绝不放行）")
        return {"task": dict(task), "revision": dict(rev),
                "decision": dict(decision), "structured": structured}

    def verify_archive_against_manifest(self, *, external_task_id,
                                        asset_manifest, archive_dir,
                                        actor) -> dict:
        """服务端从受控本地归档重读原始附件字节并重算 SHA-256，与 a13
        asset_manifest 逐文件精确一致（篡改立即拒绝）。

        **单次读取消除 TOCTOU（O4）**：返回 ``{filename: verified_bytes}``
        内存字节字典，消费方严禁二次按路径读盘。
        """
        raw_archive = Path(str(archive_dir))
        # Grok v2 观察 #2：归档根目录为符号链接时 ``.resolve()`` 之后
        # ``is_symlink()`` 恒假——必须在 resolve 之前做全祖先链路符号链接
        # 检查（从根 / 逐级检查每一个前缀组件，仅豁免系统顶层 /tmp /var /
        # /etc），拒绝归档根目录路径链路为符号链接。
        archive_link = full_hierarchy_symlink(raw_archive)
        if archive_link is not None:
            self._reject("ARCHIVE_INVALID", external_task_id=external_task_id,
                         actor=actor,
                         message="受控归档根目录路径链路含符号链接：拒绝",
                         symlink=archive_link)
        archive = raw_archive.resolve()
        if not archive.is_dir() or archive.is_symlink():
            self._reject("ARCHIVE_INVALID", external_task_id=external_task_id,
                         actor=actor, message="受控归档目录非法")
        verified: dict = {}
        for asset in asset_manifest or []:
            name = str(asset.get("path") or asset.get("asset_id") or "")
            if not name or Path(name).is_absolute() or ".." in Path(
                    name).parts:
                self._reject("ARCHIVE_ASSET_NAME_INVALID",
                             external_task_id=external_task_id, actor=actor,
                             message=f"资产名非法：{name!r}")
            target = archive / name
            if target.is_symlink() or not target.is_file():
                self._reject("ARCHIVE_ASSET_MISSING",
                             external_task_id=external_task_id, actor=actor,
                             message=f"归档资产缺失或是符号链接：{name}")
            data = target.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != str(asset.get("sha256") or ""):
                self._reject("ARCHIVE_ASSET_TAMPERED",
                             external_task_id=external_task_id, actor=actor,
                             message=f"归档资产字节被篡改：{name}",
                             expected=str(asset.get("sha256"))[:16],
                             actual=digest[:16])
            verified[name] = data
        return verified

    # ---- a13 用户答复强制绑定（F2 核心修复）----

    def _authoritative_option(self, trusted: dict, *, external_task_id,
                              actor) -> str:
        """从 a13 decision 重读权威用户答复（structured.option 优先，
        raw_answer 兜底），并用 question.allowed_options 校验合法性。"""
        decision = trusted["decision"]
        structured = trusted["structured"]
        option = str(structured.get("option") or "").strip()
        if not option:
            option = str(decision.get("raw_answer") or "").strip()
        question = self.a13.one(
            "SELECT * FROM question WHERE question_id=?",
            (str(decision["question_id"]),))
        allowed_raw = question["allowed_options"] if question is not None \
            else None
        try:
            allowed = [str(a) for a in json.loads(allowed_raw or "[]")]
        except (TypeError, ValueError):
            allowed = []
        if not option or (allowed and option not in allowed):
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message=f"a13 权威答复 {option!r} 不在允许选项"
                                 f" {allowed} 内，无法建立服务端绑定")
        return option

    def _derive_sheet_binding(self, trusted: dict, option: str,
                              verified_bytes: dict, *,
                              external_task_id, actor) -> dict:
        """按服务端权威答复推导价格页/申报页绑定（F2 核心修复）。

        映射来源全部是**服务端可信状态**：
          1. 选项字母本身：a13 decision（structured.option / raw_answer）；
          2. 选项 → 工作表名映射：a13 ``question.proposal_summary`` 中记录
             的提案（如 ``A='Invoice ' 为价格页；B='Invoice  (2)'…``）；
          3. 工作表名合法性：受控归档中**已验真**工作簿（内存字节直接读取
             sheetnames，O4 单次读取）必须确实包含这些工作表。
        例如 A → ``Invoice `` 为价格页、``Invoice  (2)`` 为申报页；B →
        ``Invoice  (2)`` 为价格页、``Invoice `` 为申报页。
        """
        question_row = self.a13.one(
            "SELECT * FROM question WHERE question_id=?",
            (str(trusted["decision"]["question_id"]),))
        proposal = str(question_row["proposal_summary"] or "") \
            if question_row is not None else ""
        mapping = {}
        for match in re.finditer(r"([A-Za-z])\s*=\s*['\"]([^'\"]+)['\"]",
                                 proposal):
            mapping[match.group(1).upper()] = match.group(2)
        if len(mapping) < 2:
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message="a13 问题提案缺少可解析的双发票页选项映射，"
                                 "服务端无法建立权威绑定")
        workbook_bytes = None
        for name in sorted(verified_bytes):
            data = verified_bytes[name]
            if data[:2] == b"PK":
                workbook_bytes = data
                break
        if workbook_bytes is None:
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message="归档资产中无可验真工作簿，无法核验发票页绑定")
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(workbook_bytes),
                                          read_only=True)
            sheets = list(wb.sheetnames)
            wb.close()
        except Exception as exc:
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message=f"受控工作簿不可读，无法核验绑定：{exc}")
        option_key = str(option).strip().upper()[:1]
        price_sheet = mapping.get(option_key)
        others = [s for s in mapping.values() if s != price_sheet]
        if price_sheet is None or price_sheet not in sheets or len(others) != 1 \
                or others[0] not in sheets:
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message=f"权威答复 {option!r} 的提案映射 {mapping} 与"
                                 f"受控工作簿实际工作表 {sheets} 不符，无法"
                                 "建立服务端绑定")
        return {"price_sheet": price_sheet,
                "declaration_sheet": others[0],
                "authoritative_option": str(option).strip()}

    def _validate_review_refs(self, residues, historical_bl, *,
                              external_task_id, actor) -> None:
        """import 之前的 residues / historical_bl 单元格格式基本校验（F2）。"""
        if not isinstance(residues, (list, tuple)):
            self._reject("VALIDATION_ERROR", external_task_id=external_task_id,
                         actor=actor, message="residues 必须是列表")
        for index, item in enumerate(residues):
            if not isinstance(item, dict):
                self._reject("VALIDATION_ERROR",
                             external_task_id=external_task_id, actor=actor,
                             message=f"residues[{index}] 非法")
            sheet = str(item.get("sheet") or "")
            cell = str(item.get("cell") or "").strip().upper()
            if not sheet.strip() or not _CELL_REF_RE.match(cell):
                self._reject("VALIDATION_ERROR",
                             external_task_id=external_task_id, actor=actor,
                             message=f"residues[{index}] 单元格引用非法："
                                     f"{sheet!r}!{cell!r}")
        if not isinstance(historical_bl, dict):
            self._reject("VALIDATION_ERROR", external_task_id=external_task_id,
                         actor=actor, message="historical_bl 必须是对象")
        bl_sheet = str(historical_bl.get("sheet") or "")
        bl_cell = str(historical_bl.get("cell") or "").strip().upper()
        if not bl_sheet.strip() or not _CELL_REF_RE.match(bl_cell):
            self._reject("VALIDATION_ERROR", external_task_id=external_task_id,
                         actor=actor, message="historical_bl 单元格引用非法："
                                              f"{bl_sheet!r}!{bl_cell!r}")

    # ---- 入口 ----

    def admit_and_execute_external_task(self, *, external_request: dict,
                                        archive_dir, output_dir,
                                        actor: str = "a5-trusted-bridge",
                                        country: str = "USA",
                                        register_trace: bool = True) -> dict:
        """外部任务接入唯一入口（全部校验链见模块 docstring）。

        阶段划分（F2）：
          A. 前置校验（任何 DB 写入之前）：总开关/红线、不可信声明扫描、
             a13 决策重读、归档字节哈希、a13 答复绑定推导核验、
             residues/historical_bl 格式基本校验；
          B. 快照隔离库（SQLite online backup），其后任何失败立即回滚，
             保证 mail_batches/mail_messages/tasks/offline_trace_runs/
             external_task_links 零新增残留，再写 1 条失败审计事件。
        """
        actor = str(actor or "").strip()
        request = dict(external_request or {})
        external_task_id = str(request.get("external_task_id") or "")
        # 1) 总开关 fail-closed
        if not self.config.external_integration_enabled:
            self._reject("EXTERNAL_INTEGRATION_DISABLED",
                         external_task_id=external_task_id or None,
                         actor=actor,
                         message="external_integration_enabled=False：外部"
                                 "接入桥接立即 fail-closed")
        # 1b) 权限红线热路径校验（O2）：拦截直接赋值篡改红线为 True 的配置
        self.config.validate()
        if not actor:
            self._reject("ACTOR_REQUIRED", external_task_id=external_task_id,
                         actor=actor, message="桥接必须提供真实 actor")
        # 2) 不可信外部证据严格拦截（归一化扫描 + simulated 键）
        hits = scan_untrusted_claims(request)
        if hits:
            self._reject("UNTRUSTED_CLAIM_REJECTED",
                         external_task_id=external_task_id or None,
                         actor=actor,
                         message="外部请求包含声称的可信字段，立即拒绝："
                                 f"{hits}", fields=hits)
        rev_no = int(request.get("rev_no") or 0)
        source_sha256 = str(request.get("source_sha256") or "")
        # 3) 服务端重读 revision/decision 验真
        trusted = self.server_reread_decision(
            external_task_id=external_task_id, rev_no=rev_no,
            source_sha256=source_sha256, actor=actor)
        revision = trusted["revision"]
        asset_manifest = json.loads(revision["asset_manifest"])
        decision = trusted["decision"]
        # 4) 服务端从受控归档重读资产字节重算哈希（单次读取，返回内存字节）
        verified_bytes = self.verify_archive_against_manifest(
            external_task_id=external_task_id, asset_manifest=asset_manifest,
            archive_dir=archive_dir, actor=actor)
        # 5) 服务端强制绑定 a13 权威用户答复 → 推导/核验 candidate_source
        option = self._authoritative_option(trusted, external_task_id=
                                            external_task_id, actor=actor)
        derived = self._derive_sheet_binding(trusted, option, verified_bytes,
                                             external_task_id=
                                             external_task_id, actor=actor)
        candidate_source = request.get("candidate_source") or {}
        price_sheet = str(candidate_source.get("price_sheet") or "")
        declaration_sheet = str(candidate_source.get("declaration_sheet") or "")
        if price_sheet != derived["price_sheet"] or \
                declaration_sheet != derived["declaration_sheet"]:
            self._reject("DECISION_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message="外部请求 candidate_source 与 a13 权威用户"
                                 "答复矛盾（服务端推导：选项 "
                                 f"{derived['authoritative_option']} → 价格页"
                                 f" {derived['price_sheet']!r}、申报页 "
                                 f"{derived['declaration_sheet']!r}；请求传："
                                 f"{price_sheet!r}/{declaration_sheet!r}）",
                         authoritative_option=derived["authoritative_option"])
        # 6) residues / historical_bl 单元格格式基本校验（import 之前）
        residues = request.get("residues") or []
        historical_bl = request.get("historical_bl") or {}
        self._validate_review_refs(residues, historical_bl,
                                   external_task_id=external_task_id,
                                   actor=actor)
        archive_assets = [{"name": name,
                           "sha256": hashlib.sha256(data).hexdigest(),
                           "size_bytes": len(data)}
                          for name, data in sorted(verified_bytes.items())]
        self._event("external_task_verified",
                    external_task_id=external_task_id, actor=actor,
                    status="verified", code="OK",
                    detail={"rev_no": rev_no, "decision_id":
                            decision["decision_id"],
                            "authoritative_option": option,
                            "price_sheet": derived["price_sheet"],
                            "declaration_sheet": derived["declaration_sheet"],
                            "assets": len(archive_assets)})
        # 7) 快照隔离库：其后任何失败立即回滚，零写入残留（F2）
        import tempfile
        db = self.ctx.db
        fd, snapshot_path = tempfile.mkstemp(
            prefix="a5-bridge-snapshot-", suffix=".sqlite3",
            dir=str(Path(str(db.path)).parent))
        import os as _os
        _os.close(fd)
        try:
            db.backup_to(snapshot_path)
        except OSError:
            _os.unlink(snapshot_path)
            raise
        report = None
        try:
            return self._execute_confirmed_flow(
                request=request, trusted=trusted, verified_bytes=
                verified_bytes, archive_assets=archive_assets,
                residues=residues, historical_bl=historical_bl,
                price_sheet=price_sheet, declaration_sheet=declaration_sheet,
                rev_no=rev_no, source_sha256=source_sha256,
                option=option, output_dir=output_dir, country=country,
                actor=actor, register_trace=register_trace,
                external_task_id=external_task_id)
        except Exception as exc:
            # 回滚隔离库快照：mail_batches/mail_messages/tasks/
            # offline_trace_runs/external_task_links 严格零新增残留
            db.restore_from(snapshot_path)
            inner_code = getattr(exc, "code", None)
            code = inner_code if inner_code else (
                None if isinstance(exc, A5BridgeReject)
                else "EXTERNAL_TASK_EXECUTION_FAILED")
            self._event("external_task_failed",
                        external_task_id=external_task_id or None,
                        actor=actor, status="failed", code=code,
                        detail={"error": f"{type(exc).__name__}: {exc}"})
            if isinstance(exc, A5BridgeReject):
                raise
            raise A5BridgeReject(
                str(inner_code or "EXTERNAL_TASK_EXECUTION_FAILED"),
                f"外部任务执行失败且已回滚零残留："
                f"{type(exc).__name__}: {exc}") from exc
        finally:
            try:
                _os.unlink(snapshot_path)
            except OSError:
                pass

    # ---- 快照保护之内的确认事务与执行（7) 之后）----

    def _execute_confirmed_flow(self, *, request, trusted, verified_bytes,
                                archive_assets, residues, historical_bl,
                                price_sheet, declaration_sheet, rev_no,
                                source_sha256, option, output_dir, country,
                                actor, register_trace, external_task_id):
        decision = trusted["decision"]
        revision = trusted["revision"]
        rev_no = int(revision["rev_no"])
        # 8) 本票确认事务：synthetic-upload 封套 → 既有 BatchService
        envelope = self._build_synthetic_upload_envelope(verified_bytes)
        batches = self.ctx.batches
        result = batches.import_eml_bytes(
            envelope, filename="a5-synthetic-upload.eml", actor=actor)
        batch_id = str(result["batch"]["id"])
        plan_id = str(result["plan"]["id"])
        preview = result["preview"]
        parts_candidates = [c for c in preview.get("candidates") or []
                            if isinstance(c, dict)
                            and str(c.get("kind")) == "parts"]
        if len(parts_candidates) != 1:
            self._reject("CANDIDATE_NOT_EXACTLY_ONE_PARTS",
                         external_task_id=external_task_id, actor=actor,
                         message=f"配件候选数 {len(parts_candidates)} != 1",
                         batch_id=batch_id)
        candidate_key = str(parts_candidates[0]["candidate_id"])
        att_sha = str(archive_assets[0]["sha256"])
        filename = str(archive_assets[0]["name"])
        decision_note = (f"经服务端重读验真 a13 决定 {decision['decision_id']}"
                         f"（user_confirmed, simulated=0, rev={rev_no}，权威"
                         f"答复 {option} → 价格页 {price_sheet!r}）")
        reviews = self.ctx.source_reviews
        out = reviews.apply_review(
            batch_id, base_plan_id=plan_id, code="STALE_BL_INVOICE",
            candidate_key=candidate_key, source_sha256=att_sha,
            sheet=str(historical_bl.get("sheet") or "BL"),
            cell=str(historical_bl.get("cell") or "A3").strip().upper(),
            actor=actor, reason="synthetic-upload 本票 BL 残留审查；"
                                + decision_note)
        plan_id = str(out["plan"]["id"])
        for item in residues:
            out = reviews.apply_review(
                batch_id, base_plan_id=plan_id,
                code="TEMPLATE_RESIDUE_ROWS", candidate_key=candidate_key,
                source_sha256=att_sha, sheet=str(item.get("sheet") or ""),
                cell=str(item.get("cell") or "").strip().upper(),
                actor=actor, reason="synthetic-upload 本票模板残留审查；"
                                    + decision_note)
            plan_id = str(out["plan"]["id"])
        out = reviews.apply_invoice_source_roles(
            batch_id, base_plan_id=plan_id, candidate_key=candidate_key,
            source_sha256=att_sha,
            price_sheet=price_sheet, declaration_sheet=declaration_sheet,
            actor=actor, reason="synthetic-upload 双发票页来源角色绑定；"
                                + decision_note,
            decision_mode="user_confirmed")
        plan_id = str(out["plan"]["id"])
        current = batches.require_plan(plan_id)
        outcome = batches.confirm_and_create(
            batch_id, plan_id=plan_id,
            fingerprint=str(current["source_fingerprint"]),
            selected=[candidate_key], exclusions={}, actor=actor)
        tasks_out = outcome.get("tasks") or []
        if len(tasks_out) != 1:
            self._reject("CONFIRM_TASK_COUNT_INVALID",
                         external_task_id=external_task_id, actor=actor,
                         message="确认建票数 != 1", batch_id=batch_id)
        prod_task_id = str(tasks_out[0]["task_id"])
        confirmed_plan_id = str(batches.require_batch(batch_id)
                                ["confirmed_plan_id"])
        # 9) 目的国确认（服务端可信快照的一部分）
        from cater.app.batch_destinations import BatchDestinationService
        destinations = BatchDestinationService(
            self.ctx.db, self.ctx.references, self.ctx.tasks_repo,
            self.ctx.logger)
        data = destinations.get_batch_destinations(batch_id)
        destinations.confirm_destinations(
            batch_id, plan_id=confirmed_plan_id,
            updates=[{"task_id": prod_task_id, "country": str(country),
                      "expected_revision": 0}],
            actor=actor, reason="synthetic-upload 目的国确认；" + decision_note,
            expected_reference_version=data["reference_version"])
        # 10) 可信快照复核（canonical trusted_hash）
        verify = batches.verify_batch_task_snapshot(prod_task_id)
        if not verify.get("ok"):
            self._reject("SNAPSHOT_VERIFY_FAILED",
                         external_task_id=external_task_id, actor=actor,
                         prod_task_id=prod_task_id,
                         message="确认快照可信哈希复核失败")
        trusted_hash = str(verify.get("trusted_hash") or "")
        # 11) 执行边界内登记追溯（BatchOfflineRunner register_trace=True）
        offline_run_id = None
        boundary = None
        counts_before = self._production_counts()
        if register_trace:
            from cater.app.batch_offline import BatchOfflineRunner
            runner = BatchOfflineRunner(self.ctx.app_config)
            try:
                report = runner.run_task(prod_task_id, output_dir, actor=actor,
                                         register_trace=True)
            finally:
                runner.close()
            if str(report.get("status")) != "ready":
                self._reject("OFFLINE_RUN_NOT_READY",
                             external_task_id=external_task_id, actor=actor,
                             prod_task_id=prod_task_id,
                             message=f"离线执行状态 {report.get('status')}"
                                     " != ready")
            registration = report.get("trace_registration") or {}
            offline_run_id = str(registration.get("run_id") or "")
            if not offline_run_id:
                self._reject("TRACE_REGISTRATION_MISSING",
                             external_task_id=external_task_id, actor=actor,
                             prod_task_id=prod_task_id,
                             message="register_trace=True 但未登记离线追溯")
        counts_after = self._production_counts()
        if counts_after != counts_before:
            self._reject("PRODUCTION_BOUNDARY_VIOLATION",
                         external_task_id=external_task_id, actor=actor,
                         prod_task_id=prod_task_id,
                         message="生产 tasks/outbox/mail_messages 发生越权"
                                 "变更",
                         before=counts_before, after=counts_after)
        from cater.app.offline_trace import OfflineTraceRegistry
        trace_view = OfflineTraceRegistry(self.ctx.db, self.ctx.app_config,
                                          self.ctx.batches,
                                          self.ctx.tasks_repo,
                                          self.ctx.logger)
        boundary = trace_view.boundary(prod_task_id)
        if not boundary.get("execution_hold") or int(boundary.get("outbox")) != 0:
            self._reject("EXECUTION_BOUNDARY_VIOLATION",
                         external_task_id=external_task_id, actor=actor,
                         prod_task_id=prod_task_id,
                         message="execution_hold 未保持或 outbox != 0",
                         boundary={k: boundary.get(k) for k in (
                             "execution_hold", "outbox", "mail")})
        # 12) 外部任务关联登记 + 审计
        link = self._register_link(
            external_task_id=external_task_id, rev_no=rev_no,
            source_sha256=source_sha256, batch_id=batch_id,
            plan_id=confirmed_plan_id, candidate_key=candidate_key,
            prod_task_id=prod_task_id, offline_run_id=offline_run_id,
            actor=actor)
        self._event("external_task_executed",
                    external_task_id=external_task_id, actor=actor,
                    prod_task_id=prod_task_id, status="ready", code="OK",
                    detail={"batch_id": batch_id, "plan_id": confirmed_plan_id,
                            "candidate_key": candidate_key,
                            "offline_run_id": offline_run_id,
                            "trusted_hash": trusted_hash})
        report_info = {}
        if register_trace:
            report_info = {
                "status": report.get("status"),
                "records": report.get("records"),
                "artifacts": report.get("artifacts"),
                "issues": report.get("issues"),
            }
        return {"ok": True, "link": link, "batch_id": batch_id,
                "plan_id": confirmed_plan_id, "candidate_key": candidate_key,
                "prod_task_id": prod_task_id, "offline_run_id": offline_run_id,
                "trusted_hash": trusted_hash, "report": report_info,
                "boundary": {
                    "execution_hold": boundary.get("execution_hold"),
                    "outbox": boundary.get("outbox"),
                    "mail": boundary.get("mail")}}

    # ---- 内部 ----

    def _build_synthetic_upload_envelope(self, verified_bytes: dict) -> bytes:
        """显式标记 synthetic-upload 的合成封套：直接消费
        ``verify_archive_against_manifest`` 返回的内存字节字典（O4 单次读取，
        严禁二次按路径读盘）；原始附件字节原样保留。"""
        msg = EmailMessage()
        msg["From"] = _ENVELOPE_SENDER
        msg["To"] = "offline@localhost"
        msg["Subject"] = _ENVELOPE_SUBJECT
        msg.set_content(_ENVELOPE_TEXT)
        for name in sorted(verified_bytes):
            msg.add_attachment(verified_bytes[name], maintype="application",
                               subtype="octet-stream",
                               filename=name)
        return msg.as_bytes()

    def _production_counts(self) -> dict:
        db = self.ctx.db
        return {
            "tasks": int(db.scalar("SELECT COUNT(*) FROM tasks") or 0),
            "outbox": int(db.scalar("SELECT COUNT(*) FROM outbox") or 0),
            "mail_messages": int(
                db.scalar("SELECT COUNT(*) FROM mail_messages") or 0),
        }

    def _register_link(self, *, external_task_id, rev_no, source_sha256,
                       batch_id, plan_id, candidate_key, prod_task_id,
                       offline_run_id, actor) -> dict:
        import secrets
        from cater.app.util import utc_now
        now = utc_now()
        link_id = "xlink_" + secrets.token_hex(12)
        with self.ctx.db.transaction() as conn:
            conn.execute(
                "INSERT INTO external_task_links (link_id, external_task_id,"
                " external_rev_no, external_source_sha256, source_channel,"
                " batch_id, plan_id, candidate_key, prod_task_id,"
                " offline_run_id, link_status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'linked', ?, ?)",
                (link_id, str(external_task_id), int(rev_no),
                 str(source_sha256), self.source_channel, str(batch_id),
                 str(plan_id), str(candidate_key), str(prod_task_id),
                 offline_run_id, now, now))
        return {"link_id": link_id, "external_task_id": str(external_task_id),
                "external_rev_no": int(rev_no),
                "batch_id": str(batch_id), "plan_id": str(plan_id),
                "candidate_key": str(candidate_key),
                "prod_task_id": str(prod_task_id),
                "offline_run_id": offline_run_id, "link_status": "linked"}
