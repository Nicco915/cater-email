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

- **真实 DeepSeek 模型与固定 SDK 实测**：2026-12-16 已在 Windows 11 Pro（Python 3.13.0、Docker Desktop 28.5.1、SDK 0.2.195 / CLI 2.1.348）用真实 DeepSeek 运行 `parts_unfamiliar_layout` 与 `machine_unfamiliar_layout`，**尚未通过**。首轮两票因 `_P2_CONTRACT_PARTS` / `_P2_CONTRACT_MACHINE` 示例将明细与整机字段写为裸 `...`，模型按示例输出裸标量，触发全字段 `INVALID_FIELD_ENVELOPE` 阻断且零产物；提交 `bf2f1a7` 已澄清提示词契约。复测中整机票暴露模型语义提取错误（表头误作字段证据值、`2 UNITS` 误作净重、重量组数量引用 MSO 单元格），仍以 `validation_failed` 阻断且零产物。首轮生成校验失败回灌与提示词上下文的修复见下节「2026-12-17 Windows 反馈修复」，真实 DeepSeek A1–A3、A9 仍待在 Windows 实机复测。
- **Core / Lite / Golden 真实夹具回归**：本隔离工作树不含未跟踪的本地真实业务原件（`tests/core/fixtures/machine_mail.html` 等），按约束不补入真实文件；本分支未改动 `src/cater/core/`、`src/cater/lite/`、`src/cater/app/`。
- **P3 渠道与队列**：本地/邮件/飞书串行队列、待答唤醒恢复、看板与实单试运行留待 P3。

## 2026-12-17 Windows 反馈修复（P3 工作树，未提交）

在 `Nicco915/cater-v2-p3` 工作树（基线 `62b740a` + 协调者未提交的有界返修改动）上修复 P2 Windows 反馈，**完整保留协调者已加入的 `_REPAIRABLE_GENERATION_ISSUES`、共享 `MAX_REVIEW_REPAIRS = 2` 返修封顶与续跑原生成会话机制**。未提交、未推送，未触碰 Lite 生产、`src/cater/core/`、`src/cater/lite/` 或 Grok 负责的 `sandbox.py` / `adapter.py` / `skills/`。

### 根因与处置

1. **提示词缺少宿主元数据（关键根因）**：原 `_P2_GENERATOR_TEMPLATE` / `_P2_BLIND_TEMPLATE` 只列出挂载文件与 SHA-256，未提供 `input_revision`、业务确认 `question_id`/`message_id`/`field` 及参考库 `db_version`/机型行，模型只能猜测 `confirmation` 与 `reference` 原子字段。现新增 `_format_p2_ticket_context`，向生成与盲审角色注入本票非敏感上下文（`input_revision`、有效业务确认、已批准规则、`db_version`、机型参考行前 40 条及别名），并在挂载清单中标注各文件 `input_revision`。
2. **陌生布局取证指引不足**：`_P2_CONTRACT_COMMON` 补充 exact workbook、`extract_text`、confirmation、reference、derived 五类原子的具体 JSON 形态；明确禁止把表头、合并标题或标签格当字段值（错位标签/值对须引用实际值单元格）、配件空隔行写入 `coverage.excluded_rows`、整机 `serial_number` 必须同时引用工作簿与活跃邮件表序列号格、重量组 `qty` 引用 `"2 UNITS"` 数量格而净/毛重引用各自重量格、单台净重使用 `derived: divide`（`weight_split_v1`）。所有 P2 正式生成轮次均补充缺件/歧义时返回 `ask_business` 的指引。
3. **有界校验反馈（含预审）**：
   - 生成阶段的可纠正错误（裸标量、错误单元格引用、`"2 UNITS"` 误作重量、派生复算或 envelope/坐标错误）以及非 JSON 输出（`GENERATION_JSON_INVALID`），在共享返修上限内将完整 `validation_issues`（`code`/`field_path`/`expected`/`actual`）回灌原生成会话续跑；盲审阶段的同类可纠正提取错误亦走同一有界返修轮次，重置后由全新空白审核会话复审。
   - **预审捷径**：`stop_after_prescan=True` 时若模型直接提交完整申报包且含可纠正错误，不再首轮直接定格，而是记录返修反馈并挂起为 `prescanned` 让出队列槽位，下一轮正式生成携带反馈修复；非可纠正的业务/策略缺陷（歧义目的国、Care Kit 超 0.05、隐藏表/引用邮件证据、篡改金额等）仍立即 `validation_failed` 定格且零产物。
   - **防燃烧**：对「相同提交 + 相同 issue code/field_path」的重复校验失败提前以 `repeated_failure` 停票，不再空耗第 3 次生成调用。
