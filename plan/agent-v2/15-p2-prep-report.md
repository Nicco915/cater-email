# P2 独立准备进展与 P1 接口需求

基线为 `72e3fe5`（分支 `Nicco915/cater-v2-p2`），未触碰 Lite 生产、Core/App 代码与真实交付，未推送 `main`。所有样本均为临时目录生成的合成数据，未读取 `input/`、`output/` 或 `database/`。

## 协作分工与审核集成

按 `plan/agent-v2/00-overview.md` 由 Orca 并行派发并完成审核集成：

- **Claude Code**：实现 `src/cater/agent_v2/evidence.py` 与 `tests/agent_v2/test_evidence.py`（只读 `SourceManifest` 与防符号链接/越界/SHA-256 校验、五类证据原子重放、全票配件/整机覆盖与复算、Care Kit 0.05/0.06 边界、纯 `PartsParseResult` / `MachineWorkbookResult` + `MailRow` 转换）。代码审核阶段检出并修复了 `derived` 嵌套输入校验返回值被丢弃、`parts` 汇总标量/信封一致性、整机 `MailRow.source` 选源问题，集成阶段补充整机 `serial_number` 工作簿+邮件双来源强制校验。
- **Grok**：实现 `src/cater/agent_v2/synthetic_p2.py`、`src/cater/agent_v2/template_readback.py` 与 `tests/agent_v2/test_p2_fixtures_and_readback.py`（整机与配件正常/陌生布局 A1/Care Kit 0.05 与 0.06/植入错误 A2 合成夹具，及 `parts_ledger`、`machine_materials`、`machine_comm` 全模板重开回读、前导零与精度校验、整机双表配对、交付清单摘要绑定）。审核阶段补充了工作簿 `close()` 释放句柄与前导零判定收紧。
- **集成验证**：新增 `tests/agent_v2/test_p2_integration.py`，打通 `synthetic_p2 -> evidence -> cater.core.api.process_standard -> template_readback` 端到端闭环，未复制任何 P1 工作流状态机或双会话循环。

## 验证结果

环境：macOS arm64，Python 3.13.5。

```sh
PYTHONPATH=src python3 -m pytest -q tests/agent_v2
```

- `tests/agent_v2`：**95 通过，4 跳过，0 失败**（其中 P2 新增 54 项：`test_evidence.py` 25 项、`test_p2_fixtures_and_readback.py` 22 项、`test_p2_integration.py` 7 项；4 项跳过均为既有的 `claude-agent-sdk==0.2.195` 未装或 `cater-agent-v2:p0` 镜像未构建）。
- `tests/core/test_template_writer.py`：工作树无未跟踪本地真实业务夹具（`tests/core/fixtures/machine_mail.html` 等），按约束不补入真实原件，故仅作为未覆盖范围记录；本分支零改动 `src/cater/core/`、`src/cater/lite/`、`src/cater/app/`。

## 对 P1（`c49b7aa`）的接入与接口需求

已只读核对 P1 本地提交 `c49b7aa`（`13-p1-contract.md`、`workflow.py`、`validator.py`、`adapter.py`），本分支新增文件与 `c49b7aa` **零文件冲突**。在将 `Nicco915/cater-v2-p2` 变基/合入 `c49b7aa` 后，接入 P2.2（三级动态审核、最多两次返修）与 P2 全量整机/配件出表需要以下接口扩展：

1. **多文件与业务上下文输入（`workflow.run_ticket` 与 `sandbox.Sandbox`）**
   - `workflow.run_ticket` 目前仅接受单路径 `source`（单个 `.xlsx`），需扩展为支持本票只读文件清单 `manifest`（含 `.xlsx`/`.xls`、邮件 HTML / `.eml` 及 `file_id`/`sha256`/`input_revision`）、`business_type`（`"parts"` | `"machine"`）、`references`（含 `db_version` 的机型与国家快照）、`confirmations`（问题/消息 ID 与有效状态）及 `approved_rules`（票级显式批准集合，防止 `care_kit_2dp_v1` 泄露至非 Care Kit 票）。
   - `sandbox.Sandbox` 目前仅挂载单个 `/input/shipment.xlsx`，整机与多附件票需要按 `manifest` 只读挂载多文件（如 `/input/<file_id>_<filename>` 或只读清单目录），保持断网与防符号链接约束。
2. **证据契约与核验入口升级（`validator.py` -> `evidence.py`）**
   - P1 `validator.py` 的字段信封采用单对象 `evidence: {...}` 且仅支持单 XLSX 直接单元格取值；P2 `evidence.py` 按 `05-validation.md` 采用 `evidence: [...]` 列表并支持 `workbook`（含 `extract_text` 零基左闭右开 `[start, end)`）、`mail_html`（0 基表号、1 基行列）、`confirmation`、`derived`（白名单 `Decimal` 运算）和 `reference` 五类原子，以及 `coverage`（排除行理由、拆分/合并守恒）和整机 `weight_groups`。
   - 接入时建议由 `validator.py` 保留 P1 单表适配层（或统一委托 `evidence.validate_declaration`），并把 `compare_parts` 扩展为同时覆盖整机与配件的盲审坐标/关键事实比对。
3. **三级动态审核与返修门控（`workflow.py` 单一审核入口）**
   - 宿主需根据规则/版式/工具成熟度计算最低审核等级 `min_review_level`（`L1`/`L2`/`L3`，无法确定成熟度时至少 `L2`）及必查项清单传入审核提示；校验审核员返回的 `review_level >= min_review_level`、必查项完备、独立证据摘要与结论，缺项禁止通过，允许审核员自主升级并在同一审核入口补证。
   - 审核结论需区分 `pass`、`repair`、`waiting_business`、`tech_blocked`；`repair` 计数上限为 2（首次生成后最多两次返修，达到上限或相同失败无新证据直接停票，严禁开启第三次返修）。
   - 每次返修必须为审核员**新建空白 SDK 会话与独立工作区**（不得恢复上一轮审核 `session_id`），同时共用单票预算与启动封顶（`sdk_launches`、`responses`、`estimated_microusd` 不清零）。
4. **双模板出表与回读清单绑定（`adapter.py` -> `template_readback.py`）**
   - P1 `adapter.write_parts` 仅写配件并返回 `Path`；需扩展为统一的 `write_and_verify(...)`（配件写 `parts_ledger.xlsx`，整机写 `machine_materials.xlsx` + `machine_comm.xlsx`），调用 `template_readback.verify_template_readback`（整机另调用 `verify_machine_pair_readback`）并在全部通过后产出 `build_delivery_manifest`，把附件 `sha256`、`template_sha256` 与 `declaration_digest`、`review_digest` 绑定后才允许进入待交付。

## 当前未覆盖 / 待 P1 基线就绪后完成项

- L1/L2/L3 动态审核分级、审核自主升级与最多两次返修闭环（等待合并 P1 `workflow.py` 基线后直接扩展，不另建工作流）。
- 算术正确但选错**可见**工作表的双会话盲审端到端回归（合成夹具已就绪，待接入 P1 双会话审核流后联调）。
- 真模型 DeepSeek + Docker 断网容器下 A1–A3、A9 实测与 Windows 复验。
