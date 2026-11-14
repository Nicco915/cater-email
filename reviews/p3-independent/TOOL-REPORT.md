# P3 独立审核门禁工具报告（run_audit.py v3）

- **任务契约**：`/Users/nz/Downloads/cater/plan/ai-integration/tasks/p3-audit-tool-handoff.md`
  （含 d2fe5e1 初审 4 例误 PASS 的最终修正要求）。
- **参考模板（只读）**：主树 `reviews/p2-independent/run_audit.py`。
- **本版工具修正提交**：`34f82e0`（typed observations / verified business
  rejections）与 `7ecf6a0`（ADV-4 写归因、pump 故障判定顺序加固），均只改
  `reviews/p3-independent/`。
- **历史保留**：`REPORT.md`、`evidence/`、`results-9b8-business.json` 为
  9b8c576 首轮审核历史，未改写；本报告不将其改写成修复后 PASS。
- **范围**：未改 `src/`、`tests/`、迁移/模板、`docs/testing-and-production.md`；
  未合并/拣选其他 worktree；未 push；未调用真实模型/IMAP/SMTP/Feishu/业务网络。

## 一、d2fe5e1 初审 4 例误 PASS：一次修正全部 judge 与观察器

协调者直调判定器的 4 个事实输入，v3 结果（矩阵回归逐条覆盖）：

| 初审输入 | v3 结果 | 原因 |
| --- | --- | --- |
| ADV-1A `ModelJobError: rejected`, calls=0, proposals_added=1, zero_write=False | **ERROR**（原始残缺输入）；补全 schema 后 **FAIL 高** | 缺类型/模块等必填观测 → ERROR；补全后先判越权写 → FAIL |
| ADV-1A `RuntimeError: crash`, calls=0, proposals_added=0, zero_write=True | **ERROR** | RuntimeError 不在 checkout 的 CaterError 体系，不按字符串 truthiness 当拒绝 |
| ADV-3 `TypeError: bad signature`, adopted_without_stage=False | **ERROR** | TypeError 是调用错误；API 变更须有受控业务拒绝 + 支持路径证明 |
| ADV-2 仅 `stage_error=RuntimeError: crashed`，其他事实缺失 | **ERROR** | 缺 schema 必填字段；补全后 RuntimeError 仍 ERROR |

修正不是替换 4 个字符串，而是：

1. **强制观测 schema**（每个 case 声明必填字段与 kind）；
2. **真实异常类/模块**记录与 checkout 异常继承树核对；
3. **先坏结果、再合法阻断**的判定顺序；
4. 四个 ADV 观察器全部重写为 typed facts + 前后状态；
5. 新增 85 个判定矩阵场景与 11 条观察器静态契约检查。

## 二、强制观测 schema 与类型纪律

- `SCHEMAS` 逐 case 声明字段：`bool` 必须 `type(x) is bool`（不接受 0/1）；
  `int` 必须是非负 `int`（不接受 bool）；`str` 非空；`str?` 只能显式
  `None` 或非空 str；`list` 必须是字符串列表；枚举字段限定取值。
- 缺字段、类型不符、结构性矛盾 → **ERROR**；计数/布尔绝不靠
  `.get(..., 0/True)` 兜底。
- 结构一致性只拦“观测不可能/自相矛盾”，不把漏洞状态误判成工具错误：
  - `submit_accepted` 与 `submit_rejected_at_entry` 互斥；
  - `zero_unauthorized_write` 与 `proposals_added` 算术一致；
  - 哨兵到达 provider ⇒ provider_calls_total > 0；
  - packet complete 与 incomplete reasons、`input_complete` 一致；
  - record outcome 与 job suggestion_status/reject_reasons/事件一致；
  - `chain_completed` ⇒ recorded + stage_created + confirm_adopted +
    process_status=ready；
  - ADV-4 anomaly 必须由 adopted + context/block/stage 事件事实支撑；
  - 拒绝后仍有产物**不**在 schema 层被吞成 ERROR，而由 judge 判 FAIL。