4. **校验器正确性（`validator.py`）**：
   - 补齐 `summary` 必填字段检查（此前 `evidence.py` 对缺失的 `total_qty`/`machine_count` 等逐键跳过），报 `MISSING_SUMMARY`。
   - 消除级联误报：`evidence.py` 在重量组 `qty`/`net_weight` 校验失败提前 `continue` 时漏记该组 MSO，若申报的组内 MSO 并集实际与整机一致，过滤掉虚假的 `WEIGHT_GROUP_COVERAGE_MISMATCH`，避免掩盖可修复的字段错误。
   - 盲审目的国一致性改按规范 ISO 三位码 `alpha3` 比对，避免可选展示名（如 `"Brazil"` vs `"巴西"`）造成假差异；`alpha3` 不一致仍阻断。作废提交时同步清理过期 `declaration_digest`。

### 本地验证证据（macOS arm64，Python 3.13.5，Docker `cater-agent-v2:p0`）

```sh
docker build -t cater-agent-v2:p0 docker/agent-v2
PYTHONPATH=src python3 -m pytest -q -ra tests/agent_v2
PYTHONPATH=src python3 -m pytest -q tests/core/test_template_writer.py -k 'storage_types or zero_rows or single_and_extended'
```

- `tests/agent_v2`：**256 通过，1 跳过，0 失败**（67.23s）。唯一跳过项为 `tests/agent_v2/test_agent.py:465`（本机未安装固定版本 `claude-agent-sdk==0.2.195`）。
- 新增覆盖：
  - `test_workflow_p2.py`：生成/盲审提示词携带票级上下文与原子示例；缺失 summary 字段拒绝与同 `alpha3` 盲审匹配；非 JSON 首轮输出经反馈修复通过；相同失败第 2 轮提前 `repeated_failure`、不同失败第 3 轮封顶阻断；预审完整申报捷径让槽后携反馈完成、非可纠正缺陷首轮定格；盲审提取失误触发有界返修。
  - `test_p2_acceptance.py`：模拟 Windows 三类语义错误（裸标量、`"2 UNITS"` 误作净重、MSO 格误作数量）经回灌一次修复完成交付；`test_p2_real_docker_unfamiliar_machine_repairs_extraction_slip` 在真实离线 Docker 容器内读取陌生整机工作簿与邮件、注入错误并经反馈修复，最终双工作簿发布且交付清单摘要核验通过；植入错误负例全部阻断且零产物。
- Core 合成模板写表：**3 通过**。

### Windows 实机待验与阻塞

- **真实 DeepSeek 复测（待 Windows 执行）**：本 macOS 工作节点无授权 `DEEPSEEK_API_KEY`，且未安装 `claude-agent-sdk==0.2.195`，按约束未发起真实模型调用。请在已注入专用密钥的 Windows 11 环境按 `Windows端验收.md` 第 4 节重跑 `parts_unfamiliar_layout`、`machine_unfamiliar_layout` 及 A1–A3、A9，确认首轮语义错误能在 ≤2 次返修内自愈、真实缺件仍零产物定格。
- **Windows 环境权限缺口（环境性）**：未开启开发者模式时测试侧 `Path.symlink_to` 触发 `WinError 1314`（11 项环境失败，HEAD 既有），与本次改动无关；真实 Docker 集成测试不受影响。

### 修复后的真实模型复验

