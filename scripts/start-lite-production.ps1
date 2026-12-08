#Requires -Version 5.1
<#
.SYNOPSIS
    One-click manual start of the CATER Lite production daemon and dashboard.

.DESCRIPTION
    Called by start-lite-production.bat (double-click entry). Starts the
    existing CATER-Lite-Intake scheduled task on demand (only when it is not
    already Running), then starts the loopback dashboard
    (scripts\lite-dashboard.py on 127.0.0.1) for the exact production task
    root, waits until it answers and opens the default browser. A second run
    reuses both processes.

    Guards, all checked before the browser is opened:
    - the task must be manual on-demand only: any enabled automatic trigger
      (logon/boot/schedule) aborts with the removal command;
    - the task action must run this checkout's venv Python, this checkout's
      scripts\lite-daemon.py and the documented production config/root
      (config\production.local.toml, runtime\production-intake); acceptance
      or test setups are refused, so the dashboard can never show a different
      root than the daemon uses;
    - the port's IPv4 loopback listener must be a lite-dashboard.py process
      with the same --root; wildcard or unrelated listeners are port
      conflicts. This holds both when reusing a running dashboard and after
      launching a new one, before the browser opens.

    A named mutex serializes concurrent double-clicks. The script never
    registers tasks, never changes triggers and never sends anything; stop
    with Stop-ScheduledTask -TaskName CATER-Lite-Intake and by closing the
    dashboard window.

.PARAMETER TaskName
    Scheduled task to start on demand (default CATER-Lite-Intake).

.PARAMETER Port
    Loopback port for the dashboard (default 8780).

.EXAMPLE
    PowerShell -NoProfile -ExecutionPolicy Bypass -File scripts\start-lite-production.ps1
#>
param(
    [string]$TaskName = "CATER-Lite-Intake",
    [int]$Port = 8780
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Daemon = Join-Path $PSScriptRoot "lite-daemon.py"
$Dashboard = Join-Path $PSScriptRoot "lite-dashboard.py"
$ExpectedRoot = Join-Path $RepoRoot "runtime\production-intake"
$ExpectedRootRelative = "runtime\production-intake"
$ExpectedConfig = Join-Path $RepoRoot "config\production.local.toml"
$Url = "http://127.0.0.1:$Port/"

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Normalize-Path([string]$Path) {
    # Case-insensitive, separator-insensitive comparison form for Windows paths.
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

function Get-DashboardResponse {
    try {
        return Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
    } catch {
        return $null
    }
}

function Get-LoopbackListenerPid {
    # PID of the IPv4 127.0.0.1 listener on the dashboard port, else 0.
    $Loopback = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -eq "127.0.0.1" })
    if ($Loopback.Count -eq 0) { return 0 }
    return [int]$Loopback[0].OwningProcess
}

function Test-SameDashboard([int]$OwnerPid) {
    # True only when the listening process is lite-dashboard.py serving the
    # resolved production root on a loopback host.
    if (-not $OwnerPid) { return $false }
    $Proc = Get-CimInstance Win32_Process -Filter "ProcessId = $OwnerPid" -ErrorAction SilentlyContinue
    if (-not $Proc -or -not $Proc.CommandLine) { return $false }
    if ($Proc.CommandLine -notmatch [regex]::Escape("lite-dashboard.py")) { return $false }
    $RootValue = Get-ArgumentValue $Proc.CommandLine "--root"
    if (-not $RootValue) { return $false }
    if ((Normalize-Path $RootValue) -ne (Normalize-Path $ExpectedRoot)) { return $false }
    $HostValue = Get-ArgumentValue $Proc.CommandLine "--host"
    if ($HostValue -and @("127.0.0.1", "localhost", "::1") -notcontains $HostValue) { return $false }
    return $true
}

