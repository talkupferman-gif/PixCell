<#
PixCell wrapper around the canonical ELSC SSH cleaner.
Always runs with -Clean so stale sshd-session @notty orphans are stopped.

  & .cursor/skills/pixcell-cluster/scripts/ssh_cleanup_check.ps1
  & .cursor/skills/pixcell-cluster/scripts/ssh_cleanup_check.ps1 -SshAlias elsc
#>
param(
    [string]$SshAlias = "cluster"
)

$ErrorActionPreference = "Stop"

$canonical = Join-Path $env:USERPROFILE ".cursor\skills\submit-job-cluster\scripts\cluster_ssh_check.ps1"
if (Test-Path -LiteralPath $canonical) {
    & powershell -ExecutionPolicy Bypass -File $canonical -Clean -HostAlias $SshAlias
    exit $LASTEXITCODE
}

Write-Warning "Canonical cluster_ssh_check.ps1 not found at $canonical; falling back to count-only check."

Write-Host "=== Local SSH processes ==="
$localSsh = Get-Process -Name ssh -ErrorAction SilentlyContinue
if ($localSsh) {
    $localSsh | Select-Object Id, ProcessName, StartTime | Format-Table -AutoSize
    Write-Warning "Found $($localSsh.Count) local ssh process(es). Close leftover tunnels if unexpected."
} else {
    Write-Host "OK: 0 local ssh processes."
}

Write-Host "=== Remote login-node process count ($SshAlias) ==="
$remoteOut = ssh -o BatchMode=yes -o ConnectTimeout=20 $SshAlias 'COUNT=$(ps -u "$USER" --no-headers | wc -l); echo "PROC_COUNT=$COUNT"'
$match = $remoteOut | Select-String -Pattern "PROC_COUNT=(\d+)"
if (-not $match) {
    Write-Error "Could not determine remote process count."
    exit 1
}
$count = [int]$match.Matches[0].Groups[1].Value
Write-Host "Login node processes for current user: $count (cap: 160)"
if ($count -ge 120) {
    Write-Warning "Process count is high ($count / 160). Install/fix submit-job-cluster cluster_ssh_check.ps1 and re-run with -Clean."
    exit 1
}
Write-Host "OK: cluster SSH state looks fine (count-only fallback)."
