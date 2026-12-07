# CATER Lite Windows 部署与联调验收

本手册交给目标 Windows 机器上的 Agent 执行。Agent 负责安装、配置检查、启动命令、监听邮件和群消息、核对工作簿、记录回执、处理可恢复失败。用户负责发送指定测试邮件或群附件、回复业务确认，并在 Outlook 和飞书确认收到结果。

## 给 Windows Agent 的启动指令

> 读取本手册，从目标机的 CATER 项目根目录开始。逐步执行安装、离线测试、飞书来件和原邮件回复。能自行完成的检查直接做。只在缺少本地凭据、需要我发消息或邮件、需要业务答复，或需要在重启前协调时请我介入。每次告诉我测试票号和要发送的准确内容。收到发出通知后继续轮询。记录实际结果、问题编号和回执。用测试群和测试邮箱执行。本次已核准的测试收件地址由 `config/test.local.toml` 的测试允许名单指定。

## 1. 准备部署目录

- 目标机安装 Python 3.11 或以上，PowerShell 可用。
- 在固定路径放置完整的 `main` 源码。记录 `git rev-parse --short HEAD`。保留 `src`、`templates`、`config/lite-recipes`、`tests` 和此手册。模板和配方从源码目录解析，部署采用可编辑安装。
- 从已联调机器安全传入本次需要的本地样例和核准件，包括 `input/new_test` 中的整机 EML、`input/邮件研究` 中 1433 和 1435 样例、`database` 中的 HS 参考表，以及 `output` 下两组核准件。这些目录内的本地资料可能被 Git 忽略。Agent 逐项检查实物，缺失时列出需要传入的文件。
- 联调输出统一放到 `runtime/windows-acceptance`。每轮新票使用独立目录。同一笔重新等待或补投时保留原目录及其问题和投递回执。

在项目根目录执行：

```powershell
git status --short
git rev-parse --short HEAD
py -0p
py -3 -m venv .venv
$CaterPy = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $CaterPy --version
& $CaterPy -m pip install -e .
& $CaterPy -c "import openpyxl, xlrd, bs4, lxml; import cater.lite.cli"
& $CaterPy -m cater.lite.cli --help
```

每条命令检查 `$LASTEXITCODE`。失败时先诊断实际报错。保留仓库的依赖版本，并记录目标机 Windows、Python 与依赖安装结果。旧版 `scripts/install.ps1` 会初始化旧 Web 应用数据库。Lite 可按上述命令独立安装。

## 2. 配置本地测试连接

在 Windows 项目根目录创建或安全传入 `.env`，并放置 `config/test.local.toml`。凭据值只保存在目标机，回报只写配置是否存在和连接结果。

| 配置 | 验收要求 |
|---|---|
| `DEEPSEEK_API_KEY` | 未匹配配方的新格式要用。进程环境优先于项目 `.env`。 |
| `DEEPSEEK_MODEL` | 可选。当前 CLI 默认 `deepseek-flash`。 |
| `CATER_FEISHU_APP_ID`、`CATER_FEISHU_APP_SECRET`、`CATER_FEISHU_RECEIVE_ID` | 与已联调的测试机器人和测试群一致，群 ID 以 `oc_` 开头。使用已发布的群消息读取、发消息及文件资源权限。此前群历史读取需要 `im:message.group_msg`。 |
| `CATER_MAIL_ACCOUNT`、`CATER_IMAP_HOST`、`CATER_SMTP_HOST` | 使用已批准测试配置。网易账号已验证的 IMAP 为 `imap.163.com:993`，开启 TLS。SMTP 采用已联调参数。 |
| `CATER_IMAP_PASSWORD`、`CATER_SMTP_PASSWORD` | 可用本地环境配置。现有凭据读取器也支持 Windows 凭据管理器。 |
| `config/test.local.toml` | 测试模式。核对测试允许名单、收件箱文件夹和 SMTP 发件账号。发送测试仅针对用户明确发来的原线程。 |

使用 `cater.app.config.load_config` 和 `CredentialProvider` 检查配置是否可读，先试 IMAP 登录及只读选择收件箱，再试飞书令牌和群历史读取。连接失败记录主机、协议和错误类型。TLS 错误应查看证书信任和代理配置。正式测试前，向用户报告可用的收件账号和测试群，等用户发送指定来件。

## 3. 离线和真实模型测试

先根据样例完备程度运行黄金样例：

```powershell
& $CaterPy -m pip install -e '.[dev]'
& $CaterPy -m pytest -q tests/golden
```

