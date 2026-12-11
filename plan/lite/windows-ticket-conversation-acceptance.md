# CATER Lite 票内续聊与归档 Windows 实机验收指令

将本页正文交给 Windows 端 Agent 执行。你负责准备验收环境、运行检查、取证和清理；用户只在必须发指定测试邮件、上传指定飞书附件、按指定问题回复和核对 Outlook 收件时参与。每次只给用户当前一步所需的主题、附件、问题编号或回复原文。

## 1. 目标与结案标准

- 验收分支为 `origin/feature/ticket-conversation-archive`。本轮修复基线为 `f579843`，验收时检出该提交或包含它的更新提交，记录实际完整 SHA 和 Windows 版本。
- 按 [开发计划](ticket-conversation-and-archive-plan.md) 的 A1–A10 验收。此前 `95a9857` 有跨票、漏建单、断点续聊和刚果追问四个阻断。`f579843` 在 macOS 上已通过 175 项 Lite 与黄金样例测试。以上记录可供对照，Windows 结果重新取证。
- 优先跑 Windows 合成回归，再跑实际测试群与测试邮箱链路。故障注入、消息乱序和 SMTP 不确定只在隔离的合成测试里强制触发。Windows 实际渠道和合成测试分别记结果。没有复现、证据不足或等待用户操作的项记录待验。
- 本轮只验收 feature。保持生产任务、生产工作区、生产配置和数据原样。发现问题就记录最小复现；本轮不合并 `main`、不部署生产、不提交实单、凭据或运行目录。

## 2. 准备独立 Windows 检出和测试任务根

先在当前 CATER 仓库核对工作区、远端和现有守护。生产计划任务若存在，只读查看启动参数。测试邮箱和群须是已获准的验收渠道，不能和正在收发的守护共用。若只有原 Windows 验收渠道可用，先核实所有使用相同渠道的进程，按既有方式暂停其中的验收守护后再启动本轮。发现这些渠道正用于生产时暂停接入，请用户确认可用的测试渠道。

在现有仓库根执行。已经有单独的 feature 验收检出时，沿用并确认符合以下提交检查。

```powershell
$Repo = (Get-Location).Path
git status --short --branch
git fetch origin
git rev-parse origin/feature/ticket-conversation-archive
git merge-base --is-ancestor f579843 origin/feature/ticket-conversation-archive
if ($LASTEXITCODE -ne 0) { throw '远端 feature 缺少本轮修复，请暂停验收' }

$Checkout = Join-Path (Split-Path -Parent $Repo) 'cater-lite-feature-acceptance'
git worktree add --detach $Checkout origin/feature/ticket-conversation-archive
if ($LASTEXITCODE -ne 0) { throw '无法创建验收检出，请核对目标路径' }
Set-Location $Checkout
git rev-parse HEAD
```

复用已验收的 Windows venv，确认所有测试和守护子进程使用 feature 的源码。将生产值留在原环境。以下路径按本机实际位置填写。`CATER_ENV_FILE` 指向只供本轮使用的本地测试配置，不回显内容。为每次验收生成独立任务根；后续守护重启必须继续用这一轮的同一个根。

```powershell
$CaterPy = (Resolve-Path (Join-Path $Repo '.venv\Scripts\python.exe')).Path
$env:PYTHONPATH = (Resolve-Path .\src).Path
$env:CATER_ENV_FILE = (Resolve-Path 'D:\替换为本轮测试环境文件').Path
$TestConfig = (Resolve-Path 'D:\替换为本轮白名单测试配置.toml').Path
$Reference = (Resolve-Path 'D:\替换为已核对的HS参考表.xlsx').Path
$RunId = Get-Date -Format 'yyyyMMdd-HHmmss'
$IntakeRoot = Join-Path $Checkout "runtime\windows-acceptance\ticket-conversation-$RunId"
$LocalInput = Join-Path $IntakeRoot 'local-input'
$ReportRoot = Join-Path $Checkout "runtime\windows-acceptance\reports\ticket-conversation-$RunId"
New-Item -ItemType Directory -Force -Path $LocalInput,$ReportRoot | Out-Null
& $CaterPy -X utf8 -c "import sys,cater.lite.agent; print(sys.version); print(cater.lite.agent.__file__)"
```

