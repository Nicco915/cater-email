"""窄范围残留审查的共享语义（plan/ai-integration 阶段 P2.5）。

用户明确批准的残留类别只有两类：旧 BL 页票号残留（STALE_BL_INVOICE）
与模板身份尾行残留（TEMPLATE_RESIDUE_ROWS）。金额/身份/数值冲突绝不
在此列。app（plan 版本登记/确认消费）与 core（执行期复核）共用本模块，
保证白名单与 occurrence 匹配语义只有一个可信定义。

审查元数据由可信服务端（app SourceReviewService）生成，随不可变 plan
版本进入确认快照：issue 保留事实，仅阻断属性经显式审批后消除；执行期
由核心按相同 occurrence 绑定重新核对，绝不信任请求自报状态。

执行期有效性（P2 返工加固）：
- 审查必须绑定候选（candidate_key 与本票一致）与实际资产内容哈希
  （source_sha256 命中本票 source_refs 中同文件名的当前哈希）——
  资产被替换后旧审查绝不移植到新资产；
- 审查的 occurrence（filename/sheet/cell）必须是该 issue 自身的真实
  来源定位之一，不能凭空白名单元数据放行；
- 一个 issue 含多个来源 occurrence 时，全部 occurrence 都被精确批准
  才消除阻断（精确批准只清除它批准的那个 occurrence）。
"""
from __future__ import annotations

import re
from typing import Any, Optional