按项目根目录运行。缺少金样、数据库或输入文件时，报告缺失资料与受影响的测试，补齐后重跑。

以 M2 已验收的坦桑尼亚 EML 验证新格式读取。该 EML 内含旧版 XLS，终端答复 `TZA 坦桑尼亚`。Agent 可依据已核准样例输入该答复。

```powershell
$CaterEml = Get-ChildItem .\input\new_test\*ATL2611039H*.eml | Select-Object -First 1
$CaterHs = Get-ChildItem .\database\*.xlsx | Select-Object -First 1
if (-not $CaterEml -or -not $CaterHs) { throw '缺少整机 EML 或 HS 参考表' }

& $CaterPy -m cater.lite.cli --output .\runtime\windows-acceptance\offline-machine `
  --reference $CaterHs.FullName $CaterEml.FullName
```

核对两份工作簿可重新打开。关键字段为发票 `CQLDEL261109TZ`、MSO `BITOE`、序列号 `S5515230`、净重 `16900 kg`、销售总价 `USD 46081.93`、目的国坦桑尼亚。用 1433 的第二张整机票再测配方，核对 `reading_recipe` 和两份核准产物。配件 QM35 用 Care Kit 配方核对。未确认差额的运行应返回 `waiting_input` 且无工作簿。

## 4. 真实飞书附件测试

1. Agent 先记下扫描起点，再让用户把已批准的测试整机 XLSX 或 EML 发到测试群。用户引用该文件消息发送 `CATER 建单`。可选用上一步的坦桑尼亚整机 EML。
2. Agent 执行下列命令。当前该入口是单次扫描，尚未到件时用同一起点再扫。

```powershell
$CaterSince = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
# 记下上述值，然后等用户发附件和建单命令，再执行下一条。
& $CaterPy -m cater.lite.cli --feishu --feishu-intake `
  --scan-feishu-since $CaterSince --reference $CaterHs.FullName `
  --output .\runtime\windows-acceptance\feishu-intake
```

3. Agent 从运行目录核对文件消息 ID、下载原件的 SHA-256、本地工作簿、`done.json` 和 `output/delivery.json`。没有原邮件的群来件应记录“飞书来件，无原邮件”。用同一窗口重扫一次，核对任务目录与完成回执得到复用。用户确认群内收到对应工作簿。

## 5. 真实监控邮箱与原线程测试

1. Agent 先用 `load_config('config/test.local.toml')`、`CredentialProvider`、`ImapGateway.scan()` 建立收件箱 UID 水位，再请用户从测试允许名单中的地址发给监控邮箱。测试用一封有明确主题的 QM35 邮件，附上该票工作簿。若用户已先发，按主题在近期邮件中只读回查。每次轮询沿用最近 UID 和 UIDVALIDITY。
2. Agent 用 `parse_mail()` 核验该信的主题、发件地址、Message-ID 与附件。由 `Reply-To` 或 `From` 解析出的实际回复地址必须仍在测试允许名单内。保存收到的原始字节为本任务的 `original.eml`。多附件邮件按主题和文件名选择 QM35，原信完整保留。将选中的原始 XLSX 保存到同一任务目录。
3. Agent 运行 Lite。下例假设已把两个本地路径设置为实际取件路径。

```powershell
$CaterOriginal = '.\runtime\windows-acceptance\mail-intake\original.eml'
$CaterWorkbook = Get-ChildItem .\runtime\windows-acceptance\mail-intake\*QM35*.xlsx | Select-Object -First 1
if (-not (Test-Path $CaterOriginal) -or -not $CaterWorkbook) { throw '请先取得原 EML 和 QM35 附件' }

& $CaterPy -m cater.lite.cli --feishu --reply-eml $CaterOriginal `
  --config .\config\test.local.toml --output .\runtime\windows-acceptance\qm35 `
  $CaterWorkbook.FullName
