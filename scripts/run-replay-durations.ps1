param(
    [string]$Serial = "",
    [Parameter(Mandatory=$true)][string]$RemoteCapture,
    [Parameter(Mandatory=$true)][string]$OutJson,
    [string]$Variant = "",
    [int]$AttemptSeconds = 240,
    [int]$MaxAttempts = 3,
    [switch]$ParamsOnly
)
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "renderdoc-android-lib.ps1")

$params = [ordered]@{
    serial = $Serial
    remote_capture = $RemoteCapture
    status = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutJson)
    args = [ordered]@{ variant = $Variant }
}
$raw = Invoke-WatchdoggedReplay -Script (Join-Path $PSScriptRoot "rdc-remote-event-durations.py") -Params $params `
    -AttemptSeconds $AttemptSeconds -MaxAttempts $MaxAttempts -FreshServer -ParamsOnly:$ParamsOnly
if ((Get-RdmcpStatus $raw) -ne "success") { Write-RdmcpError $raw; exit 2 }
exit 0
