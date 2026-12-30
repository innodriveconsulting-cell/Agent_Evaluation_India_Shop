<#
.SYNOPSIS
  Chat with the shopping agent (agent-lc) from PowerShell, with one model or several at once.

.DESCRIPTION
  Each line you type is one turn. It goes to every selected model, each in its own session,
  and the models run in parallel; each reply is printed under its model's name. A follow-up
  goes to each model's own session, so every model sees its own earlier turns.

  The caller key is read from an environment variable (default AGENT_CALLER_KEY), never from
  a file. Works in Windows PowerShell 5.1 and PowerShell 7.

  Commands while chatting:
    /models          the selected models and their session ids
    /use a,b         select other models (new sessions for models not used before)
    /new             start new sessions for the selected models
    /quit            print the summary table and stop

.EXAMPLE
  $env:AGENT_CALLER_KEY = "<the key printed by caller create>"
  .\agent-lc\scripts\chat.ps1 -Models luna
  .\agent-lc\scripts\chat.ps1 -Models glm-5-3,luna
  .\agent-lc\scripts\chat.ps1 -Set all
  .\agent-lc\scripts\chat.ps1 -Set open -Message "a white shirt under Rs 700"
#>
[CmdletBinding()]
param(
    [string[]] $Models,
    [string] $Set,
    [string] $SetsFile = (Join-Path $PSScriptRoot "..\..\registry\model_sets.yaml"),
    [string] $Url = "http://127.0.0.1:8771",
    [string] $UserId = "me",
    [string] $KeyVar = "AGENT_CALLER_KEY",
    [int] $MaxModelCalls = 0,
    [int] $TimeoutS = 600,
    [string] $Message
)

$ErrorActionPreference = "Stop"

