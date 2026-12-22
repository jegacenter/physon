param(
    [int]$Port = 9222,
    [string]$ProfileDir = "C:\chrome-cdp-profile",
    [string]$StartUrl = "https://sites.google.com",
    [string]$LockFile = "C:\chrome-cdp-profile\cdp_session.lock"
)

$ErrorActionPreference = "Stop"
$CdpHost = "127.0.0.1"
$VersionUrl = "http://${CdpHost}:${Port}/json/version"

function Test-CdpReady {
    param([string]$Url)
    try {
        $resp = Invoke-RestMethod -Uri $Url -TimeoutSec 2 -ErrorAction Stop
        return ($null -ne $resp.Browser)
    } catch {
        return $false
    }
}

if (Test-CdpReady -Url $VersionUrl) {
    Write-Host "[CDP] 이미 ${CdpHost}:${Port} 에서 Chrome 세션이 실행 중입니다. 기존 세션을 유지합니다."
    exit 0
}

if (Test-Path $LockFile) {
    try {
        $lockData = Get-Content $LockFile -Raw | ConvertFrom-Json
        $oldPid = [int]$lockData.pid
        $alive = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
        if (-not $alive) {
            Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
            Write-Host "[CDP] 죽은 PID(${oldPid})의 stale lock 파일을 정리했습니다."
        }
    } catch {
        Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
    }
}

$ChromeCandidates = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
)
$ChromeExe = $ChromeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $ChromeExe) {
    throw "Chrome 실행 파일(chrome.exe)을 찾을 수 없습니다."
}

New-Item -ItemType Directory -Path $ProfileDir -Force | Out-Null

$ChromeArgs = @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=$ProfileDir",
    "--no-first-run",
    "--no-default-browser-check",
    $StartUrl
)

$proc = Start-Process -FilePath $ChromeExe -ArgumentList $ChromeArgs -PassThru

@{
    pid        = $proc.Id
    port       = $Port
    profileDir = $ProfileDir
    startedAt  = (Get-Date).ToString("o")
} | ConvertTo-Json | Set-Content -Path $LockFile -Encoding UTF8

$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline) {
    if (Test-CdpReady -Url $VersionUrl) {
        Write-Host "[CDP] 준비 완료: http://${CdpHost}:${Port} (PID=$($proc.Id), 종료 후에도 유지됨)"
        exit 0
    }
    Start-Sleep -Milliseconds 300
}

throw "포트 ${Port}에서 CDP 응답이 시간 초과되었습니다."
