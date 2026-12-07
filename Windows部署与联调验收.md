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

## 6. Windows 自动启动和重启恢复

当前 `cater.lite.cli` 支持单次处理和单次群扫描，并已保存差额问题和投递回执。Lite 专属常驻入口、重启自动恢复及后台业务答疑仍是 M5 实现与验收项。已有 `scripts/register-tasks.ps1` 注册旧 Web 与轮询程序。

Windows Agent 在手动项目通过后，补齐或启用 Lite 专属的后台入口。验收要求如下：

1. 计划任务明确指向当前检出的 Lite 入口、虚拟环境 Python 和固定项目目录。以经授权的 Windows 账号运行，确认该账号可读取本地凭据。前台调试通过后注册，写日志到本地运行目录。
2. 重启前准备一笔差额待确认票，记录问题编号、任务路径和当前回执。先和用户协调重启时间。
3. 重启后核对计划任务已自动启动。由同一任务目录恢复飞书问题、群消息进度和投递回执。在群里回原编号确认，核对工作簿及两端回执各产生一次。已完成票再扫描时核对输出和回执得到复用。
4. 验收后台过程无需交互式 PowerShell 输入。业务答复可由飞书进入，或者由任务已保存的答复恢复。手动执行通过和重启恢复通过分别记录。

## 7. Agent 验收回报

在 `runtime/windows-acceptance` 记录实际日期、Windows 和 Python 版本、Git 提交、使用的测试样例、产物路径及各项结果。至少逐项填写：

| 项目 | 通过标准 |
|---|---|
| 安装 | 依赖、模块和 CLI 可运行 |
| 本地出表 | 两种业务输出可重新打开，关键字段与原件或核准件吻合 |
| 配方 | 同格式第二票零模型调用，产物与核准件一致 |
| 飞书来件 | 附件下载、建单、答疑或确认后出表、同群回传 |
| 监控邮件 | 收到用户原信、保留原始 EML、核验后回复原线程，Outlook 有附件 |
| 重启恢复 | Windows 自动启动，恢复待确认任务，完成后两端各一次投递 |

M5 完成需要目标机的实测证据。报告中把待用户操作、待实现和实际失败写清楚，给出对应日志位置。
