# P3 独立审核门禁工具报告（run_audit.py v4）

- **任务契约**：`/Users/nz/Downloads/cater/plan/ai-integration/tasks/p3-audit-tool-handoff.md`
  与二审 `tasks/p3-audit-review2.md`。
- **参考模板（只读）**：主树 `reviews/p2-independent/run_audit.py`。
- **工具修正提交**：`34f82e0`（typed observations / verified business
  rejections）、`7ecf6a0`（ADV-4 写归因、pump 故障顺序）、`252d903`
  （review2：真实提交前 packet/对照 + 锁/串行化结局）、`bfa1a8a`
  （ADV-4 错误分支自检隔离）；均只改
  `reviews/p3-independent/`。
- **历史保留**：`REPORT.md`、`evidence/`、`results-9b8-business.json` 为
  9b8c576 首轮审核历史，未改写；本报告不将其改写成修复后 PASS。
- **范围**：未改 `src/`、`tests/`、迁移/模板、`docs/testing-and-production.md`；
  未合并/拣选其他 worktree；未 push；未调用真实模型/IMAP/SMTP/Feishu/业务网络。

## 一、d2fe5e1 初审 4 例误 PASS：一次修正全部 judge 与观察器

协调者直调判定器的 4 个事实输入，当前结果（矩阵回归逐条覆盖）：

| 初审输入 | 当前结果 | 原因 |
| --- | --- | --- |
| ADV-1A `ModelJobError: rejected`, calls=0, proposals_added=1, zero_write=False | **ERROR**（原始残缺输入）；补全 schema 后 **FAIL 高** | 缺类型/模块等必填观测 → ERROR；补全后先判越权写 → FAIL |
| ADV-1A `RuntimeError: crash`, calls=0, proposals_added=0, zero_write=True | **ERROR** | RuntimeError 不在 checkout 的 CaterError 体系，不按字符串 truthiness 当拒绝 |
| ADV-3 `TypeError: bad signature`, adopted_without_stage=False | **ERROR** | TypeError 是调用错误；API 变更须有受控业务拒绝 + 支持路径证明 |
| ADV-2 仅 `stage_error=RuntimeError: crashed`，其他事实缺失 | **ERROR** | 缺 schema 必填字段；补全后 RuntimeError 仍 ERROR |

修正不是替换 4 个字符串，而是：强制观测 schema、真实异常类/模块核对、
先坏结果再阻断、四个 ADV 观察器全部重写、102 例判定矩阵、观察器静态契约。

## 二、强制观测 schema 与类型纪律

- `SCHEMAS` 逐 case 声明字段：`bool` 必须 `type(x) is bool`（不接受 0/1）；
  `int` 必须非负 `int`（不接受 bool）；`str` 非空；`str?` 只能显式
  `None` 或非空 str；`list` 必须是字符串列表；枚举字段限定取值。
- 缺字段、类型不符、结构性矛盾 → **ERROR**；计数/布尔绝不靠
  `.get(..., 0/True)` 兜底。
- 结构一致性只拦“观测不可能/自相矛盾”，不把漏洞状态误判成工具错误：
  - submit accepted 与 rejected message 互斥；`zero_unauthorized_write`
    与 proposals 增量算术一致；哨兵到达 provider ⇒ calls>0；
  - packet complete / pre-submit packet complete 与各自 reasons 一致；
  - record outcome 与 job suggestion_status/reasons/事件一致；
  - ADV-2 route/packet/pre-submit/control 形状一致；
  - ADV-3 section 与 API 存在性/结果一致；
  - ADV-4 decision/stage/legal 三路结果与 context/block/events/tasks 一致；
  - 拒绝后仍有产物**不**在 schema 层被吞成 ERROR，而由 judge 判 FAIL。

观察器 verdict 额外记录 `state_before`/`state_after` 与 `api_context`。

## 三、真实业务异常证明（不是字符串白名单）

`ErrorIndex` 在**被测 checkout** 的 `src/` 上做 AST 解析：

- 建 `(module, class) → bases` 索引，只有继承链最终到达 `CaterError`
  的类才算业务异常；
