# P0 验收报告

开发基线 `6b7a031`，包含计划提交 `256ae92`。Codex 负责接口、状态、联调和验收，Claude Code 负责 SDK，Grok 负责沙箱。测试素材由夹具生成。V2 通过独立的 `python -m cater.agent_v2.p0` 运行，未接入邮件、飞书或写表交付。

## 环境与复跑

macOS 14.6.1 arm64、Python 3.13.5、Docker 29.5.3。SDK 依赖见 [P0 锁定文件](requirements-p0.txt)。基础镜像固定为 Python 3.12.12 Alpine 3.23 的多平台 digest，应用镜像为 `cater-agent-v2:p0`，容器内 openpyxl 3.1.5。目标机步骤见 [Windows 实机验收](11-p0-windows-acceptance.md)。

```sh
PYTHONPATH=src python3 -m pytest -q tests/agent_v2
PYTHONPATH=src python3 -m pytest -q tests/core tests/lite tests/golden
```

P0 测试为 35 通过，含三项实际 Docker 集成测试。Core、Lite、Golden 回归为 890 通过、2 失败。使用 `git archive 6b7a031 src templates config` 提取基线并用其源码复跑，得到同样的失败。

- `test_recipe_binds_to_new_destination_answer_not_stale_journal_id` 仍读取旧 TGO。
- `test_model_path_ignores_stale_journal_when_current_destination_is_fra` 未按预期拒绝旧答复。

本阶段只消费 Python 标准输出。每次调用在有容量上限的 `/work` 和 `/tmp` 临时文件系统写入，结束后清除。宿主角色目录与 SDK 会话目录不挂载到容器。

Windows 实机复验于 2026-12-16 在 `b6b5cf8` 上执行，修复提交为 `47d7d7b`。环境为 Windows 11 Pro、Python 3.13.0、Docker Desktop 28.5.1（WSL2 Linux 容器），SDK 0.2.195 / CLI 2.1.348，镜像 digest 与上述一致。本机原 `daemon.json` 配置的失效镜像加速器已替换为可用镜像后完成构建。`tests/agent_v2` 为 32 通过、4 失败：4 项失败均在测试侧创建符号链接时触发 `WinError 1314`（未开启 Windows 开发者模式，属环境权限限制）；3 项真实 Docker 集成测试全部通过，另以 `New-Item -ItemType Junction` 复验目录联接拒绝通过。`tests/lite tests/golden` 回归为 267 通过、3 失败，其中 1 项同为 `WinError 1314`，另 2 项即上述旧 TGO 答复基线失败。

复验中修复一处 Windows 真实缺陷：Python 3.13.0 裸 `os.read` 读取 openpyxl 生成的工作簿时可能仅返回前 121 字节即报 EOF，导致 `_sha256` 漏检文件末尾追加篡改；已改为 `os.fdopen` 缓冲读取并补充回归测试。沙箱超时清理后无残留容器，`/work` 与 `/tmp` 实测均为 64 MiB tmpfs；Docker 守护进程不可达时返回错误且未在宿主执行代码。完整证据保存在本机 `runtime/windows-acceptance/agent-v2-p0/`。

## W3 预算口径

