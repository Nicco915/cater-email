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

## 3. Durable 作业队列（SQLite，migration 18）

`model_jobs` / `model_job_events` / `mapping_stage_events`
（+ `mapping_proposals.staged_context_json`）：

- **幂等**：默认键 = 规范化上下文（batch/plan id+version+fingerprint/
  candidate/role/mode/provider+model+provider 修订/prompt+validator+
  extractor+minimizer+adapter 版本/profile 目录摘要/packet 摘要）的
  sha256——任何一处代码/配置/目录漂移都会得到新键，绝不静默返回
  语义不同的旧作业；同显式键 + 不同上下文 → `ModelJobConflict`，
  零新作业；
- **租约**：16 字节随机 token，`UPDATE ... WHERE status='running'
  AND lease_token=?` 原子复核；取消/晚到/旧 token/deadline 过期 →
  `StaleResponseError` + 审计事件，零业务写入；
- **时效边界（统一有界规则）**：`lease_expires_at > now AND
  deadline_at > now`，**等于截止即过期**——`_guarded_update` 的 Python
  侧检查与落库 SQL 条件一致，不能只验证调用开始时间；
- **时钟**：complete/fail_attempt 缺省读完成时刻真实时钟（可注入统一
  时钟），**绝不沿用 pump 入口 now**；长调用协议 = lease 60s 不续租 +
  deadline 300s 有界：调用返回时已过期的结果一律零写入拒绝，由恢复
  流程处理（可能重排队重调模型），绝不静默采纳；
- **恢复**：只回收 `lease_expires_at < now` 的租约，绝不抢夺存活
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
- **采用侧 fail-closed**：`input_complete=0` 的 document_understanding
  结果可执行留评测，但发布闸拒绝登记提案（原因 + 重分析提示），
  stage/confirm 无对象，截断上下文绝不进入采用链；
- packet 有界（字节/单元格/字符上限），越界拒绝提交；
- 输出严格 schema（复用 P1 `parse_proposal` 语义 + 角色模板版本
  PROMPT_VERSIONS），禁止任意表达式/工具/路径/环境键；**有界结构
  检查（深度/键数/条目/字符）先于任何递归转换/脱敏/序列化**，超限
  只留有界摘要（preview ≤500 字符 + digest）与原因，服务/队列继续
  处理；document_understanding 的提案 ID 由服务端换发，模型自设
  ID 一律替换；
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

`complete()` 有界校验通过后**单事务**写入受保护结果并置
`suggestion_status='pending_record'`（document_understanding）或
'recorded'（旁路角色），SQL 守卫 `lease_expires_at > now AND
deadline_at > now`（等于即过期）——事务外崩溃 → 租约过期 → 重排队
（允许重调模型）；事务内崩溃 → 由 `publish_pending_records` 扫尾
补发布。`publish_suggestion` 只读作业落库结果（**绝不接受调用者
validated**），发布前重推导票域并重跑服务端验证，幂等条件
`WHERE suggestion_status='pending_record'`（rowcount 守卫）+ 服务端
签发的确定性 `proposal_id`（INSERT 唯一约束第二道防线）恰好一次；
发布失败（坏源/旧 plan/验证不过）受控迁移 `rejected` 并审计，绝不
复活终态。stage lineage 硬绑定：作业必须 `succeeded` + `recorded`
+ `assisted` 且 `job.proposal_id == proposal_id`；confirm 事务再次
全量复核（digest 三方一致/票域/资产清单/lineage/mode）。

## 5c. stage 原子性与采用权威（ADV-3/4）

- stage 首写 `UPDATE ... WHERE staged_context_json IS NULL AND
  status='pending'`：块构建（重提源+全量重验证）窗口内被并发决定的
  提案，staged 产物**绝不落在非 pending 行**；rowcount=0 重读状态，
  非 pending 显式拒绝（不把竞态误当幂等成功），同上下文且仍 pending
  才幂等返回同一块；
- **唯一采用路径是 confirm 事务**：`finalize_proposal(adopted=True)`
  公开旁路已封闭（显式拒绝并提示走 `batch-confirm --staged`）；
  `adopted=False`（显式拒绝）保留可审计；
- confirm 建票前复核冻结块记录的 profile definition digest /
  validator / extractor / adapter 版本 pin：stage 后代码/受控定义
  漂移显式拒绝（零建票），不拖到 core 重放才失败。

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
