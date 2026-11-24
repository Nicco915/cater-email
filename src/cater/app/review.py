"""本票窄范围审查（plan/ai-integration 阶段 P2.5，contracts.md §3 review）。

只覆盖用户明确批准的残留类别：旧 BL 页票号残留（STALE_BL_INVOICE）与
模板身份尾行残留（TEMPLATE_RESIDUE_ROWS）。边界（全部强制）：

- 审批绑定确切 occurrence：batch + 当前 plan 版本 + fingerprint +
  candidate + source sha256 + region sheet + cell + issue code；
- 审查**生成新的不可变 plan 版本**：原 issue 保留并附加 reviewed 元数据，
  绝不查询时删除问题、掩盖事实或给旧确认动态补授权；
- 绝不顺带放行金额/身份冲突：白名单 code 之外的阻断永远保持阻断；
- 未知审批类型、跨批次/来源哈希不符/plan 过期/fingerprint 漂移一律拒绝；
- 后续字段/资产变动 → fingerprint 变化 → 新 plan 版本 → 旧审查绑定的是
  旧版本 occurrence，自动失效（复核时按 plan 版本隔离）；
- 本票确认与通用规则启用是两个动作：审查不产生/不启用任何 mapping rule。
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Optional

from cater.core.residue import REVIEWABLE_CODES

from .batches import BatchService
from .db import Database
from .errors import ValidationError
from .util import new_id, utc_now

# A2 第六批：精确差价行确认的坐标/行号强校验正则（服务层登记唯一入口，
# 与 kit_confirmed._PRICE_CONFLICT_CELL_RE 同口径，大写归一后比对）。
_PRICE_CONFLICT_CELL_RE = re.compile(r"^[A-Za-z]{1,3}[0-9]{1,5}$")
_PRICE_CONFLICT_CELL_ROW_RE = re.compile(r"^[A-Za-z]{1,3}([0-9]{1,5})$")
INVOICE_PRICE_CONFLICT_ROWS_MODE = "prefer_price_sheet_allocated_final_v1"

# 白名单语义（code -> approval_type）的单一可信定义在 cater.core.residue；
# 此处只保留 app 侧登记逻辑。扩类别必须先经协调者与用户明确批准
# （Gate D），绝不顺带放行金额/身份类阻断。


class SourceReviewService:
    def __init__(self, db: Database, batches: BatchService,
                 logger=None) -> None:
        self.db = db
        self.batches = batches
        self.logger = logger

    # ------------------------------------------------------------------
    # apply（生成新的不可变 plan 版本）
    # ------------------------------------------------------------------
    def apply_review(self, batch_id: str, *, base_plan_id: str, code: str,
                     candidate_key: str, source_sha256: str, sheet: str,
                     cell: str, actor: str, reason: str) -> dict:
        """对当前 plan 中一个确切的 issue occurrence 登记窄范围审查。

        返回新的 plan 版本（原 issue 保留 + reviewed 元数据）。任何不符
        （过期 plan/未知 code/来源不属于本票/无此 occurrence）整体拒绝，
        不产生任何写入。
        """
        if code not in REVIEWABLE_CODES:
            raise ValidationError(
                f"未知或不允许的审查类别 {code!r}；当前仅支持 "
                f"{sorted(REVIEWABLE_CODES)}（金额/身份冲突绝不能审查放行）")
        approval_type = REVIEWABLE_CODES[code]
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("审查必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("审查必须填写可审计的理由 reason")
        sha = str(source_sha256 or "").strip().lower()
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValidationError("source_sha256 必须是 64 位十六进制内容哈希")
        sheet = str(sheet or "")
        cell = str(cell or "").strip().upper()
        if not sheet.strip() or not cell:
            raise ValidationError("审查必须给出确切的 region sheet 与 cell")

        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ValidationError(
                f"批次状态 {batch['status']} 不允许登记审查；已确认建票的批次"
                "不能事后补授权")
        base = self.batches.require_plan(base_plan_id)
        if str(base["batch_id"]) != batch_id:
            raise KeyError(base_plan_id)
        if str(base["id"]) != str(batch.get("current_plan_id")):
            raise ValidationError(
                "审查所基于的方案版本已过期（已有更新版本），请刷新后基于"
                "最新方案重新审查")
        fingerprint = str(base["source_fingerprint"])
        preview = json.loads(str(base["preview_json"]))
        assignments = json.loads(str(base["assignments_json"]))

        candidates = {str(c.get("candidate_id")): c
                      for c in preview.get("candidates", [])}
        if candidate_key not in candidates:
            raise ValidationError(
                f"候选 {candidate_key!r} 不在当前方案中，不能跨票审查")
        candidate = candidates[candidate_key]
        filename = self._match_source(candidate, sha, sheet)
        if filename is None:
            raise ValidationError(
                f"来源 {sha[:12]} / sheet {sheet!r} 不属于候选 {candidate_key}"
                "的已确认资产区域，审查范围越界，已拒绝")

        # occurrence 绑定：candidate issues 中 code + filename + sheet +
        # cell 精确匹配至少一条，且该 occurrence 尚未审查。
        annotated = copy.deepcopy(preview)
        matched = self._annotate_occurrences(
            annotated, candidate_key, code=code, filename=filename,
            sheet=sheet, cell=cell,
            review=None)  # 先计数
        if matched == 0:
            raise ValidationError(
                f"当前方案中不存在可审查的 {code} occurrence"
                f"（{filename} / {sheet}!{cell}）；请核对精确位置，"
                "不允许宽范围或无目标审查")
        review_id = new_id("srev")
        now = utc_now()
        review_meta = {
            "review_id": review_id,
            "approval_type": approval_type,
            "code": code,
            "actor": actor.strip(),
            "reason": reason.strip(),
            "created_at": now,
            "batch_id": batch_id,
            "plan_id": str(base["id"]),
            "plan_version": int(base["version"]),
            "fingerprint": fingerprint,
            "candidate_key": candidate_key,
            "source_sha256": sha,
            "filename": filename,
            "sheet": sheet,
            "cell": cell,
        }
        self._annotate_occurrences(
            annotated, candidate_key, code=code, filename=filename,
            sheet=sheet, cell=cell, review=review_meta)

        version = int(base["version"]) + 1
        plan_id = new_id("plan")
        # 实际资产哈希复核 + 计划/指纹/血缘复核都在批次确认锁与同一事务
        # 边界内完成；任一不符整体拒绝、零写入。绝不只信 preview 引用。
        with self.batches._confirm_lock(batch_id):
            self._verify_asset_hash(batch_id, sha)
            with self.db.transaction() as conn:
                row = conn.execute(
                    "SELECT status, current_plan_id FROM mail_batches"
                    " WHERE id = ?",
                    (batch_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(batch_id)
                if row["status"] != "open":
                    raise ValidationError(
                        "批次已确认建票，方案已锁定，不能登记审查")
                if str(row["current_plan_id"]) != str(base["id"]):
                    raise ValidationError(
                        "审查所基于的方案版本已过期，请刷新后基于最新方案"
                        "重新审查")
                plan_row = conn.execute(
                    "SELECT source_fingerprint FROM batch_plan_versions"
                    " WHERE id = ?",
                    (base_plan_id,),
                ).fetchone()
                if plan_row is None or str(
                        plan_row["source_fingerprint"]) != fingerprint:
                    raise ValidationError(
                        "方案指纹不匹配：页面内容已过期或材料已变化，"
                        "请刷新后重新核对")
                conn.execute(
                    """
                    INSERT INTO source_reviews (
                        id, batch_id, plan_id, plan_version, fingerprint,
                        candidate_key, source_sha256, region_sheet, cell, code,
                        approval_type, actor, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        review_id, batch_id, str(base["id"]),
                        int(base["version"]), fingerprint, candidate_key, sha,
                        sheet, cell, code, approval_type, actor.strip(),
                        reason.strip(), now,
                    ),
                )
                self.batches._insert_plan_conn(
                    conn, batch_id=batch_id, plan_id=plan_id, version=version,
                    preview=annotated, assignments=assignments,
                    derived_from=str(base["id"]),
                    reason=f"窄范围审查 {code} {filename}/{sheet}!{cell}",
                    actor=actor.strip(), now=now)
                self.batches._event_conn(
                    conn, batch_id, plan_id, "source_reviewed",
                    actor=actor.strip(),
                    detail={"review_id": review_id, "code": code,
                            "candidate_key": candidate_key,
                            "source_sha256": sha, "sheet": sheet, "cell": cell,
                            "approval_type": approval_type,
                            "base_plan_id": str(base["id"]),
                            "base_version": int(base["version"])}, now=now)
        if self.logger:
            self.logger.info("source_review_applied", review_id=review_id,
                             batch_id=batch_id, code=code, actor=actor)
        return {"review": self.get_review(review_id),
                "plan": self.batches.require_plan(plan_id)}

    # ------------------------------------------------------------------
    # 双发票页来源角色绑定（A2：kit_dual_invoice_allocated_final_v1）
    # ------------------------------------------------------------------
    def apply_invoice_source_roles(
        self,
        batch_id: str,
        *,
        base_plan_id: str,
        candidate_key: str,
        source_sha256: str,
        price_sheet: str,
        declaration_sheet: str,
        actor: str,
        reason: str,
        decision_mode: str = "user_confirmed",
    ) -> dict:
        """把同一资产的两张 kit_invoice 发票页分别绑定为价格页/申报要素页。

        与 :meth:`apply_review` 同一确认锁、同一 ``_verify_asset_hash`` 实际
        资产哈希复核、同一事务内状态/方案/指纹复核，并生成新的不可变 plan
        版本（绑定写入候选 ``invoice_source_roles``，随确认快照进入执行期，
        由 confirmed_input / core api / kit_confirmed 三处重复核验）。
        sheet 名保留尾随空格逐字符匹配（如 ``"Invoice "`` 绝不等于
        ``"Invoice"``）；不改数据库 schema。已有绑定的候选显式拒绝，
        不允许静默覆盖。
        """
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("来源角色绑定必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("来源角色绑定必须填写可审计的理由 reason")
        # Grok v2 残余 #1 闭合：角色绑定严格只接受用户逐票确认模式，
        # historical_simulation 或任何其他值一律拒绝（历史模拟只允许于
        # BL 残留审查与目的国确认，绝不能用来登记「哪张是价格页」）。
        if decision_mode != "user_confirmed":
            raise ValidationError(
                f"decision_mode {decision_mode!r} 非法（来源角色绑定仅支持 "
                "user_confirmed，historical_simulation 不得登记角色绑定）")
        sha = str(source_sha256 or "").strip().lower()
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValidationError("source_sha256 必须是 64 位小写十六进制内容哈希")
        # sheet 名保留尾随空格原样（真实模板 "Invoice " 即如此），只拒绝
        # 空白/空串，绝不 strip 后再比对。
        if not isinstance(price_sheet, str) or not price_sheet.strip():
            raise ValidationError("price_sheet 必须是非空字符串")
        if not isinstance(declaration_sheet, str) or not declaration_sheet.strip():
            raise ValidationError("declaration_sheet 必须是非空字符串")
        if price_sheet == declaration_sheet:
            raise ValidationError("price_sheet 与 declaration_sheet 不得为"
                                  "同一 sheet，已拒绝")

        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ValidationError(
                f"批次状态 {batch['status']} 不允许登记来源角色绑定；已确认建票"
                "的批次不能事后补绑定")
        base = self.batches.require_plan(base_plan_id)
        if str(base["batch_id"]) != batch_id:
            raise KeyError(base_plan_id)
        if str(base["id"]) != str(batch.get("current_plan_id")):
            raise ValidationError(
                "来源角色绑定所基于的方案版本已过期（已有更新版本），请刷新后"
                "基于最新方案重新登记")
        fingerprint = str(base["source_fingerprint"])
        preview = json.loads(str(base["preview_json"]))
        assignments = json.loads(str(base["assignments_json"]))

        candidates = {str(c.get("candidate_id")): c
                      for c in preview.get("candidates", [])}
        if candidate_key not in candidates:
            raise ValidationError(
                f"候选 {candidate_key!r} 不在当前方案中，不能跨票绑定来源角色")
        candidate = candidates[candidate_key]
        if candidate.get("kind") != "parts":
            raise ValidationError(
                f"候选 {candidate_key!r} 的 kind={candidate.get('kind')!r} 不是"
                "配件候选；双发票页来源角色绑定仅适用于 Health Care Kit 配件票")
        filename = None
        for ref in candidate.get("source_refs") or []:
            if not isinstance(ref, dict):
                continue
            if str(ref.get("sha256") or "").strip().lower() != sha:
                continue
            regions = ref.get("regions") or []
            kit_invoice_sheets = {
                str(r.get("sheet")) for r in regions
                if isinstance(r, dict)
                and str(r.get("role") or "").strip() == "kit_invoice"}
            if price_sheet not in kit_invoice_sheets \
                    or declaration_sheet not in kit_invoice_sheets:
                raise ValidationError(
                    f"price_sheet={price_sheet!r} 与 declaration_sheet="
                    f"{declaration_sheet!r} 必须同时存在于来源 {sha[:12]} 的 "
                    "kit_invoice 区域（sheet 名保留尾随空格逐字符匹配），"
                    "已拒绝")
            filenames = ref.get("filenames") or [ref.get("filename")]
            filename = str(filenames[0]) if filenames else None
            break
        if filename is None:
            raise ValidationError(
                f"来源 {sha[:12]} 不属于候选 {candidate_key} 的已确认资产，"
                "来源角色绑定范围越界，已拒绝")
        if candidate.get("invoice_source_roles") is not None:
            raise ValidationError(
                "该候选已存在 invoice_source_roles 绑定，不允许静默覆盖；"
                "如需变更请调整材料后重新分票确认")

        now = utc_now()
        binding = {
            "schema_version": 1,
            "binding_id": new_id("srole"),
            "mode": "kit_dual_invoice_allocated_final_v1",
            "candidate_key": candidate_key,
            "source_sha256": sha,
            "filename": filename,
            "price_sheet": price_sheet,
            "declaration_sheet": declaration_sheet,
            "price_policy": "kit_allocated_final_v1",
            "declaration_fields": ["spec"],
            "decision_mode": decision_mode,
            "actor": actor.strip(),
            "reason": reason.strip(),
            "batch_id": batch_id,
            "plan_id": str(base["id"]),
            "plan_version": int(base["version"]),
            "fingerprint": fingerprint,
            "created_at": now,
        }
        annotated = copy.deepcopy(preview)
        for cand in annotated.get("candidates", []):
            if str(cand.get("candidate_id")) == candidate_key:
                cand["invoice_source_roles"] = dict(binding)
                break
        version = int(base["version"]) + 1
        plan_id = new_id("plan")
        # 实际资产哈希复核 + 计划/指纹复核都在批次确认锁与同一事务边界内
        # 完成；任一不符整体拒绝、零写入。绝不只信 preview 引用。
        with self.batches._confirm_lock(batch_id):
            self._verify_asset_hash(batch_id, sha)
            with self.db.transaction() as conn:
                row = conn.execute(
                    "SELECT status, current_plan_id FROM mail_batches"
                    " WHERE id = ?",
                    (batch_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(batch_id)
                if row["status"] != "open":
                    raise ValidationError(
                        "批次已确认建票，方案已锁定，不能登记来源角色绑定")
                if str(row["current_plan_id"]) != str(base["id"]):
                    raise ValidationError(
                        "来源角色绑定所基于的方案版本已过期，请刷新后基于最新"
                        "方案重新登记")
                plan_row = conn.execute(
                    "SELECT source_fingerprint FROM batch_plan_versions"
                    " WHERE id = ?",
                    (base_plan_id,),
                ).fetchone()
                if plan_row is None or str(
                        plan_row["source_fingerprint"]) != fingerprint:
                    raise ValidationError(
                        "方案指纹不匹配：页面内容已过期或材料已变化，"
                        "请刷新后重新核对")
                self.batches._insert_plan_conn(
                    conn, batch_id=batch_id, plan_id=plan_id, version=version,
                    preview=annotated, assignments=assignments,
                    derived_from=str(base["id"]),
                    reason="双发票页来源角色绑定 "
                           f"{filename}/{price_sheet!r}+{declaration_sheet!r}",
                    actor=actor.strip(), now=now)
                self.batches._event_conn(
                    conn, batch_id, plan_id, "invoice_source_roles_bound",
                    actor=actor.strip(),
                    detail={"binding_id": binding["binding_id"],
                            "candidate_key": candidate_key,
                            "source_sha256": sha, "filename": filename,
                            "price_sheet": price_sheet,
                            "declaration_sheet": declaration_sheet,
                            "decision_mode": decision_mode,
                            "base_plan_id": str(base["id"]),
                            "base_version": int(base["version"])}, now=now)
        if self.logger:
            self.logger.info("invoice_source_roles_bound",
                             binding_id=binding["binding_id"],
                             batch_id=batch_id, candidate_key=candidate_key,
                             actor=actor)
        return {"binding": binding,
                "plan": self.batches.require_plan(plan_id)}

    # ------------------------------------------------------------------
    # 精确差价行逐票确认（A2 第六批：prefer_price_sheet_allocated_final_v1）
    # ------------------------------------------------------------------
    def apply_invoice_price_conflict_rows(
        self,
        batch_id: str,
        *,
        base_plan_id: str,
        candidate_key: str,
        source_sha256: str,
        price_sheet: str,
        declaration_sheet: str,
        rows: list[dict],
        actor: str,
        reason: str,
        decision_mode: str = "user_confirmed",
    ) -> dict:
        """对该票用户逐行确认的跨页差价行登记精确豁免（默认关闭窄豁免）。

        前置条件：候选已存在 ``invoice_source_roles`` 绑定（user_confirmed）
        且本方法绑定的 candidate/sha/两 sheet 必须与之逐字段一致；已登记过
        ``confirmed_price_conflict_rows`` 的候选显式拒绝（禁止静默覆盖）。
        与 :meth:`apply_invoice_source_roles` 同一确认锁、同一
        ``_verify_asset_hash`` 实际资产哈希复核、同一事务内状态/方案/指纹
        复核，并生成新的不可变 plan 版本（确认对象写入候选
        ``invoice_source_roles["confirmed_price_conflict_rows"]``，随确认
        快照进入执行期，由 confirmed_input / core api / kit_confirmed 三处
        共享纯函数重复核验后，解析期才按行豁免该行的跨页最终价差异）。
        身份字段/费用行/票面合计/公式链任一不符仍 fail-closed，绝不豁免。
        """
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("差价行确认必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("差价行确认必须填写可审计的理由 reason")
        if decision_mode != "user_confirmed":
            raise ValidationError(
                f"decision_mode {decision_mode!r} 非法（差价行确认仅支持 "
                "user_confirmed）")
        sha = str(source_sha256 or "").strip().lower()
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValidationError("source_sha256 必须是 64 位小写十六进制内容哈希")
        # sheet 名保留尾随空格原样（真实模板 "Invoice " 即如此），只拒绝
        # 空白/空串，绝不 strip 后再比对。
        if not isinstance(price_sheet, str) or not price_sheet.strip():
            raise ValidationError("price_sheet 必须是非空字符串")
        if not isinstance(declaration_sheet, str) \
                or not declaration_sheet.strip():
            raise ValidationError("declaration_sheet 必须是非空字符串")
        if price_sheet == declaration_sheet:
            raise ValidationError("price_sheet 与 declaration_sheet 不得为"
                                  "同一 sheet，已拒绝")
        if not isinstance(rows, list) or not rows \
                or any(not isinstance(item, dict) for item in rows):
            raise ValidationError("rows 必须是非空对象列表")
        seen_rows: set = set()
        normalized_rows: list[dict] = []
        for item in rows:
            row = item.get("row")
            if not (isinstance(row, int) and not isinstance(row, bool)
                    and row > 0):
                raise ValidationError("rows[].row 必须是严格正整数（非布尔）")
            if row in seen_rows:
                raise ValidationError(f"rows 内行号 {row} 重复，已拒绝")
            seen_rows.add(row)
            normalized: dict = {"row": row}
            for name in ("price_cells", "declaration_cells"):
                cells = item.get(name)
                if not isinstance(cells, (list, tuple)) \
                        or len(cells) != 2:
                    raise ValidationError(f"rows[].{name} 必须恰好 2 个坐标")
                normalized_cells = []
                for cell in cells:
                    text = str(cell or "").strip().upper()
                    if not _PRICE_CONFLICT_CELL_RE.match(text):
                        raise ValidationError(
                            f"rows[].{name} 含非法坐标 {cell!r}")
                    suffix = _PRICE_CONFLICT_CELL_ROW_RE.match(text).group(1)
                    if suffix != str(row):
                        raise ValidationError(
                            f"坐标 {text} 的行号后缀与 row={row} 不一致")
                    normalized_cells.append(text)
                if len(set(normalized_cells)) != 2:
                    raise ValidationError(f"rows[].{name} 两个坐标必须互异")
                normalized[name] = sorted(normalized_cells)
            normalized_rows.append(normalized)
        normalized_rows.sort(key=lambda entry: entry["row"])

        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ValidationError(
                f"批次状态 {batch['status']} 不允许登记差价行确认；已确认建票"
                "的批次不能事后补确认")
        base = self.batches.require_plan(base_plan_id)
        if str(base["batch_id"]) != batch_id:
            raise KeyError(base_plan_id)
        if str(base["id"]) != str(batch.get("current_plan_id")):
            raise ValidationError(
                "差价行确认所基于的方案版本已过期（已有更新版本），请刷新后"
                "基于最新方案重新登记")
        fingerprint = str(base["source_fingerprint"])
        preview = json.loads(str(base["preview_json"]))
        assignments = json.loads(str(base["assignments_json"]))

        candidates = {str(c.get("candidate_id")): c
                      for c in preview.get("candidates", [])}
        if candidate_key not in candidates:
            raise ValidationError(
                f"候选 {candidate_key!r} 不在当前方案中，不能跨票确认差价行")
        candidate = candidates[candidate_key]
        if candidate.get("kind") != "parts":
            raise ValidationError(
                f"候选 {candidate_key!r} 的 kind={candidate.get('kind')!r} 不是"
                "配件候选；差价行确认仅适用于 Health Care Kit 配件票")
        binding = candidate.get("invoice_source_roles")
        if not isinstance(binding, dict):
            raise ValidationError(
                "该候选不存在有效的 invoice_source_roles 来源角色绑定；"
                "差价行确认必须先完成用户确认的角色绑定，已拒绝")
        if binding.get("decision_mode") != "user_confirmed" \
                or candidate_key != binding.get("candidate_key") \
                or sha != binding.get("source_sha256") \
                or price_sheet != binding.get("price_sheet") \
                or declaration_sheet != binding.get("declaration_sheet"):
            raise ValidationError(
                "差价行确认的候选/来源哈希/两 sheet 必须与既有来源角色绑定"
                "逐字段一致，已拒绝（禁止跨票/换资产/换页绑定）")
        if binding.get("confirmed_price_conflict_rows") is not None:
            raise ValidationError(
                "该候选已登记 confirmed_price_conflict_rows 差价行确认，"
                "不允许静默覆盖；如需变更请调整材料后重新分票确认")
        filename = None
        for ref in candidate.get("source_refs") or []:
            if not isinstance(ref, dict):
                continue
            if str(ref.get("sha256") or "").strip().lower() != sha:
                continue
            filenames = ref.get("filenames") or [ref.get("filename")]
            filename = str(filenames[0]) if filenames else None
            break
        if filename is None or filename != binding.get("filename"):
            raise ValidationError(
                f"来源 {sha[:12]} 不属于候选 {candidate_key} 的已确认资产，"
                "或文件名与既有角色绑定不一致，差价行确认范围越界，已拒绝")

        now = utc_now()
        version = int(base["version"]) + 1
        plan_id = new_id("plan")
        confirmation = {
            "schema_version": 1,
            "confirmation_id": new_id("pconf"),
            "mode": INVOICE_PRICE_CONFLICT_ROWS_MODE,
            "candidate_key": candidate_key,
            "source_sha256": sha,
            "filename": filename,
            "price_sheet": price_sheet,
            "declaration_sheet": declaration_sheet,
            "decision_mode": "user_confirmed",
            "actor": actor.strip(),
            "reason": reason.strip(),
            "batch_id": batch_id,
            "base_plan_id": str(base["id"]),
            "base_plan_version": int(base["version"]),
            "plan_id": plan_id,
            "plan_version": version,
            "fingerprint": fingerprint,
            "rows": normalized_rows,
            "created_at": now,
        }
        annotated = copy.deepcopy(preview)
        for cand in annotated.get("candidates", []):
            if str(cand.get("candidate_id")) == candidate_key:
                cand["invoice_source_roles"]["confirmed_price_conflict_rows"] \
                    = dict(confirmation)
                break
        # 实际资产哈希复核 + 计划/指纹复核都在批次确认锁与同一事务边界内
        # 完成；任一不符整体拒绝、零写入。绝不只信 preview 引用。
        with self.batches._confirm_lock(batch_id):
            self._verify_asset_hash(batch_id, sha)
            with self.db.transaction() as conn:
                row = conn.execute(
                    "SELECT status, current_plan_id FROM mail_batches"
                    " WHERE id = ?",
                    (batch_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(batch_id)
                if row["status"] != "open":
                    raise ValidationError(
                        "批次已确认建票，方案已锁定，不能登记差价行确认")
                if str(row["current_plan_id"]) != str(base["id"]):
                    raise ValidationError(
                        "差价行确认所基于的方案版本已过期，请刷新后基于最新"
                        "方案重新登记")
                plan_row = conn.execute(
                    "SELECT source_fingerprint FROM batch_plan_versions"
                    " WHERE id = ?",
                    (base_plan_id,),
                ).fetchone()
                if plan_row is None or str(
                        plan_row["source_fingerprint"]) != fingerprint:
                    raise ValidationError(
                        "方案指纹不匹配：页面内容已过期或材料已变化，"
                        "请刷新后重新核对")
                self.batches._insert_plan_conn(
                    conn, batch_id=batch_id, plan_id=plan_id, version=version,
                    preview=annotated, assignments=assignments,
                    derived_from=str(base["id"]),
                    reason="精确差价行确认 "
                           f"{filename}/{price_sheet!r}+{declaration_sheet!r} "
                           "rows="
                           f"{[entry['row'] for entry in normalized_rows]}",
                    actor=actor.strip(), now=now)
                self.batches._event_conn(
                    conn, batch_id, plan_id,
                    "invoice_price_conflict_rows_confirmed",
                    actor=actor.strip(),
                    detail={"confirmation_id": confirmation["confirmation_id"],
                            "candidate_key": candidate_key,
                            "source_sha256": sha, "filename": filename,
                            "price_sheet": price_sheet,
                            "declaration_sheet": declaration_sheet,
                            "row_count": len(normalized_rows),
                            "decision_mode": "user_confirmed",
                            "base_plan_id": str(base["id"]),
                            "base_version": int(base["version"])}, now=now)
        if self.logger:
            self.logger.info("invoice_price_conflict_rows_confirmed",
                             confirmation_id=confirmation["confirmation_id"],
                             batch_id=batch_id, candidate_key=candidate_key,
                             actor=actor)
        return {"confirmation": confirmation,
                "plan": self.batches.require_plan(plan_id)}

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def get_review(self, review_id: str) -> Optional[dict]:
        row = self.db.fetchone(
            "SELECT * FROM source_reviews WHERE id = ?", (review_id,))
        return dict(row) if row is not None else None

    def reviews(self, batch_id: str,
                candidate_key: Optional[str] = None) -> list[dict]:
        if candidate_key is None:
            rows = self.db.fetchall(
                "SELECT * FROM source_reviews WHERE batch_id = ?"
                " ORDER BY created_at, rowid", (batch_id,))
        else:
            rows = self.db.fetchall(
                "SELECT * FROM source_reviews WHERE batch_id = ?"
                " AND candidate_key = ? ORDER BY created_at, rowid",
                (batch_id, candidate_key))
        return [dict(row) for row in rows]

    @staticmethod
    def approved_occurrences(candidate: dict) -> list[dict]:
        """提取候选 issue 上已审查的 occurrence（执行期复核用）。

        语义与 :func:`cater.core.residue.approved_residue_occurrences` 一致
        （单一可信定义在 core；此处仅转发保持模块 API 稳定）。
        """
        from cater.core.residue import approved_residue_occurrences
        return approved_residue_occurrences(candidate)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _verify_asset_hash(self, batch_id: str, sha: str) -> None:
        """重算批次资产的实际文件哈希并与审查绑定哈希比对。

        绝不只信 preview 里的来源引用：资产必须真实存在、位于批次资产
        目录内（受控路径）、且当前内容哈希与审查绑定一致；缺失/越界/
        被篡改一律拒绝（零写入）。
        """
        from pathlib import Path

        from .util import sha256_file

        row = self.db.fetchone(
            "SELECT filename, path FROM batch_assets"
            " WHERE batch_id = ? AND sha256 = ?",
            (batch_id, sha),
        )
        if row is None:
            raise ValidationError(
                f"来源 {sha[:12]} 不在批次资产中，审查绑定无效")
        path = Path(str(row["path"])).resolve()
        root = self.batches._assets_dir(batch_id).resolve()
        if root not in path.parents or not path.is_file():
            raise ValidationError("批次资产不可用（路径越界或文件缺失）")
        if sha256_file(path) != sha:
            raise ValidationError(
                f"批次材料 {row['filename']} 校验失败（内容已被篡改），"
                "审查绑定的是已确认内容，已拒绝")

    @staticmethod
    def _match_source(candidate: dict, sha: str,
                      sheet: str) -> Optional[str]:
        """确认 sha 属于候选 source_refs 且 sheet 在其 regions 内；
        返回规范化文件名（资产哈希由批次既有链路在审查/确认/执行时逐次
        复核，此处绑定 plan 内已确认的来源清单与区域）。"""
        for ref in candidate.get("source_refs") or []:
            if str(ref.get("sha256") or "").strip().lower() != sha:
                continue
            regions = ref.get("regions") or []
            if not any(isinstance(r, dict) and str(r.get("sheet")) == sheet
                       for r in regions):
                return None
            filenames = ref.get("filenames") or [ref.get("filename")]
            return str(filenames[0]) if filenames else None
        return None

    @staticmethod
    def _annotate_occurrences(preview: dict, candidate_key: str, *, code: str,
                              filename: str, sheet: str, cell: str,
                              review: Optional[dict]) -> int:
        """在 plan 预览副本上按 occurrence 精确匹配并附加 reviewed 元数据。

        返回匹配条数；review=None 时只做计数（预检）。同一 occurrence
        不重复审查；同一 issue 的不同 occurrence 可分别审查（精确批准
        只清除它批准的那个 occurrence）。"""
        matched = 0
        for candidate in preview.get("candidates", []):
            if str(candidate.get("candidate_id")) != candidate_key:
                continue
            for issue in candidate.get("issues") or []:
                if not isinstance(issue, dict) or issue.get("code") != code:
                    continue
                if not SourceReviewService._issue_matches(issue, filename,
                                                          sheet, cell):
                    continue
                reviewed = issue.setdefault("reviewed", [])
                if any(isinstance(r, dict) and r.get("review_id")
                       and str(r.get("sheet") or "") == sheet
                       and str(r.get("cell") or "").strip().upper() == cell
                       for r in reviewed):
                    continue  # 该 occurrence 已审查，不重复
                matched += 1
                if review is not None:
                    reviewed.append(dict(review))
        return matched

    @staticmethod
    def _issue_matches(issue: dict, filename: str, sheet: str,
                       cell: str) -> bool:
        for source in issue.get("sources") or []:
            if not isinstance(source, dict):
                continue
            if str(source.get("sheet")) != sheet:
                continue
            src_cell = str(source.get("cell") or "").strip().upper()
            src_file = str(source.get("filename") or "")
            if src_cell != cell:
                continue
            if src_file == filename:
                return True
            # 文件名以审查时规范化名为准；哈希绑定在 review 载荷里。
        return False
