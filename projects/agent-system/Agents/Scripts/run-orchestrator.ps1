# Runs the workspace orchestrator unattended. Started daily at 9am by
# Windows Task Scheduler (task "Workspace Orchestrator").
# Each run overwrites 00 Inbox\Current briefing.md; git history keeps earlier ones.
# Output of the last run goes to Agents\Scripts\last-run.log (not tracked by git).

$ErrorActionPreference = 'Stop'
$workspace = Join-Path $env:USERPROFILE 'Documents\Workspace'
$log = Join-Path $workspace 'Agents\Scripts\last-run.log'
$preflight = Join-Path $workspace 'Agents\Scripts\orchestrator-preflight.py'
$dashboardBuilder = Join-Path $workspace 'Agents\Scripts\build-life-dashboard.py'
$python = 'python'
Set-Location $workspace

# Only these tools run. Anything else, including edits to protected files
# (which need Peter's approval), is refused instead of prompting.
$allowed = @(
    'Read', 'Glob', 'Grep', 'Edit', 'Write', 'Agent'
)

$basePrompt = 'Run /orchestrate as a scheduled run. Follow the "Scheduled runs" section of Agents/Rules/Orchestrator.md. Do not run git or any shell command: this script commits after you finish.'

# Uncommitted files right now, with a fingerprint of each, so the commit
# after the run includes only what the run changed. Changes Peter or another
# agent left uncommitted stay uncommitted.
function Get-FileSha256($filePath) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.IO.File]::ReadAllBytes($filePath)
        return ([System.BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '')
    } finally {
        $sha.Dispose()
    }
}

function Get-Changed {
    $result = @{}
    $entries = (git status --porcelain -z --untracked-files=all) -split "`0" | Where-Object { $_ }
    foreach ($entry in $entries) {
        if ($entry.Length -lt 4) { continue }   # rename source halves of -z output
        $path = $entry.Substring(3)
        $full = Join-Path $workspace $path
        $hash = if (Test-Path -LiteralPath $full -PathType Leaf) { Get-FileSha256 $full } else { 'missing' }
        $result[$path] = $hash
    }
    $result
}

$today = Get-Date -Format 'yyyy-MM-dd'
$before = Get-Changed
$commitPrefix = 'claude'
$commitSuffix = 'scheduled'
$usedZeroToken = $false
$exit = 0

"=== Run started $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" | Out-File $log -Encoding utf8

# Zero-token pre-flight: scan queue, reminders, and staleness in local Python first.
$preflightExit = -1
$preflightJson = ''
if (Test-Path -LiteralPath $preflight -PathType Leaf) {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $preflightLines = & $python $preflight --check 2>> $log
        $preflightExit = $LASTEXITCODE
        $preflightJson = ($preflightLines -join "`n").Trim()
    } catch {
        "Pre-flight error: $_" | Out-File $log -Append -Encoding utf8
        $preflightExit = 1
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

if ($preflightExit -eq 0) {
    # Empty queue: generate 00 Inbox/Current briefing.md deterministically for zero tokens.
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $python $preflight --write-briefing 2>&1 | Out-File $log -Append -Encoding utf8
        $writeExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if ($writeExit -eq 0) {
        "Zero-token run: no open agent tasks; skipped Claude invocation." | Out-File $log -Append -Encoding utf8
        $commitPrefix = 'script'
        $commitSuffix = 'zero-token'
        $usedZeroToken = $true
        $exit = 0
    } else {
        "Zero-token briefing write failed (exit $writeExit); falling back to Claude." | Out-File $log -Append -Encoding utf8
    }
}

if (-not $usedZeroToken) {
    $prompt = $basePrompt
    if ($preflightExit -eq 10 -and $preflightJson) {
        "Pre-flight found open agent tasks; handing extracted queue to Claude." | Out-File $log -Append -Encoding utf8
        $prompt = "$basePrompt`n`nPre-flight already scanned the vault and found the open queue below (skip vault-wide grepping for #agent and verify these exact items):`n$preflightJson"
    } elseif ($preflightExit -ne 0) {
        "Pre-flight returned exit $preflightExit; running standard Claude orchestrator." | Out-File $log -Append -Encoding utf8
    }

    # Send the prompt through stdin: Windows PowerShell breaks up arguments that
    # contain double quotes, and the queue is JSON. 'Continue' keeps a message on
    # stderr from ending the script before it is logged.
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $OutputEncoding = New-Object System.Text.UTF8Encoding $false
    try {
        $prompt | & 'claude' -p `
            --permission-mode dontAsk `
            --allowedTools $allowed 2>&1 | Out-File $log -Append -Encoding utf8
        $exit = $LASTEXITCODE
    } catch {
        "Claude could not run: $_" | Out-File $log -Append -Encoding utf8
        $exit = 1
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if ($exit -ne 0) { "Claude exited $exit; the briefing may be out of date." | Out-File $log -Append -Encoding utf8 }
}

# Refresh the offline HTML Life Dashboard (zero tokens, gitignored).
if (Test-Path -LiteralPath $dashboardBuilder -PathType Leaf) {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $python $dashboardBuilder 2>&1 | Out-File $log -Append -Encoding utf8
    } catch {
        "Dashboard HTML refresh warning: $_" | Out-File $log -Append -Encoding utf8
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

# Commit only files that are new or different since the run started.
$after = Get-Changed
$runFiles = @($after.Keys | Where-Object { -not $before.ContainsKey($_) -or $before[$_] -ne $after[$_] })
if ($runFiles.Count -gt 0) {
    git add -- $runFiles
    git commit -q -m "${commitPrefix}: orchestrator $today ($commitSuffix)" -m "See 00 Inbox/Current briefing.md (as of this commit) for what was done and what needs Peter. Run output: Agents/Scripts/last-run.log (untracked)."
    "Committed: $($runFiles -join ', ')" | Out-File $log -Append -Encoding utf8
}
$skipped = @($before.Keys | Where-Object { $runFiles -notcontains $_ })
if ($skipped.Count -gt 0) {
    "Left uncommitted (changed before the run): $($skipped -join ', ')" | Out-File $log -Append -Encoding utf8
}
"=== Run ended $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') exit $exit" | Out-File $log -Append -Encoding utf8
exit $exit