```

4. 目标为阿联酋时输入 `ARE 阿联酋`。测试样例应给出发票 `CQLALB261104OHCB`、明细合计 `USD 6914.00`、发票总额 `USD 6913.95`、差额 `USD 0.05`。Agent 从 `feishu-question.json` 取本轮问题编号，通知用户引用该消息回复“确认”，或发“问题编号 确认”。默认等待 180 秒。超时后用同一任务目录重新运行，从已保存的问题继续检查。历史确认只能用于离线金样，本轮须使用实际群回复。
5. Agent 验证确认前无台账，确认后台账可重新打开且与 QM35 核准件逐格一致。记录 `delivery.json` 中的飞书消息回执和 SMTP 接受时间。用户在 Outlook 原会话中确认收到同线程回执及附件。CLI 的 `--feishu --reply-eml` 是显式真实发送入口，发件账号和凭据由测试配置解析。旧应用的 dry-run 开关属于旧入口。联调前先核对测试收件人和群。
6. 如 SMTP 报投递状态不确定，先查收据、Sent 文件夹或请用户查 Outlook。确认是否投递后再补发。飞书错误 230027 应核查已发布权限。收到确认但未生效时核对问题编号、引用父消息及测试群。

## 6. Windows 自动启动、运行状态与日志

Lite 常驻入口为 `scripts\lite-daemon.py`，由 `scripts\register-lite-task.ps1` 注册为登录后自动启动的计划任务 `CATER-Lite-Intake`。守护进程按固定扫描起点循环调用单次群扫描，重启后沿用 `daemon-state.json` 中的起点恢复任务；业务答复保存在各票任务目录（阶段二起 `answers.txt` 停用，见 6.5）。登录自动启动、`--once` 单次扫描和同一起点重扫恢复的行为保持不变。

```powershell
PowerShell -ExecutionPolicy Bypass -File scripts\register-lite-task.ps1
Start-ScheduledTask -TaskName 'CATER-Lite-Intake'
```

### 6.1 状态入口

```powershell
PowerShell -ExecutionPolicy Bypass -File scripts\lite-status.ps1
```

状态入口读取计划任务、`daemon-heartbeat.json`、`daemon-tasks.json` 和任务目录，一屏显示：

| 区块 | 内容 |
|---|---|
| 计划任务 | 名称、状态、上次运行时间与结果 |
| 守护进程 | PID 及进程是否存活、心跳距今秒数、运行阶段、周期数、连续错误数、最近周期明细 |
| 扫描 | 飞书、监控邮箱、本地 input 三个来源各自的最近扫描时间与结果；未配置的来源如实显示“未接入”及原因 |
| 任务 | 完成、待答复、已答复待恢复、失败、发送不确定、新到件计数；待答复列出票号和问题编号，失败与发送不确定列出票号、任务目录和原因 |
| 日志 | 当前日志文件路径与轮转口径 |

待答复（waiting_reply）是业务状态，不计入失败，也不累计连续错误。发现守护进程退出、心跳过期、连续扫描错误或失败任务时，脚本在“需处理”一节列出原因并以退出码 1 结束，正常为 0。`-Json` 输出同一内容供脚本使用。

### 6.2 日志入口

```powershell
PowerShell -ExecutionPolicy Bypass -File scripts\lite-logs.ps1 [-Date 2026-12-07] [-Ticket CQLALB261103KHCB] [-Tail 50] [-Follow]
```

全局日志 `daemon.log` 记录启动、退出、每次扫描结果与异常，异常行保留错误码（如 `WinError 10061`）和最后报错行。票号行（`ticket ...`）贯穿来件、答复、核验、输出与回执，用 `-Ticket` 按票号过滤。日志按天轮转，历史文件为 `daemon.log.YYYY-MM-DD`，默认保留 30 天（守护进程 `--log-days` 可调）。

### 6.3 阶段一离线验证

在目标机依次验证四种场景，每步用状态入口和日志入口取证：

1. 正常：启动计划任务后，状态显示 PID 存活、心跳在扫描间隔内更新、飞书扫描结果为 ok。
2. 待答复：送入一笔有差额的测试票且暂不答复，状态把该票列为待答复并给出问题编号，连续错误保持 0。
3. 断网模拟：用 `Disable-NetAdapter` 断网（或停掉代理）等待一个扫描周期，状态显示最近结果为 error、明细含 `network` 与 WinError 错误码、连续错误递增；`Enable-NetAdapter` 恢复后下一周期自动回到 ok，连续错误清零。
4. 退出：`Stop-ScheduledTask` 强制停止后，状态指出 PID 不存在、心跳停留在 running；`--once` 或 Ctrl+C 正常退出时，心跳写为 exited 并带原因（once/interrupt），日志有 `daemon exit` 行。

### 6.4 重启恢复验收

1. 重启前准备一笔差额待确认票，记录问题编号、任务路径和当前回执，并和用户协调重启时间。
2. 重启后用状态入口核对计划任务已自动启动、PID 存活，再由同一任务目录恢复飞书问题、群消息进度和投递回执。在群里回原编号确认，核对工作簿及两端回执各产生一次。
3. 已完成票再扫描时核对输出和回执得到复用。验收后台过程无需交互式 PowerShell 输入。手动执行通过和重启恢复通过分别记录。

### 6.5 阶段二：监控邮箱、本地 input 与票内答疑

阶段二守护在同一个工作进程里依次扫描飞书群、监控邮箱和本地 input 目录，各来源分别记录进度。计划任务命令行不变：守护发现 `config\test.local.toml` 即启用邮箱扫描（可用 `--config` 指定其他文件），本地投放目录默认为 `<任务根>\local-input`。共享 `answers.txt` 已停用：守护不再读取它，业务答复只保存在各票自己的任务目录里，放置旧答复文件不会为新任务填值。

**邮件发送授权**：仅存在 `test.local.toml` 不会自动真发。守护合并回复原线程前检查 `[sending]` 开关，需同时满足 `enabled = true`、`dry_run = false` 且 `[allowlist] mode` 为 `test` 或 `production`。未授权时守护照常收信、核验、出表，状态入口把该组列为发送未授权（SEND_DISABLED），不产生任何 SMTP 动作；改好配置后下一扫描周期自动补发。启用邮件测试发送请在 `config\test.local.toml` 设置：

```toml
[sending]
dry_run = false
enabled = true
```

1. 更新 main 后先运行 `lite-status.ps1`：扫描一节应列出飞书、邮箱、本地三个来源；邮箱缺配置时显示未接入及原因。首次邮箱扫描只建立 UID 水位，不处理历史邮件；请用户在水位建立后再发测试邮件。
2. 2A 明确目的国整机邮件：守护自行收信、建单、核验、出表并回复原线程，全程无飞书确认。核对任务目录 `original.eml` 原始 MIME、各子票 `subtasks\tN\subtask.json` 中 `destination` 的来源证据（工作簿标签或邮件主题/正文，`group.json` 的 `mail_destination` 仅留档整封邮件证据）、两张整机表和 Outlook 原线程附件。目的国按子票判定：本票工作簿内标签永远算数，邮件主题/正文证据只在单票邮件时归属该票，多票邮件不套用；两来源冲突时该票转待答复，不自动选用任一来源。
3. 2B 目的国缺失或冲突：状态入口把该票列为待答复并给出问题编号；确认前无工作簿。在群里引用该问题或用“问题编号 答复”回复后，下一扫描周期恢复出表。答复保存在该票 `output\feishu-answers.json`，重启后同票继续有效。
4. 2C 一封邮件多票：`subtasks\t1..tn` 各自独立，一票待答复不阻塞其他票。全部齐备后仅在原线程合并回复一封，附件名带各票票号前缀。重扫和重启后核对收件端没有重复邮件。
5. 发送不确定：调用 SMTP 前先落 `sending` 标记，结果不确定或进程中断都记为“发送不确定”，守护先查已发送文件夹——查到即恢复回执，绝不自动重发。查不到不代表未送达（本配置 SMTP 未必保存 Sent），状态保持发送不确定，人工核验收件端确认未送达后，在该任务组目录放置 `resend.ok` 文件，下一周期用同一 Message-ID 补发一次（授权一次性使用）。可在日志用 `source=mail` 和票号过滤定位。
6. 差额等待不再占用扫描进程：问题发出后本轮即返回，答复到达后的下一周期恢复，其他票照常处理。

新格式实票模型问答与同版式反序答复留待后续真人联调；模型回退路径未改动。

### 6.6 阶段二补：本机 Web 看板

看板入口为 `scripts\lite-dashboard.py`，在同一台机器上与本机回环地址提供只读状态与运维操作；守护进程仍是唯一执行者，看板只读取守护落盘的状态并把操作写成小状态文件（`cancelled.json` / `archived.json`），与守护互不读改写覆盖。事件（来件、处理、发问、答复、投递、运维操作）在发生时就追加到各任务目录的 `events.jsonl`，时间线不依赖扫描结束后的快照。

```powershell
python scripts\lite-dashboard.py --root <任务根> [--host 127.0.0.1] [--port 8780] [--overdue-days 3]
```

`--host` 仅允许回环地址（默认 127.0.0.1，端口 8780），页面带签名会话 Cookie、CSRF 令牌与同源/回环校验，未授权 POST 一律拒绝。启动后在本机浏览器打开 `http://127.0.0.1:8780/`。

