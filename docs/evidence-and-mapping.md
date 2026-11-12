# 证据与受控映射设计说明（P1）

实现范围：plan/ai-integration 阶段 P1.1–P1.5（README §46–53）与
contracts.md §1–§3。代码：`src/cater/core/evidence/`、
`src/cater/core/mapping/`，唯一既有文件改动是
`parsing/workbook.py`（只读暴露 xls 合并区域，向后兼容）。

## 1. EvidenceBundle（contracts.md §1）

- 提取入口：`extract_workbook(path)`、`extract_mail_html(html,
  message_id=…)`、`extract_mail_text(text, message_id=…)`；容量上限
  经 `WorkbookLimits` / `MailLimits` 配置。
- **稳定 ID**：`bundle_id`/`region_id`/`evidence_id` 全部由
  源内容 sha256 + 定位 + 提取器版本派生（`stable_id`），同一文件同一
  提取器版本重放必得相同引用；不使用随机 UUID。`bundle.digest()` 是
  规范化 JSON 的 sha256，绑定全部源哈希、定位与提取器版本。
- **原值保真**：保留 `raw_type`（string/number/date/bool/error/blank）
  与 `raw_value`；标识符前导零按字符串保留，不做“看起来像数字”的转换；
  xlsx 公式记录文本（`formula`）与缓存状态（`cached_value`/
  `cache_present`，缺失即 `False`），不执行任何公式/宏；xls 与正文
  无公式信息，`formula_info=False`、`cache_present=None`。
- **定位**：工作簿 `sheet`+A1 cell；正文表格 `table`/`row`/`col`（1 基）
  与合并跨度（`merges`）；正文文本按原始行号。引用区（历史回复）表格
  与嵌套表不单独提取。
- **完整性**：`coverage.complete` + `incomplete_reasons`
  （TRUNCATED_SHEETS/ROWS/CELLS/TEXT）；超限截断的 bundle 可查看，
  但映射验证一律阻断（`COVERAGE_COMPLETE`）。
- **反序列化**：`load_bundle` 严格校验——未知版本/字段、非法引用、
  `bundle_id`/`digest` 与内容派生值不符（伪造）即拒绝
  （`BundleSchemaError`）。

## 2. MappingProposal（contracts.md §2）

`parse_proposal` 严格解析，任何结构问题收集全部原因后抛
`ProposalSchemaError`：

- 仅允许枚举操作：`cell`（A1 或 row/col）、`column`
  （`index` 或语义 `header` 文本 + `header_row`）、`identity_links`、
  `profile_refs`（仅注册表中的代码 profile）、带理由的 `exclusions`
  （仍需独立 review）。**没有任何任意表达式/公式/代码/SQL/文件路径
  入口**——未知 `op.kind` 一律拒绝。
- 行范围仅 `explicit{first,last}` 与 `after_header{header_row,
  stop_at: total|end}`；行数、字符串长度、行号都有显式上限；
  `bool` 不被当作 `int`。
- 审批伪造防线：`approved/ready/actor/reviewer/ignore_blocking/
  final_output/value_override/review` 等字段出现在提案任何层级即
  整体拒绝（`FORBIDDEN_KEYS`）。`confidence` 仅展示，边界 [0,1]，
  不决定放行。
- `candidate_scope.source_ids` 必须是非空 `src_` 引用数组；模型不能
  提供任意磁盘路径，sources 由系统分配。

## 3. ValidationResult / Check（contracts.md §3）

`validate_mapping(bundle, proposal)` 不盲信提案取值：所有操作在
证据束上重新解析，产出逐条 check（`rule_id`/`rule_version`/`status`/
`blocking`/`scope`/`expected`/`observed`/`evidence_refs`/`reason`/
`action`）。任何 blocking 失败即不可适配。

