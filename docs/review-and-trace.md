# P4 人工审核与追溯界面（设计、边界与数据清理影响）

状态：2026-11-15 P4 离线实现。本阶段只做 **离线 fake/合成** 验证；
真实模型供应商（Gate A）、真实业务歧义（Gate B）与真实目标系统上传
（Gate C）仍未开放。本文描述当前代码可验证的行为，不把 fake 覆盖
当成真实模型/真实用户验收。

相关：`plan/ai-integration/README.md` P4.1–4.5、`contracts.md` §2/§3/§5、
`docs/model-suggestions.md`（P3 作业/提案边界）。

## 1. 页面与入口

| 入口 | 作用 | 关键限制 |
|---|---|---|
| `GET /batches/{id}`（既有） | 批次页新增识别状态、enabled 规则版本、模型建议与验证摘要、异步作业状态 | 渲染只读预检；**不泵送 provider**，不等待模型 |
| `GET /batches/{id}/review` | 例外确认页：按票显示原文/单元格/公式、问题、建议、逐条 checks、stage/拒绝/重新分析入口 | 跨批次 proposal/候选一律 404/不可见 |
| `POST /batches/{id}/review/analyze` | 显式提交分析或重新分析（新作业） | `ai.mode=off` 明确拒绝；在途作业/并存 pending 被拒绝；规则唯一命中时零模型调用 |
| `POST /batches/{id}/review/stage` | 把服务端 pending 提案变为本票冻结映射的 **准备** 状态 | **不是采用**；仅 assisted；旧方案/漂移/越权/无 lineage 拒绝且零写入 |
| `POST /batches/{id}/review/reject` | 显式拒绝 pending 提案（保留审计） | 只有 pending 可拒绝；不影响已确认快照/旧任务 |
| `GET /model-jobs`、`GET /model-jobs/{id}` | 作业列表/详情：provider/model、prompt/schema 版本、输入摘要、脱敏输出、tokens/latency、错误/取消/拒绝、append-only 事件 | 只读；不泵送；不展示 lease token；不采集内部思考链 |
| `GET /rules`、`POST /rules/{key}/{version}/review` | 通用规则启用/停用（独立 actor/role/理由/确认） | 与模型提案、本票采用严格分离；模型路径绝不自动改规则 |
| `POST /batches/{id}/confirm`（既有） | **唯一采用路径**：确认建票事务内复核并原子采用 staged 提案 | 未 staged/越权/旧 plan/fingerprint/资产漂移零采用 |
| `GET /tasks/{id}/trace` | 输出 artifact/sheet/cell 或 record/field 的完整追溯 | 只读、按 task 限定；跨任务/不存在 404 |

三层权限动作保持分离：

1. **模型建议**：只写 `model_jobs` / `mapping_proposals` / 审计事件，
   不写业务表、不审批、不采用；
2. **本票 stage/confirm**：stage 只是准备（同一 proposal 不可覆盖；
   漂移需重新分析），采用只发生在 `confirm_and_create` 的确认事务；
3. **通用规则启用**：独立的 `rule_reviews`，不会把本票 stage/采用
   泛化成规则，也不会因规则状态变化改写已确认快照/旧任务。

## 2. 状态、失败与失效（全部留痕）

- `ai.mode=off`：提交分析直接拒绝并显示明确原因，零 provider 调用；
  `/model-jobs` 仍可查看历史作业；页面不会静默切到 shadow/assisted。
- `shadow`：建议/验证可记录，但不能本票 stage/采用；页面显式提示
  “不能本票 stage”，不会静默升级。升级必须显式改设置并重新分析。
- `assisted`：可对服务端已登记、已成功发布、lineage/版本/pin 复核通过
  的 pending 提案做本票 staging。
- 作业成功、失败、取消、schema/闭包拒绝、晚到响应（旧租约 token/终态/
  过期）、模式代次/请求版本漂移全部在 `model_jobs` / `model_job_events`
  / `mapping_stage_events` / `mapping_proposals` 中保留；晚到/失效只追加
  审计，零业务状态变更。
