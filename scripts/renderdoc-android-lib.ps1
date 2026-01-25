$RenderDocScriptDir = $PSScriptRoot
$RenderDocServerPackage = "org.renderdoc.renderdoccmd.arm64"
$DefaultQRenderDoc = "C:\Program Files\RenderDoc\qrenderdoc.exe"

$env:RENDERDOC_MCP_ROOT = Split-Path -Parent $RenderDocScriptDir

function Resolve-AndroidSerial {
  param([string]$Serial = "")
  if ($Serial -and $Serial.Trim()) { return $Serial.Trim() }
  if ($env:RENDERDOC_ANDROID_SERIAL -and $env:RENDERDOC_ANDROID_SERIAL.Trim()) {
    return $env:RENDERDOC_ANDROID_SERIAL.Trim()
  }
  $devices = @(& adb devices | Select-Object -Skip 1 |
    Where-Object { $_ -match "\sdevice$" } | ForEach-Object { ($_ -split "\s+")[0] })
  if ($devices.Count -eq 1) { return $devices[0] }
  if ($devices.Count -eq 0) { throw "No adb device is online." }
  throw ("Multiple adb devices are online ({0}); pass -Serial or set RENDERDOC_ANDROID_SERIAL." -f ($devices -join ", "))
}

function Write-RdmcpParams {
  param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][System.Collections.IDictionary]$Params
  )
  $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $full) | Out-Null
  Remove-Item -LiteralPath ($full + ".error.json") -Force -ErrorAction SilentlyContinue
  $json = $Params | ConvertTo-Json -Depth 8
  [System.IO.File]::WriteAllText($full, $json, (New-Object System.Text.UTF8Encoding($false)))
  $env:RDMCP_PARAMS = $full
  return $full
}

function Get-RdmcpTempPath {
  param([Parameter(Mandatory = $true)][string]$Name)
  $dir = Join-Path ([System.IO.Path]::GetTempPath()) "renderdoc_android_mcp"
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  return (Join-Path $dir $Name)
}

function Invoke-WithTimeout {
  param(
    [string]$Name,
    [scriptblock]$ScriptBlock,
    [int]$TimeoutSeconds = 30
  )
  $job = Start-Job -ScriptBlock $ScriptBlock
  try {
    if (-not (Wait-Job $job -Timeout $TimeoutSeconds)) {
      Stop-Job $job -ErrorAction SilentlyContinue | Out-Null
      throw "$Name timed out after ${TimeoutSeconds}s"
    }
    $output = Receive-Job $job
    return ($output -join "`n")
  } finally {
    Remove-Job $job -Force -ErrorAction SilentlyContinue | Out-Null
  }
}

function Stop-HostRenderDoc {
  Get-Process qrenderdoc,renderdoccmd -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  for ($i = 0; $i -lt 5; $i++) {
    Start-Sleep -Milliseconds 400
    $left = Get-Process qrenderdoc,renderdoccmd -ErrorAction SilentlyContinue
    if (-not $left) { return }
    $left | Stop-Process -Force -ErrorAction SilentlyContinue
  }
  $left = Get-Process qrenderdoc,renderdoccmd -ErrorAction SilentlyContinue
  if ($left) { throw "Could not clear host qrenderdoc/renderdoccmd (PIDs: $($left.Id -join ','))." }
}

function Test-RenderDocServer {
  param([Parameter(Mandatory = $true)][string]$Serial)
  $serverPid = Invoke-WithTimeout -Name "renderdoc pidof" -TimeoutSeconds 30 -ScriptBlock {
    & adb -s $using:Serial shell pidof org.renderdoc.renderdoccmd.arm64
  }
  $forward = Invoke-WithTimeout -Name "adb forward --list" -TimeoutSeconds 30 -ScriptBlock {
    & adb -s $using:Serial forward --list
  }
  return ([bool]$serverPid.Trim() -and ($forward -match "renderdoc_38920"))
}