| check | 阻断 | 防线 |
|---|---|---|
| SCHEMA_VALID | 是 | 未知字段/操作/版本、审批伪造 |
| BUNDLE_DIGEST | 是 | 提案与证据束摘要不符（伪造/过期） |
| REFS_EXIST | 是 | 引用不存在的证据/区域/来源 |
| SCOPE_SOURCES | 是 | 操作触碰 candidate_scope 之外来源（跨票） |
| COVERAGE_COMPLETE | 是 | 截断区域不得作为完整性交付依据 |
| PROFILE_KNOWN | 是 | 未知 profile（模型不能自带计算逻辑） |
| REFS_RESOLVE | 是 | 空单元格引用、表头缺失/多候选冲突 |
| FORMULA_CACHE | 是 | 缓存缺失公式被当作取值依据 |
| ROW_COVERAGE | 是 | 明细区（含声明范围之下到 TOTAL 前）有内容但未归属/未排除行 |
| EXCLUSIONS_REVIEW | 是 | 提案排除声明未经独立 review（P2 接入） |
| DUPLICATE_IDENTITY | 默认是 | 重复身份值；声明 `row_keyed` 后放行并记录 |
| IDENTITY_LINK | 是 | 关联两端规范化身份集合不一致/区域不符 |
| FIELD_TYPES | 是 | profile 必填缺失、数值字段不可解析 |

重复料号（E 初审关注点）：默认阻断；确认真实多行后提案声明
`identity_strategy="row_keyed"`，验证放行（非阻断记录），适配器按
物理行产出 `record_key`（如 `0P1` 与 `0P1#row9`），绝不按料号
dict 压缩丢行。

## 4. 标准记录适配器（P1.5）

`build_standard_records(bundle, proposal, validation=None)`：
validation 有 blocking 失败即抛 `MappingRejectedError`；通过在证据束
上重新解析产出 JSON（schema_version=1）：

```
{adapter, adapter_version, bundle_id, bundle_digest, proposal_id,
 result_id, records: [{record_key, row,
   fields: {name: {raw, value, sources: [{sheet/cell 或 table/row/col
     或 line, evidence_id}]}}}], issues: []}
```

- 数值字段经 `Decimal` 规范化（复用 `to_decimal`，千分位/货币符号
  清洗沿用既有规则）；标识符经 `normalize_identifier` 保留前导零；
  标量 `cell` 映射广播到全部记录。
- 代码实现的复核示例：数量×单件重 ≈ 总净重（`decimals_close`、
  `MAX_DP_WEIGHT`），不符即拒绝（`NET_WEIGHT_MISMATCH`）。
- 输出是后续确认/执行阶段（P2+）的消费契约；不包含审批语义，
  本阶段不做 registry/快照/落库。

## 5. 公共导入面（后续阶段依赖，保持稳定）

```python
from cater.core.evidence import (EvidenceBundle, EvidenceCell, Region,
    SourceManifest, load_bundle, BundleSchemaError, WorkbookLimits,
    extract_workbook, MailLimits, extract_mail_html, extract_mail_text)
from cater.core.mapping import (MappingProposal, parse_proposal,
    ProposalSchemaError, ValidationResult, Check, validate_mapping,
    build_standard_records, MappingRejectedError, PROFILES, get_profile)
```

## 6. 已知限制（如实声明）

- 表头候选是启发式定位候选，不构成“这就是表头”的事实；语义列定位
  由映射的 `header` 引用在验证期复核。
- 排除（exclusions）本阶段一律阻断等待 review；review 对象与
  registry 在 P2 实现。
- profile 目前只有 `parts_invoice_v1`；整机/kit profile 随 P2 需求
  注册。
- 普通 append-only 审计不等于防 DB 管理员篡改（contracts §5），
  本阶段不冒称不可篡改。
- E 初审指出的既有配件 override `record_map` 按料号压缩重复行的
  风险属于旧解析路径，不在 P1 修复范围（已按协调者指示仅报告，
  新映射路径不继承该模式）。

## 7. 测试

`tests/core/test_evidence_*.py`、`tests/core/test_mapping_*.py`
共 72 例，全部合成输入（临时目录生成工作簿/HTML，含 tests/fixtures
下既有合成 xls）。覆盖：稳定 ID 重放、digest 伪造拒绝、截断标记、
公式缓存、合并区域、移列/双行表头/表头多候选、丢行、重复料号、
跨票越域、关联不符、类型检查、未知 profile、任意表达式拒绝、
审批伪造拒绝、适配行身份/前导零/复核拒绝。本 worktree 无商业
input/database 夹具，既有真实样例测试按基线缺失跳过/失败（与
E 树相同的已记录基线限制）；最终全套由协调者在主机核验。