- 页面查询本身不改变任何作业状态；异步作业由既有 poller/CLI 泵送，
  网页渲染不阻塞在 provider 上。

## 3. 追溯链（实际读取的数据）

从输出产物开始：

```
task_artifacts（artifact 路径 + sha256 + 模板 key/模板 sha256）
  → spec（固定模板 sheet/数据起始行/列→字段/数值列）
  → 读取输出单元格（openpyxl 只读、data_only；不执行宏/公式）
  → 行内记录键 → field_provenance（record_key + row_index + field + value）
  → source_ref（文件名/sheet/cell 或正文表/行；computed/fixed/reference 说明）
  → 按数据库登记的 tasks/batches/inputs/assets 路径读取来源单元格：
    原值 + 公式文本 + 缓存值/是否有缓存 + 来源文件哈希复核
  → batch_tasks/快照（trusted_hash/verified_hash、schema、mapping 冻结块）
  → mapping_digest / rule@version 或 proposal_id+digest / 来源 job
  → task_issues / layout checks / mapping execution checks
  → 批次确认、source_reviews、stage events、提案决定、目的国确认事件、
    人工 overrides
  → 固定模板契约与产物登记模板哈希（与当前模板哈希对比）
```

要点：

- `field_provenance.row_index` 是 P4 新增的稳定输出行身份；重复料号按
  输出行号区分。历史行没有 `row_index` 时页面会显式标注“无法唯一定位”，
  绝不任取一行。
- `P4` 之前的任务，`field_provenance.source_kind/source_ref_json` 可能为
  NULL（历史写入只保存了值）；追溯会显示“来源未记录”，不会用当前
  数据库值反推历史来源。
- 来源文件按“确认快照不可变副本 → 批次原始资产 → 任务输入”的顺序
  定位；同名多哈希时拒绝猜测。`.xls` 只能显示可读值与“无公式信息，
  不冒充缓存”；xlsx 公式只展示文本，绝不执行。
- 输出字段没有直接 provenance 时（例如某些参考/固定/派生列），页面
  显示“未记录/不适用”，并保留同记录其他字段供人工核对；不创建
  虚构的审计列，也不向输出模板写任何追溯列。P4 对整机输出补充了真实
  参考/固定/派生列的 provenance（值不变，只增加来源留痕）。

追溯完整度标签：

- `完整`：batch 任务同时具备可信快照、冻结映射、输出产物、字段来源、
  可读来源证据、模板哈希；
- `完整（旧单票路径）`：旧路径不适用冻结映射/快照，但产物/来源/模板
  哈希链完整；
- `部分`：明确列出缺失环节（如历史产物未登记模板哈希、来源被清理）；
- `不可信`：产物/来源/快照哈希不一致、输出值与标准值不一致，或当前
  模板字节与产物登记模板哈希不一致。

## 4. 安全边界

- 页面只绑定回环地址；保留既有 `Host` 校验、CSRF token、同源 `Origin`
  校验、Jinja 自动转义、CSP（无 inline script）。
- 所有新增 POST 都是显式动作并校验 CSRF/Origin；模型/问题文本只作为
  数据渲染，不执行 HTML/脚本。
- 追溯只按 `task_id` 限定 artifact/record，跨任务或不存在一律 404；
  批次审核只显示 `batch_id` 范围内的候选/提案；跨批次 proposal 的
  stage/reject 返回 404 且零写入。
- 文件不接收客户端路径：只读取数据库登记的 artifact/snapshot/asset/
  input 路径，并校验解析后仍位于本次 `runtime` 根目录内；产物额外
  重算 sha256 与登记值比对。
- 页面不展示 `.env`、凭据、lease token；作业输入/结果在入库前已做
  服务端脱敏，展示层再做一次有界/脱敏处理。
- 不新增真实网络调用：P4 全部 fake/offline；真实 provider 仍需 Gate A。

## 5. 可检出篡改 vs “防管理员篡改”

- **普通 append-only + 哈希可检出**：审计表只追加；artifact/source/
  snapshot 都登记 sha256；追溯会重算并比对。文件被改动、快照被改、
  输出与标准值不一致都会被页面标为 `不可信`。