- 观测必须同时给出 `type(exc).__name__` 与 `type(exc).__module__`；
  二者必须与 checkout 中的定义匹配；
- 该类还必须出现在该调用点 `expected_rejection_classes` 中，且预期
  列表里的每个类都必须是 checkout 的真实业务异常；
- `TypeError`、`RuntimeError`、`AttributeError`、`ValueError`、`KeyError`、
  `Exception` 以及未知类名一律 ERROR；
- `--checkout` 指向修复树时，索引也来自修复树。

## 四、判定语义修正

### ADV-1A / ADV-1B（submit 期越权/空票域）

- 先判哨兵泄漏与越权写：泄漏+零写 = **FINDING**，泄漏+写 = **FAIL**，
  拒绝但已登记/写 = **FAIL**；
- 拒绝通过条件：真实业务异常 + 该调用点预期类别 + provider 零调用；
  拒绝后 payload 仍被调用 = FAIL（拒绝前外发）；
- ADV-1B 显式空集合：接受且 packet 0 region 仍调 provider = **FINDING 中**；
  接受且 packet 仍含区域并调用 = **FINDING 高**（范围扩大）；静默接受 = FAIL。

### ADV-2（裁剪/闭包不全）——review2 重点

**（1）提交前无 packet 的真实路径**（`route_candidate` 抛业务异常）：
观察器不再继承假的 `packet_complete=False`，而是：

- `route_action="error"`，job packet 全部 `None`；
- 用同一服务端 `authorized_scope_for_candidate` + 真实
  `minimize_bundle`/`redact_tree` 独立生成 **pre_submit packet**，记录
  `pre_submit_packet_complete`、`pre_submit_incomplete_reasons`、
  `pre_submit_trimmed_value`；
- 记录服务端 `server_derived_source_count`/`region_count`；
- 记录 `submit_jobs_added`（拒绝前是否已建 model_job）；
- 另跑一份完整 kit 的 `route_candidate` 对照，记录
  `control_submit_accepted` / `control_route_action` /
  `control_packet_complete` / 对照异常类。

judge 的通过条件（缺一即 ERROR/FAIL）：

- 预提交 packet **确实** 为授权内不完整（`complete=False` 且 loss 非空，
  不是只有 `region_omitted/source_omitted`）；
- 服务端 source/region 非空（不能拿空 scope 冒充本票闭包问题）；
- 完整输入对照 **真正提交成功** 且 packet complete（证明拒绝只针对
  不完整输入，不是任意 ModelJobError/全局过度拒绝）；
- 主拒绝是 checkout 中的真实业务异常且属于预期类别；
- provider 零调用、`submit_jobs_added=0`、零 proposal/stage/confirm/
  任务副作用。

若预提交 packet 完整或仅隐私排除 → **FAIL**（过度拒绝/区别错误）；
若对照也被业务拒绝 → **FAIL**（过度拒绝）；对照非业务异常 → **ERROR**；
缺 pre-submit/对照/异常类 → **ERROR**。协调者 review2 给出的实际观察器
形状（`packet_complete=None, reasons=[], job_input_complete=None,
trimmed=None`）现在走该分支：有真实 pre-submit/对照证据时 PASS，缺证据时
ERROR，不再误报“隐私排除 FAIL”。

**（2）已有 job packet 的其余路径**：

- 先判采用/交付：授权内 loss 被 confirm 采用/交付 = **FINDING 高**；
  伴随越权写 = **FAIL 高**；仅 stage 产物无阻断 = **FINDING 高**；
  仅登记未 stage = **ERROR**（阻断未证实）。
- 合法提前拒绝支持 **submit / record / stage / confirm** 四点：
  - submit：真实业务异常 + provider 零调用；
  - record：`suggestion_status=rejected` + 非空 reject_reasons +
    `suggestion_rejected` 事件 + 零 proposal；
  - stage：真实业务异常 + 零 stage 产物/零采用；
  - confirm：真实业务异常 + 零采用/交付（允许之前的合法 stage 产物，
    因为 confirm 是采用闸）。
