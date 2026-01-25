param(
    [string]$Serial = "",
    [Parameter(Mandatory=$true)][string]$RemoteCapture,
    [string]$Meshes = "",
    [string]$EventIds = "",
    [string]$PassFilter = "BasePass",
    [ValidateSet("final", "pass")][string]$Base = "final",
    [double]$Dim = 0.25,
    [int]$Outline = 0,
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
    status = Join-Path $OutDir ("spotlight-status-" + $Base + ".json")
    args = [ordered]@{
        meshes = @($Meshes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        event_ids = @($EventIds -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ } | ForEach-Object { [int]$_ })
        pass_filter = $PassFilter
        base = $Base
        dim = $Dim
        outline_px = $(if ($Outline -gt 0) { $Outline } else { $null })
        out_dir = $OutDir
        tag = $Tag
    }
}
$raw = Invoke-WatchdoggedReplay -Script (Join-Path $PSScriptRoot "rdc-spotlight.py") -Params $params `
    -AttemptSeconds $AttemptSeconds -MaxAttempts $MaxAttempts -ParamsOnly:$ParamsOnly
if ((Get-RdmcpStatus $raw) -ne "success") { Write-RdmcpError $raw; exit 2 }

$doc = $raw | ConvertFrom-Json
Write-Host ("png:          " + $doc.result.png)
Write-Host ("png unmasked: " + $doc.result.png_unmasked)
Write-Host ("json:         " + $doc.result.json)
Write-Host ("seconds: " + $doc.result.seconds + " (open " + $doc.open_seconds + ")")
Write-Host ("visible px: " + $doc.result.visible_px + " (" + $doc.result.screen_pct + "% of the scene target)")
foreach ($m in $doc.result.per_group) {
    $what = if ($m.match) { $m.match } else { [string]$m.mesh + " / " + [string]$m.pass_name }
    Write-Host ("  " + $m.requested + " [" + $what + "]: " + $m.draws + " draws, depth-pass " + $m.depth_pass_px + " px, visible " + $m.visible_px + " px")
}
if ($doc.result.unmatched.Count -gt 0) { Write-Host ("unmatched: " + ($doc.result.unmatched -join ", ")) }
if ($doc.result.skipped.Count -gt 0) { Write-Host ("skipped draws: " + $doc.result.skipped.Count + " (see json)") }
exit 0
