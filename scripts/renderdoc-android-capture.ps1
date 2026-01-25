param(
  [string]$Serial = "",
  [string]$Package = "",
  [string]$LauncherActivity = "com.epicgames.unreal.SplashActivity",
  [string]$RenderDocPackage = "org.renderdoc.renderdoccmd.arm64",
  [string]$QRenderDoc = "C:\Program Files\RenderDoc\qrenderdoc.exe",
  [string]$OutDir = "",
  [int]$GameWarmupSeconds = 10,
  [int]$FocusSleepSeconds = 3,
  [int]$CaptureTimeoutSeconds = 90,
  [switch]$KeepServer
)

$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
if (-not $ScriptDir -and $PSCommandPath) { $ScriptDir = Split-Path -Parent $PSCommandPath }
if (-not $ScriptDir -and $MyInvocation.MyCommand.Path) { $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
$ParamsFile = Join-Path $ScriptDir "capture-params.txt"
if ($PSBoundParameters.Count -eq 0) {
  if (-not (Test-Path -LiteralPath $ParamsFile)) {
    throw "Zero-argument call but capture-params.txt does not exist: $ParamsFile (nothing captured)"
  }
  $kv = @{}
  foreach ($rawLine in Get-Content -LiteralPath $ParamsFile) {
    $line = $rawLine.Trim()
    if ($line.Length -eq 0) { continue }
    if ($line.StartsWith("#")) { continue }
    $eq = $line.IndexOf("=")
    if ($eq -lt 1) { continue }
    $kv[$line.Substring(0, $eq).Trim()] = $line.Substring($eq + 1).Trim()
  }
  if (-not $kv.ContainsKey("Package") -or [string]::IsNullOrWhiteSpace($kv["Package"])) {
    throw "capture-params.txt has no Package: $ParamsFile (nothing captured)"
  }
  if ($kv.ContainsKey("Serial"))                { $Serial = $kv["Serial"] }
  if ($kv.ContainsKey("Package"))               { $Package = $kv["Package"] }
  if ($kv.ContainsKey("LauncherActivity"))      { $LauncherActivity = $kv["LauncherActivity"] }
  if ($kv.ContainsKey("RenderDocPackage"))      { $RenderDocPackage = $kv["RenderDocPackage"] }
  if ($kv.ContainsKey("QRenderDoc"))            { $QRenderDoc = $kv["QRenderDoc"] }
  if ($kv.ContainsKey("OutDir"))                { $OutDir = $kv["OutDir"] }
  if ($kv.ContainsKey("GameWarmupSeconds"))     { $GameWarmupSeconds = [int]$kv["GameWarmupSeconds"] }
  if ($kv.ContainsKey("FocusSleepSeconds"))     { $FocusSleepSeconds = [int]$kv["FocusSleepSeconds"] }
  if ($kv.ContainsKey("CaptureTimeoutSeconds")) { $CaptureTimeoutSeconds = [int]$kv["CaptureTimeoutSeconds"] }
  if ($kv.ContainsKey("KeepServer")) {
    $kvKeep = $kv["KeepServer"].ToLower()
    if ($kvKeep -eq "true" -or $kvKeep -eq "1" -or $kvKeep -eq "yes" -or $kvKeep -eq "on") { $KeepServer = $true }
  }
  Write-Host "[params] from $ParamsFile : Package=$Package OutDir=$OutDir Serial=$Serial KeepServer=$KeepServer"
}
if ([string]::IsNullOrWhiteSpace($Package)) {
  throw "-Package is required (or call with no arguments and set Package in capture-params.txt)"
}
if (-not $OutDir) { $OutDir = Join-Path (Join-Path (Get-Location) "captures") $Package }

. (Join-Path $ScriptDir "renderdoc-android-lib.ps1")

$TriggerScript = Join-Path $ScriptDir "renderdoc-trigger-capture.py"
$RemoteCaptureDir = "/sdcard/Android/media/$Package/files/RenderDoc"

function Run-Adb {
  param([Parameter(ValueFromRemainingArguments = $true)][string[]]$AdbArgs)
  $oldErrorActionPreference = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $output = & adb -s $Serial @AdbArgs 2>&1
    $exitCode = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $oldErrorActionPreference
  }
  if ($exitCode -ne 0) {
    throw "adb failed with exit code $exitCode for args: $($AdbArgs -join ' ')`n$($output -join "`n")"
  }
  return $output
}

function Stop-MobileState {
  Run-Adb shell am force-stop $Package | Out-Null
  Run-Adb shell am force-stop $RenderDocPackage | Out-Null
  & adb -s $Serial forward --remove-all | Out-Null
}

function Start-TargetApp {
  Run-Adb shell am start -n "$Package/$LauncherActivity" | Out-Null
}

function Ensure-ScreenAwake {
  Run-Adb shell input keyevent KEYCODE_WAKEUP | Out-Null
  Run-Adb shell wm dismiss-keyguard | Out-Null
  Run-Adb shell svc power stayon true | Out-Null
  for ($i = 0; $i -lt 8; $i++) {
    $state = (Run-Adb shell "dumpsys display | grep -m1 mScreenState || true") -join ""
    if ($state -match "mScreenState=ON") { return }
    Start-Sleep -Seconds 1
  }
  throw "Screen did not reach mScreenState=ON after wake; a panel-off launch cannot be captured (state: $state)"
}

function Restore-ScreenPolicy {
  & adb -s $Serial shell svc power stayon false 2>$null | Out-Null
}

function Enable-RenderDocLayer {
  Run-Adb shell settings put global enable_gpu_debug_layers 1 | Out-Null
  Run-Adb shell settings put global gpu_debug_app $Package | Out-Null
  Run-Adb shell settings put global gpu_debug_layers VK_LAYER_RENDERDOC_Capture | Out-Null
  Run-Adb shell settings put global gpu_debug_layer_app $RenderDocPackage | Out-Null
}

function Assert-RenderDocLayer {
  $enabled = ((Run-Adb shell settings get global enable_gpu_debug_layers) -join "").Trim()
  $app = ((Run-Adb shell settings get global gpu_debug_app) -join "").Trim()
  $layers = ((Run-Adb shell settings get global gpu_debug_layers) -join "").Trim()
  $layerApp = ((Run-Adb shell settings get global gpu_debug_layer_app) -join "").Trim()

  if ($enabled -ne "1" -or $app -ne $Package -or $layers -ne "VK_LAYER_RENDERDOC_Capture" -or $layerApp -ne $RenderDocPackage) {
    throw "RenderDoc GPU debug layer settings did not stick: enable_gpu_debug_layers=$enabled gpu_debug_app=$app gpu_debug_layers=$layers gpu_debug_layer_app=$layerApp"
  }
}

function Assert-NoRivalVulkanLayer {
  $listing = (Run-Adb shell "if [ -d /data/local/debug/vulkan ]; then ls /data/local/debug/vulkan/; fi") -join "`n"
  $rivals = ($listing -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -like "*.so" })
  if ($rivals) {
    throw ("A rival global Vulkan layer is installed and will block capture: " +
           ($rivals -join ", ") + " in /data/local/debug/vulkan/. " +
           "Move it aside (adb shell mv /data/local/debug/vulkan/<so> /data/local/tmp/<so>.movedaside) " +
           "and re-run; keep the bytes so whoever put it there can restore it.")
  }
}

