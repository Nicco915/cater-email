"""P3 前（已验收 P2 代码，main@76b55ed）真实生成的 schema=2 冻结块重放兼容。

协调者提供的纯合成档案（tests/fixtures/model_p3_v2_compat/，授权只读复制）：
普通 parts 与 allocated kit 两套 rule origin v2 块 + 未改字节的源 xlsx。
验收口径：新代码重放必须复核通过且重算 mapping_digest 与记录值
**逐字节一致**（v2 摘要算法/旧 pin 语义不得被 P3 变更漂移）；
旧块无 region_ids（缺失=旧语义：整表票域），不得被新检查误拒。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cater.core.api import ConfirmedInputError, _verify_frozen_mapping

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" \
    / "model_p3_v2_compat"


def _load(name: str):
    data = json.loads((FIXTURE_DIR / name / "legacy.json").read_text(
        encoding="utf-8"))
    sources = [dict(s, path=str(FIXTURE_DIR / name / s["path"]))
               for s in data["sources"]]
    return data, sources


@pytest.mark.parametrize("name", ["parts", "kit"])
def test_legacy_v2_block_replays_with_identical_digest(name):
    data, sources = _load(name)
    block = data["mapping"]
    assert block["schema_version"] == 2
    assert block["rule"]["key"].startswith("legacy_")
    assert "origin" not in block  # v2 块来源互斥：顶层 rule
    # 旧语义：trusted_scope 无 region_ids（缺失=整表票域，不拒绝）
    assert "region_ids" not in block["trusted_scope"]

    result = _verify_frozen_mapping(block, sources)
    assert result["verified"] is True
    assert result["schema_version"] == 2
    assert result["origin"] is None
    assert result["rule"] == block["rule"]
    assert result["trusted_scope_enforced"] is True
    assert result["mapping_digest"] == block["mapping_digest"]
    assert result["record_count"] == len(data["adapter_result"]["records"])


def test_legacy_v2_block_rejects_tampered_digest():
    data, sources = _load("parts")
    tampered = json.loads(json.dumps(data["mapping"]))
    tampered["mapping_digest"] = "0" * 64
    with pytest.raises(ConfirmedInputError, match="摘要重算不符"):
        _verify_frozen_mapping(tampered, sources)


def test_legacy_v2_block_rejects_v3_origin_field():
    data, sources = _load("parts")
    forged = json.loads(json.dumps(data["mapping"]))
    forged["origin"] = {"kind": "proposal", "proposal_id": "prop_fake"}
    with pytest.raises(ConfirmedInputError, match="来源互斥"):
        _verify_frozen_mapping(forged, sources)
