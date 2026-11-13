"""服务端可信票域推导（plan/ai-integration 阶段 P3 契约修订 §1）。

候选的 ``source_refs`` 携带每个材料资产的 regions（sheet/role 等定位），
服务端据此建立 **(资产 sha256, sheet) 成对授权**——绝不把多资产的
sheet 名称汇总成全局集合做笛卡尔积：

- bundle 中一个区域仅当其来源 sha256 与 sheet 同时命中某对授权时才
  进入票域（同文件不同票的 region 由此隔离）；
- 候选无 region 信息/授权对为空：返回显式空集合——空 ``region_ids``
  在验证器语义是**拒绝全部访问**，不是未限制；
- 未知归属/incomplete 不自动扩大到整个文件；调用方（提交/登记/
  stage/confirm/执行重放）都用同一条推导路径。
"""
from __future__ import annotations

from typing import Any


def candidate_authorized_pairs(candidate: dict) -> dict[str, set]:
    """候选 source_refs → {sha256: set(sheet)} 成对授权（小写 sha）。"""
    pairs: dict[str, set] = {}
    for ref in (candidate or {}).get("source_refs") or []:
        if not isinstance(ref, dict):
            continue
        sha = str(ref.get("sha256") or "").strip().lower()
        if not sha:
            continue
        sheets = pairs.setdefault(sha, set())
        for region in ref.get("regions") or []:
            if not isinstance(region, dict):
                continue
            sheet = str(region.get("sheet") or "").strip()
            if sheet:
                sheets.add(sheet)
    return pairs


def authorized_ticket_scope(bundle, candidate: dict) -> dict:
    """从当前 bundle + 候选推导可信票域 trusted_scope（含 region_ids）。

    返回 ``{"source_ids": [...], "boundaries": {}, "region_ids": [...]}``；
    候选没有任何 (sha, sheet) 授权对时返回空集合（= 拒绝全部访问）。
    """
    pairs = candidate_authorized_pairs(candidate)
    source_ids: set = set()
    region_ids: list = []
    if pairs:
        for source in bundle.sources:
            sha = str(source.sha256 or "").strip().lower()
            allowed_sheets = pairs.get(sha)
            if not allowed_sheets:
                continue
            for region in bundle.regions:
                if region.source_id != source.source_id:
                    continue
                sheet = ""
                if region.kind == "sheet":
                    sheet = str((region.locator or {}).get("sheet")
                                or "").strip()
                if sheet and sheet in allowed_sheets:
                    source_ids.add(source.source_id)
                    region_ids.append(region.region_id)
    return {
        "source_ids": sorted(source_ids),
        "boundaries": {},
        "region_ids": sorted(set(region_ids)),
    }
