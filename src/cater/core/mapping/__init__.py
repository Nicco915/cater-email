"""受控映射公共入口（plan/ai-integration 阶段 P1，contracts.md §2/§3）。

稳定导入面（后续阶段依赖）：

- :class:`MappingProposal` / :func:`parse_proposal` /
  :class:`ProposalSchemaError` / ``FORBIDDEN_KEYS``
- :class:`ValidationResult` / :class:`Check` / :func:`validate_mapping`
- :func:`build_standard_records` / :class:`MappingRejectedError`
- :func:`get_profile` / ``PROFILES``
- 常量 ``SCHEMA_VERSION`` / ``VALIDATOR_VERSION``

JSON 契约与 check 语义见 docs/evidence-and-mapping.md §2/§3。
"""
from .adapter import (ADAPTER_SCHEMA_VERSION, MappingRejectedError,
                      build_standard_records)
from .engine import (RESULT_SCHEMA_VERSION, VALIDATOR_VERSION, Check,
                     ValidationResult, validate_mapping)
from .frozen import (FROZEN_BLOCK_SCHEMA_V3, FROZEN_MAPPING_SCHEMA,
                     FrozenMappingError, adapter_result_digest,
                     build_frozen_block, build_frozen_block_v3,
                     compute_mapping_digest, compute_origin_mapping_digest,
                     profile_definition_digest,
                     validate_frozen_block_structure)
from .profiles import (PROFILES, detect_profiles, get_profile,
                       profile_catalog_digest)
from .proposal import (FORBIDDEN_KEYS, SCHEMA_VERSION, MappingProposal,
                       ProposalSchemaError, parse_proposal)
from .scope import authorized_ticket_scope, candidate_authorized_pairs

__all__ = [
    "SCHEMA_VERSION", "VALIDATOR_VERSION", "RESULT_SCHEMA_VERSION",
    "ADAPTER_SCHEMA_VERSION",
    "FROZEN_MAPPING_SCHEMA", "FROZEN_BLOCK_SCHEMA_V3", "FrozenMappingError",
    "build_frozen_block", "build_frozen_block_v3",
    "compute_mapping_digest", "compute_origin_mapping_digest",
    "adapter_result_digest",
    "profile_definition_digest", "validate_frozen_block_structure",
    "authorized_ticket_scope", "candidate_authorized_pairs",
    "MappingProposal", "parse_proposal", "ProposalSchemaError",
    "FORBIDDEN_KEYS",
    "ValidationResult", "Check", "validate_mapping",
    "build_standard_records", "MappingRejectedError",
    "PROFILES", "get_profile", "detect_profiles", "profile_catalog_digest",
]
