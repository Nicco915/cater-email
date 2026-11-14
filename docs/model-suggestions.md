# 模型建议与持久作业（P3 设计/边界/限制）

本文档描述 P3（provider 抽象 + durable model jobs + 证据最小化 +
规则优先路由 + 本票提案 staging）的设计、信任边界与已知限制。
真实外部 provider 适配**不在本文范围**：任何真实模型网络流量属于
Gate A 待决项，当前全部路径离线（缺省 provider 为
`FakeModelProvider`，零网络、可脚本化、逐请求留痕）。

## 1. 三层权限分离（核心不变量）

1. **模型提案**：模型只能产生"建议"（pending 提案、旁路解释）。
   模型输出绝不直接落业务表，绝不写 task_issues / 快照 / 输出。
2. **本票 stage/confirm**：采用永远起于显式人工动作
   （`mapping_confirm.stage_proposal` / `batch-confirm --staged`），
   服务端在 stage 与 confirm 两个检查点分别复核 scope/版本/作业/
   pending/当前 plan。stage 不可变：proposal_id 即 stage ID，
   同上下文幂等返回同一块，漂移显式拒绝并要求重新分析。
3. **通用规则启用**：注册表规则经独立人工登记 + 审核流程，
   模型路径**绝不**自动启用/停用/改写任何规则，也不伪造 rule key。

## 2. ai.mode 闸（SettingsService 审计）

`ai.mode ∈ off | shadow | assisted`（默认 `off`，变化全部记
config_versions，actor/reason 必填）：

- `off`：提交即拒绝，执行泵送零 provider 调用（提交与执行两处复核）；
- `shadow`：建议可记录，但不得本票 stage/confirm（不得静默升级）；
- `assisted`：可对服务端已登记 pending 提案做本票 staging；
  已确认快照的**重放不依赖当前模式**（重放是纯程序复核）。

升级 shadow → assisted 必须显式设置并留审计理由；不存在"silent
upgrade"路径。

**授权代次（P3 二审§1）**：每次 `ai.mode` 变更（含 off→assisted 回切）
都推进 `config_versions` 的审计代次。作业在认领事务内绑定
`execution_mode/_epoch`；provider 调用前、完成、发布、stage、confirm
分别比较当前 mode/代次与执行时绑定。调用期间发生 off/shadow 事件（即使
随后切回 assisted）的在途结果保留安全审计、但降为 `suggestion_status=
'rejected'`、零提案发布；绝不改旧 `job.mode` 来升级，也不把旧结果套
当前模式重签。

## 3. Durable 作业队列（SQLite，migration 18）

`model_jobs` / `model_job_events` / `mapping_stage_events`
（+ `mapping_proposals.staged_context_json`）：

- **幂等与版本绑定**：默认键 = 规范化上下文（batch/plan id+version+
  fingerprint/candidate/role/mode/provider+model+provider 修订/prompt+
  validator+extractor+minimizer+adapter 版本/提案与验证 schema 版本/
  profile 目录摘要/packet 摘要）的 sha256——任何一处代码/配置/目录
  漂移都会得到新键，绝不静默返回语义不同的旧作业；同显式键 + 不同
  上下文 → `ModelJobConflict`，零新作业。作业行另存
  `request_versions_json`（原始受保护请求版本）与 `result_digest`；
  执行/发布/stage/confirm 逐项与当前代码比较，不匹配显式失效并要求
  重新分析（历史 NULL 绑定 fail-closed），绝不给旧结果套当前 pin
  静默重签。**身份边界**：provider_id/model_id/provider revision/
  adapter 实现、prompt/schema/validator/extractor/minimizer/adapter
  版本与 profile 目录摘要都影响请求语义，任一变化=新请求版本，必须
  重新分析；provider 返回的 tokens/latency 等运行元数据不影响授权，
  只做有界审计。
- **租约**：16 字节随机 token，`UPDATE ... WHERE status='running'
  AND lease_token=?` 原子复核；取消/晚到/旧 token/deadline 过期 →
  `StaleResponseError` + 审计事件，零业务写入；
- **时效边界（统一有界规则）**：`lease_expires_at > now AND
  deadline_at > now`，**等于截止即过期**——`_guarded_update` 的 Python
  侧检查与落库 SQL 条件一致，不能只验证调用开始时间；
