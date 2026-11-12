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
- **定位**：工作簿 `sheet`+A1 cell；正文表格 `table`/`row`/`col`（1 基，
  逻辑网格坐标）与合并跨度（`merges`）；正文文本按原始行号。引用区
  （历史回复）表格与嵌套表不单独提取；引用区被跳过时覆盖状态显式
  记 `QUOTED_OMITTED`（`complete=False`），不暗示整封邮件全覆盖。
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

`validate_mapping(bundle, proposal, *, trusted_scope=None)` 不盲信提案
取值：所有操作在证据束上重新解析，产出逐条 check（`rule_id`/
`rule_version`/`status`/`blocking`/`scope`/`expected`/`observed`/
`evidence_refs`/`reason`/`action`）。任何 blocking 失败即不可适配。
`trusted_scope`（可选）是可信调用方允许的票域来源集合：candidate_scope
由模型声明，模型自行扩大 source_ids 不构成授权；应用接线前必须由
可信调用方提供。

| check | 阻断 | 防线 |
|---|---|---|
| SCHEMA_VALID | 是 | 未知字段/操作/版本、审批伪造 |
| BUNDLE_DIGEST | 是 | 提案与证据束摘要不符（伪造/过期） |
| GLOBAL_COVERAGE | 是 | 全局 incomplete（max_sheets/值截断等）fail closed |
| TRUSTED_SCOPE | 是（提供时） | candidate_scope 越出可信调用方票域 |
| REFS_EXIST | 是 | 引用不存在的证据/区域/来源 |
| SCOPE_SOURCES | 是 | 操作触碰 candidate_scope 之外来源（跨票） |
| COVERAGE_COMPLETE | 是 | 截断区域不得作为完整性交付依据 |
| PROFILE_KNOWN | 是 | 必须恰好一个已实现 profile、参数在受控白名单内 |
| REFS_RESOLVE | 是 | 空单元格引用、表头缺失/多候选冲突 |
| FORMULA_CACHE | 是 | 缓存缺失公式被当作取值依据 |
| HEADER_BOUNDARY | 是 | 声明的表头行必须经过程序验证（文本为主、无消费身份值、早于明细行）；未通过即阻断 |
| ROW_COVERAGE | 是 | 可信明细边界（验证表头行/全区域回退、TOTAL 结束）内有内容但未归属/未排除行 |
| TOTAL_CONSISTENCY | 是 | TOTAL 行数量列与明细合计独立核对，不符即阻断 |
| EXCLUSIONS_REVIEW | 是 | 提案排除声明未经独立 review（P2 接入） |
| DUPLICATE_IDENTITY | 默认是 | 重复身份值；声明 `row_keyed` 后放行并记录 |
| IDENTITY_LINK | 是 | 真实 join：按身份保序配对，集合/数量不一致、重复身份值（含相等多重性）即拒绝 |
| FIELD_TYPES | 是 | 逐身份行必填 + 数值 finite/合理量级（≤1e15、指数 [-50,15]，拒 NaN/Inf/bool/微小指数） |

覆盖边界（第二轮返工加固）：ROW_COVERAGE 的可信下界只来自
**程序验证通过**的声明表头行（`_verify_header_row`：≥2 非空、文本
多于数值、不含已消费身份值、且早于明细行）。伪造表头（把数据行
声明为 header）在此被拦下；未通过/未声明任何表头行时，唯一可信
解释是全区域逐行覆盖——模型把 first/last 裁成 9..9 丢下第 8 行
内容仍被检出并阻断。可信上界为区域已用行；TOTAL 行由
`_classify_total_row` 独立分类（含数值 + total 标签 + 不含消费身份
值），结束明细块后进入尾注区；“Total …”开头的品名描述因含真实
身份值不会被误判为终结行。TOTAL 之后的第二个数据型业务区域首版
显式拒绝（不支持多区域表拼接）。任何 bundle 全局 incomplete 由
GLOBAL_COVERAGE fail-closed 拦截。

重复料号（E 初审关注点）：默认阻断；确认真实多行后提案声明
`identity_strategy="row_keyed"`，验证放行（非阻断记录），适配器按
物理行产出 `record_key`（如 `0P1` 与 `0P1#row9`，展示键碰撞自动加
后缀），不可变物理行身份在 `row_id`（source|region|row）中，绝不按
料号 dict 压缩丢行。

跨表结合（审核返工加固）：同一区域字段按完整物理行身份
`(region_id, row)` 结合；跨区域字段必须经 identity_links 形成确定的
一对一 join——link 一侧为身份字段，另一侧为对方表身份列（以辅助
字段名映射，如 `part_code_supp`），按规范化身份在对方区域按行序
配对物理行。对方表同 ID 数量不一致、身份缺失或多余即拒绝；对方
区域同一身份值出现重复（即使两侧多重性相等）同样拒绝——重复多重性
不构成确定的一对一语义，禁止按桶内行序推断关联，除非提供经验证的
唯一复合键。同一身份值在多个 link 对方区域同时出现时（多区域
join），适配器报 `LINK_AMBIGUOUS_REGION` 阻断，不得静默取第一个；
首版多区域 join 要求全部 link 被显式且无歧义地消费，否则显式拒绝。

