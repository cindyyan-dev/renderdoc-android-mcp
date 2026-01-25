param(
  [string]$Serial = "",
  [string]$QRenderDocPath = "C:\Program Files\RenderDoc\qrenderdoc.exe",
  [switch]$StartServer
)

$ErrorActionPreference = "Stop"

. "$PSScriptRoot\renderdoc-android-lib.ps1"

function Fail($Message) {
  Write-Host "FAIL: $Message"
  exit 1
}

try { $Serial = Resolve-AndroidSerial -Serial $Serial } catch { Fail $_.Exception.Message }
Write-Host "serial=$Serial"

$adbState = (& adb -s $Serial get-state).Trim()
if ($adbState -ne "device") {
  Fail "adb state is '$adbState', expected 'device'."
}
Write-Host "adb_state=device"

$echo = Invoke-WithTimeout -Name "adb shell echo ok" -TimeoutSeconds 30 -ScriptBlock {
  & adb -s $using:Serial shell echo ok
}
if ($echo.Trim() -ne "ok") {
  Fail "adb shell is unhealthy; got '$echo'. Unlock the phone and retry."
}
Write-Host "adb_shell=ok"

if (-not (Test-RenderDocServer -Serial $Serial)) {
  if (-not $StartServer) {
    Fail "RenderDoc server/forward missing. Rerun with -StartServer or start server from qrenderdoc Remote Host."
  }
  try {
    Ensure-RenderDocServer -Serial $Serial -QRenderDoc $QRenderDocPath
  } catch {
    Fail $_.Exception.Message
  }
}

if (-not (Test-RenderDocServer -Serial $Serial)) {
  Fail "RenderDoc device server is not running or forward renderdoc_38920 is missing."
}

$serverPid = (Invoke-WithTimeout -Name "renderdoc pidof" -TimeoutSeconds 30 -ScriptBlock {
  & adb -s $using:Serial shell pidof org.renderdoc.renderdoccmd.arm64
}).Trim()

Write-Host "renderdoc_pid=$serverPid"
Write-Host "forward_renderdoc_38920=ok"
Write-Host "preflight=ok"
