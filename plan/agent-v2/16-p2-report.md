# P2 集成验收报告

基线为 P1 提交 `c49b7aa`（基于 P0 `72e3fe5`），保留并变基 P2 独立准备提交 `901ab13`（原 `1378781`），开发分支为 `Nicco915/cater-v2-p2`。未触碰 Lite 生产、Core/App 代码或真实交付渠道，未推送 `main`。所有验收均使用合成夹具。

## 协作分工与审核

按 `plan/agent-v2/00-overview.md` 由 Orca 并行派发并完成代码审核与集成：

- **Grok**：扩展 `src/cater/agent_v2/sandbox.py`（多文件只读挂载 `sources`、`sandbox_mount_map`、全量源哈希 postcheck）、`src/cater/agent_v2/adapter.py`（`template_digests` 与 `write_and_verify` 统一配件/整机出表、全模板回读、整机双表配对及失败回滚清理）、三份已批准技能 `src/cater/agent_v2/skills/*/SKILL.md`（覆盖整机、多文件证据、L1/L2/L3 与返修，保持 P1 查询与结构兼容），并新增 `tests/agent_v2/test_p2_sandbox_adapter.py`。
- **Claude Code**：扩展 `src/cater/agent_v2/validator.py`（`DeclarationValidationError`、`VerifiedDeclaration`、`manifest_digest`、`validate_declaration_package`、`compare_declaration_blind_review`）与 `src/cater/agent_v2/workflow.py`（直接在既有 `run_ticket` 上扩展 P2 多文件模式、`compute_review_policy` L1/L2/L3 动态分级、自主升级校验、最多两次返修、返修新建空白审核会话与轮次隔离工作区、`waiting_business`/`tech_blocked`/重复失败早停与完成态重入零 SDK 复核），并新增 `tests/agent_v2/test_workflow_p2.py`。
- **协调审核与集成验收**：修复 `validator._signature` 对纯标量汇总字段（如 `summary.machine_count`）误折叠为 `<missing>` 的边界缺陷，并新增端到端无替身验收套件 `tests/agent_v2/test_p2_acceptance.py`（涵盖 A1–A3、A9 与真实 Docker 多文件只读沙箱测试）。

## 四项既有接口扩展（全部保持 P0/P1 向下兼容）

1. **`sandbox.Sandbox` & `sandbox_mount_map`**：保留单 `source`（`/input/shipment.xlsx`）P0/P1 行为；新增 `sources` 只读多文件挂载（`/input/<file_id>_<safe_filename>`）、安全键名校验、防符号链接/越界及全量源 SHA-256 变更检出。
2. **`validator`**：保留 `validate_parts` / `compare_parts`；新增 `validate_declaration_package`（委托 `evidence.py` 校验五类证据原子、配件覆盖/拆分合并守恒/Care Kit 0.05 与 0.06 边界、整机双源序列号与重量组覆盖）与 `compare_declaration_blind_review`（不依赖行序比对关键事实与来源坐标，拦截算术正确但选错可见工作表的提交）。
3. **`workflow.run_ticket`**：保留 P1 单表路径；在 P2 模式下接入多文件 `manifest`、`business_type`、`references`、`confirmations`、`approved_rules`、`risk_signals`，按规则/版式/工具成熟度计算最低审核等级（未知成熟度至少 L2）、禁止审核降级或豁免必查项、支持同入口自主升级、返修上限 `MAX_REVIEW_REPAIRS = 2`（严禁第 3 次返修）且每次返修新建空白审核会话与独立工作区 `reviewer_r{N}`，全票共享持久化启动封顶与响应/费用预算。
4. **`adapter`**：保留 `write_parts`；新增 `template_digests` 与 `write_and_verify`，支持配件 `parts_ledger.xlsx` 与整机 `machine_materials.xlsx` + `machine_comm.xlsx` 暂存写表、重开全模板回读、整机双表配对、原子发布（任一失败零产物残留）与绑定 `declaration_digest` / `review_digest` 的 `delivery_manifest`。

## 复跑与退出条件验收（A1–A3、A9）

