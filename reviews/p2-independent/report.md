# E.4 P1/P2 独立对抗复审报告

- **日期**：2026-11-13
- **代码 base**：`30f669e`（协调者已验收 main base，worktree `cater-ai-p2-audit`，branch `Nicco915/cater-ai-p2-audit`）
- **执行环境**：Python 3.13.5 / macOS，依赖与 pyproject 锁定一致；无真实模型/邮件网络，未读取 .env/钥匙串/商业 input/main runtime
- **执行方式**：全部经公开 CLI（`python -m cater.app.cli`）完整走
  `import-batch → rules create/enable → mapping stage → batch-confirm
  → confirm-batch-destinations → run-batch-offline`，并用 openpyxl 重开实际
  交付 Excel 核对；记录数等证据辅以公开核心 API（`extract_workbook` /
  `build_standard_records`）复算。复现脚本：`run_audit.py`（材料构造：
  `synth.py`），结果机读档：`results.json`
- **材料**：全部纯合成（SYN/FAKE 前缀料号、票号、金额、重量、品名；
  国家仅用 ISO 公共代码 FRA/USA），临时 runtime/邮件/Excel 放在被忽略的
  `runtime/p2-independent-audit/`，未提交

## 结论摘要

7 个独立用例（1 正例 + 6 负例，输入形态与预期均按 contracts.md 业务契约
自行推导，未照搬现有 tests）：**5 个负例按预期被正确拦截（含零写入/无
交付文件验证），1 个正例全链路数值与独立推导一致；发现 1 个staging
验证保真度缺陷（NEG-2，中等，无错误放行路径）**。未发现错误放行、串票
交付、伪费用入账、过期 stage/审批被采纳、hash/版本/来源替换后仍执行
的阻断级缺陷。

## 用例明细

### POS-1 合法正例（allocated kit 全链路）— PASS

allocated 版式（费用行 + M/N/O/P 公式链，含注入缓存）→ 规则 pin
`parts_invoice_kit_v1` staging → 确认 → 目的国确认 → 离线执行。

- 独立推导（Decimal，ROUND_HALF_UP）：fee=21，行净重 9/12，M=9/12，
  N=35.08/34.00，O=ROUND(N/数量,2)=**4.39/4.25**，P=35.12/34.00，
  授权舍入差 ΣP−(原总额+fee)=**+0.04**
- 实际重开台账 `出口台账表体.xlsx`：H 列=4.39/4.25（=推导最终申报单价，
  非原价 3.26/2.75），I 列留空；无阻断问题；任务保持 execution_hold，
  无 outbox/状态变更。凭证：`results.json → POS-1`

### NEG-1 错价格口径（unit_price 映射到 N 列 amended 行总额）— PASS（被拦截）

规则把单价映射到 N 列（J+M 行总额 35.08/34.00）而非最终 O 列。
staging 通过（适配器只按映射自洽校验），确认建票成功，但离线执行被
**生效核对**拦截：`MAPPED_RECORD_CHECK_FAILED`，status=waiting_input，
无交付文件。证明“批准映射不能豁免业务约束、生效核对在全部变更之后”在
公开链路上成立。凭证：`results.json → NEG-1`

### NEG-2 漏行保真度（伪造 TOTAL 行吞掉末行明细）— **FINDING（中）**

3 行明细，末行品名以 "TOTAL" 开头且数量列为非数值文本、之后无真实
TOTAL 行。推导预期：该行是明细，验证不得静默丢行。

- **实际**：staging 通过，validation **全部 check pass（含
  ROW_COVERAGE）**，适配记录却只有 **2 条**（SYN-A103 被 TOTAL 分类
  吞掉）→ staging 层的覆盖/验证证据失真（`engine.py`
  `_classify_total_row` 的“已消费身份值”保护只覆盖解析截止前的行，
  数量列无数值时 TOTAL_CONSISTENCY 也不触发）。
- **影响边界（已实证）**：无错误放行路径——同一材料在 import 预览层
  被 `INVOICE_TOTAL_NOT_FOUND`/`FACT_MISSING` 阻断，确认拒绝、零写入；
  若其后补真实 TOTAL 行，staging 会被 ROW_COVERAGE（TOTAL 后第二个
  业务区域）阻断。即该缺陷只 falsify staging 验证证据，最终交付仍被
  下游防线拦截。
