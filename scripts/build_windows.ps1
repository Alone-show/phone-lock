param(
    [string]$Version = "",
    [switch]$SkipInstaller,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root
$Python = if ($env:PHONELOCK_PYTHON) { $env:PHONELOCK_PYTHON } else { "python" }

if (-not $Version) { $Version = $env:PHONELOCK_VERSION }
if (-not $Version) {
    $initText = [IO.File]::ReadAllText((Join-Path $Root "phonelock\__init__.py"))
    if ($initText -match '__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] } else { throw "Cannot determine version" }
}
$Version = $Version.TrimStart("v")
$env:PHONELOCK_VERSION = $Version

$Parts = @($Version -split '[.\-+]' | Where-Object { $_ -match '^\d+$' } | Select-Object -First 4 | ForEach-Object { [int]$_ })
while ($Parts.Count -lt 4) { $Parts += 0 }
$FileVersion = ($Parts -join ",")

$BuildDir = Join-Path $Root "build\windows"
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
$VersionFile = Join-Path $BuildDir "version_info.txt"
$VersionText = @"
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($FileVersion),
    prodvers=($FileVersion),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '080404B0',
        [StringStruct('CompanyName', 'PhoneLock'),
         StringStruct('FileDescription', 'PhoneLock Android remote control'),
         StringStruct('FileVersion', '$Version'),
         StringStruct('InternalName', 'PhoneLock'),
         StringStruct('OriginalFilename', 'PhoneLock.exe'),
         StringStruct('ProductName', 'PhoneLock'),
         StringStruct('ProductVersion', '$Version')])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"@
[IO.File]::WriteAllText($VersionFile, $VersionText, (New-Object Text.UTF8Encoding($false)))
$env:PHONELOCK_VERSION_FILE = $VersionFile

if (-not $env:PHONELOCK_SKIP_INSTALL) {
    & $Python -m pip install -e ".[dev,windows-build]"
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
}

if (-not $SkipTests) {
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "pytest failed" }
}

$DistDir = Join-Path $Root "dist"
$WorkDir = Join-Path $Root "build\pyinstaller"
$Spec = Join-Path $Root "packaging\windows\phonelock.spec"
$env:QT_QPA_PLATFORM = "offscreen"
& $Python -m PyInstaller --noconfirm --clean --distpath $DistDir --workpath $WorkDir $Spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$PortableDir = Join-Path $DistDir "PhoneLock"
$GuiExe = Join-Path $PortableDir "PhoneLock.exe"
$CliExe = Join-Path $PortableDir "phonelock-cli.exe"
if (-not (Test-Path -LiteralPath $GuiExe)) { throw "PhoneLock.exe was not built" }
if (-not (Test-Path -LiteralPath $CliExe)) { throw "phonelock-cli.exe was not built" }

function Find-SignTool {
    if ($env:PHONELOCK_SIGNTOOL) {
        if (Test-Path -LiteralPath $env:PHONELOCK_SIGNTOOL) { return $env:PHONELOCK_SIGNTOOL }
        throw "PHONELOCK_SIGNTOOL does not exist: $($env:PHONELOCK_SIGNTOOL)"
    }
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $roots = @(
        (Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"),
        (Join-Path $env:ProgramFiles "Windows Kits\10\bin"),
        (Join-Path $env:ProgramFiles "Windows Kits\8.1\bin")
    )
    $found = @()
    foreach ($root in $roots) {
        if (-not $root -or -not (Test-Path -LiteralPath $root)) { continue }
        $dirs = @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending)
        foreach ($dir in $dirs) {
            $candidate = Join-Path $dir.FullName "x64\signtool.exe"
            if (-not (Test-Path -LiteralPath $candidate)) { $candidate = Join-Path $dir.FullName "signtool.exe" }
            if (Test-Path -LiteralPath $candidate) { $found += $candidate; break }
        }
    }
    if ($found.Count -gt 0) { return $found[0] }
    $kit = Get-ChildItem -LiteralPath (Join-Path $env:ProgramFiles "Windows Kits") -Filter "signtool.exe" -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match '\\x64\\' } | Sort-Object FullName -Descending | Select-Object -First 1
    if ($kit) { return $kit.FullName }
    return $null
}

