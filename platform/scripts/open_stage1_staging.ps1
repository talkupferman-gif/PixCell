<#
Open the Stage-1 detector staging app (separate QA copy, own DB; the live pilot is untouched).
Starts the Slurm job if it is not running, opens an SSH tunnel through the login node,
signs in with a single-use SSH grant and opens your default (external) browser.
Press Enter in this window to close the tunnel. With -NoWait the tunnel stays up and its PID is printed.
#>
param([switch]$NoWait)

$B = "/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform"
$R = "$B/.releases/2026-12-04-stage1-bulk-r2"
$S = "$B/.pilot-staging-stage1"
$port = 18781

# Windows PowerShell 5.1 turns ssh's stderr banner into a terminating error under "Stop",
# so ssh runs with "Continue" and stderr discarded.
function Invoke-Remote([string]$Script) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    # PowerShell appends CRLF when piping, so the remote side strips carriage returns.
    try { return $Script | ssh -o BatchMode=yes cluster "tr -d '\r' | bash -s" 2>$null }
    finally { $ErrorActionPreference = $previous }
}

if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Port $port is already in use on this computer (an earlier tunnel?)."
    Write-Host "Close it with: Get-Process ssh | Stop-Process   (only if no other ssh session of yours is needed)"
    exit 1
}

$remote = @"
J=`$(cat $S/service.job 2>/dev/null || true)
N=""
if [ -n "`$J" ]; then N=`$(squeue -h -j "`$J" -o '%N' 2>/dev/null || true); fi
if [ -z "`$N" ]; then
  PILOT_STATE=$S bash $R/platform/scripts/start_pilot.sh 04:00:00 >&2
  sleep 20
  J=`$(cat $S/service.job)
  N=`$(squeue -h -j "`$J" -o '%N')
fi
echo "NODE=`$N"
"@
$node = (Invoke-Remote $remote | Where-Object { $_ -like "NODE=*" } | Select-Object -Last 1) -replace "^NODE=", ""
$node = "$node".Trim()
if (-not $node) { Write-Host "The staging job has no node yet (still pending). Run this script again in a minute."; exit 1 }
Write-Host "Staging app is on node $node"

$tunnel = Start-Process ssh -ArgumentList "-N", "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes", "-L", "${port}:${node}:${port}", "cluster" -WindowStyle Hidden -PassThru
$healthy = $false
for ($i = 0; $i -lt 20 -and -not $healthy; $i++) {
    try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/api/health" -TimeoutSec 5 | Out-Null; $healthy = $true } catch { Start-Sleep 2 }
}
if (-not $healthy) {
    Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue
    Write-Host "The app did not answer through the tunnel. Run this script again."
    exit 1
}

$issue = "cd $R/platform && ANNOTATOR_CONFIG=$S/config.yaml $R/venv/bin/python scripts/issue_pilot_login.py"
$code = Invoke-Remote $issue | Where-Object { $_ -match '^[A-Za-z0-9_-]{43}$' } | Select-Object -Last 1
if (-not $code) {
    Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue
    Write-Host "Could not issue a sign-in code."
    exit 1
}
Start-Process "http://127.0.0.1:$port/login#ssh=$code"
if ($NoWait) {
    Write-Host "Opened in your browser. Tunnel PID $($tunnel.Id) is still running. Close it with: Stop-Process -Id $($tunnel.Id)"
} else {
    try { Read-Host "Opened in your browser. Press Enter here to close the tunnel" | Out-Null }
    finally { Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue }
}