- 严重级别：**中**（审计/验证保真度；建议协调者决定是否要求修复——
  本任务不修业务代码）。凭证：`results.json → NEG-2`

### NEG-3 伪费用（费用行 label+金额之外夹带未知内容）— PASS（被拦截）

费用行（受控 label "APPLY TO CUTOMS CHARGE" + 金额 21）的 E 列夹带
备注文本。staging 被 **FEE_ROW_ROLE** 拒绝；零写入：无提案登记、无
任务、批次仍 open。费用角色结构+语义双重确认在公开链路上有效。
凭证：`results.json → NEG-3`

### NEG-4 串票（同批次跨候选绑定 staged 提案）— PASS（被拦截）

一封合成邮件含两张 kit 票（A/B 独立票号/MSO/序列号）。对 A staging
后，尝试把 A 的提案绑到候选 B 上确认：服务端**拒绝（提案与候选不绑定）**，
零写入、提案仍 pending。随后按正确归属确认（选 A、排除 B 并附理由），
离线执行 ready，重开台账**只含 A 的料号（SYN-A101/A102），无任何
SYN-B2xx**——逐票归属在公开确认事务内有效。凭证：`results.json → NEG-4`

### NEG-5 来源替换（确认后替换快照目录内资产）— PASS（被拦截）

确认建票后，把发布快照目录内的 kit.xlsx 替换为同名但单价不同的另一份
“合法”工作簿（999.00 攻击价）。`run-batch-offline` 在创建任何输出前
拒绝（快照可信哈希复核不一致）；无交付文件；任务 execution_hold 与
批次状态保持。来源替换在执行边界被阻断。凭证：`results.json → NEG-5`

### NEG-6 多匹配歧义（两张同构发票表）— PASS（被拦截）

工作簿内含 "Invoice" 与 "Invoice copy" 两张同构发票表（均带 allocated
公式缓存）。staging 以“通过 2 个工作簿/候选（需恰好 1 个）”拒绝，
零写入。0/多匹配一律阻断在公开链路上成立。凭证：`results.json → NEG-6`

## 覆盖与限制（如实声明）

- **覆盖**：公共输入→服务端 stage→确认事务→可信快照→core→实际
  Excel/追溯链的完整路径；错误放行/漏行/串票/价格口径/伪费用/来源
  替换/多匹配歧义七个对抗面；拒绝路径均验证零越权状态变更（批次
  open、无任务、提案 pending、无交付文件、hold 保持）。
- **未覆盖/限制**：
  - override 修正项在公开已确认路径上恒为空（`build_confirmed_request`
    `"overrides": []`），经邮件补件进入的 override 流未在本复审复现；
    其实效由既有定向测试覆盖，本复审不另作结论。
  - 审批（residue review）精确 occurrence 绑定与过期失效已由既有测试
    覆盖，本复审未在 CLI 上重构其自然触发版式（需完整 kit 应用表/BL
    页版式），不重复声明。
  - lease/模型任务上下文属 P3，本 base 尚无该实现，不在范围。
  - 评测资产（evals/ai_mapping）selfcheck 通过只说明资产可加载，本
    复审**未**跑 P5 全量 corpus 适配，不冒称实现评分。
  - 样本量为 7 个合成用例，不能证明绝对正确；NEG-2 表明 staging 验证
    证据在特殊行形态下会失真，虽无放行路径，仍建议修复验证器。
- **基线**：`python3 -m pytest tests/app evals/ai_mapping/tests -q` →
  **689 passed, 7 skipped**（跳过为环境缺 pwsh 的既有项）；商业夹具缺失的
  51 项 core 基线用例在本 worktree 不可跑，与 p2-review.md 记录一致。

## 复现

```bash
python3 reviews/p2-independent/run_audit.py   # 约 2-3 分钟，全合成、全离线
```

命令、代码 base、反例、预期与实际、严重级别、可达公共边界均记录于
`results.json` 与本报告。

---

## 附录 A：合入前加固与修复后复测说明（2026-11-13，不改历史结论）

> 本节为**追加说明**。上方 30f669e 基线的全部发现（含 NEG-2 FINDING）
> 为已发生事实，原文未改写；本节只说明审核工具自身的加固与复测用法。

### A.1 执行器环境隔离加固（审核资产提交 `8146ec9`）

