# P3 独立审核报告：票域、数据留存与确认权威

- **审核 base（固定未合入实现）**：`9b8c57660d8f09c65e65640eedd9acf3c4027af0`
  （`P3 2D: tests, pre-P3 v2 compat fixtures, and design doc`，分支
  `Nicco915/cater-ai-p3-audit`，独立审核 worktree）
- **审核性质**：独立 reviewer，未合入 P3 实现者的修复树；本报告仅基于上述
  base commit 的可重放实测，不引用原实现者的任何新提交。
- **政策依据（只读主树绝对路径）**：
  `/Users/nz/Downloads/cater/plan/ai-integration/contracts.md`、
  `p3-contract-review.md`、`tasks/p3-review1.md`。
- **环境纪律**：AppService 仅配 FakeModelProvider（离线零网络）+ Simulator
  网关 + 假引擎；全部 `CATER_*` 环境变量清除，`CATER_ENV_FILE` 显式指向
  不存在的合成 env；每个 case 独立 tmp cwd；未读取主树 .env/keychain/
  商业 input/runtime；未用真实模型/邮箱网络。
- **范围声明**：协调者已直接复现的四项（off 参数绕过、pending 作业伪
  validated 可采用、旧 now 超时通过、坏源 UnboundLocalError）本报告**不**
  作为新发现重复主张；`p3-review1.md` §6（响应有界与入库顺序）中已点名
  的 metadata/日志脱敏修复项亦不作为本报告头条（见「限制」）。

---

## 一、发现（均为协调者四直接复现未覆盖的独立对抗例）

### ADV-1A〔high〕批次绑定 submit 接受调用者 bundle —— 别票数据在 provider 前泄漏

- **实际可达条件（公共 API）**：`AppService.model_jobs.submit_document_understanding(
  bundle=<任意工作簿证据束>, allowed_source_ids=None, allowed_region_ids=None,
  batch_id=本票批次, plan_id=本票方案, candidate_key=本票候选)`——
  绑定字段只进幂等上下文，**不与 bundle 内容做任何一致性校验**
  （`src/cater/app/model_jobs.py:223-256`）。
- **预期**（contracts §1/§5；p3-contract-review 修订§1）：提交必须服务端
  从当前 batch/plan/candidate 与实际资产 hash 推导授权 source/region；
  越界 bundle 在 submit 处拒绝，provider 零调用。
- **实测**：越界工作簿（含哨兵 `OOS-SENTINEL-…` 的合成“别票”工作簿）以
  本票绑定提交 → 作业 `pending` 被接受 → `pump` 调用 provider 一次且
  哨兵字符串出现在 provider 输入中 → 仅在 provider 返回后
  `record_suggestion` 才以 BUNDLE_DIGEST 拒绝。`mapping_proposals` 零新增
  （零越权业务写），但**外发已发生**——泄漏在唯一的拒绝防线之前。
- **零越权写证明**：`proposals_added=0`、作业 `suggestion_status=rejected`、
  `batch_tasks`/`mapping_rules` 无变化（verdict 字段 `zero_unauthorized_write`）。

### ADV-1B〔medium〕显式空 allowed_region_ids（契约=拒绝全部访问）仍被提交并调用 provider

- **可达条件**：同上 API，`allowed_region_ids=set()`（本票 bundle）。
- **预期**（p3-contract-review 修订§1-1）：「明确传空集合必须拒绝全部访问，
  不能当成未限制」——submit 应拒绝，provider 零调用。对照：服务端推导为
  空时 `route_candidate` 正确返回 `scope_pending`（ADV-1C，fail-closed）。
- **实测**：packet `complete=false`、`no_authorized_regions`、0 个 region、
  作业 `input_complete=0`，仍创建并泵送，provider 被调用一次。
- **根因同 ADV-1A**：`_submit` 不校验调用者授权集合与服务端票域的一致性，
  也不拒绝 incomplete/空闭包 packet。

### ADV-2〔medium〕裁剪致 packet 闭包不全（complete=false）无阻拦走完整可采用链

- **可达条件（公共应用路径）**：`ai.mode=assisted` 下
  `cater-app ai suggest-mapping`/`route_candidate` 对含 >200 字符单元格的
  本票工作簿正常提交（minimizer 裁剪该值并置 `value_trimmed:` incomplete）。