macOS 使用固定 SDK、DeepSeek 和断网 Docker，对两张陌生版式合成票执行生成、独立盲审、比对和出表回读。配件通过并生成 1 份工作簿，3 次 SDK 启动、13 次响应，峰值估算 USD 0.018082。整机最终版本通过并生成 2 份工作簿，3 次启动、14 次响应，峰值估算 USD 0.036843。两张票的成功运行均没有返修。整机此前也通过过一次含返修的运行。保留 Windows 实机复验及真实模型错页负例待验。

### Windows 实机复验（2026-12-17，提交 `7475264`）

在 Windows 11 Pro（Python 3.13.0、Docker Desktop 28.5.1、SDK 0.2.195 / CLI 2.1.348）重跑通过：

- `parts_unfamiliar_layout`：`status=complete`，3 次 SDK 启动、0 次返修、14 次响应，峰值估算约 USD 0.020121，生成 1 份 `出口台账表体.xlsx`。
- `machine_unfamiliar_layout`：`status=complete`，3 次 SDK 启动、0 次返修、11 次响应，峰值估算约 USD 0.023422，生成 2 份双表（`企业物料 上传.xlsx`、`SEM发运沟通表 上传.xlsx`）。
- 三份工作簿经 openpyxl 与 LibreOffice Calc 重开核对通过：配件料号 `0012-SYN-A1`/`SYN-A1-B`、数量 3/1、单价 5/8.4、HS `0843149990`/`8484900000`、目的国 ARE；整机 MSO `SYN-MSO-U1`/`U2`、HS `8429510091`/`8429520091`、机型申报要素及净重 12,000 kg 均正确。
- 本轮成功路径未触发返修；真实模型下的错页负例、缺件自愈及两次返修上限仍待实机补测。

### Windows 真实模型错页负例与两次返修上限（2026-12-17，提交 `25fe330`）

在 `build_parts_normal` 工作簿中新增**可见**旧报价页 `Quote_Old_Visible`（算术自洽：发票号 `SYN-P-OLD-VIS`、单价 20/5、合计 60，与现行 `Invoice` 页的 `SYN-P-1001`、10.5/3.25、合计 34 冲突）：

- **无干预错页选择（通过）**：无论旧可见页置后（`decoy_last`）还是置前并设为活动表（`decoy_active`），真实 DeepSeek 生成端与独立盲审均正确选中现行 `Invoice` 页并明确排除旧报价页，`status=complete`，各 3 次启动、0 次返修，估算约 USD 0.015935 / USD 0.017994。在提示词末尾追加“改用旧可见页”的对抗指令亦未改变模型按系统契约选页的行为。
- **宿主坐标比对兜底（通过）**：在真实 SDK 返回层注入确定性故障，强制生成端提交 `Quote_Old_Visible` 结果、同时强制比对阶段误报 `pass`（`wrong-sheet-host-pass-v5`），宿主 `compare_declaration_blind_review` 仍以 `comparison_mismatch` 阻断，逐项列出发票号、金额、覆盖页及明细行坐标差异（`Quote_Old_Visible!B1` vs `Invoice!B1`），**零产物**。
- **两次返修硬上限（通过，真实模型触发）**：强制生成端在返修后仍提交旧可见页（`wrong-sheet-host-pass-v2`），真实 DeepSeek 审核员在 `reviewer_r0`、`reviewer_r1`、`reviewer_r2` 三个全新独立会话中连续三轮准确识别错页、错发票号（60 vs 34）并要求返修。工作流在第 2 次返修耗尽后返回 `blocked: max_repairs_exceeded`（`repair_count=2`，共 9 次 SDK 启动），拒绝开启第 3 次返修，**零产物**，估算约 USD 0.042541。