环境：macOS arm64、Python 3.13.5、Docker（已构建 `cater-agent-v2:p0` 镜像）。

```sh
PYTHONPATH=src python3 -m pytest -q tests/agent_v2
```

- 实测结果：**205 通过，1 跳过，0 失败**（77.58s，仅既有 `tests/agent_v2/test_agent.py:465` 因未安装 `claude-agent-sdk==0.2.195` 跳过；含 7 项真实 Docker 容器集成测试全部通过，其中 P2 集成新增 `test_p2_sandbox_adapter.py` 18 项、`test_workflow_p2.py` 30 项、`test_p2_acceptance.py` 8 项）：
  - **A1（陌生布局不改通用内核）**：配件与整机陌生布局（改标签、隐藏旧页、移列、合并表头、空隔行、`extract_text`、`2 UNITS`、邮件引用块干扰）经同一通用内核通过审核并完成全模板回读与重入零 SDK 复核。
  - **A2（植入错误阻断与盲审选错可见页）**：配件与整机植入错误（歧义目的国“刚果”、漏行、重复行、改金额、Care Kit 0.06、非 Care Kit 0.05 泄漏、错序列号、缺重量组 MSO）全部阻断且产出零文件；新增含两张**可见**工作表的合成配件票（旧页算术内部自洽），验证即便模拟比较阶段误报 `pass`，宿主盲审坐标比对仍以 `comparison_mismatch` 阻断且零文件发布。
  - **A3（L1/L2/L3 分级、自主升级与最多两次返修）**：普通成熟单 L1 自主升级至 L2、Care Kit 费用单自动提升至 L2 并拒绝 L1 降级、冲突整机单强制 L3；第 1 次返修验证审核员启用全新空白会话及独立工作区 `reviewer_r1` 后通过；第 2 次返修仍未解决时以 `max_repairs_exceeded` 停票，严禁开启第 3 次返修且零文件发布；重复相同失败提前以 `repeated_failure` 停票。
  - **A9（未审批候选隔离与预算耗尽）**：未提交审批的票内候选存于本票 `candidates/`，本票经正常审核可交付，但获批知识检索与其他票均不可见；启动封顶 `launch_cap` 与响应/费用预算耗尽均阻断并留明原因、零文件发布。
  - **真实 Docker 多文件只读沙箱**：容器内同时只读读取 `/input/f1_machine.xlsx` 与 `/input/m1_mail.html` 并验证写入被拒绝。

## 剩余缺口（待实机/真实模型或 P3 阶段补齐）

- **真实 DeepSeek 模型与固定 SDK 实测**：2026-12-16 已在 Windows 11 Pro（Python 3.13.0、Docker Desktop 28.5.1、SDK 0.2.195 / CLI 2.1.348）用真实 DeepSeek 运行 `parts_unfamiliar_layout` 与 `machine_unfamiliar_layout`，**尚未通过**。首轮两票因 `_P2_CONTRACT_PARTS` / `_P2_CONTRACT_MACHINE` 示例将明细与整机字段写为裸 `...`，模型按示例输出裸标量，触发全字段 `INVALID_FIELD_ENVELOPE` 阻断且零产物；提交 `bf2f1a7` 已澄清提示词契约。复测中整机票暴露模型语义提取错误（表头误作字段证据值、`2 UNITS` 误作净重、重量组数量引用 MSO 单元格），仍以 `validation_failed` 阻断且零产物。当前工作流对首轮生成校验失败直接定格，不会将 `validation_issues` 自动回灌模型返修，需完善契约/返修机制后重跑真实模型 A1–A3、A9。
- **Core / Lite / Golden 真实夹具回归**：本隔离工作树不含未跟踪的本地真实业务原件（`tests/core/fixtures/machine_mail.html` 等），按约束不补入真实文件；本分支未改动 `src/cater/core/`、`src/cater/lite/`、`src/cater/app/`。
- **P3 渠道与队列**：本地/邮件/飞书串行队列、待答唤醒恢复、看板与实单试运行留待 P3。