- **时钟权威（P3 二审§2）**：pump 每轮重新读统一时钟做过期收割/恢复/
  选队；acquire 在 **BEGIN IMMEDIATE 取得写锁之后**再读 `tx_now`（容量
  只计存活租约、候选选择、租约起算、事件时间），候选解码/版本判定后
  **认领 UPDATE 前重读 `claim_now`**（deadline 等号即过期，绝不认领）；
  provider 调用边界（P3 final-boundary§2）：先完成所有可能耗时的
  授权/版本/源复核，再读最新作业核对 status/token/owner，最后才取真实
  `call_now` 核对 lease/deadline（等号过期）；慢检查绝不排在最终时效
  核对之后。complete/fail/reject/cancel 在提交事务**取得锁之后**重读
  终判时刻，锁后仍有授权判定/序列化/哈希等耗时工作时，**最终写入前
  再读 `guard_now`**，SQL 守卫与时间戳用最后时刻。验证、等待事务锁
  期间推进的时间绝不被旧 now 掩盖；`pump(now=...)` 仅是测试/回放用
  的“从该时刻起按真实单调时间前进”的模拟时钟，生产路径不固定入口
  时间；
- **恢复**：只回收 `lease_expires_at <= now` 的租约（等号即过期），绝不抢夺存活
  进程（额度计数/候选选择/认领全在单事务内，跨进程并发也不超
  `max_running`）；restart recovery 不调用 provider；
- **重试**：传输类错误指数退避（5s 起，上限 300s），超限 failed；
  schema 违规/假引用/超界等**非重试**错误立即 rejected 留痕；
- **deadline**：超时完成一律丢弃（failed + deadline_exceeded）；
- **并发**：`max_running` 上限，provider 调用在 DB 锁外执行；
- **脱敏**：input/result/metadata（model_id/revision/tokens/latency）/
  错误文本/CLI 出口统一 sentinel 扫描 + 有界截断，命中计数落库，
  秘密绝不入持久层/日志/终端。

## 4. 证据最小化与闭包

- 提交按**服务端票域**裁剪：per-asset (sha256, sheet) 成对授权，
  `trusted_scope.region_ids` 白名单（缺失=旧整表语义；显式空集=
  拒绝全部访问，提交即拒、零 provider 调用）；批次绑定提交只接受
  批次/方案/候选 ID——bundle/allowed_ids 由服务端从当前可信 plan/
  候选/资产 hash 推导，调用者无法自带越界 bundle（P3 初审§4 /
  ADV-1A/1B）；
- **完整性是"对本票授权范围"而言的**（ADV-2）：授权集**之外**的
  source/region 排除记入带版本的 `scope_exclusion` 审计事实
  （`authorized_scope_completeness`），不破坏 `complete`；授权集
  **之内**的证据丢失（coverage 不全、值裁剪、预算超限、授权区域
  为空）才是 `incomplete_reasons` → `input_complete=0`；
- **内容完整性（P3 二审§6）**：授权区域**内**必要证据（cell 的
  raw/normalized/formula/cached 值）被秘密哨兵脱敏替换时，不只是一条
  redactions 计数：packet 的版本化 `content_integrity` 记录
  `definition=authorized_evidence_cells`、`redacted_evidence_ids` 与
  `complete=false`，`input_complete=0`；授权**外**排除仍只记
  `scope_exclusion`（不破坏 complete），非必要元数据脱敏只计数。
  必要证据集合由服务端最小化器定义，绝不由模型自证；
- **采用侧 fail-closed**：`input_complete=0` 的 document_understanding
  结果可执行留评测，但发布闸拒绝登记提案（原因 + 重分析提示），
  stage/confirm 无对象，截断上下文绝不进入采用链；
- packet 有界（字节/单元格/字符上限），越界拒绝提交；脱敏后重算
  packet digest（幂等键绑定最终外发字节）；
- 输出严格 schema（复用 P1 `parse_proposal` 语义 + 角色模板版本
  PROMPT_VERSIONS），禁止任意表达式/工具/路径/环境键；**有界结构
  检查（深度/键数/条目/字符/整数位宽/有限浮点/允许的 JSON 类型）
  先于任何递归转换/脱敏/序列化**，超限/未知对象只生成固定有界形状
  摘要（preview ≤500 字符 + **preview_digest**，明确
  `digest_scope=bounded_preview_v1`，不冒称完整响应哈希）与原因，
  服务/队列继续处理；provider metadata（model_id/revision/tokens/
  latency）只接受白名单 primitive 类型/范围/长度，未知嵌套对象/
  NaN/Inf 受控拒绝，绝不先 str()/repr() 展开；document_understanding
  的提案 ID 由服务端换发，模型自设 ID 一律替换；