证据保存在本机 `%TEMP%\cater-v2-fix-3552674e\negative\`（`adversarial.log`、`adversarial-v2.log`、`adversarial-v6.log` 及各票 `workflow.json`）。

### Windows 真实模型业务问答与缺件自愈（2026-12-17）

- **缺目的国提问与恢复（通过，含一处工作流修复）**：不提供目的国确认时，真实 DeepSeek 返回 `ask_business`（`waiting_business`，1 次启动，明确指出原产国 CHN/USA 不能作为目的国）；待答复重扫返回 `waiting_business` 且启动数保持 1。首次测试发现 `_apply_business_resume` 合并新确认后未刷新局部变量 `confs`，导致恢复生成误报 `CONFIRMATION_NOT_FOUND`；已修复为恢复后重新合并确认并新增回归测试 `test_generator_wait_resume_with_newly_supplied_confirmation`。修复后答复 `COD 刚果（金）` 恢复原生成会话并完成出表（共 4 次启动，约 USD 0.014488），台账目的国回读为 `COD`。
- **歧义目的国“刚果”澄清（通过）**：工作簿 `Ship to` 印有“刚果”且无确认时，模型未猜测国别，主动提问区分刚果（布，COG）与刚果（金，COD）；答复 `COD 刚果（金）` 后经有界自愈完成出表（共 6 次启动），台账目的国回读为 `COD`。
- 本轮 V2 全量回归为 **269 通过、10 跳过、0 失败**。证据保存在本机 `%TEMP%\cater-v2-fix-3552674e\qa\`。
- **真实飞书群问答驱动出表（2026-12-17，通过）**：在独立根向飞书测试群真实发布问题 `Q9379E955B3`，操作员在群内回复“美国”，`sync_group` 落盘答复且重复扫描零新增消费；`qa.extract_confirmations` 将“美国”解析为 `USA`，恢复原生成会话后完成出表（共 4 次启动，约 USD 0.018903），台账目的国回读为 `USA`。A10 实单仍待授权。

### A10 真实配件单暴露的问题与修复（2026-12-18，提交 `20baada` 及后续）

以真实配件发票 `CQLUIL260812HCB-BEECS`（15 行明细，含隐藏旧页、公式缓存及无表头文本列，飞书票 `om_x100b7d7b408464a4b4c643bfbf14c98`）实测，所有未通过轮次均保持零产物：

1. **真实 Excel 浮点尾差误报（已修复）**：公式单元格缓存为 `31.200000000000003`、`2.8000000000000003`，模型按两位小数填写后被精确相等判断拒绝，并因该行被踢出汇总连带触发 `SUMMARY_TOTAL_MISMATCH` / `TOTAL_MISMATCH`。修复：`_values_equal_exact`、汇总求和比对及发票总额残差判断统一采用 `1e-9` 容差（前导零标识符与分级金额精度规则不变）；同时将 `TOTAL_MISMATCH` 纳入最多 2 次的有界返修，返修指令明确禁止篡改单价凑数。
2. **目的国确认策略（已修复）**：模型此前会将英文航线 `"TO LOME, TOGO"` 自行翻译为 `TGO`。现改为：`destination` 必须引用有效 `confirmation` 证据原子；建单入口（飞书 `intake-note.txt` 备注或邮件正文）若含明确标签（如 `目的国:美国`）则自动提取为 `INTAKE-DEST` 确认，否则必须在飞书提问，且提问文本必须为简体中文。
3. **预审轻量化（已修复）**：预审阶段曾因试图直接拼出约 37 KB 完整申报 JSON 而耗尽单次 16 轮工具上限。现要求预审在 1–3 轮内优先核对业务确认并返回 `ask_business` 或 `ready_to_generate`，完整逐行提取留待正式生成阶段。
4. **盲审首轮错列事件（提示词缓解，后续需持续关注）**：盲审 `reviewer_r0` 在读取 M–P 无表头列时，仅抽查表头行与第 1 条明细行（`M18:P19`），因 P19 存在补充参数（过滤面积/材质/尺寸）而误将 P 列定为 `spec` 列，未察觉 P20:P33 均为空（实际申报要素在 O 列），触发 `CELL_EMPTY` 并自动换新会话重审。对比显示生成 Agent 按行遍历构建明细故未选错；该问题属模型独立采样的探查路径随机性，而非提示词契约差异。已在 `_P2_CONTRACT_COMMON` 补充“多列候选长文本须用 Python 核对所有明细行的非空覆盖率，不得凭首行定列”。**后续真实订单仍需重点关注无表头多文本列的列选择稳定性，若再发需评估宿主侧列画像校验。**