页面与验收要点（对应 `plan\lite\web-dashboard.md` 阶段三前的看板验收）：

1. 首页显示守护 PID、心跳、三个来源最近扫描结果和只读 HS 资料版本（路径、版本标识、加载状态，由每次扫描的 CLI 实写，三来源一致）；任务列表含父邮件与子票、真实队列/处理中计数、状态与来源筛选、逾期筛选（默认满 3 天，阈值 `--overdue-days` 可调）、等待时长。页面每分钟自动刷新。
2. 票内详情按时间展示来件、发问（含票内自由问答与发票差额确认）、答复、核验、出表、投递与运维操作时间线，并只读展开本票相关 daemon.log 行（最多 200 行）；守护未提供日志文件时页面如实提示用 `lite-logs.ps1 -Ticket` 过滤，不把该字段虚标为已通过。取消的票保留原件、答复与回执，重扫和迟到答复均不能复活。
3. 网页操作与守护通过任务级文件锁（任务根下独立受控的 `.locks\<任务名>.lock`，按任务身份寻址、flock/msvcrt 实现、进程崩溃由系统释放，锁文件不算去重记录也不在被删目录树内）互斥：操作要么先于本轮扫描落地、被守护下一轮看到，要么在本轮持有期间被拒绝（界面 409，提示本轮结束后再试）；发送中或发送中断待核验（`delivery.json` 的 `sending`，由守护按发送不确定口径恢复）拒绝操作，`processing.json` 仅为显示标记，崩溃遗留不会阻塞已拿到真实锁的网页操作。飞书、本地目录与邮件子票使用同一套取消/归档/跳过语义和逐票处理标记。
4. 取消后恢复：仍未解决的业务问题换新编号重新发问，旧编号答复不再生效；已产出产物的子票被归档仍计入齐备并随合并回执交付，归档只影响展示；取消始终阻断回执。多票邮件的永久删除只对整封父任务开放（子票、飞书与本地目录一律拒绝），需输入任务键二次确认，删除即清除本地记录与去重标记，原邮件来源不受影响。
5. 任一子票取消时父任务显示“部分取消”，同封邮件暂停合并回执；原子票恢复且全部齐备后才重新具备回执资格。发送不确定仍按 6.5 第 5 条人工核验，`resend.ok` 流程不变。
6. 首版不提供：投递重试、SMTP 补发按钮、守护启停、HS 资料与别名编辑、跨网访问、原始附件下载与完整模型工具调用浏览。