- **不是防管理员篡改**：本机 SQLite/文件系统的管理员可以同时改写文件
  和数据库中的登记哈希，也可以删除审计行/备份；本阶段没有外部 WORM、
  远程签名或独立公证。哈希只能证明“与当前登记值不一致”，不能证明
  “从未被有权限的人改过”。
- 模型建议/confidence/问题文本不是事实或批准；追溯展示它们只为人工
  核对，不能替代已确认快照、价格/身份决定或用户 Gate。
- 不采集模型内部思考链；只保留请求版本、输入摘要、可见输出、错误/
  拒绝理由和采用状态。

## 6. 备份、保留期、清理对追溯的影响

| 操作 | 影响 |
|---|---|
| `runtime/backups/cater-*.sqlite3`（数据库备份） | 备份包含任务/版本/来源/问题/产物登记/作业/提案/规则/事件等 DB 行；**不包含** runtime 下的附件、输出文件、快照 JSON、批次资产。仅恢复 DB 备份会得到“登记存在但文件缺失”的部分追溯。备份按 `backup_retention` 轮转，旧备份被删除。 |
| 任务文件保留期 `task_file_retention_days` | 只清理终态（COMPLETED/CANCELLED）且早于保留期的 `runtime/tasks/<task>` 目录，DB 行保留；之后 artifact 文件/来源副本/`references.json` 可能不可读，追溯显示“文件缺失/部分”，但字段来源与登记哈希仍可核对。 |
| 永久清理任务文件（回收站、显式确认） | 删除该任务所有 runtime 文件（含输出、输入副本、reference/request 快照），DB 摘要（task/versions/events/provenance/artifacts 行）保留；追溯仍能显示登记值与哈希，但无法再打开产物/来源字节。 |
| 测试数据清空（仅测试身份、二次确认、先备份） | 删除 tasks/versions/inputs/overrides/issues/provenance/artifacts/events/outbox/mail 及对应 runtime 任务/邮件文件。**当前实现不删除 batch/`mapping_*`/`model_*`/`source_reviews`/`rule_*` 表**，因此清空后这些历史行可能引用已不存在的任务/批次，相关追溯会显示缺失；生产 runtime 不应依赖该操作做归档。 |
| 日志保留期 `retention_days` | 仅删除 JSONL 日志文件；不影响 DB/快照追溯。日志中也不保存完整正文/凭据。 |
| 参考机型库编辑 | 任务版本若已保存 `references.json`，追溯显示该版本快照；P4 之前/未保存快照的版本只能显示当前参考值并明确“无历史快照”，不冒充历史。 |
| 快照目录 | 已确认快照目录永不覆盖；未被引用的失败发布目录由既有 sweep 清理。清理快照/批次资产会使 batch 任务无法再证明映射/来源，即使 DB 行仍在。 |
| 模板文件变更 | 产物登记了写入时的模板 key 与模板字节哈希；之后模板被编辑会显示“当前模板哈希与产物登记不一致”。历史产物未登记模板哈希时明确显示未记录。 |

## 7. 已知限制与后续阶段

- P4 的 trace 覆盖已登记 `task_artifacts` 的输出；已确认批次子任务当前
  仍处于 `execution_hold=1`，`run-batch-offline` 的离线报告产物不会写入
  `task_artifacts`。批次执行/产物登记与真实输出验收属于 P5；P4 不把
  离线报告冒充已登记追溯。
- P4 之前写入的 `field_provenance` 缺 `row_index`/来源列；这些历史任务
  只能显示值并标注缺失，需要重新处理/重新确认才能获得完整新链。
- 真实 provider、真实邮件、真实用户复核与目标系统上传仍未验收；
  `evals/ai_mapping` 与 `docs/ai-mapping-evaluation.md` 是独立 DeepSeek
  资产，本阶段未修改。
- 固定模板表头/列位/保护行/样式不变；本阶段只增加数据库侧的模板绑定
  与追溯展示，**没有给输出文件增加任何审计列**。