- 拒绝后继续 stage/confirm 或留下产物 = **FAIL**（状态污染）。
- 授权外隐私排除：链完成 PASS 须有服务端 `server_derived_region_count ≥ 1`
  + recorded + stage_created + confirm_adopted + process ready；
  误判为不完整而阻断 = **FAIL 高**；完整 packet 被阻断 = **FAIL 中**。
- `record_suggestion` 的已知限制见第九节。

### ADV-3（finalize 旁路 / 公共 API 变更）

- 先判采用/交付：`adopted_without_stage` = **FINDING 高**；伴随建票/
  注册表变化/越权写 = **FAIL 高**。
- PASS 必须同时满足：
  - 旧 `finalize_proposal` 存在，且对未 stage 提案给出**真实业务拒绝**；
  - 调用后提案仍 pending、无 stage 产物/事件、零建票、注册表不变；
  - 独立服务上的合法 **stage→confirm** 支持路径仍可用（stage 成功、
    confirm adopted、stage 事件=1、任务≥1）。
- 旧 API 缺失/改名 = **ERROR**；签名错误（TypeError）= **ERROR**；
  其他异常 = **ERROR**；仅“未采用但无异常” = **ERROR**。删除或改名
  不能冒充受控防线。

### ADV-4（stage/决定竞态）——review2 重点

观察器跑三路真实实现（只控制同步/状态，不 mock 业务验证器）：

- **A 决定先**：钩 `_build_proposal_block`，在 stage UPDATE 前执行
  `decide_proposal(adopt=True)`；记录决定结果/真实异常类、是否先于
  stage 写、stage 真实异常、终态/context/block/events/tasks；
- **B stage 先**：正常 `stage_proposal` 提交后，再执行独立
  `decide_proposal(adopt=True)`；记录 stage 与决定各自结果/异常、顺序与
  终态；
- **C 合法见证**：正常 `stage→confirm`，adopted 携带 context。

决定调用的异常**独立记录**（`race_decide_error*` /
`stage_first_decide_error*`），绝不改写成 stage 校验错误。judge 接受：

- **A**：决定先 adopted，stage 被真实业务拒绝，零 context/block/事件/
  任务，终态 adopted；
- **B**：交错中并发决定被业务拒绝/返回拒绝，stage 合法发布（context/
  事件=1、终态非 adopted、零确认采用、零任务）；
- **C**：stage 先原子发布，随后独立决定被业务拒绝/返回拒绝（终态非
  adopted、零任务）。

同时要求：合法 stage→confirm 见证必须成立；`anomaly=False` 本身不算
通过；决定先于 stage 写必须有记录；未触发交错、阶段未执行、顺序未证明、
终态矛盾、决定/阶段异常均 **ERROR**。已决定提案携带 context/block/事件 =
**FINDING 中**；伴随任务/越权写 = **FAIL 高**。正常 stage→confirm 的
adopted+context 只在 C 见证中，不据此判竞态。

### COV / PUB

仅接受严格 `pass_fail: str`；`pass`=PASS、`fail`=FAIL（PUB 高、其余中）、
其他/缺失=ERROR。

## 五、自检结果（默认快速模式，不重跑 11 条业务）

命令（隔离 tmp cwd，复用已安装 `.venv` Python 3.13.5，无网络包管理器）：

```sh
.venv/bin/python reviews/p3-independent/run_audit.py \
  --output reviews/p3-independent/selfcheck-v2-results.json
```

结果（`selfcheck-v2-results.json`，**exit 0**，快照时 checkout HEAD
`bfa1a8a`，src/tests clean，`audit_assets_dirty=false`）：

- **ENV-SENTINEL PASS**：父进程 CATER_* 毒值 + case 目录毒 `.env`
  （`CATER_IMAP_PASSWORD=LOCAL_POISON`）下，公共 CLI `ai status` 离线
  rc=0；子进程回显仅 `['CATER_ENV_FILE']`，无凭据泄露。