- **实测全链**：提交 → 执行 → `record_suggestion`（recorded）→
  `stage_proposal`（v3 冻结块）→ `batch-confirm --staged`（adopted+快照）→
  `process_job`（`ready`，`mapping_confirmation.verified=true`）全部通过。
  不完整痕迹只留在 `model_jobs.input_complete=0` 与 packet
  `incomplete_reasons`；提案、冻结块、快照、输出**无任何 incomplete 标记**。
- **预期**（contracts §1「完整性不能由模型或截断上下文宣称」；p3-review1 §2
  「只能从服务端完整保存且不可变的受保护结果读取」）：record/stage/confirm
  至少一处以输入完整性为由阻断，或采用物显式携带 incomplete 派生标记。
- **要害**：服务端登记/stage/confirm 复核的都是**完整 bundle**（裁剪只发生
  在 packet），模型却只见过截断值——「不得依赖截断上下文」在采用侧失去
  阻断意义。`submit`/`pump`/`record`/`stage`/`confirm` 五处均无
  `input_complete`/`packet["complete"]` 闸门（全库仅 `_submit` 写该字段）。
- **性质说明**：本 case 走合法本票链，无越权数据写；缺陷是完整性闸门缺失。

### ADV-3〔high〕`finalize_proposal` 公开采用旁路：无 stage、无票域复核、无 ai.mode 闸

- **可达条件（AppService 公共对象图）**：
  `AppService.mapping_confirm.finalize_proposal(proposal_id, adopted=True,
  actor=<任意>, reason=<任意>)`。该方法在 `src/` 中**无任何调用方**
  （confirm 事务直接走 `proposal_store.decide_proposal`，
  `src/cater/app/batches.py:1467`），是无约束的遗留公共面。
- **实测**：模型登记的 pending 提案（record_suggestion 已存服务端验证证据，
  恰好满足 `validation_is_adoptable`）在 **ai.mode=off** 下被直接
  `adopted`：`decided_by=any-caller`、无 `staged_context`、无 stage 事件。
  随后合法 `stage_proposal`（因 mode=off 被拒）与
  `confirm --staged`（因「已处于 adopted」被拒）全部阻断——**伪造的人工
  采用审计 + 合法链可用性破坏**。
- **预期**（p3-contract-review §2）：采用永远起于显式人工动作并经
  server-owned per-ticket stage（重提源/重验证/冻结）+ confirm 事务绑定；
  仅 assisted 可用；shadow/off 不得静默升级。
- **零业务交付证明**：`tasks_created=0`、注册表零变化；越权写仅限
  `mapping_proposals.status` 本身（即被滥用的权威写）。

### ADV-4〔medium〕stage 原子发布 UPDATE 缺 `status='pending'` 条件 —— stage/决定竞态

- **代码定位**：`src/cater/app/mapping_confirm.py:634-649`
  `UPDATE mapping_proposals SET staged_context_json=…, frozen_block_json=…
  WHERE proposal_id=? AND staged_context_json IS NULL`——pending 检查在
  读阶段，块构建（重提源+全量重验证）的耗时窗口内提案可被并发决定。
- **实测（受控交错：在 `_build_proposal_block` 内先行
  `decide_proposal(adopt=True)`，再返回真实块构建结果；不 mock 任何业务
  验证器）**：stage 的 UPDATE 命中 → 提案最终 `status=adopted` 且携带
  `staged_context` + `frozen_block` + 一条 `stage` 审计事件；合法
  `confirm --staged` 被「已处于 adopted」阻断。
- **预期**：UPDATE 带 `AND status='pending'`（rowcount=0 → 显式拒绝/幂等
  路径），staged 产物绝不落在非 pending 提案上；与 ADV-3 叠加放大
  可用性破坏。

---

## 二、合法公共链正例（PUB-1）

CLI 公共面全链：`ai set-mode assisted`（settings 审计）→
`ai suggest-mapping --candidate`（服务端推导票域提交）→ 泵送
（`ModelJobService.pump`，注入 FakeModelProvider；CLI run-once 与事件循环
同一代码路径）→ `ai job --json`（服务端换发 proposal_id）→
`ai stage-proposal`（重提源重验证 + v3 origin=proposal 冻结块）→ 重复
stage 幂等返回同一块（stage 事件=1，零写入）→
`batch-confirm --select … --staged key=proposal_id`（事务内复核+原子采用）→
`process_job` 实际输出 `ready`，`mapping_confirmation.verified=true`、
digest 与冻结块一致、origin 绑定 proposal+job lineage；注册表规则数
0→0（不自动启用/新增）。**PASS**。

