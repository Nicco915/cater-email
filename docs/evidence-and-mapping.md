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
可信调用方提供。`trusted_scope.boundaries` 可携带已复核计划授权的
表头行（见上“覆盖边界”），结构非法或越出 source_ids 即阻断。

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
| HEADER_BOUNDARY | 是 | 声明的表头行必须经过程序验证：结构（文本为主、无消费身份值、早于明细行）+ 语义（声明文本是映射字段的已注册别名，或调用方在 trusted_scope.boundaries 显式授权的行） |
| ROW_COVERAGE | 是 | 可信明细边界（验证表头行/全区域回退、TOTAL 结束）内有内容但未归属/未排除行 |
| TOTAL_CONSISTENCY | 是 | TOTAL 行数量列与明细合计独立核对，不符即阻断 |
| EXCLUSIONS_REVIEW | 是 | 提案排除声明未经独立 review（P2 接入） |
| DUPLICATE_IDENTITY | 默认是 | 重复身份值；声明 `row_keyed` 后放行并记录 |
| IDENTITY_LINK | 是 | 真实 join：按身份保序配对，集合/数量不一致、重复身份值（含相等多重性）即拒绝 |
| FIELD_TYPES | 是 | 逐身份行必填 + 数值 finite/合理量级（≤1e15、指数 [-50,15]，拒 NaN/Inf/bool/微小指数） |

覆盖边界（第二轮/第三轮返工加固）：ROW_COVERAGE 的可信下界只来自
**程序验证通过**的声明表头行。验证分两层：

1. **结构层** `_verify_header_row`：≥2 非空、文本多于数值、不含已
   消费身份值、且早于明细行。启发式“看起来像表头”到此为止——
   文本丰富的数据行（如带 Filter/CN/Notes/BOX 可选列的品名行）
   在结构层可能通过，但不足以构成可信边界。
2. **语义层**：声明的表头文本必须命中映射字段在 profile 注册的
   受控别名表（`header_aliases`，版本化词表，小写+空白归一匹配；
   identity_links 的辅助身份字段如 `part_code_supp` 共用身份字段
   别名）。模型自选的任意字面量（哪怕恰好等于某行的产品值）不
   构成语义边界；未注册别名的字段（无语义确认可能）同理。
   未知语义一律阻断（HEADER_BOUNDARY），与是否丢行无关——模型
   应改用 `index` 列定位或注册别名。

另一独立确认路径：可信调用方在 `trusted_scope.boundaries`
（`{region_id: {"header_rows": [int]}}`，源自已复核计划）中显式
授权的行可豁免别名要求（结构层仍生效）。授权来自调用方参数而非
提案，模型无法在提案里复制冒用；授权只对 `source_ids` 内的区域
生效（scope-bound），结构非法即 TRUSTED_SCOPE 阻断。注意：该授权
只建立**覆盖边界**，不能为金额聚合角色背书——金额锚点只接受声明
表头文本全部通过注册别名语义确认的表头行（见下 TOTAL 判据）。

伪造/未确认的表头边界被拦下后回退全区域覆盖：first/last 裁剪
丢下任何有内容的行都由 ROW_COVERAGE 检出阻断，杜绝静默丢行。
未声明任何表头行时唯一可信解释同样是全区域逐行覆盖。可信上界
为区域已用行；TOTAL 行由 `_scan_total_rows` 独立分类（E.4 NEG-2
返工，见下），结束明细块后进入尾注区；“Total …”开头的品名描述
因含真实身份值不会被误判为终结行。TOTAL 之后的第二个数据型业务
区域首版显式拒绝（不支持多区域表拼接）。任何 bundle 全局
incomplete 由 GLOBAL_COVERAGE fail-closed 拦截。

