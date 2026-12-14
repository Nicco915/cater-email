# CATER Lite 票级诊断与模型受控自愈设计

## 1. 背景与目标

### 1.1 生产实测暴露的问题

2026-12-14 新架构上线后，前两单生产飞书票暴露了模型与核验器协作的三类缺口：

| 票号 | 现象 | 根因 | 已有修复 |
|---|---|---|---|
| `CQLTRA261104HCB-BGVTG` | 误读隐藏旧稿发票页，总额行错位 | `list_files` 未标注 Sheet 可见性 | `800dcf3` |
| `CQLTRA261104HCB-BGVTG` | 提交报 `slice(None, 0, None)`，模型盲目重试 | 模型把 `invoice_total_cell` 包成 `{"source": {...}}`，且工具 Schema 未约束 `document` 结构 | `62b88a1` |
| `CQLUIL260812HCB-BEECS` | 6 次提交同一错误后 `AGENT_STALLED`；恢复后旧会话仍拒绝提交 | 内核只认首行 `INVOICE NO.:`；模型只看到单行错误文本，看不到内核解析视图；相同失败无熔断 | `903c4ff` |

### 1.2 目标

1. **错误可观测**：内核核验失败时，不仅返回错误码与文本，还记录「内核实际读到了什么、在哪一步失败」，供模型按需读取。
2. **预检与提交分离**：提供只读预检工具 `verify_standard`，让模型在正式出表前低成本迭代修正标准件，不消耗正式提交配额、不触发飞书外发。
3. **相同失败熔断**：同一输入版本下相同标准件撞同一错误时逐级升级提示，避免跨周期盲目重试燃烧 token。
4. **守住核验底线**：原件只读、内核规则不可被票内模型修改；所有模型/业务修正均带溯源，最终裁决权留在确定性内核。

### 1.3 非目标与安全边界

- **不提供全局日志或任意文件读取工具**：防止跨票数据泄露（违反 A1 隔离）及恶意单元格提示词注入窃取 `.env` 凭据。
- **不允许票内模型修改原始附件或核验代码**：防止模型为通过核验而篡改证据或放宽规则。
- 不替代运维 Agent 修改内核代码：遇到内核版式缺陷时，目标是**快速诊断、精准停票、留档给运维 Agent 修复**。

---

## 2. 现状分析（代码触点）

- `src/cater/lite/agent.py`（`execute()`，约 117–143 行）：
  - 捕获 `(ValueError, KeyError, IndexError, TypeError)` 后仅返回 `{"error": str(exc)}`，异常堆栈与内核中间状态全部丢失。
  - `persist()` 仅保存 `messages`、`submissions`、`facts`、`waiting`、`input_version`，无失败摘要历史。
- `src/cater/lite/cli.py`：
  - `schemas` 中 `submit_standard` 的 `document` 仅声明 `version` 和 `kind`（约 409 行），其余字段仅靠提示词约束，模型易产生结构偏差。
  - `submit_standard`（约 332–357 行）将「写 `standard.json` + 核验 + 写产物工作簿 + 差额发问」耦合在一起，格式错误也计入 `submissions`（上限 4 次）。
- `src/cater/lite/standard.py`：
  - `verify()` 回读单元格后直接进入解析与合计校验；发生异常时缺少结构化的上下文快照。

---

## 3. 总体架构与分工

```text
┌──────────────────────────── 票内目录 (<ticket>/) ───────────────────────────┐
│  input/ (原件，只读)    output/diagnostics.jsonl (本票诊断日志，追加写)        │
│       ▲                          ▲                    ▲                     │
│       │ 只读回读                  │ 记录失败快照         │ 仅按 diag_id 读取    │
│  ┌────┴──────────────────────────┴────────────────────┴──────────────────┐  │
│  │ 确定性内核 standard.py / core                                         │  │
│  │  - verify_standard (dry_run=True，临时目录，不外发、不计入提交上限)     │  │
│  │  - submit_standard (正式核验 + 写产物 + 差额确认)                       │  │
│  │  - Failure Circuit-Breaker (input_version + doc_digest + code)        │  │
│  └─────────────────────────────────▲─────────────────────────────────────┘  │
└────────────────────────────────────┼─────────────────────────────────────────┘
                                     │ 工具调用 / 结构化结果
                          ┌──────────┴───────────┐
                          │   票内模型 (DeepSeek)  │
                          │ 读表 → 组单 → 预检    │
                          │  ↗ inspect_error 看诊断 │
                          │  ↘ ask_business 问业务  │
                          └──────────────────────┘
```

**分工原则**：模型负责整理、组单、看诊断、迭代修正；内核负责只读原件、执行硬性校验与出表；运维 Agent 依据票级诊断包修复内核缺陷。

---

## 4. 详细设计

### 4.1 P1：标准件 JSON Schema 强约束

在 `src/cater/lite/cli.py`（或新增 `src/cater/lite/schemas.py`）定义完整的 `PARTS_DOCUMENT_SCHEMA` 与 `MACHINE_DOCUMENT_SCHEMA`：