# Serialize concurrent double-clicks: the second run fails fast instead of
# racing the first one through task start and port probing.
$Mutex = New-Object System.Threading.Mutex($false, "CATER-Lite-Start-Production")
if (-not $Mutex.WaitOne(0)) {
    Fail "another start-lite-production run is in progress; wait for it to finish and try again."
}
try {
    # --- 1. The production scheduled task must already exist ----------------
    $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $Task) {
        Fail "scheduled task '$TaskName' not found. Finish the production setup first (production doc section 4)."
    }

    # --- 2. Manual on-demand only: no enabled automatic trigger -------------
    # (a triggerless task may expose Triggers as $null or contain $null items)
    $Automatic = @($Task.Triggers | Where-Object { $null -ne $_ -and $_.Enabled })
    if ($Automatic.Count -gt 0) {
        Fail "'$TaskName' still has $($Automatic.Count) enabled automatic trigger(s); production must never start at logon. Disable them first (production doc section 4): `$t = Get-ScheduledTask -TaskName '$TaskName'; `$t.Triggers | ForEach-Object { `$_.Enabled = `$false }; Set-ScheduledTask -TaskName '$TaskName' -Trigger `$t.Triggers"
    }

    # --- 3. The task action must be this checkout's documented production ---
    #        setup (venv Python, lite-daemon.py, production config and root).
    $FirstAction = $Task.Actions | Select-Object -First 1
    if (-not $FirstAction) {
        Fail "'$TaskName' has no action. Re-apply the production action per production doc section 4."
    }
    if ((Normalize-Path $FirstAction.Execute) -ne (Normalize-Path $Python)) {
        Fail "'$TaskName' does not run this checkout's venv Python. Re-apply the production action per production doc section 4."
    }
    if (-not $FirstAction.WorkingDirectory -or
        (Normalize-Path $FirstAction.WorkingDirectory) -ne (Normalize-Path $RepoRoot)) {
        Fail "'$TaskName' does not use this checkout as its working directory. Re-apply the production action per production doc section 4."
    }
    $ActionArguments = $FirstAction.Arguments
    if (-not $ActionArguments -or
        $ActionArguments.IndexOf($Daemon, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
        Fail "'$TaskName' does not run this checkout's scripts\lite-daemon.py. Re-apply the production action per production doc section 4."
    }
    $TaskRoot = Get-ArgumentValue $ActionArguments "--root"
    $TaskConfig = Get-ArgumentValue $ActionArguments "--config"
    if (-not $TaskRoot -or (Normalize-Path $TaskRoot) -ne (Normalize-Path $ExpectedRoot)) {
        Fail "'$TaskName' does not use the documented production root '$ExpectedRoot'. Fix the task action per production doc section 4 (acceptance/test roots are refused)."
    }
    if (-not $TaskConfig -or (Normalize-Path $TaskConfig) -ne (Normalize-Path $ExpectedConfig)) {
        Fail "'$TaskName' does not use the production config '$ExpectedConfig'. Fix the task action per production doc section 4 (test/acceptance configs are refused)."
    }
    if (-not (Test-Path $ExpectedRoot)) {
        Fail "production task root not found: $ExpectedRoot (finish the section-4 migration first)."
    }
    if (-not (Test-Path $ExpectedConfig)) {
        Fail "production config not found: $ExpectedConfig (copy config\production.example.toml and fill it in, see production doc section 2)."
    }
    if (-not (Test-Path $Python)) { Fail "venv Python not found: $Python" }
    if (-not (Test-Path $Dashboard)) { Fail "dashboard script not found: $Dashboard" }

    # --- 4. Start the daemon only when it is not already running ------------
    if ($Task.State -eq "Running") {
        Write-Host "Daemon:    '$TaskName' already Running - reusing it."
    } else {
        Write-Host "Daemon:    starting '$TaskName' (root $ExpectedRoot) ..."
        try {
            Start-ScheduledTask -TaskName $TaskName
        } catch {
            Fail "could not start '$TaskName' (state $($Task.State)): $($_.Exception.Message)"
        }
        Write-Host "Daemon:    started. Manual stop: Stop-ScheduledTask -TaskName '$TaskName'"
    }

    # --- 5. Dashboard on 127.0.0.1 only, same root as the daemon ------------
    $Existing = Get-DashboardResponse
    if ($Existing) {
        if ($Existing.Content -notmatch "CATER Lite") {
            Fail "port $Port answers but is not the CATER Lite dashboard. Another program uses it; free the port or rerun with -Port <other>."
        }
        $OwnerPid = Get-LoopbackListenerPid
        if (-not (Test-SameDashboard $OwnerPid)) {
            Fail "a page answers on $Url but no loopback lite-dashboard.py serving the production root '$ExpectedRoot' could be verified (listener PID $OwnerPid). Close the other dashboard/program or rerun with -Port <other>; refusing to open the wrong root."
        }
        Write-Host "Dashboard: already serving the production root on $Url - reusing it (PID $OwnerPid)."
    } else {
        $Listener = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
        if ($Listener.Count -gt 0) {
            $OwnerPid = [int]$Listener[0].OwningProcess
            $OwnerName = (Get-Process -Id $OwnerPid -ErrorAction SilentlyContinue).ProcessName
            Fail "port $Port is already used by another program (PID $OwnerPid $OwnerName). Free the port or rerun with -Port <other>."
        }
        Write-Host "Dashboard: starting on $Url (root $ExpectedRoot) ..."
        $ArgumentLine = '-X utf8 "{0}" --root "{1}" --port {2}' -f $Dashboard, $ExpectedRoot, $Port
        $DashProcess = Start-Process -FilePath $Python -ArgumentList $ArgumentLine `
            -WorkingDirectory $RepoRoot -PassThru
        $Ready = $false
        for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
            # The venv launcher waits for its child interpreter, so HasExited
            # still tracks the dashboard server's lifetime.
            if ($DashProcess.HasExited) {
                Fail "dashboard exited immediately (code $($DashProcess.ExitCode)). Check its console window for the cause."
            }
            $Probe = Get-DashboardResponse
            if ($Probe -and ($Probe.Content -match "CATER Lite")) {
                # The venv python.exe is a launcher: the listening server is
                # usually its child, so the listener PID legitimately differs
                # from $DashProcess.Id. Test-SameDashboard on the listener
                # (script + same root + loopback) is the readiness proof.
                $OwnerPid = Get-LoopbackListenerPid
                if (Test-SameDashboard $OwnerPid) { $Ready = $true; break }
                Fail "port $Port answered from an unexpected process (PID $OwnerPid) while starting the dashboard; refusing to open the browser."
            }
            Start-Sleep -Milliseconds 500
        }
        if (-not $Ready) {
            Fail "dashboard did not answer on $Url within 20 seconds. Check its console window."
        }
        Write-Host "Dashboard: ready (PID $($DashProcess.Id), loopback only). Close its window to stop it."
    }

    # --- 6. Open the default browser only after the dashboard is verified ---
    Write-Host "Browser:   opening $Url ..."
    Start-Process $Url
    Write-Host ""
    Write-Host "Done. Daemon status: powershell -ExecutionPolicy Bypass -File scripts\lite-status.ps1 -IntakeRoot '$ExpectedRootRelative'"
    Write-Host "Manual stop: Stop-ScheduledTask -TaskName '$TaskName'; close the dashboard window."
    exit 0
} finally {
    $Mutex.ReleaseMutex()
    $Mutex.Dispose()
}
