# Reply hook for the coding agents in Herdr: hands the agent's reply to Workspace Voice, which reads it aloud.
#   Claude Code   Stop hook        speak.ps1
#   Codex CLI     Stop hook        speak.ps1 -Agent codex
#   Antigravity   Stop hook        speak.ps1 -Agent antigravity
#   Gemini CLI    AfterAgent hook  speak.ps1 -Agent gemini
# Does nothing unless this Herdr terminal is the one turned on and the app is running.
# Turn an agent on or off with the speaker button on its pane in Herdr.
# Keep this file ASCII: Windows PowerShell 5.1 misreads other characters in it.
param([string]$Agent = '')
$ErrorActionPreference = 'Stop'
$kind = $Agent
$pending = $null
$unread = $true
$utf8 = New-Object Text.UTF8Encoding $false

# Share the file fully, so its writer can add to, replace or delete it meanwhile
function Open-Shared($path) {
    $share = [IO.FileShare]'ReadWrite, Delete'
    $file = New-Object IO.FileStream $path, ([IO.FileMode]::Open), ([IO.FileAccess]::Read), $share
    New-Object IO.StreamReader $file, $utf8
}

function Read-Lines($path) {
    $lines = New-Object Collections.Generic.List[string]
    $reader = Open-Shared $path
    try { while ($null -ne ($line = $reader.ReadLine())) { $lines.Add($line) } } finally { $reader.Dispose() }
    , $lines
}

function ConvertFrom-Line($line) {
    try { $line | ConvertFrom-Json } catch { }  # A damaged line counts as nothing
}

function Test-Reply($entry) {
    $entry.type -ceq 'PLANNER_RESPONSE' -and $entry.source -ceq 'MODEL' -and $entry.status -ceq 'DONE' -and
        -not [string]::IsNullOrWhiteSpace([string]$entry.content)
}

# The last text Antigravity wrote since the latest user message, or nothing
function Get-TranscriptReply($path) {
    $lines = Read-Lines $path
    $reply = $null
    for ($index = $lines.Count - 1; $index -ge 0; $index--) {
        $entry = ConvertFrom-Line $lines[$index]
        if ($entry.type -ceq 'USER_INPUT') { break }
        # PowerShell can't read some valid lines, but a user message still ends the turn
        if ($null -eq $entry -and $lines[$index] -cmatch '"type"\s*:\s*"USER_INPUT"') { break }
        if (-not $reply -and (Test-Reply $entry)) { $reply = $entry; $at = $index }
    }
    if ($index -lt 0 -or -not $reply) { return }  # No user message, or no text after it
    if (@($reply.truncated_fields) -ccontains 'content') {
        try {
            $full = Read-Lines (Join-Path (Split-Path -LiteralPath $path) 'transcript_full.jsonl')
            if ($null -ne $reply.step_index) {
                for ($index = $full.Count - 1; $index -ge 0; $index--) {
                    $entry = ConvertFrom-Line $full[$index]
                    if ($entry.step_index -eq $reply.step_index -and (Test-Reply $entry)) { return [string]$entry.content }
                }
            }
            # Without step numbers to compare, the same line holds the same step
            if ($at -lt $full.Count) {
                $entry = ConvertFrom-Line $full[$at]
                if (($null -eq $reply.step_index -or $null -eq $entry.step_index) -and (Test-Reply $entry)) {
                    return [string]$entry.content
                }
            }
        } catch { }  # The shortened text is better than none
    }
    [string]$reply.content
}

try {
    # Each check returns from this block, so the answer at the end is always given
    . {
        $terminal = $env:HC_TERMINAL_ID
        if (-not $terminal) { return }
        # A "claude -p" run by the agent inherits its terminal, but nobody attends that session
        if ($env:CLAUDE_CODE_SESSION_ATTENDED -eq '0') { return }
        $folder = Join-Path $env:LOCALAPPDATA 'WorkspaceVoice\agent-voice'
        $agentFile = Join-Path $folder 'agent.json'
        if (-not [IO.File]::Exists($agentFile)) { return }

        $reader = Open-Shared $agentFile
        try { $chosen = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        if ($chosen.terminal -cne $terminal) { return }

        $name = $env:WORKSPACE_VOICE_MUTEX
        if (-not $name) { $name = 'Local\WorkspaceVoice' }
        $mutex = $null
        if (-not [Threading.Mutex]::TryOpenExisting($name, [ref]$mutex)) { return }
        $mutex.Dispose()

        # [Console]::In would garble accents, so decode the raw input as UTF-8
        $reader = New-Object IO.StreamReader ([Console]::OpenStandardInput()), $utf8
        $unread = $false
        $data = $reader.ReadToEnd() | ConvertFrom-Json
        if (-not $kind) {
            if ($data.hookEventName -or $data.transcriptPath) { $kind = 'antigravity' }
            elseif ($data.hook_event_name -eq 'AfterAgent' -or $data.prompt_response) { $kind = 'gemini' }
        }
        # Another agent run by Claude Code inherits its terminal, but its reply isn't the pane's own
        if ($env:CLAUDECODE -and $kind -in 'antigravity', 'codex', 'gemini') { return }
        if ($kind -eq 'antigravity') {
            if ($data.terminationReason -in 'USER_CANCELED', 'ERROR' -or -not $data.transcriptPath) { return }
            $text = [string](Get-TranscriptReply $data.transcriptPath)
        } elseif ($kind -eq 'gemini') {
            $text = [string]$data.prompt_response
        } else {
            $text = [string]$data.last_assistant_message
        }
        if ([string]::IsNullOrWhiteSpace($text)) { return }

        # The app looks only for .json files, so it never sees a half-written one
        $path = Join-Path $folder ('reply-' + [guid]::NewGuid().ToString('N'))
        $pending = "$path.tmp"
        $json = @{ terminal = $terminal; text = $text } | ConvertTo-Json -Compress
        [IO.File]::WriteAllText($pending, $json, $utf8)
        [IO.File]::Move($pending, "$path.json")
    } | Out-Null
} catch {
    try { if ($pending) { [IO.File]::Delete($pending) } } catch { }
}

# Antigravity and Gemini read an answer from the hook's output, even when nothing is read aloud
try {
    if ($kind -eq 'antigravity') { [Console]::Out.Write('{"decision":"allow"}') }
    elseif ($kind -eq 'gemini') { [Console]::Out.Write('{}') }
} catch { }

# Leaving a long input unread would break the agent's write. Don't wait forever if the agent keeps it open.
try {
    if ($unread) { [void][Console]::OpenStandardInput().CopyToAsync([IO.Stream]::Null).Wait(3000) }
} catch { }
exit 0
