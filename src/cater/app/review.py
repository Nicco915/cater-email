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
from typing import Any, Optional

from cater.core.residue import REVIEWABLE_CODES

from .batches import BatchService
from .db import Database
from .errors import ValidationError
from .util import new_id, utc_now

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
        sheet = str(sheet or "").strip()
        cell = str(cell or "").strip().upper()
        if not sheet or not cell:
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
