<#
.SYNOPSIS
  Run Android emulators on a Google Colab VM and drive them with local adb/Gradle.
.DESCRIPTION
  login   Sign in to Colab. Interactive: a person must run it in a real terminal.
  start   Create the VM, boot the emulators, open the tunnel. Safe to repeat. Bills until 'stop'.
  tunnel  Reopen the tunnel to a VM that is still running.
  status  Show sessions, balance and connected emulators.
  stop    Close the tunnel and delete the VM.
.EXAMPLE
  ./colab-android.ps1 start -Emulators 2
  $env:ANDROID_ADB_SERVER_PORT = 15037; $env:ANDROID_SERIAL = 'emulator-5600,emulator-5602'; $env:JAVA_TOOL_OPTIONS = '-Dddmlib.getprop.timeout.sec=60'
  ./gradlew connectedDebugAndroidTest
  ./colab-android.ps1 stop
#>
#requires -Version 7.3
param(
  [Parameter(Mandatory, Position = 0)][ValidateSet('login', 'start', 'tunnel', 'status', 'stop')][string]$Action,
  [ValidateRange(1, 2)][int]$Emulators = 2, # 4 is unreliable, see references/limits.md
  [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Session = 'android',
  [int]$Port = 15037,
  [ValidatePattern('^[A-Za-z0-9_.;-]+$')][string]$Image = 'system-images;android-34;aosp_atd;x86_64'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$env:PYTHONUTF8 = '1'
# Kept outside the skill folder, so updating or reinstalling the skill cannot orphan a running tunnel.
$State = Join-Path $env:LOCALAPPDATA 'colab-android-emulator'
$Colab = Join-Path $State '.venv\Scripts\colab.exe'
$Key = Join-Path $HOME '.ssh\id_ed25519_colab'
# Not whatever 'ssh' is on PATH: Git's build treats NUL as a real file and then rejects each new VM's host key.
$Ssh = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh.exe'
$PidFile = Join-Path $State "tunnel-$Session.pid"
$TunnelLog = Join-Path $State "tunnel-$Session.log"

function Install-Prerequisite {
  if (-not (Get-Command adb -ErrorAction SilentlyContinue)) { throw 'adb is not on PATH (Android SDK platform-tools)' }
  # adb kills a server whose protocol version differs from its own, which would take down the VM's.
  if (-not ((adb version) -match 'version 1\.0\.41')) { throw 'adb is too old: update Android SDK platform-tools (needs protocol 1.0.41)' }
  if (-not (Test-Path $Ssh)) { throw "Windows OpenSSH client not found at $Ssh (Settings > Optional features)" }
  New-Item -ItemType Directory -Force $State | Out-Null
  if (-not (Test-Path $Colab)) {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv is not installed: winget install astral-sh.uv, then open a new terminal' }
    uv venv -q --clear --python 3.12 (Join-Path $State '.venv')
    # Pinned: Google does not support this CLI on Windows, and this is the version tested there.
    uv pip install -q --python (Join-Path $State '.venv\Scripts\python.exe') google-colab-cli==0.8.1
    if (-not (Test-Path $Colab)) { throw 'Could not install google-colab-cli' }
  }
  if (-not (Test-Path $Key)) {
    New-Item -ItemType Directory -Force (Split-Path $Key) | Out-Null
    ssh-keygen -q -t ed25519 -N '' -C colab-android -f $Key
    if (-not (Test-Path $Key)) { throw "Could not create SSH key $Key" }
  }
}

# Runs the Colab CLI with a hard deadline: its connections sometimes hang forever.
function Invoke-Colab([string[]]$Arguments, [string]$InputText = '', [int]$Seconds = 90) {
  $info = [Diagnostics.ProcessStartInfo]::new($Colab)
  $Arguments | ForEach-Object { $info.ArgumentList.Add($_) }
  $info.WorkingDirectory = $PSScriptRoot
  $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
  $proc = [Diagnostics.Process]::Start($info)
  $out = $proc.StandardOutput.ReadToEndAsync(); $err = $proc.StandardError.ReadToEndAsync()
  $proc.StandardInput.Write($InputText); $proc.StandardInput.Close()
  $finished = $proc.WaitForExit($Seconds * 1000)
  if (-not $finished) { $proc.Kill($true); $proc.WaitForExit(5000) | Out-Null }
  $text = if ([Threading.Tasks.Task]::WaitAll(@($out, $err), 5000)) { ($out.Result + $err.Result).Trim() } else { '' }
  if ($text -match 'Enter the authorization code') { throw "Not signed in to Colab. In a normal terminal, run:  pwsh -File `"$PSCommandPath`" login" }
  if (-not $finished) { $text += "`n(killed after ${Seconds}s)" }
  [pscustomobject]@{ Ok = $finished -and $proc.ExitCode -eq 0; Text = $text }
}

# Runs Python on the VM, retrying dropped or hung connections.
function Invoke-Vm([string]$Code) {
  foreach ($try in 1..4) {
    $r = Invoke-Colab @('exec', '-s', $Session, '--timeout', '40') $Code 60
    if ($r.Ok) { return $r.Text }
    Start-Sleep 3
  }
  throw "Colab VM did not respond. It may still be billing; run 'stop' to end it.`n$($r.Text)"
}

function Test-Session {
  $r = Invoke-Colab @('sessions')
  if (-not $r.Ok) { throw "Could not list Colab sessions:`n$($r.Text)" }
  $r.Text -match "\[$([regex]::Escape($Session))\]"
}

# Colab allows SSH only while the account has a positive compute unit balance.
function Assert-Balance {
  $r = Invoke-Colab @('usage')
  if ($r.Text -notmatch 'Current balance:\s*([\d.,]+)') { throw "Could not read the Colab balance:`n$($r.Text)" }
  if ([double]::Parse($Matches[1].Replace(',', ''), [cultureinfo]::InvariantCulture) -le 0) {
    throw 'No compute units left. Colab does not allow SSH without them: https://colab.research.google.com/signup'
  }
}

function Stop-Tunnel {
  if (Test-Path $PidFile) {
    $id = [int](Get-Content $PidFile)
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    # Guard against a recycled PID belonging to some other program.
    if ($proc -and $proc.CommandLine -match 'colab-android-tunnel') { taskkill /T /F /PID $id 2>&1 | Out-Null }
    Remove-Item $PidFile
  }
}

function Get-Listener { Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 }

# True only if ssh owns the port. adb starts a local server there when the tunnel is down.
function Test-Tunnel {
  $l = Get-Listener
  [bool]($l -and (Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue).ProcessName -eq 'ssh')
}

function Get-Device {
  $job = Start-Job { param($p) adb -P $p devices } -ArgumentList $Port
  $lines = if (Wait-Job $job -Timeout 20) { Receive-Job $job } else { @() }
  Remove-Job $job -Force
  @($lines | Where-Object { $_ -match '^emulator-\d+\s+device\s*$' } | ForEach-Object { ($_ -split '\s+')[0] })
}

function Start-Tunnel {
  Stop-Tunnel
  $l = Get-Listener
  if ($l) {
    $name = (Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue).ProcessName
    if ($name -ne 'adb') { throw "Port $Port is already in use by '$name'; pass -Port" }
    # A stray local adb server, started by an adb or Gradle command while the tunnel was down.
    adb -P $Port kill-server 2>&1 | Out-Null; Start-Sleep 2
  }
  # Reconnects forever until 'stop' kills it.
  $loop = @"
# colab-android-tunnel
`$env:PYTHONUTF8 = '1'
while (`$true) {
  & '$Ssh' -N -L 127.0.0.1:${Port}:127.0.0.1:5037 -i '$Key' -o IdentitiesOnly=yes -o BatchMode=yes -o 'ProxyCommand="$Colab" ssh --proxy-mode -s $Session -i "$Key"' -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 -o ServerAliveCountMax=3 -o ConnectTimeout=30 root@colab *>> '$TunnelLog'
  Start-Sleep 3
}
"@
  $loopFile = Join-Path $State "colab-android-tunnel-$Session.ps1"
  Set-Content $loopFile $loop
  Set-Content $TunnelLog ''
  $p = Start-Process pwsh -ArgumentList '-NoProfile', '-File', "`"$loopFile`"" -WindowStyle Hidden -PassThru
  Set-Content $PidFile $p.Id
  $deadline = (Get-Date).AddSeconds(90)
  while ((Get-Date) -lt $deadline) {
    # Only ask adb once ssh holds the port: adb would otherwise start a local server on it.
    if (Test-Tunnel) {
      $devices = Get-Device
      if ($devices) {
        Write-Host "Connected: $($devices -join ', ')"
        # Gradle's ddmlib gives getprop 2s by default. These emulators need 3-4s, and on timeout it assumes API level 1.
        Write-Host "Use them in this shell:  `$env:ANDROID_ADB_SERVER_PORT = $Port; `$env:ANDROID_SERIAL = '$($devices -join ',')'; `$env:JAVA_TOOL_OPTIONS = '-Dddmlib.getprop.timeout.sec=60'"
        Write-Host "End billing when done:   pwsh -File `"$PSCommandPath`" stop -Session $Session"
        return
      }
    }
    Start-Sleep 2
  }
  throw "Tunnel did not come up in 90s. The VM is still billing; retry 'tunnel' or run 'stop'. Log: $TunnelLog"
}

Install-Prerequisite
switch ($Action) {
  'login' {
    # Runs in the foreground so the person can paste the code. Prints the balance if already signed in.
    & $Colab usage
    if ($LASTEXITCODE) { throw 'Sign-in did not complete' }
  }
  'start' {
    Assert-Balance
    if (-not (Test-Session)) {
      $r = Invoke-Colab @('new', '-s', $Session, '--high-mem') -Seconds 180
      if (-not $r.Ok) { throw "Colab did not allocate a VM (run 'status' to confirm nothing is billing):`n$($r.Text)" }
    }
    $r = Invoke-Colab @('upload', '-s', $Session, 'vm.sh', '/content/vm.sh')
    if (-not $r.Ok) { throw "Upload failed. The VM is billing; run 'stop' to end it.`n$($r.Text)" }
    Invoke-Vm @"
import subprocess
if subprocess.run(['pgrep', '-f', 'bash /content/vm.sh']).returncode:
    s = open('/content/vm.sh').read().replace('\r', ''); open('/content/vm.sh', 'w').write(s)
    subprocess.Popen(['bash', '/content/vm.sh', '$Emulators', '$Image'], stdout=open('/content/vm.log', 'w'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
"@ | Out-Null
    $shown = 0; $deadline = (Get-Date).AddMinutes(35)
    while ($true) {
      $lines = @((Invoke-Vm "print(open('/content/vm.log').read())") -split "`r?`n" | Where-Object { $_ })
      $lines | Select-Object -Skip $shown | ForEach-Object { Write-Host "  $_" }
      $shown = $lines.Count
      if ($lines -match '\] READY ') { break }
      if ($lines -match '\] FAILED ') { throw "VM setup failed. The VM is still running and billing; run 'stop' to end it." }
      if ((Get-Date) -gt $deadline) { throw "VM setup exceeded 35 minutes. Run 'stop' to end billing." }
      Start-Sleep 15
    }
    Start-Tunnel
  }
  'tunnel' { Start-Tunnel }
  'status' {
    (Invoke-Colab @('sessions')).Text; (Invoke-Colab @('usage')).Text
    if (Test-Tunnel) { "Tunnel up: $((Get-Device) -join ', ')" } else { 'Tunnel down' }
  }
  'stop' {
    Stop-Tunnel
    (Invoke-Colab @('stop', '-s', $Session)).Text
    (Invoke-Colab @('usage')).Text
    if (Test-Session) { throw "Session '$Session' is STILL RUNNING and billing. Run stop again." }
  }
}