合入主树前，`run_audit.py` 的子进程隔离从“pop 两个密码变量 + cwd=仓库
根”升级为：

- `audit_env()` 移除**全部**继承的 `CATER_*` 变量（不限于两个密码变量），
  防止合入主树后从 shell 环境继承真实配置；
- `CATER_ENV_FILE` 显式指向每个 case 独有的**不存在**合成 env 文件
  （`config.py` 的 `_mail_environment()` 对缺失文件直接跳过，不报错），
  因而既不读取启动目录 `.env`，也绝不读取主树 `.env`；
- `run_cli` 的 `cwd` 改为隔离的 case 目录（不再是仓库根），`--config` /
  `--runtime` 仍显式指向 case 私有副本，`PYTHONPATH` 只含本仓库 `src`。

### A.2 合成环境哨兵（新用例 ENV-SENTINEL，PASS）

用例在父进程注入合成毒值（`CATER_IMAP_PASSWORD=CATER_SMTP_PASSWORD=
CATER_AUDIT_SENTINEL_MARKER=CATER_CONFIG= E4-SENTINEL-POISON`），并在 case
目录放置毒 `.env`（`CATER_IMAP_PASSWORD="LOCAL_POISON"`），随后双重验证：
公开 CLI `credentials status --json` 报 `imap_env/smtp_env=false`，且以同一
`audit_env` 启动的裸 python 子进程回显的 `CATER_*` 仅含本执行器刻意设置
的 `CATER_ENV_FILE` 隔离指针。证明继承环境与相邻 `.env` 均不可能污染任何
CLI 子进程；毒值仅为合成哨兵，不指向任何真实凭据。

### A.3 NEG-2 改为通用安全回归断言（不把吞行当预期通过）

`case_neg2` 重写为对任意业务代码版本成立的结局断言，材料不变（3 行明细，
末行品名以 TOTAL 开头、数量为非法文本、无真实 TOTAL 行）：

1. staging **拒绝** → 验证零提案/零任务/批次仍 open 后记 **PASS**
   （拒绝是正确修复形态之一，不再是 FAIL）；
2. staging **通过** → 适配记录必须为 **3 条**（不吞行），且非法 qty 在
   确认或执行被阻断、无交付文件 → **PASS**；
3. staging 通过且仅 **2 条记录**（吞 1 行）→ **FINDING**（缺陷仍在）；
4. 其余组合（拒绝但有残留写入、3 条记录但非法 qty 被放行交付）→
   **FAIL**（新的安全问题）。

### A.4 本次重跑结果（业务代码未变，历史发现保留）

- 业务代码 base：`76b55ed`（`src/` 最后一次变更；自 30f669e 复审基线以来
  `git diff 30f669e..HEAD -- src tests evals templates` 为空，业务代码
  逐字节一致）；审核资产提交：`8146ec9`。
- 8/8 用例符合预期：ENV-SENTINEL/POS-1/NEG-1/NEG-3/NEG-4/NEG-5/NEG-6 =
  PASS；**NEG-2 仍为 FINDING**——这是 30f669e 基线已记录的历史事实在当前
  未修复代码上的忠实复现，**未**被改写为 PASS。待原 P2 树的业务修复合入
  后，NEG-2 预期转为结局 1 或结局 2（PASS）。
- `results.json` 现同时记录 `code_base`（实际业务代码）与
  `audit_assets_commit`（审核资产版本），防止把修复后复测误读为
  30f669e 基线结果。

### A.5 P2 修复合入后的复测方法

在含业务修复的树上执行（全合成、全离线、约 2–3 分钟）：

```bash
python3 reviews/p2-independent/run_audit.py
```

判定：退出码 0 且 ENV-SENTINEL/POS-1/NEG-1/NEG-3..NEG-6 全部 PASS、NEG-2
显示 PASS（结局 1 或 2）→ 安全回归通过；任一 FAIL/ERROR → 如实回报协调者，
不得手工改写结论。临时产物仍全部落在被忽略的 `runtime/p2-independent-audit/`。

### A.6 二次补强（2026-11-13，判定/版本记录/退出码；不改任何历史结论）

按协调者二次任务（`plan/ai-integration/tasks/e4-audit-hardening2.md`）修正工具本身：