- `submit_standard` 与 `verify_standard` 的 `document` 参数使用 `oneOf: [PARTS_DOCUMENT_SCHEMA, MACHINE_DOCUMENT_SCHEMA]`。
- 明确字段类型：
  - `invoice_total_cell`：`{"type": "string", "pattern": "^[A-Z]+[0-9]+$"}`（内核仍保留对 `{"source": {"cell": ...}}` 的兼容，以兼容旧会话恢复）。
  - `coverage`：必填 `first`、`last`、`key_column`、`amount_column`、`total_cell`。
  - `records`：按 `kind` 约束必填子字段（配件 8 项、整机 `invoice_fields`/`mail_fields`）。
- `agent.py` 在调用 handler 前先用 `jsonschema`（或现有轻量校验器，避免新增重依赖时手写关键字段检查）做参数校验；Schema 不通过直接返回 `{"error": "SCHEMA_INVALID", "details": ...}`，不进入内核、不计入提交次数。

### 4.2 P2：票级诊断日志 `output/diagnostics.jsonl`

每次核验失败或异常时，在当前票 `output/` 下追加一条 JSON 记录（文件随票归档，单票上限保留最近 50 条，防止无限增长）：

```json
{
  "id": "diag_9f2c1a8b3e4d",
  "at": "2026-12-14T06:33:10+00:00",
  "input_version": "06e892d187434503",
  "document_digest": "sha256:7c3f...",
  "stage": "source_read | parse | reconcile | render",
  "code": "INVOICE_NO_FORMAT",
  "message": "发票号来源缺少 INVOICE NO. 标记",
  "exception_type": "ValueError",
  "kernel_trace": [
    {"step": "read_source_value", "cell": "CI-For Dealer (2)!E10",
     "raw_preview": "INVOICE NO.:  \\nCQLUIL260812HCB-BEECS\\n\\nPRICE EFF DATE: ..."},
    {"step": "parse_invoice_header", "line_1_label": "INVOICE NO.",
     "line_1_value": "", "rejected_reason": "same_line_value_empty"}
  ],
  "kernel_view": {
    "sheet_states": {"CI-For Dealer": "hidden", "CI-For Dealer (2)": "visible"},
    "detail_sum": "1139.41",
    "total_cell_value": "1168.41"
  },
  "document_snapshot": {"invoice_no": {}, "coverage": {}},
  "sanitized_stack": "cater/lite/standard.py:173 in run_standard -> ..."
}
```

**采集点与脱敏规则**：
1. `standard.py`：在发票号解析、合计单元格读取、费用分摊核对、明细合计比对处填充 `kernel_trace` 与 `kernel_view`。
2. `agent.py:execute()`：捕获异常时生成 `diag_id`，记录脱敏堆栈（仅保留 `cater.*` 模块的调用帧与行号，剔除环境变量、用户目录、凭据及无关绝对路径），并把 `diag_id` 附在工具返回中：`{"error": "...", "diag_id": "diag_..."}`。
3. `document_snapshot` 仅记录结构与来源引用，长文本截断至 200 字符；完整标准件仍以 `output/standard.json` 为准。

### 4.3 P3：`inspect_error` 本票诊断工具

- **工具签名**：`inspect_error(diag_id?: string)`。省略时返回当前 `input_version` 下最近一次诊断。
- **隔离保证**：
  - 工具闭包在 `run_local` 内创建，只能读取**当前票** `output/diagnostics.jsonl`。
  - 不接受任何文件路径、任务名或票号参数，从机制上杜绝跨票读取与目录穿越。
- **返回内容**：诊断记录全文 + 派生字段：
  - `same_failure_count`：同一 `(input_version, document_digest, code)` 已出现的次数。
  - `suggested_action`：
    - `fix_document`：参数/选表/格式问题，修正后调 `verify_standard` 预检。
    - `ask_business`：缺少业务信息或存在真实数据差额，需向业务确认。
    - `stop_retrying`：相同提交已多次失败，禁止原样重试。

### 4.4 P4：`verify_standard` 只读预检工具

- **行为**：接收与 `submit_standard` 相同的 `document`，调用内核同一套 `run_standard` 逻辑，但：
  1. 产物写入临时目录（`TemporaryDirectory`），完成后丢弃，不污染 `output/`。
  2. 不写 `output/standard.json`，不触发飞书差额问题发送（遇到差额返回 `{"ok": false, "code": "INVOICE_DIFFERENCE", "pending": {...}}`）。
  3. 不增加 `submissions` 计数（正式提交仍保留 4 次上限保护）。
- **预算保护**：每次模型执行（单次 `run_agent` 调用）最多允许 12 次 `verify_standard` 调用，防止模型在预检工具里无限空转。
- **返回**：`{"ok": true, "business_identity": "...", "warnings": []}` 或 `{"ok": false, "issues": [...], "diag_id": "..."}`。

### 4.5 P5：相同失败熔断（Circuit-Breaker）