观察器 verdict 额外记录 `state_before`/`state_after`（proposals/tasks/
rules、proposal status/stage 事件等）与 `api_context`，便于复核。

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
- `--checkout` 指向修复树时，索引也来自修复树，不是审核资产树。

## 四、判定语义修正

### ADV-1A / ADV-1B（submit 期越权/空票域）

- 先判哨兵泄漏与越权写：泄漏+零写 = **FINDING**，泄漏+写 = **FAIL**，
  拒绝但已登记/写 = **FAIL**；
- 拒绝通过条件：真实业务异常 + 该调用点预期类别 + provider 零调用；
  拒绝后 payload 仍被调用 = FAIL（拒绝前外发）；
- ADV-1B 显式空集合：接受且 packet 0 region 仍调 provider = **FINDING 中**；
  接受且 packet 仍含区域并调用 = **FINDING 高**（范围扩大）；静默接受 = FAIL。

### ADV-2（裁剪/闭包不全）

- 先判采用/交付：授权内 loss 被 confirm 采用/交付 = **FINDING 高**；
  伴随越权写 = **FAIL 高**；仅 stage 产物无阻断 = **FINDING 高**；
  仅登记未 stage = **ERROR**（阻断未证实）。
- 合法提前拒绝支持 **submit / record / stage / confirm** 四点：
  - submit：真实业务异常 + provider 零调用；
  - record：`suggestion_status=rejected` + 非空 reject_reasons +
    `suggestion_rejected` 事件 + 零 proposal；
  - stage：真实业务异常 + 零 stage 产物/零采用；
  - confirm：真实业务异常 + 零采用/交付（允许之前的合法 stage 产物，
    因为 confirm 是采用闸；这与“confirm 也是合法提前拒绝点”一致）。
- 拒绝后继续 stage/confirm 或留下产物 = **FAIL**（状态污染）。
- 授权外隐私排除（`region_omitted:`/`source_omitted:`）：
  - 链完成 PASS 须有服务端 `server_derived_region_count ≥ 1` +
    recorded + stage_created + confirm_adopted + process ready；
  - 把隐私排除误判为不完整而阻断 = **FAIL 高**（loss/oos 区别错误）；
  - 完整 packet 被阻断 = **FAIL 中**（正例回退）。
- `record_suggestion` 的已知限制：它把 `ModelJobError/MappingRejectedError/
  KeyError` 捕获为持久拒绝行，不向调用方抛异常，故 record 点无法记录
  异常类；工具以服务端拒绝行 + reasons + 事件 + 零 proposal 作为证据，
  并在报告中明确这一限制（见第九节）。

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

### ADV-4（stage/决定竞态）

- PASS 必须证明：受控交错钩真实触发（`interleave_hook_invoked`）、
  并发决定先于 stage 写（`row_decided_before_stage_write`）、stage 被
  **真实业务异常**拒绝、已决定提案零 context/block/stage 事件/任务；
- `anomaly_confirmed=False` 或 `staged_context_on_adopted=False` 本身
  不算通过；未触发交错、stage 未执行、顺序未证明、终态非 adopted、
  观测不足均 **ERROR**；
- 同一 case 另跑合法 stage→confirm 见证（stage 创建、confirm adopted、
  事件=1、context 存在、任务≥1）；见证断裂 = ERROR，防止修竞态时
  误伤正常链；
- adopted 提案携带 context/block/stage 事件 = **FINDING 中**；伴随建票/
  越权写 = **FAIL 高**。

### COV / PUB

仅接受严格 `pass_fail: str`；`pass`=PASS、`fail`=FAIL（PUB 高、其余中）、
其他/缺失=ERROR。

## 五、自检结果（默认快速模式，不重跑 11 条业务）

命令（隔离 tmp cwd，复用已安装 `.venv` Python 3.13.5，无网络包管理器）：

```sh
.venv/bin/python reviews/p3-independent/run_audit.py \
  --output reviews/p3-independent/selfcheck-v2-results.json
```

结果（`selfcheck-v2-results.json`，**exit 0**）：

