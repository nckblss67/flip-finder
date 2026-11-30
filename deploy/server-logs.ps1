# Shows the last 50 lines of Flip Finder's log on the Oracle server.
# Usage:   .\deploy\server-logs.ps1 -Server 123.45.67.89
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$User = "ubuntu",
    [string]$Key = "$env:USERPROFILE\.ssh\flipfinder_oracle"
)
& ssh -i $Key -o ConnectTimeout=20 "$User@$Server" "systemctl is-active flipfinder; tail -n 50 ~/flipfinder/logs/flipfinder.log"