## 4. 标准记录适配器（P1.5）

`build_standard_records(bundle, proposal, *, validation=None,
trusted_scope=None)`：

- **总是重新校验**：调用方传入的 ValidationResult 不是审批凭据——
  伪造 digest、空 checks、跨 bundle 复用、同 proposal_id 改映射后
  复用旧结果全部失效；`validation` 参数仅作非权威提示保留。
- 验证有 blocking 失败即抛 `MappingRejectedError`；通过在证据束上
  重新解析产出 JSON（schema_version=1）：

```
{adapter, adapter_version, bundle_id, bundle_digest, proposal_id,
 result_id, trusted_scope_enforced, records: [{record_key, row_id, row,
   fields: {name: {raw, value, sources: [{sheet/cell 或 table/row/col
     或 line, evidence_id, region_id}]}}}], issues: []}
```

- 数值字段经 `parse_finite_decimal` 规范化（NaN/Infinity/极端量级/
  bool/微小指数统一拒绝，|x|≤1e15、adjusted exponent ∈ [-50,15]——
  防 `1e-99999` 这类值在 `format(...,'f')` 时展开成超大定点串的
  内存/运行时风险）；标识符经 `normalize_identifier` 保留
  前导零；标量 `cell` 映射单独校验后广播到全部记录；逐行必填与
  标量广播分别处理，不以 blank 跳过。
- **可执行资格**：必须恰好一个已注册 profile 且参数在受控白名单；
  `unresolved_questions` 非空即拒绝（可展示为建议，不可执行）。
- 代码实现的复核示例：数量×单件重 ≈ 总净重（`decimals_close`、
  `MAX_DP_WEIGHT`），不符即拒绝（`NET_WEIGHT_MISMATCH`）。
- 输出是后续确认/执行阶段（P2+）的消费契约；不包含审批语义，
  本阶段不做 registry/快照/落库。

## 4b. 证据束结构校验（审核返工加固）

`load_bundle` 接受 dict（外部 JSON）或 EvidenceBundle（内部复核），
两者走同一条 `validate_bundle_structure` 防线：派生 ID 复核
（source_id/region_id/evidence_id 与内容派生值一致）、ID 与坐标
唯一、raw_type 枚举、cache_present/truncated/formula_info 必须真
布尔（`"false"` 字符串、`True` 冒充版本号均被拒）、coverage 结构。
任何不符即 `BundleSchemaError` 确定拒绝。**digest 只证明内容一致
性，不是自我签名或事实认证**；与原始文件/可信 manifest 的绑定由
应用层快照保留（P2）。截断语义：单元格/正文文本超长度上限 →
`TRUNCATED_VALUE` + region.truncated；HTML 表格格数上限**跨行累计**；
非法 rowspan/colspan 按 1 处理并标记 `MALFORMED_SPAN`；正文
`raw_value` 保留原文（含内联 b/a/em/strong 等格式文本，恰好一次、
可重放定位）、`normalized_value` 为派生展示值；正文表格坐标为
**逻辑网格**（colspan/rowspan 占位后推导，`colspan=2` 的后续表头
落在实际逻辑列，不静默错位）；引用区（历史回复）内容跳过并显式记
`QUOTED_OMITTED`。一切截断/显式省略都使 `coverage.complete=False`，
验证层 fail-closed。原文仍可追查：source manifest 保留原始 payload
的 sha256。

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
共 129 例，全部合成输入（临时目录生成工作簿/HTML，含 tests/fixtures
下既有合成 xls）。覆盖：稳定 ID 重放、digest 伪造拒绝、截断标记
（值/行/表/全局）、公式缓存、合并区域、移列/双行表头/表头多候选、
可信边界覆盖（头/尾裁剪、TOTAL 边界、全局 incomplete）、程序验证
表头（伪造表头裁剪/纯 index 全区域回退/晚于明细的伪造表头）、TOTAL
独立分类与合计核对（正常合计放行、“Total”品名不误伤、合计不符
阻断、TOTAL 后第二业务区域显式拒绝）、重复料号、跨票越域、真实
join（乱序配对/数量不一致/重复身份歧义/多区域 LINK_AMBIGUOUS_REGION）、
逐行数值（NaN/Inf/bool/极端指数与微小指数有界拒绝）、validation
复用伪造、可执行资格（profile/unresolved/trusted_scope）、严格反序
列化（派生 ID/重复坐标/布尔冒充）、HTML 裸文本/内联格式恰好一次/
逻辑网格坐标（colspan/rowspan）/引用省略 QUOTED_OMITTED/非法跨度/
累计格数/嵌套格式。本 worktree 无商业
input/database 夹具，既有真实样例测试按基线缺失跳过/失败（与
E 树相同的已记录基线限制）；最终全套由协调者在主机核验。