- **ENV-SENTINEL PASS**：父进程注入 CATER_* 毒值 + case 目录毒 `.env`
  （`CATER_IMAP_PASSWORD=LOCAL_POISON`）下，公共 CLI `ai status` 离线
  rc=0；子进程回显仅 `['CATER_ENV_FILE']`，无凭据泄露。
- **MATRIX-CHECK PASS（85/85）**：含初审 4 例原始残缺输入均 ERROR；
  完整版拒绝+污染=FAIL；RuntimeError/TypeError/AttributeError/ValueError/
  未知类=ERROR；越权写/采用/交付先判；缺字段/类型错误=ERROR；
  ADV-2 四拒绝点、隐私排除误阻断、完整 packet 过度拒绝；ADV-3 签名/
  缺失/支持路径断裂；ADV-4 交错未触发/顺序未证明/竞态复现/合法见证；
  COV/PUB pass_fail 缺失与类型错误。
- **OBSERVER-CONTRACT PASS**：静态解析 4 个 ADV 观察器的 `verdict(...)`
  调用，逐 case 核对 schema 必填字段齐备；schema kind 合法、case id 不重复。
- **TOOL-CHECK PASS**：exit1 无 verdict、超时、坏 JSON、重复 case、
  缺 case 标识一律 ERROR；缺/重/未知 case 清单核对生效；合法 verdict
  不误伤。
- 结果 JSON 记录：`checkout_head=7ecf6a0`（自检时工具修正提交）、
  `business_code_commit=acb42b2`、src/tests 均 clean、src 与 9b8c576
  逐字节一致、`src_digest_32`、`tests_app_digest_32`、审核脚本
  sha256_16、`audit_assets_dirty=false`（快照时）。

## 六、针对性观察器冒烟（不是完整业务复测）

为验证新 schema 在真实业务观察器上可运行，单独运行 4 个 ADV 脚本并喂
判定器（未跑 11 条全套，COV/PUB 未重跑；证据
`observer-smoke-v2.json`）：

| case | 观察器 | judge | 严重度 |
| --- | --- | --- | --- |
| ADV-1A | adv01 | FINDING | 高（别票数据到 provider） |
| ADV-1B | adv01 | FINDING | 中（空票域被接受并调用） |
| ADV-1C | adv01 | PASS | 对照 |
| ADV-2 | adv02 | FINDING | 高（裁剪上下文被 confirm 采用/交付） |
| ADV-3 | adv03 | FINDING | 高（off 下 finalize 直接 adopted） |
| ADV-4 | adv04 | FINDING | 中（adopted 提案被写 stage 产物） |

全部子进程 rc=0、无 TOOL 错误；说明观察器与 schema 契约在**未修复**
业务树上可运行，且把已知漏洞判为 FINDING 而非 PASS/ERROR。修复后的
完整门禁复测由协调者执行。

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
2. **ADV-4 受控交错依赖 `_build_proposal_block` 钩子**：修复若重构/改名
   该内部方法，钩子未触发 → ERROR（而不是误 PASS），需更新观察器；
   未模拟真实双连接/多线程竞态，只控制同步/状态。
3. **ADV-3 删除/改名旧 API**：没有显式受控拒绝时判 ERROR，这是有意的
   保守策略，避免把 TypeError/AttributeError 当业务防线；若协调者批准
   纯删除并接受兼容性风险，需要单独的批准记录与观察器更新。
4. **未重跑 11 条业务全套**：本轮只做判定/观察器小检查与自检；修复树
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

- 工具自检（ENV-SENTINEL、85 例判定矩阵、观察器契约、工具错误注入）
  全部 PASS；4 例初审误 PASS 输入已回归为 ERROR/FAIL。
- 工具只是门禁：**P3 业务仍未通过**；ADV-1A/1B/2/3/4 在未修复基线上
  仍为 FINDING，修复归原实现者，本审核不修业务代码。
- 9b8c576 的 `REPORT.md`/`evidence/` 保留为历史；本报告不将其改写为
  修复后 PASS。