响应计数与 token 用量只覆盖 SDK 提供的观测范围。费用按 DeepSeek Flash 峰值费率估算，输入未命中、输入命中和输出分别按每百万 token 0.30、0.006 和 1.20 美元计算。按票持久化，生成和审核共用。待答重扫不启动 SDK，未结算运行中断后会阻止新一轮。账单对账需使用专用 API 凭据和独立测试窗口。[DeepSeek 计价](https://api-docs.deepseek.com/quick_start/pricing/)，[Anthropic 兼容用量](https://api-docs.deepseek.com/guides/anthropic_api/)

SDK 回合上限不能证明每次运行的 HTTP 请求和重试数。当前按轮次之间观察到的计量做门控，单轮可能跨过限额。A9 的硬限制分项仍阻塞。先在 Windows 上确认固定版本是否提供可证明的请求上限和逐请求用量，估计半个工作日。若 SDK 缺少该能力，最小补救方案是评估仅针对固定 DeepSeek 端点的请求级预留与结算，预计另需 1–2 人日及一次 Windows 复验。

## W1–W3 结果

|场景|macOS 实测|Windows|
|---|---|---|
|W1|真实 DeepSeek，SDK 0.2.195 和 CLI 2.1.348。生成工具先返回注入错误，重试成功，读取 TEST-482 并复算 USD 55.90。Docker 测试强制超时，核对容器已删且下次执行成功。|通过（2026-12-16）。工具结果依次为 `injected_error`、`ok`、`sandbox_error`（模型在单次容器中未重开工作簿，下一轮自行纠正）、`ok`，返回 TEST-482、USD 55.90 和“刚果”。SDK 子进程环境白名单仅注入 `https://api.deepseek.com/anthropic` 与 `deepseek-flash`，实测 `observed_model=deepseek-flash`（未另做出站抓包）。强制超时测试通过，无残留容器。|
|W2|初始化工具只见 `mcp__cater__run_python`。同名 B 票独立取得 TEST-917、巴西、USD 32.00。实际容器检查邻票及生成私有结果读取、改原件、宿主凭据环境和网络访问均受阻。首次盲审复算 USD 55.90，第二阶段恢复审核 ID 后读取只读候选并拒绝 USD 56.90。Docker 缺失通过替身测试验证拒绝。|通过（2026-12-16）。可用工具仅 `mcp__cater__run_python`；B 票独立取得 TEST-917、巴西、USD 32.00；A 票盲审复算 USD 55.90 并定位旧页 `OLD-77`，`compare` 复用同一审核 ID 拒绝只读挂载的 USD 56.90。Docker Desktop 文件共享、Junction 拒绝、宿主凭据隔离及守护不可达拒绝均实测通过。|
|W3|两个独立进程重扫均返回 `waiting`。确认 COD 后生成 ID 保持一致，B 票状态文件逐字节一致。审核 ID 独立并可恢复。两张额外合成票分别触发 `response_budget` 与 `cost_budget`，重启和切换角色均被拦截。|会话恢复与门控通过（2026-12-16）。两次独立进程重扫均返回 `waiting`（约 0.2 秒，无 SDK 调用）；确认 COD 后生成 ID `932208b5-…` 不变，B 票哈希不变。两个独立根首轮分别观测 4 次（USD 0.001079）和 3 次（USD 0.000808）响应后，`resume --answer COD` 与 `blind` 分别被 `response_budget`、`cost_budget` 拦截。硬预算上限仍阻塞。|

五段成功联调的计量如下。计价为峰值估算，时间为 SDK 本轮墙钟耗时，不含 Docker 镜像构建、进程重扫和调试探针。

|调用|观察到的响应|未命中输入|命中输入|输出|秒|
|---|---:|---:|---:|---:|---:|
|A 票生成|5|1,633|4,352|669|8.928|
|B 票生成|6|1,817|6,016|923|10.546|
|A 票生成恢复|1|193|1,664|70|2.117|
|A 票盲审|4|2,446|3,968|1,167|10.934|
|A 票审核恢复|2|275|6,784|225|3.606|
|合计|18|6,364|22,784|3,054|36.131|

五段合计约 USD 0.005711，缓存创建为 0。两个门控试验首轮分别观测到 4 和 5 条响应，估算 USD 0.001130 和 USD 0.001677，后续受阻的轮次没有继续计量。尚无独立账单对账，也未将这 18 条响应视作 HTTP 请求总数。

Windows 五段成功调用的计量如下（同一计费口径，时间为 SDK 返回的 `duration_ms`，不含 Docker 构建、进程重扫和等待重扫）。

|调用|观察到的响应|未命中输入|命中输入|输出|秒|
|---|---:|---:|---:|---:|---:|
|A 票生成|5|1,549|3,712|634|5.247|
|B 票生成|2|984|896|234|2.104|
|A 票盲审|3|1,134|2,048|1,181|5.883|
|A 票审核恢复|2|439|4,224|354|2.552|
|A 票生成恢复|1|257|1,408|29|0.430|
|合计|13|4,363|12,288|2,432|16.216|

Windows 五段合计约 USD 0.004303，缓存创建为 0。两次确认等待的 `resume` 重扫均未启动 SDK。

联调先遇到 Docker 未接通 stdin，Python 无输出，SDK 用尽回合后停票。接通 stdin 后复测成功。生成会话两次续跑仍返回原文“刚果”，补上宿主确认优先权后按原 ID 输出 COD。失败探针不计入上表。Windows 环境验证已完成，功能场景 W1–W3 通过；SDK 0.2.195 仍未提供可证明的单轮 HTTP 请求数与费用硬上限，A9 硬限制及 P0 整体验收保持阻塞，补救工期如上。

## A9 验收口径调整

P0 采用异常封顶。单票默认最多启动 SDK 8 次，启动前扣减，生成、审核、恢复与重启共用额度。待答重扫不扣减。单轮沿用 SDK 轮次及超时控制，停票原因记录在票级状态。

响应次数与估算费用继续记录，并用于下一轮的启动检查。逐 HTTP 请求数和单轮费用硬上限列为后续加固。

上述异常封顶已于 2026-12-16 在 Windows 11 Pro（Python 3.13.0、Docker Desktop 28.5.1，分支 `Nicco915/cater-v2-p3`，提交 `838c9e4`/`bf2f1a7`）复验通过：`extract --launch-limit 1` 后 `sdk_launches=1`，两次独立进程 `resume` 均返回 `waiting` 且不扣减，随后 `resume --answer COD` 与 `blind` 均被 `launch_cap` 阻断且启动数保持 1；默认 8 次下正常四步（生成、B 票、盲审、比对、COD 恢复）在 A 票共用 4 次启动，审核会话复用并拒绝 USD 56.90；`response_budget` 与 `cost_budget` 轮间门控复测通过。单轮内部 HTTP 重试计数与实际费用硬上限仍缺证。