function Start-AndroidServerViaAdb {
  param(
    [Parameter(Mandatory = $true)][string]$Serial,
    [int]$TimeoutSeconds = 25
  )
  try {
    & adb -s $Serial shell am start -n "$RenderDocServerPackage/.Loader" -e renderdoccmd remoteserver | Out-Null
    foreach ($port in 38920, 39920) {
      & adb -s $Serial forward "tcp:$port" "localabstract:renderdoc_$port" | Out-Null
    }
    for ($i = 0; $i -lt ($TimeoutSeconds * 2); $i++) {
      Start-Sleep -Milliseconds 500
      if (Test-RenderDocServer -Serial $Serial) { return $true }
    }
  } catch {
    Write-Host "renderdoc_server: adb intent path errored: $($_.Exception.Message)"
  }
  return $false
}

function Ensure-RenderDocServer {
  param(
    [Parameter(Mandatory = $true)][string]$Serial,
    [string]$QRenderDoc = $DefaultQRenderDoc,
    [int]$TimeoutSeconds = 30,
    [string]$ServerScript = (Join-Path $RenderDocScriptDir "renderdoc-start-android-server.py"),
    [string]$ServerLog = (Get-RdmcpTempPath "renderdoc-start-android-server.log")
  )

  if (Test-RenderDocServer -Serial $Serial) {
    Write-Host "renderdoc_server=already_running"
    return
  }

  if (-not (Test-Path -LiteralPath $QRenderDoc)) { throw "qrenderdoc not found: $QRenderDoc" }
  if (-not (Test-Path -LiteralPath $ServerScript)) { throw "server helper not found: $ServerScript" }

  Stop-HostRenderDoc
  & adb -s $Serial forward --remove-all | Out-Null
  & adb -s $Serial shell am force-stop $RenderDocServerPackage | Out-Null

  if (Start-AndroidServerViaAdb -Serial $Serial) {
    Write-Host "renderdoc_server=ready (adb intent)"
    return
  }
  Write-Host "renderdoc_server: adb intent path did not come up; falling back to the qrenderdoc helper"

  Remove-Item -LiteralPath $ServerLog -Force -ErrorAction SilentlyContinue
  $paramsPath = Write-RdmcpParams -Path (Get-RdmcpTempPath "renderdoc-start-android-server.params.json") `
    -Params ([ordered]@{ serial = $Serial; status = $ServerLog; args = [ordered]@{} })
  Start-Process $QRenderDoc -ArgumentList "--python", $ServerScript -WindowStyle Hidden

  $ready = $false
  for ($i = 0; $i -lt ($TimeoutSeconds * 2); $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-RenderDocServer -Serial $Serial) { $ready = $true; break }
  }

  if (-not $ready) {
    if (-not (Test-Path -LiteralPath $ServerLog)) {
      if (Test-Path -LiteralPath ($paramsPath + ".error.json")) {
        throw ("The server helper could not read its params: " + (Get-Content -LiteralPath ($paramsPath + ".error.json") -Raw))
      }
      if (Get-Process qrenderdoc -ErrorAction SilentlyContinue) {
        throw "qrenderdoc started but the Python helper never wrote its log ($ServerLog). qrenderdoc is likely blocked by a startup modal/crash-restore dialog. Launch qrenderdoc visibly once, dismiss any dialogs, close it normally, then retry."
      }
      throw "RenderDoc server did not start and no qrenderdoc/helper log was found ($ServerLog)."
    }
    $tail = (Get-Content -LiteralPath $ServerLog -Tail 12 -ErrorAction SilentlyContinue) -join "`n"
    throw "RenderDoc device server did not become ready within ${TimeoutSeconds}s. Helper log tail:`n$tail"
  }

  Stop-HostRenderDoc
  if (-not (Test-RenderDocServer -Serial $Serial)) {
    throw "RenderDoc device server vanished after host cleanup (unexpected)."
  }
  Write-Host "renderdoc_server=ready"
}