function Get-LatestRemoteCapture {
  $listing = Run-Adb shell "ls -t $RemoteCaptureDir/*.rdc 2>/dev/null | head -n 1"
  return (($listing -join "`n").Trim())
}

function Get-RemoteFileSize {
  param([string]$Path)
  $listing = Run-Adb shell "ls -l $Path 2>/dev/null"
  $line = (($listing -join "`n").Trim() -split "`n" | Select-Object -First 1)
  if (!$line) {
    return -1
  }
  $parts = $line -split "\s+"
  if ($parts.Count -lt 5) {
    return -1
  }
  return [int64]$parts[4]
}

function Wait-ForRemoteCaptureStable {
  param([string]$Path)
  $lastSize = -1
  $stableCount = 0
  $deadline = (Get-Date).AddSeconds($CaptureTimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    $size = Get-RemoteFileSize -Path $Path
    if ($size -gt 0 -and $size -eq $lastSize) {
      $stableCount += 1
      if ($stableCount -ge 5) {
        return
      }
    }
    else {
      $stableCount = 0
      $lastSize = $size
    }
    Start-Sleep -Seconds 1
  }
  throw "Remote RenderDoc capture did not become size-stable: $Path last_size=$lastSize"
}

function Wait-ForNewRemoteCapture {
  param([string]$Before)
  $deadline = (Get-Date).AddSeconds($CaptureTimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    $latest = Get-LatestRemoteCapture
    if ($latest.Length -gt 0 -and $latest -ne $Before) {
      Wait-ForRemoteCaptureStable -Path $latest
      return $latest
    }
    if (Test-Path -LiteralPath $TriggerLog) {
      $logText = Get-Content -LiteralPath $TriggerLog -Raw -ErrorAction SilentlyContinue
      if ($logText -match "saw_new_capture=True" -and $latest.Length -gt 0) {
        Wait-ForRemoteCaptureStable -Path $latest
        return $latest
      }
    }
    Start-Sleep -Seconds 1
  }
  throw "No new RenderDoc capture appeared on device"
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path
$Serial = Resolve-AndroidSerial -Serial $Serial
Write-Host "serial=$Serial package=$Package out_dir=$OutDir"
$TriggerLog = Join-Path $OutDir "renderdoc-trigger-capture.log"

function Clear-GpuDebugSettings {
  $left = @()
  foreach ($k in @('enable_gpu_debug_layers','gpu_debug_app','gpu_debug_layers','gpu_debug_layer_app')) {
    Run-Adb shell settings delete global $k | Out-Null
    $v = ((Run-Adb shell settings get global $k) -join '').Trim()
    if ($v -ne 'null' -and $v -ne '') { $left += "$k=$v" }
  }
  return $left
}

trap {
  Restore-ScreenPolicy
  try {
    $left = Clear-GpuDebugSettings
    if ($left) { Write-Host ("WARN: gpu_debug settings still set after the failure: " + ($left -join ", ")) }
  } catch {
    Write-Host "WARN: could not clear the gpu_debug settings after the failure: $_"
  }
  break
}

Write-Host "[1/9] cleanup + screen awake (gate)"
Stop-HostRenderDoc
Stop-MobileState
Ensure-ScreenAwake

Write-Host "[2/9] ensure Android RenderDoc server (shared helper)"
Ensure-RenderDocServer -Serial $Serial -QRenderDoc $QRenderDoc
Enable-RenderDocLayer
Assert-RenderDocLayer
Assert-NoRivalVulkanLayer

Write-Host "[3/9] grant storage + start target app"
Run-Adb shell am force-stop $Package | Out-Null
$prevEAP = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& adb -s $Serial shell pm grant $Package android.permission.WRITE_EXTERNAL_STORAGE | Out-Null
& adb -s $Serial shell pm grant $Package android.permission.READ_EXTERNAL_STORAGE | Out-Null
$ErrorActionPreference = $prevEAP
Ensure-AppLayerProvisioned -Package $Package -Serial $Serial -QRenderDoc $QRenderDoc
Start-TargetApp
Start-Sleep -Seconds $GameWarmupSeconds
$gamePid = (Run-Adb shell pidof $Package) -join ""
if ($gamePid.Trim().Length -eq 0) {
  throw "Target app did not start"
}

Write-Host "[4/9] focus workaround: RenderDoc Loader foreground"
Run-Adb shell am start -n "$RenderDocPackage/.Loader" | Out-Null
Start-Sleep -Seconds $FocusSleepSeconds

Write-Host "[5/9] focus workaround: game foreground"
Start-TargetApp
Start-Sleep -Seconds $FocusSleepSeconds

Write-Host "[6/9] trigger capture"
$before = Get-LatestRemoteCapture
Remove-Item -LiteralPath $TriggerLog -Force -ErrorAction SilentlyContinue
Write-RdmcpParams -Path (Join-Path $OutDir "renderdoc-trigger-capture.params.json") `
  -Params ([ordered]@{ serial = $Serial; status = $TriggerLog; args = [ordered]@{} }) | Out-Null
Start-Process -FilePath $QRenderDoc -ArgumentList @("--python", $TriggerScript) -WindowStyle Hidden
$remoteCapture = Wait-ForNewRemoteCapture -Before $before
Stop-HostRenderDoc

Write-Host "[7/9] pull capture"
$localCapture = Join-Path $OutDir (Split-Path -Leaf $remoteCapture)
function Invoke-CapturePull {
  $oldEAP = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $script:pullOutput = & adb -s $Serial pull $remoteCapture $localCapture 2>&1
    return $LASTEXITCODE
  }
  finally { $ErrorActionPreference = $oldEAP }
}
$pullExitCode = Invoke-CapturePull
if ($pullExitCode -ne 0 -and "$pullOutput" -match "not found|offline|no devices") {
  Write-Host "  adb wedged mid-pull; recovering (kill-server + reauth wait, up to ~2 min)"
  & adb kill-server 2>$null | Out-Null
  Start-Sleep -Seconds 5
  $recovered = $false
  for ($i = 0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    $devs = & adb devices 2>$null
    if ("$devs" -match "$Serial\s+device") {
      $ok = & adb -s $Serial shell echo ok 2>$null
      if ("$ok" -match "ok") { $recovered = $true; break }
    }
  }
  if (-not $recovered) { throw "adb did not recover from the mid-pull wedge within ~2 min (physical replug needed)" }
  Write-Host "  adb recovered; retrying pull"
  $pullExitCode = Invoke-CapturePull
}
if ($pullExitCode -ne 0) {
  throw "adb pull failed with exit code $pullExitCode for $remoteCapture -> $localCapture`n$($pullOutput -join "`n")"
}
if (!(Test-Path -LiteralPath $localCapture)) {
  throw "Failed to pull capture to $localCapture"
}

Write-Host "[8/9] cleanup runtime state"
Stop-HostRenderDoc
Restore-ScreenPolicy
Run-Adb shell am force-stop $Package | Out-Null
$notCleared = Clear-GpuDebugSettings
if (-not $KeepServer) {
  Run-Adb shell am force-stop $RenderDocPackage | Out-Null
  & adb -s $Serial forward --remove-all | Out-Null
} else {
  Write-Host "keep_server=on (device server + adb forward left running for export)"
}
if ($notCleared) {
  throw ("Capture pulled to $localCapture, but these gpu_debug settings did NOT clear: " +
         ($notCleared -join ", ") + ". Clear them by hand (adb shell settings delete global <name>) " +
         "before any timing run.")
}

Write-Host "[9/9] done"
Write-Host $localCapture