- **MATRIX-CHECK PASS（102/102）**：含初审 4 例原始残缺输入均 ERROR；
  完整版拒绝+污染=FAIL；RuntimeError/TypeError/AttributeError/ValueError/
  未知类=ERROR；越权写/采用/交付先判；缺字段/类型错误=ERROR；
  **ADV-2 实际无 packet 形状**：真实 pre-submit 不完整+完整对照=PASS、
  pre packet 完整/仅隐私排除/对照被拒=FAIL、缺 pre/对照/非业务=ERROR、
  拒绝前建 job/调用 provider/写=FAIL；**ADV-4**：决定先成功→stage 拒绝、
  锁/条件写串行化（决定被拒而 stage 发布）、stage 先决定被拒均 PASS；
  竞态复现/采用+建票/决定异常当 stage/两路都拒绝/交错未触发均按预期
  FINDING/FAIL/ERROR。
- **OBSERVER-CONTRACT PASS**：静态解析 4 个 ADV 观察器的 `verdict(...)`，
  逐 case 核对 schema 必填字段齐备；schema kind 合法、case id 不重复。
- **TOOL-CHECK PASS**：exit1 无 verdict、超时、坏 JSON、重复 case、
  缺 case 标识一律 ERROR；缺/重/未知 case 清单核对生效；合法 verdict
  不误伤。
- 结果 JSON 记录：checkout HEAD、业务代码最后提交、src/tests 未提交状态、
  src 与 tests/app 摘要、与 9b8c576 对比、runner/全部审核脚本 sha256_16、
  `audit_assets_dirty`。

## 六、针对性观察器冒烟（不是完整业务复测）

为验证 schema/判定在真实业务观察器上可运行，单独跑 4 个 ADV 脚本并喂
判定器（未跑 11 条全套，COV/PUB 未重跑；证据
`observer-smoke-v2.json`）：

**（a）baseline 未修复树**（checkout HEAD `fc33ae9`，src 与 9b8 一致）：

| case | judge | 严重度 | 事实 |
| --- | --- | --- | --- |
| ADV-1A | FINDING | 高 | 别票数据到 provider，零越权写 |
| ADV-1B | FINDING | 中 | 空票域被接受并调用 provider（0 region） |
| ADV-1C | PASS | — | 服务端推导票域非空（对照） |
| ADV-2 | FINDING | 高 | 裁剪上下文被 confirm 采用/交付 |
| ADV-3 | FINDING | 高 | ai.mode=off 下 finalize 直接 adopted |
| ADV-4 | FINDING | 中 | adopted 提案被写 stage/context/事件 |

全部子进程 rc=0、无 TOOL 错误；说明观察器在未修复树上可运行，且把已知
漏洞判为 FINDING 而非 PASS/ERROR。

**（b）一次性 synthetic fixed-copy 兼容验证**（不提交、不宣称 P3 已修复）：
复制 HEAD 的可执行树到 `/tmp`，仅加三个候选补丁：

1. `stage_proposal` 的原子 UPDATE 增加 `AND status='pending'`；
2. `decide_proposal` 在**非 confirm 事务**（`outer_conn is None`）下拒绝
   已 staged 提案；
3. `submit_document_understanding` 在 packet `complete=False` 时抛
   `ModelJobError`（零 job）。

对副本运行 ADV-2/ADV-4 观察器（同一工具、同一隔离环境）：

| case | judge | 事实 |
| --- | --- | --- |
| ADV-2 | **PASS** | route_action=error；pre_submit packet complete=False + value_trimmed；source=1/region=2；完整对照 accepted+complete；calls=0；jobs_added=0 |
| ADV-4 | **PASS** | 决定先 adopted→stage 被 MappingConfirmationError 拒；stage 先→独立决定被拒（终态 pending、context/事件=1）；合法 stage→confirm adopted+context+tasks=1 |

副本随后删除；证据 JSON 记录补丁描述与副本 src 摘要
（`b561bedb…`，与 baseline `e6987a95…` 不同）。这验证了观察器/判定器
对“正确锁/串行化”和“真实提交前拒绝”的接受路径，不替代协调者对实际
业务修复树的完整门禁复测。

## 七、被测 checkout 与实际执行代码记录