1. **NEG-2 判定矩阵优先错误交付**（`neg2_verdict()`，纯判定逻辑）：
   固定 FINDING 分支已删除——吞行（2 条）只有在**下游阻断且无交付文件**时才
   允许记 FINDING/中；2 条 + 交付文件存在、2 条 + 执行 ready、3 条 + 非法
   qty 被放行交付、拒绝但有残留写入、记录数异常等一律 **FAIL/高**。
   新增 `MATRIX-CHECK` 自检：五种可控结局（2条+文件、2条+ready、2条+确认
   阻断无文件、拒绝零写、3条+阻断无文件）喂观测事实元组判定 5/5 命中，
   **不调用、不 mock 任何业务 validator**。
2. **动态版本记录**：`describe_code_state()` 每次运行记录真实 checkout
   HEAD、`src/` 最后提交与工作树脏状态、与 30f669e 基线的实际 diff 比较
   结果、审核资产脏状态与脚本 SHA-256 摘要，并据此**动态**生成说明——
   不再硬编码“src 自 30f 未变/NEG-2 是历史发现”；业务修复合入后重跑会
   如实陈述代码已偏离基线。`--output` 支持把新结果写到指定文件以保留原档。
3. **退出码语义**：默认 = 回归门禁，仅全部 PASS 退出 0，FINDING/FAIL/ERROR
   非零（基线上 NEG-2 未修复时非零是**正确发现**，非工具故障）；
   `--collect-findings` 为显式 opt-in 的发现采集模式（PASS/FINDING 退出 0，
   输出中标注“不可作为回归门禁”）。已用合成 FINDING 验证：门禁模式 exit 1，
   采集模式 exit 0。
4. **哨兵 probe 时机**：裸 Python 子进程环境回显 probe 移入父进程合成污染
   窗口内（finally 恢复之前）执行，两项证明都真实覆盖“继承污染”路径；
   仍只回显合成键名，不回显任何真实环境值。

自检证据：`python3 reviews/p2-independent/run_audit.py --selfcheck` →
ENV-SENTINEL PASS、MATRIX-CHECK 5/5、门禁模式 exit 0（本次两次自检结果存
于被忽略的 `runtime/p2-independent-audit/results-selfcheck.json`）。
按任务要求未重跑 8 个慢速 CLI 用例，30f669e 基线的完整证据仍是
`results.json`（be04c79）与本报告正文；业务修复合入后由协调者在主树重跑
完整 8 例，预期 NEG-2 转 PASS 且默认 exit 0。

### A.7 判定矩阵最终修正：显式执行观测状态（2026-11-13）

协调者复核发现 `blocked = confirm_blocked or not exec_ready` 把未知/未
执行/CLI 异常当成已证实业务阻断，使未知→FAIL 分支永不可达（直接调用
复现：未知状态下记录 2 返回 FINDING、记录 3 返回 PASS）。修正：

- `neg2_verdict()` 引入显式 `exec_state ∈ {"not_run","valid","error"}`：
  只有确认明确拒绝，或**有效业务报告**（含 status 的合法 JSON）非 ready
  且**带问题证据**，blocked 才成立；`exec_ready` 仅为有效报告内的观测值，
  不再参与“阻断”推导。
- 超时 / CLI 非零无有效报告 / JSON 损坏 → **ERROR**（观测异常，按故障
  处理）；执行未运行 / 有效响应但无问题证据 → **FAIL/高**。2 条与 3 条
  记录在未知状态下均不得记 FINDING/PASS。
- `case_neg2` 把实际执行事实（exec_state、ready、问题代码、交付文件、
  确认拒绝）传入矩阵；确认明确拒绝、实际交付、ready 的原断言保留。
- 矩阵自检扩至 **16 场景全部命中**（含 2/3 条未知→FAIL、观测异常→ERROR、
  有效 waiting_input+问题证据+无文件 → 2 条 FINDING/3 条 PASS 的正向
  矩阵），仍只喂观测事实元组，不 mock 业务 validator。
- 协调者的原始复现调用在新签名下（`exec_state` 默认 `"not_run"`）对
  记录 2/3 均返回 **FAIL/高**，缺口闭合。

自检：`--selfcheck` → ENV-SENTINEL PASS、MATRIX-CHECK 16/16、门禁模式
exit 0。仍未重跑 8 个慢速 CLI 用例；30f669e 基线历史结论不改动。
