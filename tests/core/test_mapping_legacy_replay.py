"""已验收旧 v2 冻结块的**真实重放**（非重新 stage）。

协调者在尚未应用 E.4 NEG-2 修复的已验收 main 上生成两份纯合成 schema2
冻结块（普通 parts 与 allocated kit），源字节与块原样保存；本测试只读
这些不可变字节，按记录中的相对 source path 重新提取证据束，再以新代码
重跑 validate_mapping + build_standard_records，逐项核对：

- 源 xlsx sha256 / legacy.json sha256 与归档一致（不重新生成）；
- bundle_id / bundle_digest 重提取后一致；
- validation 非阻断，result_id / adapter 结果逐字节一致；
- ``adapter_result_digest`` 与 ``mapping_digest`` 重算与 pin 一致；
- profile 版本与语义定义摘要仍与当前代码一致（无静默 pin 漂移）。

这证明新语义只收紧错误载荷，不改变已证明合法旧档的重放摘要/结果。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cater.core.evidence import extract_workbook
from cater.core.mapping import (VALIDATOR_VERSION, build_standard_records,
                                get_profile, validate_mapping)
from cater.core.mapping.adapter import ADAPTER_SCHEMA_VERSION
from cater.core.mapping.frozen import (adapter_result_digest,
                                       compute_mapping_digest,
                                       profile_definition_digest,
                                       validate_frozen_block_structure)

FIXTURES = Path(__file__).resolve().parents[1] / \
    "fixtures" / "legacy_v2_synthetic_xvxfj7fb"

# 归档时的原始字节摘要（与主树 runtime 合成目录逐字节一致）；任何重生成
# 都会改变这些值并在测试中暴露。
_RECORDED = {
    "parts": {
        "source": "a32f39e0013366c86963cb997f678e009c7e69b02ab75b54a87f30e9ccf02b18",
        "legacy": "42c1604e9ea939efd0e4c7dd854bcf10495828b349b587b59f049a4c65a57cdf",
    },
    "kit": {
        "source": "01b706de700b93e73429fe88d0110aa0ad413c00f7f6902625e24cac85c91a3b",
        "legacy": "0a966fe417be919ddc4cab7f54acb70ab46c128d4bb1a026a1b227af872dcbef",
    },
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", ["parts", "kit"])
def test_legacy_v2_frozen_block_replays_byte_identically(name):
    base = FIXTURES / name
    legacy_path = base / "legacy.json"
    assert _sha256(legacy_path) == _RECORDED[name]["legacy"]
    fixture = json.loads(legacy_path.read_text(encoding="utf-8"))
    source = fixture["sources"][0]
    source_path = base / source["path"]
    assert _sha256(source_path) == _RECORDED[name]["source"] == \
        source["sha256"]
    block = fixture["mapping"]
    validate_frozen_block_structure(block)

    # profile pin 必须仍是当前实现的同名同版本同语义摘要；旧块不得静默
    # 迁移到新语义。
    profile = get_profile(block["profile"]["name"])
    assert profile["name"] == block["profile"]["name"]
    assert profile["version"] == block["profile"]["version"]
    assert profile_definition_digest(profile) == \
        block["profile"]["definition_digest"]
    assert str(VALIDATOR_VERSION) == block["validator_version"] == "2"
    assert int(ADAPTER_SCHEMA_VERSION) == int(block["adapter_version"])

    bundle = extract_workbook(str(source_path),
                              filename=str(source["filename"]))
    assert bundle.bundle_id == block["proposal"]["bundle_id"]
    assert bundle.digest() == block["proposal"]["bundle_digest"]

    validation = validate_mapping(
        bundle, block["proposal"], trusted_scope=block["trusted_scope"])
    assert not validation.blocking, [
        (c.rule_id, c.observed) for c in validation.checks
        if c.status == "fail"]

    result = build_standard_records(
        bundle, block["proposal"], trusted_scope=block["trusted_scope"])
    assert result == fixture["adapter_result"]
    assert adapter_result_digest(result) == block["adapter_result_digest"]
    assert validation.result_id == result["result_id"]
    assert result["result_id"] == fixture["adapter_result"]["result_id"]

    mapping_digest = compute_mapping_digest(
        adapter_result=result, proposal=block["proposal"],
        rule_key=block["rule"]["key"], rule_version=block["rule"]["version"],
        profile=profile, validator_version=block["validator_version"],
        extractor_version=block["extractor_version"],
        adapter_version=block["adapter_version"])
    assert mapping_digest == block["mapping_digest"]