function Read-ModelSets([string] $path) {
    # One set per line: name: [a, b, c] (the flow form used in model_sets.yaml).
    $sets = @{}
    foreach ($line in Get-Content -LiteralPath $path) {
        if ($line -match '^\s*([A-Za-z0-9_-]+)\s*:\s*\[(.*)\]\s*(#.*)?$') {
            $sets[$Matches[1]] = @($Matches[2] -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        }
    }
    return $sets
}

function Invoke-Agent([string] $method, [string] $path, $body = $null) {
    $headers = @{ Authorization = "Bearer $script:Key" }
    $params = @{ Method = $method; Uri = "$Url$path"; Headers = $headers }
    if ($null -ne $body) {
        $json = $body | ConvertTo-Json -Depth 10 -Compress
        $params.Body = [System.Text.Encoding]::UTF8.GetBytes($json)
        $params.ContentType = "application/json; charset=utf-8"
    }
    try {
        return @{ ok = $true; data = (Invoke-RestMethod @params) }
    } catch {
        $detail = $_.ErrorDetails.Message
        if (-not $detail) { $detail = $_.Exception.Message }
        return @{ ok = $false; error = $detail }
    }
}

function New-RequestId([string] $app) {
    return "chat:${app}:" + [guid]::NewGuid().ToString("N")
}

# Selection: -Models, else -Set from the sets file.
if (-not $Models -and -not $Set) { throw "Give -Models (for example -Models luna,glm-5-3) or -Set (a name in $SetsFile)." }
$sets = Read-ModelSets $SetsFile
if ($Set) {
    if (-not $sets.ContainsKey($Set)) { throw "No set '$Set' in $SetsFile (sets: $($sets.Keys -join ', '))." }
    $Models = $sets[$Set]
}
$Models = @($Models | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

$script:Key = [Environment]::GetEnvironmentVariable($KeyVar)
if (-not $script:Key) { throw "Set the caller key first: `$env:$KeyVar = '<key>'" }

# Health: backend, versions, which apps are loaded.
$health = Invoke-RestMethod -Method Get -Uri "$Url/health"
$loadedApps = @($health.profiles | ForEach-Object { $_.app } | Sort-Object -Unique)
Write-Host ("backend {0} {1}, contract {2}, status {3}" -f $health.backend, $health.backend_version, $health.contract_version, $health.status)
$unknown = @($Models | Where-Object { $loadedApps -notcontains $_ })
if ($unknown) { throw "Not loaded on this backend: $($unknown -join ', '). Loaded: $($loadedApps -join ', ')." }

# Per model: session id, turns, cost, last status.
$state = [ordered]@{}
function Select-Models([string[]] $names) {
    foreach ($m in $names) {
        if (-not $state.Contains($m)) { $state[$m] = @{ session = $null; turns = 0; cost = 0.0; status = ""; all = @() } }
    }
    $script:Selected = $names
}
Select-Models $Models

function Send-Turn([string] $text) {
    $jobs = @{}
    foreach ($m in $script:Selected) {
        $body = [ordered]@{ app = $m; user_id = $UserId; message = $text; mode = "async"; request_id = (New-RequestId $m) }
        if ($state[$m].session) { $body.session_id = $state[$m].session }
        if ($MaxModelCalls -gt 0) { $body.run_options = @{ max_model_calls = $MaxModelCalls } }
        $r = Invoke-Agent "Post" "/run" $body
        if (-not $r.ok) { Write-Host "[$m] refused: $($r.error)" -ForegroundColor Red; continue }
        if ($state[$m].all -notcontains $r.data.session_id) { $state[$m].all += $r.data.session_id }
        $state[$m].session = $r.data.session_id
        $jobs[$m] = $r.data.job.job_id
    }
    $started = Get-Date
    $pending = @($jobs.Keys)
    while ($pending.Count -gt 0) {
        if (((Get-Date) - $started).TotalSeconds -gt $TimeoutS) {
            foreach ($m in $pending) { Write-Host "[$m] still running after $TimeoutS s (job $($jobs[$m]))" -ForegroundColor Yellow }
            break
        }
        Start-Sleep -Milliseconds 700
        foreach ($m in @($pending)) {
            $j = Invoke-Agent "Get" "/jobs/$($jobs[$m])"
            if (-not $j.ok) { continue }
            if ($j.data.state -ne "done" -and $j.data.state -ne "failed") { continue }
            $pending = @($pending | Where-Object { $_ -ne $m })
            Show-Turn $m $j.data
        }
    }
}

function Show-Turn([string] $m, $job) {
    $sid = $state[$m].session
    $e = Invoke-Agent "Get" "/sessions/$sid/events?invocation_id=$($job.invocation_id)&limit=5000"
    if (-not $e.ok) { Write-Host "[$m] could not read the events: $($e.error)" -ForegroundColor Red; return }
    $events = @($e.data.events)
    $end = $events | Where-Object { $_.type -eq "invocation_end" } | Select-Object -Last 1
    $reply = $events | Where-Object { $_.type -eq "agent_message" } | Select-Object -Last 1
    $tools = @($events | Where-Object { $_.type -eq "tool_call" }).Count
    $cost = 0.0
    if ($end -and $null -ne $end.payload.cost_usd) { $cost = [double] $end.payload.cost_usd }
    $state[$m].turns += 1
    $state[$m].cost += $cost
    $state[$m].status = if ($end) { $end.payload.status } else { $job.state }
    Write-Host ""
    Write-Host ("=== {0} (turn {1}: {2}, {3} steps, {4} tool calls, `${5:N4})" -f $m, $job.turn_no, $state[$m].status, $end.payload.steps, $tools, $cost) -ForegroundColor Cyan
    if ($reply) { Write-Host $reply.payload.text } else { Write-Host "(no reply; reason: $($end.payload.reason))" -ForegroundColor Yellow }
}

function Show-Summary {
    Write-Host ""
    $rows = foreach ($m in @($state.Keys | Where-Object { $state[$_].all.Count -gt 0 })) {
        [pscustomobject]@{ model = $m; session_ids = ($state[$m].all -join " "); turns = $state[$m].turns; last_status = $state[$m].status; cost_usd = "{0:N4}" -f $state[$m].cost }
    }
    $rows | Format-Table -AutoSize | Out-String -Width 250 | Write-Host
    Write-Host "Check what Neon holds for these sessions:"
    $ids = @($state.Values | ForEach-Object { $_.all }) -join " "
    Write-Host "  docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli check-session $ids"
}

if ($Message) { Send-Turn $Message; Show-Summary; return }

Write-Host "Models: $($script:Selected -join ', '). Type a message; /models, /use a,b, /new, /quit."
while ($true) {
    $line = Read-Host "you"
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    if ($line -eq "/quit") { break }
    if ($line -eq "/models") {
        foreach ($m in $script:Selected) { Write-Host "  $m  session $($state[$m].session)  turns $($state[$m].turns)" }
        continue
    }
    if ($line -eq "/new") {
        foreach ($m in $script:Selected) { $state[$m].session = $null; $state[$m].turns = 0 }
        Write-Host "New sessions on the next message."
        continue
    }
    if ($line -like "/use *") {
        $names = @($line.Substring(5) -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($sets.ContainsKey($line.Substring(5).Trim())) { $names = $sets[$line.Substring(5).Trim()] }
        $bad = @($names | Where-Object { $loadedApps -notcontains $_ })
        if ($bad) { Write-Host "Not loaded: $($bad -join ', ')" -ForegroundColor Red; continue }
        Select-Models $names
        Write-Host "Models: $($script:Selected -join ', ')"
        continue
    }
    Send-Turn $line
}
Show-Summary