function Ensure-AppLayerProvisioned {
  param(
    [Parameter(Mandatory = $true)][string]$Package,
    [Parameter(Mandatory = $true)][string]$Serial,
    [string]$QRenderDoc = $DefaultQRenderDoc
  )
  $soName = "libVkLayer_GLES_RenderDoc.so"
  $cacheDir = Join-Path $env:LOCALAPPDATA "renderdoc-layer-cache"
  $localSo = Join-Path $cacheDir $soName
  if (!(Test-Path -LiteralPath $localSo)) {
    $rdDir = Split-Path -Parent $QRenderDoc
    $apk = Join-Path $rdDir "plugins\android\org.renderdoc.renderdoccmd.arm64.apk"
    if (!(Test-Path -LiteralPath $apk)) { throw "RenderDoc server APK not found: $apk (cannot provision Vulkan layer)" }
    New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($apk)
    try {
      $entry = $null
      foreach ($e in $zip.Entries) { if ($e.FullName -like "lib/arm64*/$soName") { $entry = $e; break } }
      if ($null -eq $entry) { throw "Vulkan layer $soName not found in $apk" }
      [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $localSo, $true)
    } finally { $zip.Dispose() }
    Write-Host "  extracted RenderDoc layer -> $localSo"
  }
  $prev = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  $pushOut = & adb -s $Serial push $localSo "/data/local/tmp/$soName" 2>&1
  $pushCode = $LASTEXITCODE
  if ($pushCode -eq 0) {
    $cpOut = & adb -s $Serial shell run-as $Package cp "/data/local/tmp/$soName" "./$soName" 2>&1
    $cpCode = $LASTEXITCODE
  }
  $ErrorActionPreference = $prev
  if ($pushCode -ne 0) { throw "adb push of the RenderDoc layer failed: $pushOut" }
  if ($cpCode -ne 0) {
    Write-Host "  WARN: run-as cp failed (target not debuggable?); relying on gpu_debug_layer_app path. $cpOut"
    return
  }
  $ls = ((& adb -s $Serial shell run-as $Package ls $soName) -join "").Trim()
  if ($ls -match [regex]::Escape($soName)) { Write-Host "  layer in $Package data dir (AppsFilter-proof)" }
  else { Write-Host "  WARN: layer not confirmed in $Package data dir" }
}