**TOTAL 共同判据（E.4 NEG-2 返工 + 复核收紧 + 4179a04 再收紧）**：独立
复审发现伪 TOTAL 吞行——3 行明细、末行品名以 TOTAL 开头且 qty 为非
数值文本、之后无真实合计行时，旧实现只产出 2 条记录且 validation 全
check pass；根因是行截断 Resolver 用“任意格文本含 total 即截止”的弱
判据，而覆盖分类的身份保护只排除**已消费**身份值——解析在疑似 TOTAL
处提前截止后末行身份根本不在该集合内，构成循环自证。2c3f27e 引入
`_scan_total_rows` 共用判据后，复核又发现两个相邻变体（数值型料号 9
与 qty 之和跨列巧合、TOTAL 前缀 SKU 缺单价被当合计），协调者修订后
最终边界：Resolver 的 `stop_at=total` 截断与验证器覆盖分类**共用**
`_scan_total_rows`，身份列/锚点来自提案映射在**完整证据网格**上的
定位。判据：(1) 身份保护覆盖全部**实际非空身份**——真实料号（str）、
数值型料号、TOTAL 前缀但**非纯合计标签**的商品身份（Total Seal Kit 等
SKU，缺字段/非法 qty 也按商品保留，由 FIELD_TYPES 等阻断），一律是
明细行；数值身份在 qty 锚直接判合计之前得到保护，仅严格 `TOTAL | N`
（身份格为行内唯一数值、qty 锚同格或为空且值等于数量累计）例外允许
身份格数值跨到数量聚合；(2) 合计标签必须在**受控标签位置**（行首首个
非空单元格）且本身是**纯合计标签**（`_TOTAL_LABEL_RE`：total / total:
空尾 / total amount / total qty / total weight / 已支持 words 合计
前缀）——行首
位置只是结构条件，TOTAL 开头的任意商品描述（即使在首列）不是合计
声明；冒号/全角冒号本身**不**把其后任意商品文本授权成标签——非 words
标签冒号后只允许空尾，words 形式只允许受控 ``SAY ...`` 金额大写尾
（0a66d5b 复核：``Total: Seal Kit``、``TOTAL AMOUNT: SEAL KIT`` 必须
保留为明细并由 FIELD_TYPES 阻断）；候选行携带其它文本（商品描述/备注/
第二业务区文字）即歧义，不当合计；(3) 映射 qty/unit_price 非空但不可解析（ON REQUEST 等非法业务值）
→ 歧义，不当合计；缺 qty 却带单价、数量+单价齐全（完整明细形状）→
商品/明细，不得改名合计来消除缺失/非法字段错误；数量锚点有数值（身份
格空或纯标签）才直接判合计，与明细是否一致由 TOTAL_CONSISTENCY 独立
核对；(4) 数量锚点无数值时，数值依据只限**受控业务聚合锚**——映射
定位的 qty/已定位 net_weight，与在**通过完整 HEADER_BOUNDARY（结构 +
注册别名语义 + 来源/范围）复核**的表头行内、按受控金额别名（profile
`header_aliases['amount']` ∪ kit 解析器 `total_price` 词表 T'Price/
Total Price/总价）**恰好一列**命中的金额列（`_total_stop_contexts`：
`_verified_header_authority` 与覆盖边界同一条判据）；别名多匹配/表头
未证明/列角色未知/无一命中 → hold。**提案声明的 amount 列本身不是
可信语义**：它不参与金额锚点授权，也不会被静默替换成真实金额列来
“修好”错误提案（记录取值仍来自声明映射，错误映射由既有执行期核对
拒绝或阻断）；amount index 指向已知 Unit Price/HS/身份/sets 列、与
其它字段同列、或指向其它已知非金额角色 → HEADER_BOUNDARY 显式阻断
（六列表格 amount→Unit Price 精确反例）；`trusted_scope` 的调用方
边界授权只建立覆盖边界，**不能**为金额角色背书，未通过注册别名语义
确认的表头行不用于金额锚定位；(5) **数学拟合永不授予聚合权**（4179a04 复核返工）：曾实现
“枚举全部数值列找 a×b≈c”的结构证明，但常数 1×单价副本列即可把 Unit
Price 列“证明”成金额锚，末行单价累计巧合值被当合计吞掉非法 qty 行
——该枚举已彻底删除，不存在数字黑名单；身份/HS/单价/sets/Factor/任意
副本数字列永不取得聚合权，金额列缺口只由受控别名唯一定位补足，无法
证明就阻断；(6) 费用等业务行只在金额型锚点累计（费用金额属于合计
总额，费用数量/重量不属于商品合计）；(7) 身份列不可定位时 fail
closed，绝不回退弱判据；无独立依据的合计候选一律不判合计，歧义行
ROW_COVERAGE/FIELD_TYPES 显式 hold。语义只收紧不假放：合法版式（真实
TOTAL/words 合计、Total 品名/料号、双表头、费用角色、TOTAL 后第二业务
区域阻断、allocated 公共流程、三个错映射负例在 staging 通过且执行期
MAPPED_* 阻断）行为不变。协调者在未应用修复的已验收 main 生成的两份
纯合成 schema2 旧冻结块（普通 parts 与 allocated kit，源字节/块不改）
已作为不可变测试夹具纳入 `tests/fixtures/legacy_v2_synthetic_xvxfj7fb/`
并由 `tests/core/test_mapping_legacy_replay.py` 自动重放：源 sha/
legacy.json sha、bundle_id/digest、validation 非阻断、result_id、
records/fee_rows 逐字节一致，mapping_digest 与 adapter_result_digest
重算与 pin 一致——VALIDATOR_VERSION 保持 2，有效旧冻结块重放不变，
曾依赖吞行 bug 的载荷被显式拒绝，无静默 pin 跳过（内部判据 revision 与
snapshot/schema/validator 版本变更分开记录，不混淆）。