$SigningConfigured = -not [string]::IsNullOrWhiteSpace($env:PHONELOCK_SIGN_PFX)
$SignTool = $null
if ($SigningConfigured) {
    if (-not (Test-Path -LiteralPath $env:PHONELOCK_SIGN_PFX)) {
        throw "PHONELOCK_SIGN_PFX does not exist: $($env:PHONELOCK_SIGN_PFX)"
    }
    $SignTool = Find-SignTool
    if (-not $SignTool) {
        throw "signtool.exe was not found. Install the Windows SDK or set PHONELOCK_SIGNTOOL."
    }
}
$TimestampUrl = if ($env:PHONELOCK_SIGN_TIMESTAMP_URL) { $env:PHONELOCK_SIGN_TIMESTAMP_URL } else { "http://timestamp.digicert.com" }

function Invoke-SignFile([string]$FilePath) {
    if (-not $SigningConfigured) { return }
    $signArgs = @("sign", "/fd", "SHA256", "/f", $env:PHONELOCK_SIGN_PFX)
    $signPassword = if ($null -eq $env:PHONELOCK_SIGN_PFX_PASSWORD) { "" } else { $env:PHONELOCK_SIGN_PFX_PASSWORD }
    $signArgs += @("/p", $signPassword)
    $signArgs += @("/tr", $TimestampUrl, "/td", "SHA256", $FilePath)
    & $SignTool @signArgs
    if ($LASTEXITCODE -ne 0) { throw "signtool sign failed for $FilePath" }
}

function Assert-SignedFile([string]$FilePath) {
    if (-not $SigningConfigured) { return }
    & $SignTool verify /pa /v $FilePath
    if ($LASTEXITCODE -ne 0) { throw "signtool verify failed for $FilePath" }
}

if ($SigningConfigured) {
    Write-Output "Signing executables with $SignTool"
    Invoke-SignFile $GuiExe
    Invoke-SignFile $CliExe
    Assert-SignedFile $GuiExe
    Assert-SignedFile $CliExe
} else {
    Write-Warning "Windows code-signing certificate is not configured (PHONELOCK_SIGN_PFX); artifacts will be unsigned."
}

$ZipPath = Join-Path $DistDir "PhoneLock-$Version-windows-x64.zip"
if (Test-Path -LiteralPath $ZipPath) { Remove-Item -Force -LiteralPath $ZipPath }
Compress-Archive -Path $PortableDir -DestinationPath $ZipPath -CompressionLevel Optimal
Write-Output $ZipPath

if (-not $SkipInstaller) {
    $Iscc = $env:ISCC_PATH
    if (-not $Iscc) {
        $candidates = @(
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
        )
        foreach ($candidate in $candidates) {
            if ($candidate -and (Test-Path -LiteralPath $candidate)) { $Iscc = $candidate; break }
        }
    }
    if (-not $Iscc) {
        $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($command) { $Iscc = $command.Source }
    }
    if (-not $Iscc) {
        throw "Inno Setup 6 (ISCC.exe) not found. Install it or set ISCC_PATH. Use -SkipInstaller for the portable zip only."
    }
    $Iss = Join-Path $Root "packaging\windows\phonelock.iss"
    $LanguageFile = Join-Path $Root "packaging\windows\ChineseSimplified.isl"
    $ReadmeFile = Join-Path $Root "packaging\windows\README-Windows.txt"
    foreach ($required in @($Iss, $LanguageFile, $ReadmeFile)) {
        if (-not (Test-Path -LiteralPath $required)) { throw "Missing installer resource: $required" }
    }
    & $Iscc "/DMyAppVersion=$Version" "/DOutputDir=$DistDir" "/DSourceDir=$PortableDir" $Iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
    $SetupPath = Join-Path $DistDir "PhoneLock-Setup-$Version-x64.exe"
    if (-not (Test-Path -LiteralPath $SetupPath)) { throw "Installer was not built: $SetupPath" }
    Invoke-SignFile $SetupPath
    Assert-SignedFile $SetupPath
    Write-Output $SetupPath
}