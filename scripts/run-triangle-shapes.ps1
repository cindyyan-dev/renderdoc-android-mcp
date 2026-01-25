param(
    [string]$Serial = "",
    [Parameter(Mandatory=$true)][string]$RemoteCapture,
    [string]$Meshes = "",
    [string]$EventIds = "",
    [string]$PassFilter = "BasePass",
    [double]$MicroAreaPx = 4,
    [double]$ThinWidthPx = 2,
    [double]$ThinAspect = 10,
    [switch]$Wire,
    [ValidateSet("auto", "+x", "-x", "+y", "-y", "+z", "-z")][string]$View = "auto",
    [int]$SizePx = 1200,
    [string]$LineColor = "#000000",
    [string]$ClassColors = "",
    [string]$OutDir = "",
    [string]$LocalCapture = "",
    [string]$Tag = "",
    [int]$AttemptSeconds = 900,
    [int]$MaxAttempts = 2,
    [switch]$ParamsOnly
)
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "renderdoc-android-lib.ps1")

if ([bool]$Meshes -eq [bool]$EventIds) {
    Write-Host "pass exactly one of -Meshes or -EventIds"
    exit 6
}
if (-not $OutDir) {
    if (-not $LocalCapture) {
        Write-Host "pass -OutDir, or -LocalCapture so the default <capture dir>\overlays can be derived"
        exit 6
    }
    $OutDir = Join-Path (Split-Path -Parent (Resolve-Path $LocalCapture)) "overlays"
}
New-Item -ItemType Directory -Force $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$params = [ordered]@{
    serial = $Serial
    remote_capture = $RemoteCapture
    status = Join-Path $OutDir "triangle-shapes-status.json"
    args = [ordered]@{
        meshes = @($Meshes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        event_ids = @($EventIds -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ } | ForEach-Object { [int]$_ })
        pass_filter = $PassFilter
        micro_area_px = $MicroAreaPx
        thin_width_px = $ThinWidthPx
        thin_aspect = $ThinAspect
        draw_wireframe = [bool]$Wire
        view = $View
        size_px = $SizePx
        line_color = $LineColor
        class_colors = $ClassColors
        out_dir = $OutDir
        tag = $Tag
    }
}
$raw = Invoke-WatchdoggedReplay -Script (Join-Path $PSScriptRoot "rdc-triangle-shapes.py") -Params $params `
    -AttemptSeconds $AttemptSeconds -MaxAttempts $MaxAttempts -ParamsOnly:$ParamsOnly
if ((Get-RdmcpStatus $raw) -ne "success") { Write-RdmcpError $raw; exit 2 }

$doc = $raw | ConvertFrom-Json
Write-Host ("json:    " + $doc.result.json)
Write-Host ("seconds: " + $doc.result.seconds + " (open " + $doc.open_seconds + ")")
foreach ($g in $doc.result.groups) {
    $s = $g.summary
    if (-not $s) { Write-Host ("  " + $g.requested + ": no measured draws"); continue }
    Write-Host ("  " + $g.requested + ": " + $g.draws + " draws, drawn tri x inst " + $s.drawn +
        ", long_thin " + $s.share_of_drawn.long_thin + " (mesh " + $s.share_of_drawn.long_thin_mesh +
        ", view " + $s.share_of_drawn.long_thin_view + "), micro " + $s.share_of_drawn.micro +
        "; area share long_thin " + $s.area_share.long_thin + ", micro " + $s.area_share.micro)
    foreach ($w in $g.wireframes) { Write-Host ("    wire: " + $w.png) }
}
if ($doc.result.unmatched.Count -gt 0) { Write-Host ("unmatched: " + ($doc.result.unmatched -join ", ")) }
if ($doc.result.skipped.Count -gt 0) { Write-Host ("skipped draws: " + $doc.result.skipped.Count + " (see json)") }
exit 0
