#Requires -Version 5.1
<#
.SYNOPSIS
    One-click manual start of the CATER V2 trial daemon and dashboard.

.DESCRIPTION
    Starts scripts\v2-daemon.py against runtime\v2-trial and
    config\v2-trial.local.toml, then opens the reused loopback dashboard on
    127.0.0.1 port 8781. A named mutex serializes double-clicks. A live V2
    heartbeat pid is a second consumer and aborts the start.

    Before launch the script checks the P0 locked SDK, CLI, model, endpoint
    and docker image name. It never registers or starts a scheduled task, and
    it never reads Lite's task, root, port 8780, or production config.

.PARAMETER Port
    Loopback port for the V2 dashboard (default 8781). 8780 is rejected.

.EXAMPLE
    PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts\start-v2-trial.ps1
#>
param(
    [int]$Port = 8781
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $RepoRoot "src"
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Daemon = Join-Path $PSScriptRoot "v2-daemon.py"
$Dashboard = Join-Path $PSScriptRoot "v2-dashboard.py"
$ExpectedRoot = Join-Path $RepoRoot "runtime\v2-trial"
$ExpectedConfig = Join-Path $RepoRoot "config\v2-trial.local.toml"
$Url = "http://127.0.0.1:$Port/"
$Image = "cater-agent-v2:p0"

$Locked = @{
    p0_sdk_version  = "0.2.195"
    p0_cli_version  = "2.1.348"
    p0_model        = "deepseek-flash"
    p0_endpoint     = "https://api.deepseek.com/anthropic"
    p0_docker_image = "cater-agent-v2:p0"
}

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Normalize-Path([string]$Path) {
    if (-not $Path) { return "" }
    $Full = $Path
    try { $Full = [IO.Path]::GetFullPath($Path) } catch { }
    return $Full.TrimEnd('\', '/').Replace('/', '\').ToLowerInvariant()
}

function Get-ArgumentValue([string]$Line, [string]$Name) {
    if (-not $Line) { return $null }
    $M = [regex]::Match($Line, [regex]::Escape($Name) + '\s+"([^"]+)"')
    if ($M.Success) { return $M.Groups[1].Value }
    $M = [regex]::Match($Line, [regex]::Escape($Name) + '\s+(\S+)')
    if ($M.Success) { return $M.Groups[1].Value }
    return $null
}

function Get-TomlValue([string]$Text, [string]$Key) {
    $Pattern = '(?m)^\s*' + [regex]::Escape($Key) + '\s*=\s*"([^"]*)"'
    $M = [regex]::Match($Text, $Pattern)
    if ($M.Success) { return $M.Groups[1].Value }
    return $null
}

function Get-DashboardResponse {
    try {
        return Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
    } catch {
        return $null
    }
}

function Get-LoopbackListenerPid {
    $Loopback = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -eq "127.0.0.1" })
    if ($Loopback.Count -eq 0) { return 0 }
    return [int]$Loopback[0].OwningProcess
}

function Test-SameDashboard([int]$OwnerPid) {
    if (-not $OwnerPid) { return $false }
    $Proc = Get-CimInstance Win32_Process -Filter "ProcessId = $OwnerPid" -ErrorAction SilentlyContinue
    if (-not $Proc -or -not $Proc.CommandLine) { return $false }
    if ($Proc.CommandLine -notmatch [regex]::Escape("v2-dashboard.py")) { return $false }
    if ($Proc.CommandLine -match [regex]::Escape("lite-dashboard.py")) { return $false }
    $RootValue = Get-ArgumentValue $Proc.CommandLine "--root"
    if (-not $RootValue) { return $false }
    if ((Normalize-Path $RootValue) -ne (Normalize-Path $ExpectedRoot)) { return $false }
    $HostValue = Get-ArgumentValue $Proc.CommandLine "--host"
    if ($HostValue -and @("127.0.0.1", "localhost", "::1") -notcontains $HostValue) { return $false }
    return $true
}

if ($Port -eq 8780) {
    Fail "port 8780 is reserved for the Lite dashboard. V2 trial uses 8781."
}
if ((Normalize-Path $ExpectedRoot) -eq (Normalize-Path (Join-Path $RepoRoot "runtime\production-intake"))) {
    Fail "V2 trial root resolved to the Lite production root."
}