- **引用闭包**：模型引用的 region/evidence/source 必须在授权闭包内——
  evidence/question 顶层引用与 identity_link/exclusion 等**任意位置**
  的内联受控 ID 引用同一防线（complete 期统一校验 + record 期
  TRUSTED_SCOPE 复核），假引用立即拒绝；
- `issue_explanation` / `semantic_review` 为纯旁路（bypass），
  永不进入业务路径。

## 5. 规则优先路由（P3.4）

`ModelJobService.route_candidate`：已启用规则唯一命中 →
`rule_matched`（零模型调用）；0/多命中且票域非空 → 提交建议作业；
票域为空 → `scope_pending`（未知归属不自动扩大到整个文件）。
模型意见绝不改写规则匹配条件、绝不充当多匹配胜出决定；模型关闭/
故障不影响旧规则路径。

**profile 钉死规则的受控实例化**（P3 初审§5，不写"已知限制"迁就）：
`detect_profiles(bundle)` 从可信证据束的结构前件确定可实例化 profile
集合——通用前件 = 某 sheet 某行归一化表头覆盖 profile `required`
全部字段的注册别名（双侧同一归一化）；`parts_invoice_kit_v1` 另有
受控费用 label 词表前件（allocated kit 判费结构）。规则按
`applies_to.profile ∈ 检出集合` 判定，**唯一命中在 off/模型故障下
仍返回 rule_matched**；0/多检出保持显式歧义走向建议，绝不猜 profile、
绝不放宽规则约束。

## 5b. 两阶段结果发布（原子权威 + 可恢复）

`complete()` 有界校验通过后**单事务**写入受保护结果/结果摘要并置
`suggestion_status='pending_record'`（document_understanding）或
'recorded'（旁路角色），SQL 守卫在取得写锁后的 `tx_now` 上判定
`lease_expires_at > tx_now AND deadline_at > tx_now`（等于即过期，
锁等待后过期同样拒绝）——事务外崩溃 → 租约过期 → 重排队（允许重调
模型）；事务内崩溃 → 由 `publish_pending_records` 扫尾补发布。
执行期授权/版本不匹配的在途结果以 `succeeded/rejected` 保留审计，零
提案发布。