**独立使用 vs 应用接线边界**：standalone 验证（无 trusted_scope）
只接受 profile 注册别名可确认的语义表头，未知布局一律阻断——
宁可误拦不可误放。应用接线后由可信调用方提供 trusted_scope
（票域来源 + 已复核的边界授权），此时经确认的边界可用非别名文本
声明。两条路径下静默丢行都不可能：未确认边界回退全区域覆盖。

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
trusted_scope=None)`：`trusted_scope` 语义与 validate_mapping 一致
（票域来源 + 可选 boundaries 边界授权），原样透传，standalone 模式
（无 trusted_scope）仅接受注册别名可确认的语义表头。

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
  由映射的 `header` 引用在验证期复核（结构 + 注册别名/调用方授权
  两层确认，见 §3 覆盖边界）。
- 声明表头只信任 profile 注册别名（`header_aliases`）或调用方授权
  边界：别名表外的新表头词汇在 standalone 模式一律阻断，需要时
  按版本化流程扩充 profile 词表（不接受模型临时自定义）。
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
共 137 例，全部合成输入（临时目录生成工作簿/HTML，含 tests/fixtures
下既有合成 xls）。覆盖：稳定 ID 重放、digest 伪造拒绝、截断标记
（值/行/表/全局）、公式缓存、合并区域、移列/双行表头/表头多候选、
可信边界覆盖（头/尾裁剪、TOTAL 边界、全局 incomplete）、程序验证
表头（伪造表头裁剪/纯 index 全区域回退/晚于明细的伪造表头）、语义
表头确认（文本丰富数据行声明表头/借用他字段别名/未注册字段/未知
语义即使全覆盖也阻断/调用方授权边界放行/授权 scope-bound 与结构
非法拒绝）、TOTAL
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

# 阶段 P2 补充：规则记忆、窄范围审查、冻结映射与配件最终申报价

以下公共导入面在 P2 保持稳定（后续阶段依赖）：

- `cater.app.registry`：`RuleRegistry`（版本化不可变规则模板，
  draft/enabled/disabled + `rule_reviews` 显式审核；`match_rules`
  返回候选集合，0/多匹配由调用方阻断）、`ProposalStore`（模型/系统
  提案登记与采用/拒绝，采用必须附当时 ValidationResult）。
- `cater.app.review`：`SourceReviewService.apply_review`（本票窄范围
  审查，生成新的不可变 plan 版本；actor/reason 必填，绑定 batch/
  plan 版本/fingerprint/candidate/source sha256/sheet/cell/code）。
- `cater.app.mapping_confirm`：`MappingConfirmationService.stage`
  （启用规则模板在当前可信来源上实例化提案 → parse_proposal +
  validate_mapping + build_standard_records 全量通过 → 冻结映射块）、
  `finalize_proposal`（确认后采用/拒绝提案）。
- `cater.core.residue`：残留审查白名单与 occurrence 匹配的唯一可信
  定义（`REVIEWABLE_CODES`、`issue_blocking_after_review`、
  `apply_residue_reviews`），app 登记与 core 执行期复核共用。
- `cater.core.mapping.frozen`：冻结映射块构造/结构校验/摘要
  （`build_frozen_block`、`validate_frozen_block_structure`、
  `compute_mapping_digest`、`profile_definition_digest`）。

关键边界（contracts.md §4）：

1. 三层权限分离：模型提案 → 本票确认 → 通用规则启用是三个不同可信
   动作；本票确认绝不自动启用规则，规则启用不改写任何已确认快照。
2. 规则模板不含单票实例引用（bundle_id/digest/source_id/evidence_id）；
   实例化在 staging 时从当前可信来源重建；profile 名称/版本与语义
   定义摘要显式 pin，版本漂移显式拒绝。
3. 冻结映射块作为确认快照（schema=2）的 `mapping` 块整体进入既有
   canonical trusted_hash（单一可信根，无 sidecar）；v1 快照兼容，
   带 mapping 块的 schema=1 伪装一律拒绝。
4. 核心执行期（`_verify_frozen_mapping`）对实际快照资产重提证据、
   按冻结 trusted_scope 重跑验证与适配并重算摘要；纯程序复核，
   重试不调用模型；trusted_scope 未强制执行的结果不得 ready。
   **重放的标准记录必须实际驱动配件业务输出**（P2 返工）：映射字段
   （qty/unit_price/净重/HS/品名/COO/规格）覆盖已确认解析记录后进入
   build_parts_rows → transform → 模板 writer，逐单元格来源留痕；
   未映射字段回退已确认解析器（packing/identity/金额核对照常执行，
   绝不被映射替代）；重放记录与解析明细的身份多重集合不一致即整体
   技术拒绝（绝不给旧结果盖“已验证”章）；整机候选携带冻结映射显式
   拒绝（整机映射 profile 未实现，不假交付）。
   **P2 二审返工（2B）**：覆盖后必须重新核对全部生效记录，批准映射
   不能豁免业务约束——`_consume_mapped_parts_records` 按物理行
   （实际资产 filename + 解析选定 sheet + 身份单元格物理行 + 冻结
   row_id）一一配对，合法重复料号（P1 row_keyed）分别保留、绝不按料号
   dict 合并或拒绝，缺行/多行/同行重复/错 sheet/row_id 与物理行不符/
   逐行身份分歧全部整体技术拒绝；`_verify_effective_parts_records`
   对生效值重运行算术（数量/金额/净重）、HS 格式、品名/要素/COO 必填、
   合计锚点（金额/净重 TOTAL、qty_cell_sum 守恒锚点——注意它是明细
   数量合计，不是独立 TOTAL 单元格——与箱单净重交叉核对），allocated
   票另按冻结已批准策略重算最终价链（单价字段归策略持有、J=N−M、
   O=ROUND(N/数量,2)、P=数量×O、行分摊 fee 一次），覆盖回原价/改数量/
   改净重全部阻断且无交付文件；合计口径与解析器一致（费用行金额/净重
   计入 TOTAL 核对，allocated 下 TOTAL=ΣJ+费用），绝不把最终 ΣP 强行
   比成原 TOTAL 来否定已授权舍入差。
   **已知公开边界**：~~allocated 版式含费用行，mapping stage 的
   ROW_COVERAGE 将费用行判为未归属内容行且 stage 不接受排除，故
   “allocated 票 + 冻结映射”暂无法经 app staging 公开路径构造~~（P2
   三审已解决，见下条）。
   **P2 三审返工（3A/3B）**：生效核对位于**全部变更之后**——冻结映射
   路径在 `_finish_parts` 内、人工修正（override）应用后、writer 之前
   对最终生效记录集重跑全部业务核对（override=999 类复现阻断、无交付
   文件；合法修正仍全核对通过；同一最终记录集驱动 checks/摘要/
   provenance/Excel；仅映射路径接线，v1 旧票语义不变）。公式链证据第
   三层：恒等证明后对**原 AST** 用实际可信缓存值做位长受限确定求值，
   逐个原表达式分母检查非零（=(J+M)*(J-10)/(J-10) 在 J=10 时四角色
   全缺），求值结果与公式单元格自身缓存按金额相等规则比较；引用缺值/
   非有限绝不补 0，缓存伪造/不一致显式阻断。费用行经**版本化受控业务
   角色**核算（新 profile parts_invoice_kit_v1 v1，fee_row_role 整体
   纳入定义摘要）：身份列空 + 唯一受控词表 label + 金额列有限正值 +
   无其它内容才归属，混入未知内容/多候选/金额缺失一律 FEE_ROW_ROLE
   阻断；费用行计入覆盖账本并带来源证据，执行期与 kit 解析器已确认
   费用事实按 sheet/行/label/金额四项绑定（映射不可篡改费用归属），
   参与 ΣJ+费用=TOTAL 与 fee-once 核对，绝不产出为商品；旧 profile
   行为不变，adapter schema v1→v2（旧 staged 块显式重 stage）。
   **P2 三审契约补强（8cc25a2，3D）**：(1) kit profile 显式 pin
   `price_policy = kit_allocated_final_v1 v1`（含策略版本），执行期
   `_enforce_kit_profile_contract` 对本票策略事实复核（allocated 布局
   缺失/策略名或版本漂移/费用非恰好一个完整角色一律 ConfirmedInputError
   ——无效费用角色**绝不降级**为“策略未启用”按原价交付；kit profile
   落在无策略票上同样执行期拒绝）；(2) `profile_definition_digest` 改为
   对 profile 字典**全键**规范化摘要，fee_row_role/price_policy 及将来
   任何执行语义键无一可漏——定义变化即 pin 变化，旧 stage/confirm 显式
   拒绝并要求重新 stage，绝不静默重签；(3) 费用原 qty/price/amount 取
   结构锚定位：以金额列为锚 qty=amount_col−2、unit_price=amount_col−1，
   并用**明细行** qty×unit_price≈amount 逐行验证该结构，费用行自身亦须
   qty×price≈amount——原 I/J 与最终 O/P 语义分别由结构关系证明，绝不
   用映射到的最终 O 列解释费用原单价（测试 fixture 已恢复费用行原 I
   非空，不再删源单元格迁就分类器）；(4) 执行期费用绑定升级为真实资产
   source_id + sha256（与事务 confirmed sources 逐位相等）+ sheet +
   物理行 + label + amount/qty/unit_price 实际值，同名异资产/替换费用/
   伪造来源一律拒绝。
   **兼容性范围**：上述 pin/digest 演进只影响**未发布 P2 开发期**的旧
   stage/确认载荷（显式拒绝 + 重新 stage 提示）；**正式旧单票 v1 快照**
   （无 mapping 块）按原路径验证，完全不受影响。
   allocated 票 + 冻结映射的公开 e2e 已恢复（staging→confirm→
   process_job→台账 H 写最终申报单价/I 留空/舍入差留痕）。
5. 本票窄范围审查只覆盖 `STALE_BL_INVOICE` 与
   `TEMPLATE_RESIDUE_ROWS`；金额/身份/数值阻断永远不可审查放行；
   审查消除的是对应 occurrence 的阻断属性，issue 事实完整保留。
6. kit_allocated_final_v1：最终申报单价/金额/分摊费用按语义别名定位
   （绝不固定列字母）；逐行独立核对 P=qty×O、O=ROUND((J+M)/qty,2)、
   费用恰好分摊一次，数量一律取语义总数量列；原/最终总额与舍入差
   异全部留痕；总额巧合绝不放行，证据不足保留
   ALLOCATED_FINAL_INSUFFICIENT 阻断；跨表公式引用视为证据不足。
   启用后 ledger H 写最终申报单价，总价列保持空，原 I/J 与 O/P/
   分摊费用在 layout 与业务记录中全部留痕。
   **P2 二审返工（2A）**：无标题辅助列的公式链角色不再用两组数值
   抽样比对，改为确定证明——AST 翻译为槽变量上的有理函数（多项式为
   指数元组→Fraction 映射），与角色规范形交叉相乘做恒等判等（安全
   重排/绝对引用按交换律成立，非等价式如 `=J+M+(J-3)*(J-17)` 必然
   拒绝）；行槽必须绑定当前物理行（跨行借用/交换行使四角色全部缺失），
   fee 与合计锚点必须是唯一可信单元格；字面量有效位数/指数在
   Fraction 构造前先验（指数 [-50,15]、≤18 位），token/节点/括号深度/
   多项式项数与次数预算在展开与交叉相乘前检查，逐值求值位长上限
   8192；ROUND 只允许作为最终申报单价列的整体包装（第二参数 ≤9），
   嵌套 ROUND 与恒零除数显式阻断，绝不以代数约分掩盖零分母；公式证明
   与逐行缓存值重算两层证据相互独立、都必须通过。

CLI（全部经 AppService 公共服务，actor 固定注入 "cli"）：

- `rules list|show|create|supersede|enable|disable`：规则注册表
  生命周期；create/supersede 的模板从 JSON 文件读入并立即严格校验。
- `reviews list|apply`：本票窄范围审查查询与登记（apply 生成新
  方案版本）。Web 批次详情页同时提供等价审查表单（仅列仍阻断的
  白名单 occurrence，sha256/sheet/cell 由服务端解析，CSRF/Origin/
  Host 与转义保护不变）。
- `mapping stage`：冻结映射 staging（输出提案号/映射摘要/验证结果；
  JSON 模式输出完整冻结块供核对）。staging 不产生任何可信授权。
- `batch-confirm <batch_id> --plan P --fingerprint F --select CAND
  [--select ...] [--exclude CAND=理由 ...] [--staged CAND=提案号 ...]`：
  公共确认入口（等价 Web `POST /batches/{id}/confirm`）。选票/排除
  理由必填可审计；stale plan/fingerprint 由服务端复核；冻结映射只
  接受服务端 staged 提案 ID（确认事务内复核批次/方案/候选/规则状态/
  pins/资产清单后原子采用，自制冻结块没有入口）；重复/并发确认幂等
  返回既有任务。
- `proposals [--batch B] [--status S]`：提案查询（建议层留痕）。

migration 16 新增 mapping_rules / rule_reviews / mapping_proposals /
source_reviews 四表；migration 17 为 mapping_proposals 增加服务端
绑定列（批次/方案/候选/验证证据/冻结块/资产清单/决定审计），历史
不完整 stage 记录在确认期显式拒绝并要求重新 staging；备份为整库
SQLite 一致性备份，新表新列自动纳入，恢复路径不变。
