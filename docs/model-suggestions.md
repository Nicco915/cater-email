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
  candidate/role/mode/provider+model 身份/prompt+validator+extractor
  版本/packet 摘要）的 sha256；同显式键 + 不同上下文 →
  `ModelJobConflict`，零新作业；
- **租约**：16 字节随机 token，`UPDATE ... WHERE status='running'
  AND lease_token=?` 原子复核；取消/晚到/旧 token/deadline 过期 →
  `StaleResponseError` + 审计事件，零业务写入；
- **恢复**：只回收 `lease_expires_at < now` 的租约，绝不抢夺存活
  进程；restart recovery 不调用 provider；
- **重试**：传输类错误指数退避（5s 起，上限 300s），超限 failed；
  schema 违规/假引用/超界等**非重试**错误立即 rejected 留痕；
- **deadline**：超时完成一律丢弃（failed + deadline_exceeded）；
- **并发**：`max_running` 上限，provider 调用在 DB 锁外执行；
- **脱敏**：input/result 入库前 sentinel 扫描（私钥/AKIA/sk-/
  bearer/credential 赋值），命中计数落库，秘密绝不入持久层。

## 4. 证据最小化与闭包

- 提交按**服务端票域**裁剪：per-asset (sha256, sheet) 成对授权，
  `trusted_scope.region_ids` 白名单（缺失=旧整表语义；显式空集=
  拒绝全部）；裁剪/超限/不完整在 packet 显式标记
  `complete/incomplete_reasons`，绝不截断后谎称完整；
- packet 有界（字节/单元格/字符上限），越界拒绝提交；
- 输出严格 schema（复用 P1 `parse_proposal` 语义 + 角色模板版本
  PROMPT_VERSIONS），禁止任意表达式/工具/路径/环境键（有界深度/
  键数/条目/字符.walk）；document_understanding 的提案 ID 由服务端
  换发，模型自设 ID 一律替换；
- **引用闭包**：模型引用的 region/evidence/source 必须在授权闭包内，
  假引用立即拒绝；
- `issue_explanation` / `semantic_review` 为纯旁路（bypass），
  永不进入业务路径。

## 5. 规则优先路由（P3.4）

`ModelJobService.route_candidate`：已启用规则唯一命中 →
`rule_matched`（零模型调用）；0/多命中且票域非空 → 提交建议作业；
票域为空 → `scope_pending`（未知归属不自动扩大到整个文件）。
模型意见绝不改写规则匹配条件、绝不充当多匹配胜出决定；模型关闭/
故障不影响旧规则路径。注意：候选在识别阶段不带映射 profile，故
`applies_to.profile` 钉死的规则在路由中不会命中（保守走向建议），
与 stage 通道（profile 来自规则自身）语义不同。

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
