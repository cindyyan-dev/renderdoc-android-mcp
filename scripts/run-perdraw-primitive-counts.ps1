param(
    [string]$Serial = "",
    [Parameter(Mandatory=$true)][string]$RemoteCapture,
    [Parameter(Mandatory=$true)][string]$OutJson,
    [ValidateSet("primitives", "vertices", "event_id")][string]$SortBy = "primitives",
    [string]$PassFilter = "",
    [int]$Top = 0,
    [switch]$ExactTopology,
    [switch]$Counters,
    [int]$AttemptSeconds = 600,
    [int]$MaxAttempts = 2,
    [switch]$ParamsOnly
)
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "renderdoc-android-lib.ps1")

$OutJson = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutJson)
$params = [ordered]@{
    serial = $Serial
    remote_capture = $RemoteCapture
    status = $OutJson
    args = [ordered]@{
        sort_by = $SortBy
        pass_filter = $PassFilter
        top_per_pass = $Top
        exact_topology = [bool]$ExactTopology
        counters = [bool]$Counters
    }
}
$raw = Invoke-WatchdoggedReplay -Script (Join-Path $PSScriptRoot "rdc-perdraw-primitive-counts.py") -Params $params `
    -AttemptSeconds $AttemptSeconds -MaxAttempts $MaxAttempts -ParamsOnly:$ParamsOnly

foreach ($k in "open_seconds", "walk_seconds", "total_seconds") {
    $m = $raw | Select-String ('"' + $k + '": ([0-9.]+)')
    if ($m) { Write-Host ("  {0} = {1}" -f $k, $m.Matches[0].Groups[1].Value) }
}
if ((Get-RdmcpStatus $raw) -ne "success") { Write-RdmcpError $raw; exit 2 }
$md = [System.IO.Path]::ChangeExtension($OutJson, ".md")
if (Test-Path -LiteralPath $md) { Get-Content -LiteralPath $md -TotalCount 60 -Encoding UTF8 | Out-Host }
exit 0
