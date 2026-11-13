"""provider 中性接口与离线 fake provider（plan/ai-integration 阶段 P3.1/P3.5，
contracts.md §5）。

- 模型角色只开放 ``document_understanding`` / ``issue_explanation``；
  ``semantic_review`` 仅是旁路预留接口，结果永不进入业务路径；
- :class:`ModelProvider` 协议只有一个 :meth:`complete` 调用，输入是**已最小化、
  已脱敏**的数据化证据 + 版本化提示模板引用；provider 没有任何 shell/SQL/
  发信/文件/数据库工具，也没有网络义务；
- :class:`FakeModelProvider` 始终离线可用（无真实联网默认），响应由调用方
  脚本化，逐请求记录调用，供作业层测试与 shadow 旁路使用；
- 真实 provider 适配（端点/TLS/凭据/外发数据范围）属 Gate A 待决项：本模块
  只固定**适配器必须满足的契约**，不选择供应商、不实现默认外联。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol

# 模型角色（contracts.md §5）。semantic_review 仅旁路预留：结果只能被记录
# 与评测，绝不驱动业务字段、审批或执行。
MODEL_ROLES = ("document_understanding", "issue_explanation", "semantic_review")
DOCUMENT_UNDERSTANDING = "document_understanding"
ISSUE_EXPLANATION = "issue_explanation"
SEMANTIC_REVIEW = "semantic_review"

# 提示模板版本（P3.3：提示模板版本化，输出严格 schema）。模板正文在本模块
# 以常量形式版本化保存；版本变更必须显式递增并保留旧版本号不可复用。
PROMPT_VERSIONS = {
    DOCUMENT_UNDERSTANDING: 1,
    ISSUE_EXPLANATION: 1,
    SEMANTIC_REVIEW: 1,
}

# 提示模板正文（版本化）。真实 provider 接入时按版本选择发送；fake provider
# 原样忽略正文但保留版本号留痕。模板明确要求：只输出严格 schema JSON、
# 不得携带审批/工具/路径/代码请求、证据引用必须来自给定闭包。
PROMPT_TEMPLATES = {
    (DOCUMENT_UNDERSTANDING, 1): (
        "你是出口单证的结构理解助手。基于给定的最小化证据（工作簿单元格/"
        "正文表格，含来源定位与证据ID），提出一个映射提案：只允许 cell/column"
        " 声明式引用、identity_links、已实现 profile 选择；引用必须落在给定"
        "证据闭包内；输出严格 MappingProposal JSON schema；不得包含任何审批"
        "字段、工具请求、文件路径、代码或 SQL。无法确定时输出 "
        "unresolved_questions，不要猜测。"
    ),
    (ISSUE_EXPLANATION, 1): (
        "你是出口单证问题的解释助手。基于给定的问题列表（code/record_key/"
        "field/message/来源），为每个问题给出简明业务解释与建议动作。输出严格"
        " explanations JSON schema；解释只是建议，不构成放行或审批；不得请求"
        "工具、路径、代码执行或数据写入。"
    ),
    (SEMANTIC_REVIEW, 1): (
        "旁路语义抽检（结果永不进入业务路径）。基于给定证据输出 reviews JSON"
        " schema 的观察与疑问；不得给出审批、放行、阻断状态变更或工具请求。"
    ),
}


class ModelProviderError(RuntimeError):
    """provider 调用失败（不可用/超时/协议错误）；作业层据此重试。"""


@dataclass(frozen=True)
class ProviderRequest:
    """发给 provider 的最小化请求（已脱敏、无秘密、无路径）。"""

    role: str
    prompt_version: int
    prompt_text: str
    input: dict                       # 最小化证据/问题快照（JSON 安全）
    constraints: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "prompt_version": self.prompt_version,
            "prompt_text": self.prompt_text,
            "input": self.input,
            "constraints": self.constraints,
        }


@dataclass(frozen=True)
class ProviderResponse:
    """provider 结构化响应（payload 仍需严格 schema 校验，见 output.py）。"""

    payload: dict                     # 候选输出（严格 schema，未经验证）
    model_id: str = "unknown"
    revision: Optional[str] = None
    tokens_used: int = 0
    latency_ms: int = 0


class ModelProvider(Protocol):
    """provider 中性协议：唯一入口 complete，无工具、无网络义务。

    真实适配器（Gate A 后实现）必须：只在配置允许的服务地址通信、只发送
    请求内已最小化的数据、凭据只从主机环境加载且绝不写入请求留痕之外；
    适配器自身负责超时与重试预算，作业层只依赖本协议的异常语义。
    """

    provider_id: str

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        ...

    def close(self) -> None:
        ...


class FakeModelProvider:
    """离线脚本化 provider：零网络、确定性、逐请求留痕。

    ``handler`` 收到 :class:`ProviderRequest` 返回 payload dict；
    抛异常即模拟 provider 失败（作业层重试路径）。缺省 handler 返回
    ``{"unresolved_questions": [...]}`` 风格的空提案骨架——仍须过严格
    schema 校验，fake 不豁免任何验证。
    """

    def __init__(self, handler: Optional[Callable[[ProviderRequest], dict]] = None,
                 *, provider_id: str = "fake", model_id: str = "fake-model",
                 revision: str = "v1") -> None:
        self.provider_id = provider_id
        self.model_id = model_id
        self.revision = revision
        self._handler = handler
        self.calls: list[ProviderRequest] = []
        self.closed = False

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        if self.closed:
            raise ModelProviderError("fake provider 已关闭")
        self.calls.append(request)
        if self._handler is not None:
            payload = self._handler(request)
            if not isinstance(payload, dict):
                raise ModelProviderError(
                    "fake handler 必须返回 dict payload")
        else:
            payload = {
                "schema_version": 1,
                "proposal_id": "fake-unresolved",
                "bundle_id": request.constraints.get("bundle_id", "eb_" + "0" * 24),
                "bundle_digest": request.constraints.get("bundle_digest",
                                                         "0" * 64),
                "candidate_scope": {
                    "kind": "unknown",
                    "source_ids": list(
                        request.constraints.get("source_ids") or []),
                },
                "region_refs": [],
                "field_mappings": [{
                    "field": "qty",
                    "role": "detail",
                    "op": {"op": "column",
                           "region": request.constraints.get("region_ref", ""),
                           "column": {"kind": "index", "index": 1},
                           "rows": {"kind": "explicit", "first": 2,
                                    "last": 2}},
                }],
                "profile_refs": [],
                "evidence_refs": [],
                "unresolved_questions": [{
                    "question": "fake provider 未配置 handler，无法提出映射",
                    "evidence_refs": [],
                }],
            }
        return ProviderResponse(payload=payload, model_id=self.model_id,
                                revision=self.revision,
                                tokens_used=len(str(payload)) // 4,
                                latency_ms=1)

    def close(self) -> None:
        self.closed = True


def build_prompt_request(*, role: str, minimized: dict,
                         constraints: Optional[dict] = None) -> ProviderRequest:
    """按角色组装版本化提示请求（模板版本必须已注册）。"""
    if role not in MODEL_ROLES:
        raise ModelProviderError(f"未知模型角色：{role!r}")
    version = PROMPT_VERSIONS[role]
    template = PROMPT_TEMPLATES.get((role, version))
    if template is None:
        raise ModelProviderError(f"角色 {role} 缺提示模板 v{version}")
    return ProviderRequest(
        role=role, prompt_version=version, prompt_text=template,
        input=minimized,
        constraints=dict(constraints or {}),
    )
