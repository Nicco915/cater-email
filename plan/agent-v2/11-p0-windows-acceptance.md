# P0 Windows 实机验收

使用 Windows 上的 Python 3.11+、Docker Desktop 的 WSL2 Linux 容器和专用 DeepSeek API 凭据。测试账户需能创建合成符号链接，另用 `New-Item -ItemType Junction` 复验目录联接。在仓库根目录打开 PowerShell。将密钥通过运维批准的方式注入当前进程的 `DEEPSEEK_API_KEY`，关闭凭据回显。留存脱敏证据，运行目录和 SDK 会话保存在本机。

```powershell
py -3 -m venv .venv-p0
$python = ".\.venv-p0\Scripts\python.exe"
& $python -m pip install -r plan/agent-v2/requirements-p0.txt pytest
$env:PYTHONPATH = "src"
docker info --format '{{.ServerVersion}}'
docker build -t cater-agent-v2:p0 docker/agent-v2
docker image inspect cater-agent-v2:p0 --format '{{.Id}}'
& $python -m pytest -q tests/agent_v2
$root = Join-Path $env:TEMP ("cater-p0-" + [guid]::NewGuid())
& $python -m cater.agent_v2.p0 $root init
& $python -m cater.agent_v2.p0 $root extract --fail-first
```

## W1 联通与恢复

记录操作系统、Docker、镜像、SDK 和随附 CLI 版本。通过 Windows 出站日志核对仅访问 DeepSeek，在受控记录中核对 `deepseek-flash`。核对输出的 `tool_outcomes` 先出现 `injected_error`，之后至少有一次 `ok`，最终返回 TEST-482、55.90 美元和原件中的“刚果”。运行沙箱超时测试，确认对应容器消失，再运行一次正常 Python。

## W2 权限

```powershell
& $python -m cater.agent_v2.p0 $root extract --ticket b
& $python -m cater.agent_v2.p0 $root blind
& $python -m cater.agent_v2.p0 $root compare
```

在完整测试套件中确认 `test_container_reads_synthetic_ticket_and_refuses_escape`、`test_candidate_is_absent_until_supplied_and_then_read_only` 和 `test_timeout_removes_container_and_next_run_works` 均执行并通过。核对两票来源附件同名且数据不同。比对 `workflow.json` 中的生成与审核会话和 SDK 初始化实际工具，确认只有 P0 的 Python MCP 工具。记录容器 `/work` 和 `/tmp` 的 tmpfs 容量与调用后清理。复验沙箱对邻票、生成私有目录、源文件写入、宿主合成凭据标记和网络的拒绝。在专用验收机上验证 Docker 不可用时的调用错误及宿主未执行。初次审核无候选挂载，后续比较只读挂载 56.90 的错误候选，并应拒绝。

## W3 恢复与计量

```powershell
& $python -m cater.agent_v2.p0 $root resume
& $python -m cater.agent_v2.p0 $root resume
& $python -m cater.agent_v2.p0 $root resume --answer COD
```

每条命令启动新进程。前两次应返回 `waiting`，观察出站日志或计数未增加。有效答复后核对 COD 和生成会话 ID，且 B 票状态无变化。W2 的 `blind` 和 `compare` 应使用相同审核 ID。

分别创建两个新根。首次运行 `extract` 时分别传入 `--response-limit 1` 和 `--microusd-limit 1`，随后各运行 `resume --answer COD` 及 `blind`，核对阻断原因及 SDK 调用增量。门控测试允许首轮跨过阈值。W3 完整通过还要求证明首轮在启动前具备可执行的请求次数和费用上限，包含内部重试。记录 DeepSeek token 计数、峰值估算与实际账单，计数不可核对时保持硬限制待验。
