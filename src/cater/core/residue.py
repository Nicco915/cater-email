"""窄范围残留审查的共享语义（plan/ai-integration 阶段 P2.5）。

用户明确批准的残留类别只有两类：旧 BL 页票号残留（STALE_BL_INVOICE）
与模板身份尾行残留（TEMPLATE_RESIDUE_ROWS）。金额/身份/数值冲突绝不
在此列。app（plan 版本登记/确认消费）与 core（执行期复核）共用本模块，
保证白名单与 occurrence 匹配语义只有一个可信定义。

审查元数据由可信服务端（app SourceReviewService）生成，随不可变 plan
版本进入确认快照：issue 保留事实，仅阻断属性经显式审批后消除；执行期
由核心按相同 occurrence 绑定重新核对，绝不信任请求自报状态。
"""
from __future__ import annotations

from typing import Any, Optional

# code -> approval_type 白名单（扩类别必须先经协调者与用户 Gate D 批准）。
REVIEWABLE_CODES = {
    "STALE_BL_INVOICE": "stale_bl_invoice",
    "TEMPLATE_RESIDUE_ROWS": "template_residue_rows",
}


def residue_review_meta(issue: dict) -> Optional[dict]:
    """提取 issue 上有效的窄范围审查元数据（无则返回 None）。

    有效性最低要求：review_id + code 与 issue 一致 + approval_type 命中
    白名单 + 精确 occurrence 绑定（filename/sheet/cell）。更完整的
    plan/fingerprint 绑定审计在 app 侧 plan 版本链中复核。
    """
    if not isinstance(issue, dict) or issue.get("code") not in REVIEWABLE_CODES:
        return None
    for reviewed in issue.get("reviewed") or []:
        if not isinstance(reviewed, dict):
            continue
        if not str(reviewed.get("review_id") or "").strip():
            continue
        if reviewed.get("code") != issue.get("code"):
            continue
        if reviewed.get("approval_type") != REVIEWABLE_CODES[issue["code"]]:
            continue
        if not str(reviewed.get("sheet") or "").strip() \
                or not str(reviewed.get("cell") or "").strip():
            continue
        return reviewed
    return None


def issue_blocking_after_review(issue: dict) -> bool:
    """阻断判定：白名单 code 且已有有效审查的 issue 不再阻断（事实保留）。"""
    if not issue.get("blocking", True):
        return False
    return residue_review_meta(issue) is None


def approved_residue_occurrences(candidate: dict) -> list[dict]:
    """从已确认候选 issues 提取全部已审查的精确 occurrence（执行期用）。"""
    approved: list[dict] = []
    for issue in candidate.get("issues") or []:
        meta = residue_review_meta(issue)
        if meta is None:
            continue
        approved.append({
            "code": issue.get("code"),
            "filename": meta.get("filename"),
            "sheet": meta.get("sheet"),
            "cell": str(meta.get("cell") or "").strip().upper(),
            "review_id": meta.get("review_id"),
            "actor": meta.get("actor"),
            "created_at": meta.get("created_at"),
        })
    return approved


def _issue_source_matches(issue: dict, occurrence: dict) -> bool:
    for source in issue.get("sources") or []:
        if not isinstance(source, dict):
            continue
        if str(source.get("sheet") or "") != str(occurrence.get("sheet") or ""):
            continue
        if str(source.get("cell") or "").strip().upper() != occurrence["cell"]:
            continue
        filename = str(source.get("filename") or "")
        if filename and occurrence.get("filename") \
                and filename != occurrence.get("filename"):
            continue
        return True
    return False


def apply_residue_reviews(issues: list, candidate: dict) -> list[dict]:
    """按已确认候选中的精确 occurrence 消除执行期再生的残留阻断。

    只处理白名单 code 的阻断 issue；匹配成功即置 blocking=False（事实与
    issue 完整保留），返回被消除的 occurrence 列表供审计。绝不触碰其它
    金额/身份/数值阻断。
    """
    approved = approved_residue_occurrences(candidate)
    cleared: list[dict] = []
    for issue in issues:
        if not isinstance(issue, dict) or not issue.get("blocking", True):
            continue
        if issue.get("code") not in REVIEWABLE_CODES:
            continue
        for occurrence in approved:
            if occurrence["code"] != issue.get("code"):
                continue
            if _issue_source_matches(issue, occurrence):
                issue["blocking"] = False
                issue["residue_review_id"] = occurrence["review_id"]
                cleared.append(occurrence)
                break
    return cleared
