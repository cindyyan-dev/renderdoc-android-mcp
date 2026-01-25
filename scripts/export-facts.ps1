param(
  [Parameter(Mandatory = $true)][string]$LocalCapture,
  [Parameter(Mandatory = $true)][string]$Package,
  [Parameter(Mandatory = $true)][string]$Variant,
  [string]$Serial = "",
  [string]$FactsOut = "",
  [string]$QRenderDoc = "C:\Program Files\RenderDoc\qrenderdoc.exe",
  [int]$ExportTimeoutSeconds = 240
)

$ErrorActionPreference = "Stop"
. "$PSScriptRoot\renderdoc-android-lib.ps1"

$Serial = Resolve-AndroidSerial -Serial $Serial
Write-Host "serial=$Serial"

if (-not (Test-Path -LiteralPath $LocalCapture)) { throw "LocalCapture not found: $LocalCapture" }
$LocalCapture = (Resolve-Path -LiteralPath $LocalCapture).Path
$base = Split-Path -Leaf $LocalCapture
$captureDir = Split-Path -Parent $LocalCapture

if ($base -match 'frame\d+') { $frame = $Matches[0] } else { $frame = 'frameNA' }
if (-not $FactsOut) { $FactsOut = Join-Path $captureDir "frame_facts-$frame-$Variant.json" }
$FactsOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FactsOut)
$remote = "/sdcard/Android/media/$Package/files/RenderDoc/$base"

Write-Host "variant=$Variant"
Write-Host "remote_capture=$remote"
Write-Host "facts_out=$FactsOut"

Ensure-RenderDocServer -Serial $Serial -QRenderDoc $QRenderDoc

$remoteLs = Invoke-WithTimeout -Name "remote rdc ls" -TimeoutSeconds 30 -ScriptBlock {
  & adb -s $using:Serial shell "ls $using:remote 2>/dev/null"
}
if (-not $remoteLs.Trim()) { throw "Remote capture not found on device: $remote" }

Stop-HostRenderDoc

$exporter = Join-Path $PSScriptRoot "renderdoc-remote-export-facts.py"
if (-not (Test-Path -LiteralPath $exporter)) { throw "exporter not found: $exporter" }

$paramsPath = Write-RdmcpParams -Path ([System.IO.Path]::ChangeExtension($FactsOut, ".params.json")) -Params ([ordered]@{
  serial = $Serial
  remote_capture = $remote
  status = $FactsOut
  args = [ordered]@{ local_capture = $LocalCapture; package = $Package; variant = $Variant }
})
Remove-Item -LiteralPath $FactsOut -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $FactsOut) {
  throw "Could not clear stale facts file (locked?): $FactsOut -- refusing to risk reporting stale output."
}

Write-Host "exporting..."
Start-Process $QRenderDoc -ArgumentList "--python", $exporter -WindowStyle Hidden

$facts = $null
for ($i = 0; $i -lt $ExportTimeoutSeconds; $i++) {
  Start-Sleep -Seconds 1
  if (Test-Path -LiteralPath $FactsOut) {
    try {
      $candidate = Get-Content -LiteralPath $FactsOut -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
      if ($candidate.PSObject.Properties.Name -contains "export_status") { $facts = $candidate; break }
    } catch {
    }
  }
}

Stop-HostRenderDoc

if ($null -eq $facts) {
  if (Test-Path -LiteralPath ($paramsPath + ".error.json")) {
    throw ("The exporter could not read its params: " + (Get-Content -LiteralPath ($paramsPath + ".error.json") -Raw))
  }
  throw "Exporter did not produce a parseable $FactsOut within ${ExportTimeoutSeconds}s."
}
if ($facts.export_status -ne "success") {
  $err = $facts.export_error
  $tb = $facts.traceback
  throw "export_status=$($facts.export_status). export_error=$err`n$tb"
}

Write-Host "export_status=success"
Write-Host "facts=$FactsOut"
