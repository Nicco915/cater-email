# CATER Lite 生产环境问题与处置记录

本文件持续记录 CATER Lite 在 Windows 生产环境及生产切换期间遇到的实际问题、根因、修复提交与运维经验。日常巡检与故障树见根目录 [CLAUDE.md](../CLAUDE.md)，上线步骤见 [票内续聊与归档上线手册](../plan/lite/windows-ticket-conversation-production-cutover.md)。

## 2026-12-14 生产首两单（票内续聊与归档新架构）

### 1. 原件保留废弃隐藏 Sheet 导致模型误读旧版发票页
- **现象**：首单 `CQLTRA261104HCB-BGVTG`（飞书票 `om_x100b7ecc61b4c0bcb495489bffd4625`）提问「明细 I19:I42 合计 1139.41，加 CUSTOMS CHARGE 59 后与 I44=1168.41 对不上，coverage 应取 I43 还是 I44」。
- **根因**：原件 `KM1X_BGVTG-6613563_655D.xlsx` 同时保留了隐藏旧稿 `CI-For Dealer`（`sheet_state=hidden`，多一行废弃 `CUSTOMS CHARGE` 第 43 行，总额在 `I44`）和可见正式页 `CI-For Dealer (2)`（`visible`，无 CUSTOMS CHARGE 行，总额在 `I43`）。此前 `list_files` 只返回 `{sheet, rows}`，不暴露 `sheet_state`，模型误把隐藏旧稿当作发票源。
- **边界注意**：不能一刀切禁用隐藏 Sheet——Care Kit 模板（QM30/QM35）中 `Invoice  (2)` 与 `BL` 本身就是业务故意隐藏的辅助页（提供 HS 编码、中文品名和申报要素）。
- **修复**：`list_files` 为每个 Sheet 标注 `state`（`visible`/`hidden`/`veryHidden`，`.xls` 经 `xlrd` 同步暴露 `sheet_state`）；系统提示词要求同名/近名发票页优先以 `visible` 页为准，禁止混用两页行号与金额。
- **提交**：`800dcf3`（回归测试 `test_hidden_sheets_annotated_in_list_files_and_prompt`）。

### 2. `invoice_total_cell` 被模型包成引用对象导致内部崩溃
- **现象**：首单切换到可见页后，模型两次提交返回 `{"error": "slice(None, 0, None)"}`。
- **根因**：提示词要求单元格引用包成 `{"source": {...}}`，模型据此把本应为字符串地址的 `invoice_total_cell` 也包成了 `{"source": {"cell": "I43"}}`，传入 `coordinate_to_tuple(dict)` 抛 `KeyError: slice(None, 0, None)`。
- **修复**：`run_standard` 在配件核验时兼容字符串与 `{"source": {"cell": ...}}` 两种写法，并对空/非法地址给出明确 `ValueError`；提示词明确 `coverage.total_cell` 与 `invoice_total_cell` 直接填字符串地址。
- **提交**：`62b88a1`（回归测试 `test_run_standard_accepts_wrapped_invoice_total_cell`）。

### 3. 多行单元格中发票号位于第二行被误判缺少标记（AGENT_STALLED）
- **现象**：第二单 `CQLUIL260812HCB-BEECS`（飞书票 `om_x100b7ecca53358a0cf3dc1366e8ed85`）反复提交均报「发票号来源缺少 INVOICE NO. 标记」，业务多次确认 `E10` 无效，最终 `AGENT_STALLED` 定格。
- **根因**：`standard.py` 仅用 `str(header.value).splitlines()[0].partition(":")` 检查第一行且要求冒号后非空。该票 `E10` 实际为：
  ```text
  INVOICE NO.:  
  CQLUIL260812HCB-BEECS

  PRICE EFF DATE: AUG.12, 2026
  ```
  号码独占第二行，第一行冒号后为空。
- **修复**：保留首行 `INVOICE NO.` 标签校验；当冒号后为空时，向下取第一个非空且不含冒号标签的行作为发票号（跳过 `PRICE EFF DATE:` 等元数据行）。
- **提交**：`903c4ff`（回归测试 `test_run_standard_accepts_invoice_number_on_next_line`）。
- **恢复经验**：修复代码后对已被误报「洗脑」的旧会话直接 `ops.restore`，模型仍受历史推理影响拒绝调用 `submit_standard`。在任务锁内将 `output/agent-state.json` 改名留档（`agent-state.stalled.json`）后重新 `ops.restore`，新会话保留 `feishu-answers.json` 中已确认的业务答复，重新确认目的国后一次出表并自动归档。

