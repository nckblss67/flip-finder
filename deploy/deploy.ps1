# Copies Flip Finder to the Oracle server and (re)starts it as an always-on service.
# Usage (from the Flip Finder folder):   .\deploy\deploy.ps1 -Server 123.45.67.89
# Safe to run again after any change: it updates the code and restarts the service.
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$User = "ubuntu",
    [string]$Key = "$env:USERPROFILE\.ssh\flipfinder_oracle"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$target = "$User@$Server"
$sshArgs = @("-i", $Key, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=20")

Write-Host "1/4 Packing the code..."
$bundle = Join-Path $env:TEMP "flipfinder-bundle.tgz"
if (Test-Path $bundle) { Remove-Item $bundle }
tar -czf $bundle -C $root --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache --exclude=logs `
    --exclude="*.db" --exclude="*.db-journal" --exclude=.env flipfinder tests deploy config.yaml requirements.txt README.md
if ($LASTEXITCODE -ne 0) { throw "Packing failed" }

Write-Host "2/4 Copying code and settings to $Server..."
& scp @sshArgs $bundle "${target}:/tmp/flipfinder-bundle.tgz"
if ($LASTEXITCODE -ne 0) { throw "Copy failed: check the server address and that the SSH key was added when the server was created." }
& scp @sshArgs (Join-Path $root ".env") "${target}:/tmp/flipfinder.env"
if ($LASTEXITCODE -ne 0) { throw "Copying .env failed" }

Write-Host "3/4 Installing on the server (first time takes a few minutes)..."
$remote = @'
set -e
APP=$HOME/flipfinder
mkdir -p "$APP"
tar -xzf /tmp/flipfinder-bundle.tgz -C "$APP"
mv /tmp/flipfinder.env "$APP/.env"
chmod 600 "$APP/.env"
rm -f /tmp/flipfinder-bundle.tgz
if ! python3 -m venv --help >/dev/null 2>&1 || ! dpkg -s python3-venv >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip >/dev/null
fi
[ -d "$APP/.venv" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
cd "$APP"
"$APP/.venv/bin/python" -m pytest -q tests | tail -1
"$APP/.venv/bin/python" -m flipfinder check
sudo tee /etc/systemd/system/flipfinder.service >/dev/null <<UNIT
[Unit]
Description=Flip Finder (washing machine / dryer deal alerts)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/python -m flipfinder run
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable flipfinder >/dev/null 2>&1
sudo systemctl restart flipfinder
sleep 5
systemctl is-active flipfinder
'@
$remote = $remote -replace "`r", ""
$remote | & ssh @sshArgs $target "bash -s"
if ($LASTEXITCODE -ne 0) { throw "Install on the server failed (see messages above)." }

Write-Host "4/4 Done. Flip Finder is running on $Server and will keep running with your laptop off."
Write-Host "Check it any time from Telegram with /status."