- 模块路径必须在 `$Checkout\src` 下。保留现有 Python 依赖版本。若 `tests/lite` 或黄金样例需要 `input`、`output`、`database`，仅从本机复用已授权样例或提供同样的本地路径，三者均不入 Git。缺件时记录哪个测试不能运行。
- 测试 TOML 使用 `[allowlist] mode = "test"`，白名单只含获准的测试发件和回复地址。配置中确认收件文件夹、已发送文件夹和 SMTP 账户。测试环境需有飞书应用和测试群、邮箱以及 DeepSeek 凭据，验证读取与连接结果即可，禁止回显值。进程环境可能覆盖文件值，验收时检查生效来源。
- 起步时保持 `[sending] enabled = false`、`dry_run = true`。真实 SMTP 验收前确认只会投递到测试白名单并检查所有待发组。飞书回传不受 SMTP 开关控制，启动前确认配置的是测试群。
- 为每个真实来件先登记用例、来源、主题或文件名、父子关系及预计结果。优先复用此前已核准版式。整机来件保留正文业务表及附件。刚果用例要有一个需要确认的弱候选目的国，且使用能进入模型答疑的样本。若命中零模型配方，另选已获准样本，不把配方通过当成已验模型续聊。

## 3. 先跑 Windows 离线回归

在 feature 检出的 PowerShell 执行并保存结果。

```powershell
& $CaterPy -X utf8 -m pytest -q tests/lite/test_lite_acceptance_fixes.py
& $CaterPy -X utf8 -m pytest -q tests/lite tests/golden
```

在 `f579843` 上，第一条预期 12 项，第二条预期 175 项。后续提交新增测试时以实际收集数为准。既有 Windows 普通用户可能在创建目录符号链接的步骤报 `WinError 1314`。保留准确用例、报错及未执行范围；若确为环境限制，可排除该项重跑其余用例，报告里分别写完整结果和排除后的结果。其他失败先归因并保留证据，存在串票、漏建单、重复外发或无法恢复时，不继续真实发送。

## 4. 在独立终端启动测试守护和看板

在保持第 2 节变量的 PowerShell 启动。保留窗口用于查看心跳与扫描。本轮不使用生产 `.bat`，不新增 Windows 登录自启触发器。

```powershell
& $CaterPy -X utf8 .\scripts\lite-daemon.py --root $IntakeRoot --config $TestConfig --reference $Reference --local-input $LocalInput --interval 30 --collect-interval 10
```

在另一个 PowerShell 切到同一 feature 检出，重新设置 `$CaterPy`、`$env:PYTHONPATH` 和同一个 `$IntakeRoot`。确认 `8781` 空闲后启动回环看板。若该端口已经使用，换一个空闲端口并记录，不关闭陌生进程。

```powershell
& $CaterPy -X utf8 .\scripts\lite-dashboard.py --root $IntakeRoot --host 127.0.0.1 --port 8781 --overdue-days 3
```

打开 `http://127.0.0.1:8781/`。在状态窗口读取 `$IntakeRoot\daemon-heartbeat.json`，确认本轮守护 PID、`collector.enabled=true`、`collector.last_at` 更新及其 `last_result`。记录 `daemon.log` 三路 `scan done`、飞书 `feishu-cursor.json` 初始进度及 `mail-state.json` 邮箱初始 UID 水位。确认首轮健康后再要求用户发测试来件。看板与守护必须指向同一验收根。

## 5. A1–A10 执行与证据

按 A1–A9 验收票内流程，再完成 A10 交付归档。可共用同一批隔离试票，逐项记录证据；重复验证时使用新来件身份并准确区分父任务与子票。群消息编号按实际生成值填写，以下 Q 编号均为占位。

