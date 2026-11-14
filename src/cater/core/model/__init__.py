"""模型建议 provider 抽象（plan/ai-integration 阶段 P3，contracts.md §5）。

公共导入面（后续阶段依赖，保持稳定）::

    from cater.core.model import (
        MODEL_ROLES, DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION,
        SEMANTIC_REVIEW, PROMPT_VERSIONS, PROMPT_TEMPLATES,
        ProviderRequest, ProviderResponse, ModelProvider, ModelProviderError,
        FakeModelProvider, build_prompt_request,
        validate_model_output, ModelOutputError,
        check_evidence_closure, redact_secrets, redact_tree,
        minimize_bundle, packet_closure, MinimizerError,
        MINIMIZER_VERSION,
    )

- 角色：``document_understanding`` / ``issue_explanation`` 开放；
  ``semantic_review`` 仅旁路预留（结果只记录与评测，绝不进业务路径）；
- provider 协议唯一入口 ``complete``，无 shell/SQL/发信/文件/数据库工具；
  fake provider 始终离线可用，无真实联网默认；
- 真实 provider 适配（供应商/端点/TLS/凭据/外发数据范围）属 Gate A
  待决项，本包只固定适配器契约。
"""
from .minimize import (CONTENT_INTEGRITY_VERSION, MINIMIZER_VERSION,
                       MinimizerError, minimize_bundle, packet_closure,
                       seal_packet)
from .output import (ModelOutputError, bounded_payload_summary,
                     check_evidence_closure, check_output_bounds,
                     redact_secrets, redact_tree, validate_model_output)
from .provider import (DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION, MODEL_ROLES,
                       PROMPT_TEMPLATES, PROMPT_VERSIONS, SEMANTIC_REVIEW,
                       FakeModelProvider, ModelProvider, ModelProviderError,
                       ProviderRequest, ProviderResponse, build_prompt_request)

__all__ = [
    "MODEL_ROLES", "DOCUMENT_UNDERSTANDING", "ISSUE_EXPLANATION",
    "SEMANTIC_REVIEW", "PROMPT_VERSIONS", "PROMPT_TEMPLATES",
    "ProviderRequest", "ProviderResponse", "ModelProvider",
    "ModelProviderError", "FakeModelProvider", "build_prompt_request",
    "validate_model_output", "ModelOutputError", "check_output_bounds",
    "check_evidence_closure", "redact_secrets", "redact_tree",
    "minimize_bundle", "packet_closure", "MinimizerError",
    "MINIMIZER_VERSION", "seal_packet", "CONTENT_INTEGRITY_VERSION",
    "bounded_payload_summary",
]