- **摘要计算**：对规范化（键排序、紧凑分隔符）后的 `document` 计算 SHA-256，得到 `document_digest`。
- **计数存储**：从当前票 `output/diagnostics.jsonl` 统计相同 `(input_version, document_digest, code)` 的历史次数，跨进程重启依然有效。
- **升级策略**：
  1. **第 1 次失败**：正常返回错误 + `diag_id`，提示可用 `inspect_error` 查看内核视图。
  2. **第 2 次相同失败**：返回中附带 `"deterministic": true, "same_failure_count": 2` 及明确指令：`"相同提交已返回相同错误，禁止原样重试；请调用 inspect_error 检查内核视图，修正文档或向业务确认"`。
  3. **第 3 次相同失败**：判定为确定性死循环，直接返回终态 `{"status": "blocked", "issues": [{"code": "DETERMINISTIC_VERIFICATION_LOOP", ...}]}` 并写入 `blocked.json` 定格，不再消耗后续模型步数。

### 4.6 P6：业务字段提议与修正（第二阶段可选扩展）

- 新增 `propose_field_value(field, value, reason)` 工具，用于模型在发现原件格式歧义时提出规范化取值（如目的国三字码、日期格式）。
- 修正记录写入票内 journal，标记来源为 `model_proposal`；涉及目的国、数量、单价、总额等关键字段时，须经 `ask_business` 获得业务确认后才作为 `Source(type="user_input")` 参与内核核验。
- 内核仍执行算术与跨字段一致性校验，模型提议不能绕过差额或缺件检查。

---

## 5. 典型场景时序

### 场景 A：模型组单格式错误（如 `invoice_total_cell` 包成对象）

1. 模型调用 `verify_standard(document)` → Schema 或内核返回 `SCHEMA_INVALID` / `diag_1`。
2. 模型调用 `inspect_error(diag_1)` → 看到期望类型为 `string`、实际收到 `object`。
3. 模型改为 `"I43"` 再次 `verify_standard` → `{"ok": true}`。
4. 模型调用 `submit_standard` → 一次通过并交付。

### 场景 B：内核版式限制（如多行 `INVOICE NO.:`）

1. 模型提交 `E10` → 返回「发票号来源缺少 INVOICE NO. 标记」+ `diag_1`。
2. 模型调 `inspect_error(diag_1)` → 看到 `line_1_value=""`、`other_lines` 含号码，判断可能是换行版式或内核限制。
3. 模型修正文档后再次提交（摘要未变或仍失败）→ 第 2 次返回 `deterministic: true`，提示禁止原样重试。
4. 模型向业务发一条精准问题（确认是否换行版式），或直接以清晰原因定格；诊断包完整保留给运维 Agent 修复内核（如 `903c4ff`）。

---

## 6. 测试计划（`tests/lite`）

| 测试项 | 断言要点 |
|---|---|
| Schema 强校验 | `invoice_total_cell` 传对象时在进入内核前被拦截，返回 `SCHEMA_INVALID` |
| `inspect_error` 隔离 | 票 A 无法读取票 B 的 `diag_id`；无路径穿越入口；堆栈不含环境变量与凭据 |
| `verify_standard` 无副作用 | 不写 `standard.json`、不生成正式产物、不增加 `submissions`、不发送飞书差额问题 |
| 预检预算上限 | 单次执行超过 12 次预检后被拒绝并提示提交或收手 |
| 同错熔断跨重启 | 相同 `document` 失败 2 次带 `deterministic=true`；模拟进程重启后第 3 次直接定格 `blocked.json` |
| 生产三单回归回放 | 隐藏 Sheet 标注、包装 `invoice_total_cell`、多行 `INVOICE NO.:` 场景均按预期诊断或通过 |
| 全量回归 | `pytest -q tests/lite tests/golden`（排除已知 WinError 1314 symlink 环境用例）全绿 |

---

## 7. 任务拆分与实施顺序

| 任务 | 交付物 | 涉及文件 | 估算 |
|---|---|---|---|
| T1 Schema 与预检工具 | 完整标准件 Schema、`verify_standard` dry-run | `cli.py`、`standard.py`、`schemas.py`（可选） | 0.5 人日 |
| T2 票级诊断与读取工具 | `diagnostics.jsonl` 采集、`inspect_error` 工具、堆栈脱敏 | `agent.py`、`standard.py`、`diagnostics.py` | 1 人日 |
| T3 相同失败熔断 | 文档摘要计数、二级提示、三级定格 | `agent.py`、`cli.py`、`wakeup.py` | 0.5 人日 |
| T4 回归测试与实机验证 | 新增单测、全量回归、生产观察 | `tests/lite/test_lite_diagnostics.py` 等 | 0.5 人日 |
| T5（可选二期）字段提议修正 | `propose_field_value` + 业务确认溯源 | `cli.py`、`feishu.py`、`standard.py` | 1 人日 |

合计首阶段（T1–T4）约 **2.5 人日**。完成后生产守护无需重启即可在下一轮扫描子进程自动生效（`src/` 改动），观察 1–2 张真实票验证诊断与自愈效果。