## 2026-12-11 ~ 12-14 新特性 Windows 实机验收发现的问题

以下 4 项在隔离验收检出中发现并修复，详见 [Windows 实机验收报告](../plan/lite/windows-ticket-conversation-acceptance-report.md)，统一修复于 `ceb5e17`：

1. **后台 collector 接线错误**：`default_collect_once` 返回了元组而非可调用对象，`collect_loop` 每 10s 报 `'tuple' object is not callable`。改为返回闭包 `collect()`。
2. **整机目的国未映射未阻断 + 答复解析不规范**：`build_machine_rows` 漏掉无法映射三位码的 `UNKNOWN_COUNTRY` 分支（错别字「哈萨尔斯坦」被原样写入产物）；`ask_business` 未清理「更正：目的国为…」标签，也未提取「刚果(金)，COD」中的内嵌三位码。已补阻断与 `CountryIndex` 规范化。
3. **相同文本更正不触发重验**：已出表（`done.json`）子票收到文本相同的更正时，`answers_digest` 不变导致旧产物不失效、`correction_pending` 悬置。现存在未消费更正即判 stale 重验。
4. **Windows 二次失效重命名崩溃**：`done.rename(done.stale.json)` 在目标已存在时抛 `FileExistsError: [WinError 183]`。两处重命名前先 `unlink(missing_ok=True)`。

## 2026-12-14 生产切换期间的环境与运维问题

1. **本地 `main` 存在未推送提交导致无法 `--ff-only`**：本地 `059bfd5`（旧版飞书/本地确定性失败定格）已被新架构 `run_scanned_ticket` + `wakeup.is_deterministic_failure` 覆盖。保留备份分支 `backup/pre-cutover-059bfd5` 后将 `main` 更新至 `origin/main`，并同步更新 `CLAUDE.md` 故障树说明（`3878df0`）。
2. **旧生产守护回放验收期来件**：切换前恢复旧守护时，因生产根尚无 `feishu-cursor.json`，飞书扫描回退到 `daemon-state.json` 的 12-08 起点，把验收期测试邮件与飞书附件建到了生产根。按用户确认清理全部旧测试票（邮件组走 `ops.delete`，飞书目录移入仓库外备份），并用官方 CLI 以当前时间初始化 `feishu-cursor.json`，保留邮箱 `last_uid=1793927393`。
3. **Windows PowerShell 5.1 写 TOML 带 BOM**：`Set-Content -Encoding utf8` 会写入 UTF-8 BOM，导致 Python `tomllib` 报 `Invalid statement (at line 1, column 1)`。写本地配置须用 `[System.IO.File]::WriteAllText(..., UTF8Encoding($false))`。
4. **GitHub HTTPS 偶发 TLS EOF / Connection reset**：本机直连 GitHub 时 TLS 握手不稳定，使用 `git -c http.sslBackend=openssl -c http.version=HTTP/1.1 push` 并重试数次可通过。
5. **PowerShell 提交信息含英文双引号被拆参**：`git commit -m` 的多行字符串若含未转义 `"` 会被 PowerShell 拆成多个参数导致提交失败；提交前用 `git log`/`git status` 核实提交确实生成。

## 历史生产问题（2026-12-08 前后）

- **Outlook 签名跨行误匹配目的国**：标签正则 `\s*` 跨换行吃掉签名前空行，把 `Best Regards` 缩成 `Be` 映射为比利时（`a47462f` 修复：禁止跨行 + 纯 ASCII 短词不回退）。
- **飞书/本地确定性失败每轮燃烧 LLM**：旧扫描只认 `status=="blocked"`，模型返回 `STANDARD_CHECK`/`UNKNOWN_COUNTRY` 时不定格，cycle 从 82s 涨到 102s（`059bfd5` 修复；新架构已并入 `run_scanned_ticket` + `wakeup.is_deterministic_failure`）。
