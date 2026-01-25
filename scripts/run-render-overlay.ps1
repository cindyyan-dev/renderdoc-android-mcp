param(
    [string]$Serial = "",
    [Parameter(Mandatory=$true)][string]$RemoteCapture,
    [Parameter(Mandatory=$true)][int]$EventId,
    [Parameter(Mandatory=$true)][ValidateSet("highlight", "depth_test", "triangle_size", "quad_overdraw")][string]$Overlay,
    [ValidateSet("draw", "pass")][string]$Scope = "draw",
    [string]$Scale = "fixed",
    [string]$OutDir = "",
    [string]$LocalCapture = "",
    [string]$Tag = "",
    [int]$AttemptSeconds = 600,
    [int]$MaxAttempts = 2,
    [switch]$ParamsOnly
)
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "renderdoc-android-lib.ps1")

if (-not $OutDir) {
    if (-not $LocalCapture) {
        Write-Host "pass -OutDir, or -LocalCapture so the default <capture dir>\overlays can be derived"
        exit 6
    }
    $OutDir = Join-Path (Split-Path -Parent (Resolve-Path $LocalCapture)) "overlays"
}
New-Item -ItemType Directory -Force $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
if ($Scale -like "*.json") { $Scale = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Scale) }

$params = [ordered]@{
    serial = $Serial
    remote_capture = $RemoteCapture
    status = Join-Path $OutDir ("render-overlay-status-" + $Overlay + "-" + $Scope + "-eid" + $EventId + ".json")
    args = [ordered]@{
        event_id = $EventId
        overlay = $Overlay
        scope = $Scope
        scale = $Scale
        out_dir = $OutDir
        tag = $Tag
    }
}
$raw = Invoke-WatchdoggedReplay -Script (Join-Path $PSScriptRoot "rdc-render-overlay.py") -Params $params `
    -AttemptSeconds $AttemptSeconds -MaxAttempts $MaxAttempts -ParamsOnly:$ParamsOnly
if ((Get-RdmcpStatus $raw) -ne "success") { Write-RdmcpError $raw; exit 2 }

$doc = $raw | ConvertFrom-Json
Write-Host ("png:  " + $doc.result.png)
Write-Host ("json: " + $doc.result.json)
Write-Host ("seconds: " + $doc.result.seconds + " (open " + $doc.open_seconds + ")")
if ($doc.result.scale) { Write-Host ("scale: " + ($doc.result.scale | ConvertTo-Json -Compress)) }
Write-Host ("histogram: " + ($doc.result.histogram | ConvertTo-Json -Compress -Depth 4))
foreach ($n in $doc.result.notes) { Write-Host ("note: " + $n) }
exit 0