## 7. Agent 验收回报

在 `runtime/windows-acceptance` 记录实际日期、Windows 和 Python 版本、Git 提交、使用的测试样例、产物路径及各项结果。至少逐项填写：

| 项目 | 通过标准 |
|---|---|
| 安装 | 依赖、模块和 CLI 可运行 |
| 本地出表 | 两种业务输出可重新打开，关键字段与原件或核准件吻合 |
| 配方 | 同格式第二票零模型调用，产物与核准件一致 |
| 飞书来件 | 附件下载、建单、答疑或确认后出表、同群回传 |
| 监控邮件 | 收到用户原信、保留原始 EML、核验后回复原线程，Outlook 有附件 |
| 运行状态 | 状态入口显示计划任务、PID、心跳、三个收件来源、任务计数与日志位置，待答复与失败分开 |
| 日志轮转 | 日志按天轮转保留 30 天，票号可检索，异常含错误码与定位信息 |
| 监控邮箱收件 | 首次只建水位；新邮件自动建组留原始 MIME，重扫和 UIDVALIDITY 变化不重复建单 |
| 票内答疑 | 问题带唯一编号只发一次，答复限本票，待答复不阻塞后续票，重启后同票恢复 |
| 多票合并回执 | 一封多票邮件全部核验后仅在原线程合并回复一封；发送不确定先查已发送，查不到保持待核验不自动重发，人工放置 `resend.ok` 后用同一 Message-ID 补发 |
| 重启恢复 | Windows 自动启动，恢复待确认任务，完成后两端各一次投递 |
| Web 看板 | 回环地址可访问，首页/详情显示真实状态、父子票、逾期、时间线与本票日志；操作与守护经任务级文件锁互斥，处理或发送中拒绝；取消跨重扫不复活，恢复换新问题编号；归档有产物的子票不误伤齐备；多票邮件仅整父任务可永久删除且需二次确认；部分取消暂停合并回执 |

M5 完成需要目标机的实测证据。报告中把待用户操作、待实现和实际失败写清楚，给出对应日志位置。