| 用例 | 操作 | 通过标准与最低证据 |
|---|---|---|
| **A1 跨票隔离** | 让同一封邮件的两个子票分别待答。先答第二票，再发一条无引用无编号的普通回复。用合成用例验证引用 A 但正文写 B 的冲突答复。 | 第二票用自己的问题和上下文继续，第一票仍保持原编号待答。普通回复不推动任一票，冲突回复不写入任何票。记录两个任务键、两个问题编号及每票问答文件。 |
| **A2 无答复零模型调用** | 让一张模型票出题后保持不答，观察至少两个完整扫描周期。待扫描空闲时停止测试守护，重启同一个测试根，再观察至少一轮。 | 原问题编号及消息 ID 保持不变，新增群问题为 **0**。Windows 离线用例直接断言本票模型调用 **0**；实群另记录等待前后会话文件、轮询日志和群消息数。没有直接调用计数时，实群证据只写观察到的文件和群状态。 |
| **A3 刚果多轮澄清** | 在弱目的国候选提示出现后，指示用户引用消息回复「刚果」。确认澄清后再次重启同一测试根，再让用户引用新问题回复指定的 `COG` 或 `COD`。 | 群里只新增一条明确给出两个代码的新问题，关联旧编号。重启不再发一遍。有效答复回到原工具调用，已有读取结果仍可用，重新打开输出工作簿核对实际目的国。 |
| **A4 部分及重复答复** | 用同一条待答消息包含两项的场景，只回答其中一项，再重复不完整答复。实单无法稳定触发两项问题时，用 Windows 合成回归验证并明确证据级别。 | 已答项留存、只追问余项。重复答复不触发新运行或刷屏；无进展时看板保留需人工关注。之后给到有效剩余答复时自动续跑。 |
| **A5 长等待与迟到答复** | 让一张票保持待答。在测试守护停止时让用户引用旧问题回复，再启动同一根，模拟断线窗口。用合成时钟覆盖多日等待，以及取消和手工归档场景。 | 从上次读取位置补读，迟到消息只入账一次，正常待答票自动继续。取消或手工归档票仍保持原状态。记录停止前后游标和同一问题 ID。测试守护停机只能证明停机期间补读；网络故障另用合成注入验证。 |
| **A6 断点及未落盘回执** | 用 Windows 合成用例分别中断发问前、发送成功但本地回执未写、答复已落盘但模型未继续，以及同批读表已完成、提问未完成。真实测试群额外执行一次普通待答重启。 | 每个问题只出现一次，已完成的工具不重复执行；所有原批次待完成工具按原 ID 补齐，再调用模型。答复不丢、不串票。记录模拟断点和工具 ID，不在真实发送中强行制造不确定。 |
| **A7 更正、同名补件与外发保护** | 邮件发送禁用时先出表。通过原线程发唯一可归属的同名替换工作簿，或引用原问题明确更正，核对产物再批准测试发送。另以合成方式注入旧回执已进入发送后收到更正。 | 原件留档，替换件另存；旧产物失效，保留仍有效的答复。合并回执只含当前版本。已发送或结果不确定的情况先核验，不能自动重发，也不能自动返工已交付票。证据包含工作簿路径、经授权的哈希摘要及回执。 |
| **A8 慢票与技术退避** | 用合成用例阻塞一张票的模型处理并给另一票答复，同时模拟网络超时和确定性核验失败；在实际守护上观察 collector 心跳能否独立更新。 | 慢票处理期间其他票答复可先落盘。临时失败最多额外重试三次，跨重启保留次数，群里不重复问。确定性失败停票。记录退避时间、次数和落盘顺序。 |
| **A9 增量读取及漏建单** | 确认飞书首轮完成后投两次新附件及引用建单命令。观察发送跨飞书、邮件或本地扫描交界时是否建单一次；精确交错及临时取历史附件失败用 Windows 合成用例覆盖。 | 建单命令不被其他扫描提前消费，失败能补读且只建单一次。无新消息时只读增量及重叠窗口，已有答复可按本地记录接续。记录游标变化、建单次数和任务键。 |
| **A10 完成票归档与防重** | 用测试群交付一张飞书票，用原线程交付一个多子票邮件父组。仅对已批准测试票开启 SMTP，交付后请用户在 Outlook 核对原线程与附件。重放同来源身份需用合成同一 Message-ID 或相同飞书消息 ID；普通转发可能生成新身份。另用合成故障点中断归档。 | 确认交付后退出活跃扫描并可查归档详情，记录中产物路径能打开；多子票整体只回一封。归档中断可恢复，重投不重建、不重发。待授权、部分取消和投递不确定的票不归档。记录归档位置、去重索引与回执。 |

如果 SMTP 状态不确定，先查测试已发送文件夹及 Outlook。只有确认未送达且获准后，才按既有流程对该测试票使用一次性 `resend.ok`。开启真实测试发送前检查这一根所有待发任务，结束后恢复本轮测试 TOML 的关闭状态。

## 6. 结案与留档

在 `$ReportRoot` 写 `验收结果.md`。按下表汇报，不把样例缺失或用户尚未确认收件写成通过。

| 字段 | 填写内容 |
|---|---|
| 版本 | 完整 Git SHA、分支、Windows、Python 版本，以及模块加载路径。 |
| 环境 | 测试任务根和看板端口，运行的进程，配置和连接检查结论。不写密钥。 |
| 自动化结果 | 完整命令、通过/失败/跳过计数、环境限制和对应测试。 |
| A1–A10 | 逐项标注通过、失败或待验，注明合成还是实际测试渠道，列出最短复现实验和证据路径。 |
| 零调用证据 | 观察时间、扫描轮数、重启前后记录、模型计数来源、新群问题数。 |
| 交付证据 | 票号、父子归属、消息身份摘要、回执、归档路径和 Outlook 核对结果。 |
| 结论 | 是否通过 Windows 验收，剩余阻断及需要用户做的具体一步。 |

证据优先放 Windows 本地。可引用 `daemon.log`、`daemon-heartbeat.json`、`daemon-tasks.json`、`feishu-cursor.json`、单票问答与会话记录、`delivery.json` 及 `archive` 中的索引。不要把整段会话或带业务内容的原件贴入公开报告。结束时在空闲阶段停止本轮守护、关闭看板窗口，核对进程退出并保留验收目录。原生产守护和计划任务按验收前状态交回。
