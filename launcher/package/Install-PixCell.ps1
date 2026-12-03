# Installs PixCell for the current user: copies PixCell.exe, saves the SSH host,
# checks the cluster login and adds Desktop and Start menu shortcuts.
param(
    [string]$SshHost,
    [switch]$NoShortcuts
)
$ErrorActionPreference = "Stop"

$exeSource = Join-Path $PSScriptRoot "PixCell.exe"
if (-not (Test-Path $exeSource)) { throw "PixCell.exe must be in the same folder as this script." }

# 1. Copy the app
$installDir = Join-Path $env:LOCALAPPDATA "Programs\PixCell"
New-Item -ItemType Directory -Force $installDir | Out-Null
$exe = Join-Path $installDir "PixCell.exe"
Copy-Item $exeSource $exe -Force
Write-Host "Installed $exe"

# 2. Save the SSH host (kept if a setting already exists)
$configDir = Join-Path $env:APPDATA "PixCell"
$configPath = Join-Path $configDir "launcher.json"
New-Item -ItemType Directory -Force $configDir | Out-Null
if (Test-Path $configPath) {
    $SshHost = (Get-Content $configPath -Raw | ConvertFrom-Json).ssh_host
    Write-Host "Keeping existing SSH host setting: $SshHost"
} else {
    if (-not $SshHost) {
        $SshHost = Read-Host "SSH host name for the cluster, the name you type in 'ssh <name>' [elsc]"
        if (-not $SshHost) { $SshHost = "elsc" }
    }
    @{ ssh_host = $SshHost } | ConvertTo-Json | Set-Content $configPath -Encoding utf8
    Write-Host "Saved SSH host: $SshHost"
}

# 3. Check the cluster login (warns only, never blocks the install)
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    Write-Warning "The Windows OpenSSH client was not found. Enable it in Settings > Apps > Optional features."
} else {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $result = & ssh -o BatchMode=yes -o ConnectTimeout=20 $SshHost "echo PIXCELL_SSH_OK" 2>&1 | Out-String
    $ErrorActionPreference = $oldPreference
    if ($result -match "PIXCELL_SSH_OK") {
        Write-Host "Cluster login works."
    } else {
        Write-Warning ("Could not log in with 'ssh $SshHost' without a password prompt. " +
            "Connect to the university network or VPN and set up your SSH key, then try again.")
    }
}

# 4. Shortcuts
if (-not $NoShortcuts) {
    $shell = New-Object -ComObject WScript.Shell
    $folders = @([Environment]::GetFolderPath("Desktop"),
                 (Join-Path ([Environment]::GetFolderPath("Programs")) ""))
    foreach ($folder in $folders) {
        $link = $shell.CreateShortcut((Join-Path $folder "PixCell.lnk"))
        $link.TargetPath = $exe
        $link.WorkingDirectory = $installDir
        $link.Description = "Open PixCell on the cluster"
        $link.Save()
    }
    Write-Host "Added PixCell shortcuts to the Desktop and Start menu."
}

Write-Host ""
Write-Host "Done. Double-click PixCell to start."