$Mutex = New-Object System.Threading.Mutex($false, "CATER-V2-Start-Trial")
if (-not $Mutex.WaitOne(0)) {
    Fail "another start-v2-trial run is in progress; wait for it to finish and try again."
}
try {
    if (-not (Test-Path $Python)) { Fail "venv Python not found: $Python" }
    if (-not (Test-Path $Daemon)) { Fail "V2 daemon script not found: $Daemon" }
    if (-not (Test-Path $Dashboard)) { Fail "V2 dashboard script not found: $Dashboard" }
    if (-not (Test-Path $ExpectedConfig)) {
        Fail "V2 trial config not found: $ExpectedConfig (copy config\v2-trial.example.toml and fill it in)."
    }
    if (-not (Test-Path $ExpectedRoot)) {
        New-Item -ItemType Directory -Path $ExpectedRoot | Out-Null
        Write-Host "Root:      created $ExpectedRoot"
    }

    $ConfigText = Get-Content -Raw -Encoding UTF8 $ExpectedConfig
    foreach ($Key in $Locked.Keys) {
        $Actual = Get-TomlValue $ConfigText $Key
        if ($Actual -ne $Locked[$Key]) {
            Fail "P0 lock $Key is '$Actual', expected '$($Locked[$Key])'. Refusing to start."
        }
    }
    if ((Get-TomlValue $ConfigText "p0_docker_image") -ne $Image) {
        Fail "P0 docker image in config is not $Image."
    }
    $Docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $Docker) {
        Fail "docker is not available; cannot verify P0 image $Image."
    }
    & docker image inspect $Image --format "{{.Id}}" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Fail "P0 image $Image is not present. Build it before starting the V2 trial."
    }
    Write-Host "P0:        locked SDK $($Locked.p0_sdk_version), CLI $($Locked.p0_cli_version), image $Image."

    $HeartbeatPath = Join-Path $ExpectedRoot "daemon-heartbeat.json"
    if (Test-Path $HeartbeatPath) {
        try {
            $Beat = Get-Content -Raw -Encoding UTF8 $HeartbeatPath | ConvertFrom-Json
        } catch {
            $Beat = $null
        }
        if ($Beat -and $Beat.state -eq "running" -and $Beat.pid) {
            $Alive = Get-Process -Id ([int]$Beat.pid) -ErrorAction SilentlyContinue
            if ($Alive) {
                Fail "V2 daemon already running as PID $($Beat.pid). Refusing a second consumer."
            }
        }
    }

    Write-Host "Daemon:    starting V2 trial daemon (root $ExpectedRoot) ..."
    $DaemonArgs = '-X utf8 "{0}" --root "{1}" --config "{2}"' -f $Daemon, $ExpectedRoot, $ExpectedConfig
    $DaemonProcess = Start-Process -FilePath $Python -ArgumentList $DaemonArgs `
        -WorkingDirectory $RepoRoot -PassThru
    $DaemonReady = $false
    for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
        if ($DaemonProcess.HasExited) {
            Fail "V2 daemon exited immediately (code $($DaemonProcess.ExitCode)). A second consumer or a P0 mismatch exits non-zero."
        }
        if (Test-Path $HeartbeatPath) {
            try {
                $Beat = Get-Content -Raw -Encoding UTF8 $HeartbeatPath | ConvertFrom-Json
            } catch {
                $Beat = $null
            }
            $BeatPid = 0
            if ($Beat -and $Beat.pid) { $BeatPid = [int]$Beat.pid }
            $OwnsBeat = $false
            $ProbePid = $BeatPid
            for ($Hop = 0; $Hop -lt 5 -and $ProbePid -gt 0; $Hop++) {
                if ($ProbePid -eq $DaemonProcess.Id) { $OwnsBeat = $true; break }
                $Parent = Get-CimInstance Win32_Process -Filter "ProcessId = $ProbePid" -ErrorAction SilentlyContinue
                if (-not $Parent -or $Parent.ParentProcessId -eq $ProbePid) { break }
                $ProbePid = [int]$Parent.ParentProcessId
            }
            if ($OwnsBeat -and $Beat.state -eq "running" -and $Beat.runtime -eq "agent_v2") {
                $DaemonReady = $true
                break
            }
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $DaemonReady) {
        Fail "V2 daemon did not publish an agent_v2 heartbeat within 20 seconds."
    }
    Write-Host ("Heartbeat: state={0} phase={1} queue={2} role={3} last_event={4}" -f `
        $Beat.state, $Beat.phase, $Beat.queue_depth, $Beat.active_role, $Beat.last_event)

    $Existing = Get-DashboardResponse
    if ($Existing) {
        if ($Existing.Content -notmatch "CATER Lite") {
            Fail "port $Port answers but is not the CATER dashboard. Free the port or rerun with -Port <other>."
        }
        $OwnerPid = Get-LoopbackListenerPid
        if (-not (Test-SameDashboard $OwnerPid)) {
            Fail "a page answers on $Url but it is not v2-dashboard.py serving '$ExpectedRoot'."
        }
        Write-Host "Dashboard: already serving the V2 trial root on $Url - reusing it (PID $OwnerPid)."
    } else {
        $Listener = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
        if ($Listener.Count -gt 0) {
            $OwnerPid = [int]$Listener[0].OwningProcess
            $OwnerName = (Get-Process -Id $OwnerPid -ErrorAction SilentlyContinue).ProcessName
            Fail "port $Port is already used by another program (PID $OwnerPid $OwnerName)."
        }
        Write-Host "Dashboard: starting on $Url (root $ExpectedRoot) ..."
        $DashArgs = '-X utf8 "{0}" --root "{1}" --host 127.0.0.1 --port {2}' -f $Dashboard, $ExpectedRoot, $Port
        $DashProcess = Start-Process -FilePath $Python -ArgumentList $DashArgs `
            -WorkingDirectory $RepoRoot -PassThru
        $Ready = $false
        for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
            if ($DashProcess.HasExited) {
                Fail "dashboard exited immediately (code $($DashProcess.ExitCode))."
            }
            $Probe = Get-DashboardResponse
            if ($Probe -and ($Probe.Content -match "CATER Lite")) {
                $OwnerPid = Get-LoopbackListenerPid
                if (Test-SameDashboard $OwnerPid) { $Ready = $true; break }
                Fail "port $Port answered from an unexpected process (PID $OwnerPid)."
            }
            Start-Sleep -Milliseconds 500
        }
        if (-not $Ready) {
            Fail "dashboard did not answer on $Url within 20 seconds."
        }
        Write-Host "Dashboard: ready (PID $($DashProcess.Id), loopback only). Close its window to stop it."
    }

    Write-Host "Browser:   opening $Url ..."
    Start-Process $Url
    Write-Host ""
    Write-Host "Done. V2 trial root: $ExpectedRoot"
    Write-Host "Manual stop: close the V2 daemon and dashboard windows. Lite is not running from this script."
    exit 0
} finally {
    $Mutex.ReleaseMutex()
    $Mutex.Dispose()
}