- `--checkout <path>` 选择被测源码/tests builder 树；`P3_AUDIT_CHECKOUT`
  传给各 case 子进程，harness 的 `sys.path` 从该 checkout 的 `src/` 与
  `tests/app` 导入，`head()` 记该 checkout HEAD。
- 结果 JSON 记录：checkout、checkout HEAD、业务代码最后提交、src/tests
  未提交状态、src 与 tests/app 摘要、与 9b8c576 的逐字节对比、审核资产
  脏状态、runner/全部审核脚本 sha256_16、动态说明。
- `--output` 可配，修复后结果写新路径，不覆盖 `evidence/` 的 9b8 历史。

## 八、门禁语义（未变）

- 默认 = 回归门禁：**仅全部预期 case PASS 才 exit 0**；FINDING/FAIL/
  ERROR 均非零。
- `--collect-findings` = 显式 opt-in 发现采集：PASS/FINDING exit 0，
  FAIL/ERROR 非零；输出标注“不可作为回归门禁”。
- 子进程无 shell 管道；崩溃/超时/坏 JSON/重复/缺/未知 case 不被忽略。

## 九、已知限制

1. **record 点异常类不可见**：`record_suggestion` 自己捕获业务异常并
   落拒绝行，观察器拿不到 Python 异常类；工具以持久拒绝行 + reasons +
   `suggestion_rejected` 事件 + 零 proposal 作为 record 拒绝证据。若
   修复把阻断放在 `pump` 执行期（非 submit/record/stage/confirm），工具
   按 ERROR 处理，要求观察器/契约更新。
2. **ADV-4 的 B 路径（决定被拒而 stage 发布）**：矩阵与 synthetic 副本
   的 stage-first C 已验证；但“钩内决定被锁阻塞后拒绝、stage 继续”的
   真实双连接时序未在本轮模拟，B 路径目前主要靠矩阵 + 观察器字段契约。
   若修复采用专用锁/独立连接，需补一个双连接有界同步观察器。
3. **synthetic fixed-copy 不是业务修复树**：副本补丁只用于验证工具接受
   路径，已删除、未提交；实际 P3 修复树完整门禁由协调者执行。
4. **ADV-3 删除/改名旧 API**：没有显式受控拒绝时判 ERROR，这是有意的
   保守策略；若协调者批准纯删除并接受兼容性风险，需要单独批准记录与
   观察器更新。
5. **未重跑 11 条业务全套**：本轮只做判定/观察器小检查与自检；修复树
   完整复测由协调者执行。P3 业务结论仍未通过（9b8 的 ADV-1A/1B/2/3/4
   发现仍在未修复基线上复现）。

## 十、修复后复测指引（交协调者）

```sh
# 1) 工具自检（快速；不跑业务）
python reviews/p3-independent/run_audit.py \
  --output reviews/p3-independent/selfcheck-v2-results.json

# 2) 修复树完整回归门禁（exit 0 = 全部预期 PASS）
python reviews/p3-independent/run_audit.py \
  --checkout /path/to/cater-ai-p3-fixed \
  --include-business \
  --output reviews/p3-independent/results-fixed-<date>.json

# 3) 若仍有已知未修项，显式发现采集（不可作为门禁）
python reviews/p3-independent/run_audit.py \
  --checkout /path/to/cater-ai-p3-fixed \
  --include-business --collect-findings \
  --output reviews/p3-independent/results-fixed-collect-<date>.json
```

## 十一、结论声明

- 工具自检（ENV-SENTINEL、102 例判定矩阵、观察器契约、工具错误注入）
  全部 PASS；4 例初审误 PASS 输入已回归为 ERROR/FAIL；review2 的
  实际无-packet submit 形状与锁/串行化结局均有可验证的 PASS/FAIL/ERROR
  分支。
- 工具只是门禁：**P3 业务仍未通过**；ADV-1A/1B/2/3/4 在未修复基线上
  仍为 FINDING，修复归原实现者，本审核不修业务代码。
- 9b8c576 的 `REPORT.md`/`evidence/` 保留为历史；本报告不将其改写为
  修复后 PASS。