function Invoke-WatchdoggedReplay {
  param(
    [Parameter(Mandatory = $true)][string]$Script,
    [Parameter(Mandatory = $true)][System.Collections.IDictionary]$Params,
    [int]$AttemptSeconds = 600,
    [int]$MaxAttempts = 2,
    [switch]$FreshServer,
    [switch]$ParamsOnly,
    [string]$QRenderDoc = $DefaultQRenderDoc
  )
  $status = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath([string]$Params["status"])
  $Params["status"] = $status
  $paramsPath = [System.IO.Path]::ChangeExtension($status, ".params.json")
  $scriptName = Split-Path -Leaf $Script
  $preflight = Join-Path $RenderDocScriptDir "renderdoc-android-preflight.ps1"

  if ($ParamsOnly) {
    Write-RdmcpParams -Path $paramsPath -Params $Params | Out-Null
    Write-Host "params: $paramsPath"
    Write-Host (Get-Content -LiteralPath $paramsPath -Raw)
    Write-Host ("run:    `$env:RDMCP_PARAMS = '{0}'; & '{1}' --python '{2}'" -f $paramsPath, $QRenderDoc, $Script)
    exit 0
  }

  try {
    $Params["serial"] = Resolve-AndroidSerial -Serial ([string]$Params["serial"])
  } catch {
    Write-Host $_.Exception.Message
    exit 6
  }
  $serial = $Params["serial"]

  for ($att = 1; $att -le $MaxAttempts; $att++) {
    if ($FreshServer) {
      Write-Host ("attempt {0}/{1}: restart server + launch" -f $att, $MaxAttempts)
      Get-Process qrenderdoc -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
      & adb -s $serial shell "am force-stop $RenderDocServerPackage" | Out-Null
      & adb -s $serial forward --remove-all | Out-Null
    } else {
      Write-Host ("attempt {0}/{1}: check server + launch" -f $att, $MaxAttempts)
      Get-CimInstance Win32_Process -Filter "Name='qrenderdoc.exe'" |
        Where-Object { $_.CommandLine -like "*$scriptName*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
      Start-Sleep -Seconds 1
      $running = Get-Process qrenderdoc -ErrorAction SilentlyContinue | Where-Object { -not $_.HasExited }
      if ($running) {
        Write-Host ("REFUSED: qrenderdoc already running (pid {0}) - another session or the UI owns RenderDoc; close it or wait, then rerun" -f (($running | ForEach-Object Id) -join ","))
        exit 3
      }
    }
    & $preflight -Serial $serial -StartServer | Out-Host
    if ($LASTEXITCODE -ne 0) {
      Write-Host "preflight failed for $serial - fix phone/server state before rerunning"
      exit 4
    }

    Remove-Item -LiteralPath $status -ErrorAction SilentlyContinue
    Write-RdmcpParams -Path $paramsPath -Params $Params | Out-Null
    $proc = Start-Process $QRenderDoc -ArgumentList '--python', $Script -PassThru
    $deadline = (Get-Date).AddSeconds($AttemptSeconds)
    while ((Get-Date) -lt $deadline) {
      if (Test-Path -LiteralPath $status) { break }
      if ($proc.HasExited) {
        Start-Sleep -Seconds 2
        if (Test-Path -LiteralPath $status) { break }
        $err = $paramsPath + ".error.json"
        if (Test-Path -LiteralPath $err) {
          Write-Host ("attempt {0}: the script could not read its params: {1}" -f $att, (Get-Content -LiteralPath $err -Raw))
        } else {
          Write-Host ("attempt {0}: qrenderdoc pid {1} exited without output - was it killed by another RenderDoc user?" -f $att, $proc.Id)
        }
        exit 5
      }
      Start-Sleep -Seconds 5
    }
    if (Test-Path -LiteralPath $status) {
      Start-Sleep -Seconds 2
      Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
      Wait-Process -Id $proc.Id -Timeout 10 -ErrorAction SilentlyContinue
      $proc.Dispose()
      $raw = Get-Content -LiteralPath $status -Raw -Encoding UTF8
      Write-Host ("attempt {0}: status={1}" -f $att, (Get-RdmcpStatus $raw))
      return $raw
    }
    Write-Host ("attempt {0}: TIMEOUT after {1}s - killing our qrenderdoc (pid {2})" -f $att, $AttemptSeconds, $proc.Id)
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    Wait-Process -Id $proc.Id -Timeout 10 -ErrorAction SilentlyContinue
    $proc.Dispose()
  }
  Write-Host "ALL ATTEMPTS EXHAUSTED"
  exit 1
}

function Get-RdmcpStatus {
  param([string]$Raw)
  $m = $Raw | Select-String '"status": "([a-z]+)"'
  if ($m) { return $m.Matches[0].Groups[1].Value }
  return ""
}

function Write-RdmcpError {
  param([string]$Raw, [int]$MaxChars = 600)
  Write-Host "the script reported failure; the error field of the status json has the traceback"
  $err = $null
  try { $err = [string]($Raw | ConvertFrom-Json).error } catch { }
  if ($err) {
    $last = ($err -split "`n" | Where-Object { $_.Trim() } | Select-Object -Last 1).Trim()
    if ($last.Length -gt $MaxChars) { $last = $last.Substring(0, $MaxChars) + "..." }
    Write-Host ("  " + $last)
  }
}