# code -> approval_type 白名单（扩类别必须先经协调者与用户 Gate D 批准）。
REVIEWABLE_CODES = {
    "STALE_BL_INVOICE": "stale_bl_invoice",
    "TEMPLATE_RESIDUE_ROWS": "template_residue_rows",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _issue_occurrences(issue: dict) -> list[dict]:
    """issue 来源的去重 occurrence 列表（filename/sheet/cell 三元组）。

    无 cell 的来源（如预览期整行残留）按 sheet+row 归一，绝不与带
    精确 cell 的 occurrence 混同。
    """
    seen: list[dict] = []
    for source in issue.get("sources") or []:
        if not isinstance(source, dict):
            continue
        occurrence = {
            "filename": str(source.get("filename") or ""),
            "sheet": str(source.get("sheet") or ""),
            "cell": str(source.get("cell") or "").strip().upper(),
            "row": source.get("row"),
        }
        if not occurrence["sheet"]:
            continue
        key = (occurrence["filename"], occurrence["sheet"],
               occurrence["cell"], occurrence["row"])
        if key not in {(o["filename"], o["sheet"], o["cell"], o["row"])
                       for o in seen}:
            seen.append(occurrence)
    return seen


def _occurrence_key(occurrence: dict) -> tuple:
    return (str(occurrence.get("filename") or ""),
            str(occurrence.get("sheet") or ""),
            str(occurrence.get("cell") or "").strip().upper())


def residue_review_metas(issue: dict) -> list[dict]:
    """提取 issue 上全部有效的窄范围审查元数据（无则返回空列表）。

    有效性要求：review_id + code 与 issue 一致 + approval_type 命中
    白名单 + 精确 occurrence 绑定（filename/sheet/cell 必须是该 issue
    自身的真实来源定位之一）+ 资产内容哈希绑定（64 位十六进制）。
    更完整的 plan/fingerprint 绑定审计在 app 侧 plan 版本链中复核。
    """
    if not isinstance(issue, dict) or issue.get("code") not in REVIEWABLE_CODES:
        return []
    issue_occurrences = {_occurrence_key(o) for o in
                         _issue_occurrences(issue)}
    valid: list[dict] = []
    for reviewed in issue.get("reviewed") or []:
        if not isinstance(reviewed, dict):
            continue
        if not str(reviewed.get("review_id") or "").strip():
            continue
        if reviewed.get("code") != issue.get("code"):
            continue
        if reviewed.get("approval_type") != REVIEWABLE_CODES[issue["code"]]:
            continue
        sha = str(reviewed.get("source_sha256") or "").strip().lower()
        if not _SHA256_RE.match(sha):
            continue
        if not str(reviewed.get("sheet") or "").strip() \
                or not str(reviewed.get("cell") or "").strip():
            continue
        # occurrence 绑定：审查的精确位置必须是该 issue 自身的真实来源
        # 定位之一（凭空白名单元数据不放行）。
        if _occurrence_key(reviewed) not in issue_occurrences:
            continue
        valid.append(reviewed)
    return valid


def residue_review_meta(issue: dict) -> Optional[dict]:
    """提取 issue 上有效的窄范围审查元数据（无则返回 None）。

    单一审查语义（issue_blocking_after_review 用）：任一有效审查即
    消除该 issue 的阻断属性；多来源 occurrence 的全覆盖语义见
    :func:`apply_residue_reviews`。
    """
    metas = residue_review_metas(issue)
    return metas[0] if metas else None


def issue_blocking_after_review(issue: dict) -> bool:
    """阻断判定：白名单 code 且全部来源 occurrence 都有有效审查的 issue
    不再阻断（事实保留）；部分覆盖保持阻断（精确批准只清除它批准的
    occurrence）。"""
    if not issue.get("blocking", True):
        return False
    if issue.get("code") not in REVIEWABLE_CODES:
        return True
    occurrences = _issue_occurrences(issue)
    if not occurrences:
        return True
    approved_keys = {_occurrence_key(m) for m in residue_review_metas(issue)}
    return not all(_occurrence_key(o) in approved_keys
                   for o in occurrences)


def approved_residue_occurrences(candidate: dict) -> list[dict]:
    """从已确认候选 issues 提取全部已审查的精确 occurrence（执行期用）。

    除 issue 级有效性外，还复核候选绑定与资产绑定：审查的
    candidate_key 必须与本票一致；审查的 source_sha256 必须命中本票
    source_refs 中同文件名的当前资产哈希——资产内容变化后旧审查自动
    失效，绝不移植。
    """
    candidate_key = str(candidate.get("candidate_id") or "")
    sha_by_filename: dict[str, str] = {}
    for ref in candidate.get("source_refs") or []:
        if not isinstance(ref, dict):
            continue
        filenames = ref.get("filenames") or [ref.get("filename")]
        sha = str(ref.get("sha256") or "").strip().lower()
        for name in filenames:
            if name and sha:
                sha_by_filename[str(name)] = sha
    approved: list[dict] = []
    for issue in candidate.get("issues") or []:
        for meta in residue_review_metas(issue):
            if candidate_key and str(meta.get("candidate_key") or "") \
                    != candidate_key:
                continue  # 审查绑定别票，绝不移植到本票
            filename = str(meta.get("filename") or "")
            if filename and sha_by_filename.get(filename) != \
                    str(meta.get("source_sha256") or "").strip().lower():
                continue  # 资产内容已变化，旧审查失效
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
        if not filename or not occurrence.get("filename") \
                or filename != occurrence.get("filename"):
            continue
        return True
    return False


def apply_residue_reviews(issues: list, candidate: dict) -> list[dict]:
    """按已确认候选中的精确 occurrence 消除执行期再生的残留阻断。

    只处理白名单 code 的阻断 issue；issue 的全部来源 occurrence 都被
    精确批准才置 blocking=False（事实与 issue 完整保留），返回被消除
    的 occurrence 列表供审计——精确批准只清除它批准的那个 occurrence，
    多来源 occurrence 未全覆盖时阻断保持。绝不触碰其它金额/身份/数值
    阻断。
    """
    approved = approved_residue_occurrences(candidate)
    cleared: list[dict] = []
    for issue in issues:
        if not isinstance(issue, dict) or not issue.get("blocking", True):
            continue
        if issue.get("code") not in REVIEWABLE_CODES:
            continue
        issue_occurrences = _issue_occurrences(issue)
        if not issue_occurrences:
            continue
        matched: list[dict] = []
        covered = True
        for occurrence in issue_occurrences:
            hit = next(
                (a for a in approved
                 if a["code"] == issue.get("code")
                 and _occurrence_key(a) == _occurrence_key(occurrence)),
                None)
            if hit is None:
                covered = False
                break
            matched.append(hit)
        if not covered:
            continue
        issue["blocking"] = False
        issue["residue_review_id"] = matched[0]["review_id"]
        cleared.extend(matched)
    return cleared