## 三、点名焦点的覆盖结论（COV，含限制）

- **同文件异 region / 跨资产 sheet 笛卡尔积**：`authorized_ticket_scope`
  为 (资产 sha, sheet) 成对授权。单元级（双 source 同名 sheet，无业务
  mock）与应用级（同文件 TicketB 哨兵）均证实未授权区域不进票域、不进
  packet、不到 provider（COV-1A/1B pass）。多工作簿候选在各引用路径被
  「恰好 1 个」约束显式拒绝。
- **直接 evidence/question/link 引用绕范围**：顶层与问题 evidence_refs
  越界在 **complete 期闭包校验**端到端拒绝（零登记，COV-2A pass）；
  identity_link/exclusion 的 region 越界不被 complete 期闭包检查（已知
  不对称），但在 **record 期 TRUSTED_SCOPE** 被逐条拒绝（COV-2B pass，
  服务端重验证路径无绕过）。
- **immutable stage 漂移**：同上下文复 stage 幂等返回同一块；plan/
  fingerprint/资产/scope 漂移显式拒绝（PUB-1 与 ADV-4 复测一致）。
  限制：stage→confirm 之间 profile/validator 版本漂移不在 confirm 复核，
  推迟到 `process_job` 重算 digest 时显式拒绝（fail-closed 但晚于建票）。
- **metadata/坏响应/异常日志泄漏**：`complete()` 将 provider 自报的
  `model_id/revision/tokens/latency` 原样入 `model_jobs` 未脱敏（
  `model_jobs.py:666-669`），CLI `ai job --json` 原样输出整包输入/结果。
  该面已列入 p3-review1 §6 指派修复（「ProviderResponse metadata…同样受
  类型、范围、长度与脱敏约束」），本报告按约定不重复主张为独立发现。
- **P2 归属限制（非 P3 缺陷）**：preview 剖析器把检测到的所有 sheet
  （含无法识别 sheet）都写进候选 regions——若同文件夹带别票 sheet 且被
  剖析器识别，服务端票域会一并授权。真正的同文件异票隔离依赖 intake
  候选归属（P2 范围）；P3 授权给定后未见绕过。
- **issue_explanation 旁路**：advisory-only、每任务限界、结果带 bypass
  永不进业务路径；issue 文本无票域最小化（整段 message 入 packet），
  属数据最小化弱点但无采用链影响，列为限制不列为发现。

## 四、可重放证据

```sh
sh reviews/p3-independent/run_all.sh     # 汇总至 evidence/verdicts.jsonl
```

- 每个 case 的完整 verdict（含真实 HEAD、可达条件、预期/实际、严重度、
  零越权写字段）在 `evidence/verdicts.jsonl`；逐 case 全量输出在
  `evidence/*.log`。全部数据合成（假发票号/MSO/序列号/哨兵串）。
- 脚本 sha256（审核时）：

| 文件 | sha256 |
| --- | --- |
| harness.py | 16379b5f…f9092eb |
| adv01_submit_scope_leak.py | 8bd26e0b…2ff815 |
| adv02_incomplete_packet_adopted.py | 344449d7…487394 |
| adv03_finalize_bypass.py | 935a9d39…03878c6 |
| adv04_stage_decision_race.py | 95f5a261…016601 |
| cov01_scope_pairs_and_refs.py | 5b8b633a…d15d74d |
| pub01_public_chain.py | db39b47c…59b6206 |
| run_all.sh | 86d7a47a…4b617b2 |

（完整摘要见各文件旁注；重跑后如对脚本有改动请以 `git` 中提交版本为准。）

## 五、处置建议（交协调者，不自行修复业务代码）

1. ADV-1A/1B：封闭调用者 bundle/allowed_* 入口——批次绑定提交必须服务端
   推导（`authorized_scope_for_candidate` 已具备），显式空集合与
   bundle/candidate 摘要不符在 submit 即拒绝（零 provider 调用）。
2. ADV-2：`record_suggestion`/`stage_proposal` 复核 `job.input_complete`
   与 packet complete，或采用物派生显式 incomplete 标记。
3. ADV-3：删除或收敛 `finalize_proposal`（唯一采用路径必须是
   confirm 事务内的 decide）。
4. ADV-4：stage 原子 UPDATE 增加 `AND status='pending'` 条件。