`publish_suggestion` 只读作业落库结果（**绝不接受调用者 validated**）：
先在事务外重推导票域并重跑服务端验证/适配（不持 DB 锁），随后在**同一
BEGIN IMMEDIATE 事务**内完成最终权威复核（job 状态/结果摘要/模式代次/
原始请求版本/当前 plan+fingerprint/候选资产清单/**事务内资产字节
重哈希**）→ 最终写入前再核对一次模式代次/版本 → 提案 INSERT →
写指针前最后读取 `commit_now` 并再次核对授权 → job 指针 UPDATE
（`suggestion_status='pending_record' AND proposal_id IS NULL`，
rowcount 必须为 1）→ 事件，整体提交或整体回滚。`rowcount=0`
一律抛错回滚，绝不遗留新提案或错误事件；唯一约束 `IntegrityError`
只在该既有行确属同 batch/plan/candidate/摘要/资产清单/created_by 时
安全接管（旧半发布孤儿），任意其它完整性错误绝不盲当幂等。发布失败
（坏源/旧 plan/验证不过/版本漂移）受控迁移 `rejected` 并审计，绝不
复活终态。stage lineage 硬绑定：作业必须 `succeeded` + `recorded`
+ `assisted` 且 `job.proposal_id == proposal_id`；confirm 事务再次
全量复核（digest 三方一致/票域/资产清单/lineage/mode/执行代次/原始
请求版本）。

## 5c. stage 原子性与采用权威（ADV-3/4）

- stage 首写 `UPDATE ... WHERE staged_context_json IS NULL AND
  status='pending'`：块构建（重提源+全量重验证）窗口内被并发决定的
  提案，staged 产物**绝不落在非 pending 行**；rowcount=0 重读状态，
  非 pending 显式拒绝（不把竞态误当幂等成功），同上下文且仍 pending
  才幂等返回同一块；
- **stage 最终权威窗口（P3 final-boundary§1）**：构块前的 adoption
  检查只是预检；取得 stage 写锁后、写入前必须事务内重读提案
  status/绑定/digest、来源作业 lineage/状态、ai.mode 授权代次、作业
  原始请求版本、批次当前 plan 与 fingerprint。构块期间 off/off→
  assisted 或 profile/minimizer 漂移一律零 stage/context/block，只在
  事务外补 reject 审计（绝不写 stage 成功事件）；合法 stage→confirm、
  决定竞争 CAS 与已确认冻结重试不变；
- **唯一采用路径是 confirm 事务**：`finalize_proposal(adopted=True)`
  公开旁路已封闭（显式拒绝并提示走 `batch-confirm --staged`）；
  `adopted=False`（显式拒绝）保留可审计；
- **模型来源提案的 adopted 权限（P3 adoption authority）**：
  `ProposalStore.decide_proposal(adopt=True)` 对模型来源提案一律
  真实业务拒绝且零状态/零决定字段/零任务，无论是否传入真实 conn、
  调用方是否自开事务、当前 mode/epoch 或有没有 stage 上下文；模型
  来源按真实 `model_jobs` lineage 行或 `created_by` 前缀 `model:`
  判定（不单凭可伪造字符串，声明 model 但无 lineage 也 fail-closed）。
  唯一 adopted 写入点是 `BatchService.confirm_and_create` 内的受控
  `_ConfirmedAdoption` 能力 + 私有 `_adopt_confirmed_proposal`：在
  确认事务内复核 pending/绑定/job lineage/当前 mode 代次/原始版本/
  plan+fingerprint/源 hash/冻结块 origin/validation 证据后，与建票/
  事件同一事务提交；conn 非 None、caller bool/role、伪造 checks 都
  不构成授权。`adopt=False` 拒绝动作仍走原权限流程；P2 非模型规则
  提案的公开 decide 行为不变。此修复无 schema 迁移，不回填/升级旧
  job 或 shadow 结果；
- confirm 建票前复核冻结块记录的 profile definition digest /
  validator / extractor / adapter 版本 pin：stage 后代码/受控定义
  漂移显式拒绝（零建票），不拖到 core 重放才失败；
- **stage/confirm 复核作业原始版本**（P3 二审§3）：除冻结块 pin 外，
  还比较作业 `request_versions`（含 minimizer/提案与验证 schema/
  profile 目录摘要/provider 身份）与 `execution_mode_epoch` 同当前
  代码/模式代次；profile version 2→3、minimizer 或目录摘要在 stage
  后变化都会显式拒绝，`staged_context.authorization` 记录绑定的
  mode/代次/版本摘要供审计。

## 6. v2 兼容

P3 前的 schema=2 rule 冻结块继续可重放：`trusted_scope` 无
`region_ids`（缺失=旧语义，整表票域）、digest 走
`compute_mapping_digest`，与 P3 前**逐字节一致**（验收 fixture：
`tests/fixtures/model_p3_v2_compat/`，协调者以已验收 P2 代码真实
生成的纯合成 parts/kit 两套块 + 未改字节源）。v2 块不得携带
`origin` 字段（来源互斥），v3 块 `origin ∈ {rule, proposal}` 互斥。

## 7. 公共 CLI

```
cater-app ai status|set-mode|jobs|job|run-once|cancel \
            |suggest-mapping [--route]|explain-issues|stage-proposal
```

只读查询默认；submit/cancel/stage/set-mode 全部显式且审计。
`run-once` 为手动泵送（真实 provider 待 Gate A 前即离线 fake）。

## 8. 已知限制 / 后续

- 真实 provider 适配（含凭据来源、超时/配额、成本护栏）待 Gate A；
- 作业泵送目前随 `poll_once` / `ai run-once` / recovery 触发，
  无独立调度进程；
- 首版单票工作簿约束与 P2 一致（候选恰好 1 个工作簿）；
- `semantic_review` 仅记录与评测挂钩，无自动反馈回路；
- E.4 报告的伪 TOTAL 末行 staging 吞行缺陷属 P2 范围，由协调者
  在原 P2 树修复，不在本阶段处理。
