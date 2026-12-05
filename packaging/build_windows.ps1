# Builds the Windows installer for Slide Label Renamer 3, with Python, the OCR
# engine, a small Java runtime and Bio-Formats all inside it. Lab users then
# need nothing else installed, and no admin rights to install it.
#
# Run on a Windows 10/11 PC (64-bit), by double-clicking build_windows.bat.
#
# Needs on the PC that builds it (not on the PCs that use it):
#   * Python 3.10+ from python.org (tick "Add python.exe to PATH")
#   * Inno Setup 6 (https://jrsoftware.org/isinfo.php) to make Setup.exe;
#     without it you get a .zip of the app folder instead
#   * internet access the first time: Java and bftools are downloaded if they
#     are not already on the PC
#
# Out:  packaging\dist\Slide-Label-Renamer-3-Setup.exe   (or ...-windows.zip)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"          # makes downloads much faster
$Here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Name  = "Slide Label Renamer 3"
$Build = Join-Path $Here "build"
$Dist  = Join-Path $Here "dist"
$Work  = Join-Path $Here "work"
$Venv  = Join-Path $Here ".buildenv"
$Cache = Join-Path $Here "downloads"

function Say($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Die($text) { Write-Host "`nERROR: $text" -ForegroundColor Red; exit 1 }
function Run($exe, [string[]]$arguments) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { Die "$exe failed (exit code $LASTEXITCODE)" }
}

# ---------------------------------------------------------------- python
$Python = $null
foreach ($candidate in @("py", "python")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) {
        $args3 = if ($candidate -eq "py") { @("-3", "-c", "import tkinter, sys; print(sys.executable)") } else { @("-c", "import tkinter, sys; print(sys.executable)") }
        $exe = & $cmd.Source @args3 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { $Python = $exe.Trim(); break }
    }
}
if (-not $Python) { Die "No Python with Tkinter found. Install Python from https://www.python.org (tick 'Add python.exe to PATH')." }
Say "Python: $Python"

if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    Say "Creating the build environment"
    Run $Python @("-m", "venv", $Venv)
}
$VPy = Join-Path $Venv "Scripts\python.exe"
Run $VPy @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
Run $VPy @("-m", "pip", "install", "--quiet", "-r", (Join-Path $Here "..\requirements.txt"), "pyinstaller")

New-Item -ItemType Directory -Force -Path $Cache | Out-Null

# ---------------------------------------------------------------- java (JDK, for jlink)
$Jdk = $null
if ($env:JAVA_HOME -and (Test-Path (Join-Path $env:JAVA_HOME "bin\jlink.exe"))) { $Jdk = $env:JAVA_HOME }
if (-not $Jdk) {
    $found = Get-ChildItem -Path $Cache -Directory -Filter "jdk*" -ErrorAction SilentlyContinue |
             Where-Object { Test-Path (Join-Path $_.FullName "bin\jlink.exe") } | Select-Object -First 1
    if ($found) { $Jdk = $found.FullName }
}
if (-not $Jdk) {
    Say "Downloading Temurin Java 25 (JDK, about 200 MB)"
    $zip = Join-Path $Cache "jdk.zip"
    Invoke-WebRequest -Uri "https://api.adoptium.net/v3/binary/latest/25/ga/windows/x64/jdk/hotspot/normal/eclipse" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $Cache -Force
    Remove-Item $zip
    $Jdk = (Get-ChildItem -Path $Cache -Directory -Filter "jdk*" | Select-Object -First 1).FullName
}
if (-not $Jdk) { Die "Could not get a Java JDK." }
Say "Java: $Jdk"

# ---------------------------------------------------------------- bftools
$Bf = $null
foreach ($dir in @($env:BFTOOLS, (Join-Path $env:USERPROFILE "bftools\bftools"), (Join-Path $env:USERPROFILE "bftools"), (Join-Path $Cache "bftools"))) {
    if ($dir -and (Test-Path (Join-Path $dir "bioformats_package.jar"))) { $Bf = $dir; break }
}
if (-not $Bf) {
    Say "Downloading bftools (Bio-Formats, about 50 MB)"
    $zip = Join-Path $Cache "bftools.zip"
    Invoke-WebRequest -Uri "https://downloads.openmicroscopy.org/bio-formats/latest/artifacts/bftools.zip" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $Cache -Force
    Remove-Item $zip
    $Bf = Join-Path $Cache "bftools"
}
if (-not (Test-Path (Join-Path $Bf "bioformats_package.jar"))) { Die "bioformats_package.jar not found." }
Say "bftools: $Bf"

# ---------------------------------------------------------------- runtime + jar
if (Test-Path $Build) { Remove-Item -Recurse -Force $Build }
New-Item -ItemType Directory -Force -Path (Join-Path $Build "bftools") | Out-Null
Say "Making a small Java runtime"
Run (Join-Path $Jdk "bin\jlink.exe") @(
    "--add-modules", "java.base,java.desktop,java.xml,java.logging,java.management,java.naming,java.sql,java.scripting,java.prefs,java.net.http,jdk.unsupported,jdk.zipfs,jdk.crypto.ec",
    "--strip-debug", "--no-header-files", "--no-man-pages", "--compress", "zip-6",
    "--output", (Join-Path $Build "runtime"))
Copy-Item (Join-Path $Bf "bioformats_package.jar") (Join-Path $Build "bftools")
if (Test-Path (Join-Path $Bf "logback.xml")) { Copy-Item (Join-Path $Bf "logback.xml") (Join-Path $Build "bftools") }

# ---------------------------------------------------------------- app
Say "Building the app (a few minutes)"
foreach ($d in @($Dist, $Work)) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
Run (Join-Path $Venv "Scripts\pyinstaller.exe") @("--noconfirm", "--clean", "--log-level", "WARN",
    "--distpath", $Dist, "--workpath", $Work, (Join-Path $Here "label_renamer3.spec"))
$AppDir = Join-Path $Dist $Name
$Internal = Join-Path $AppDir "_internal"
if (-not (Test-Path (Join-Path $AppDir "$Name.exe"))) { Die "PyInstaller did not produce the app." }
Say "Adding the Java runtime"
Copy-Item -Recurse (Join-Path $Build "runtime") (Join-Path $Internal "runtime")

Say "Self-test"
$exe = Join-Path $AppDir "$Name.exe"
Start-Process -FilePath $exe -ArgumentList "--selftest" -Wait -NoNewWindow
$report = Join-Path $env:USERPROFILE "slide_label_renamer3_selftest.txt"
if (Test-Path $report) { Get-Content $report | Write-Host }

# ---------------------------------------------------------------- installer
$Iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($Iscc) {
    Say "Making Setup.exe"
    Run $Iscc @("/Q", "/DAppSource=$AppDir", "/DOutDir=$Dist", (Join-Path $Here "installer.iss"))
    Say "Done: $(Join-Path $Dist 'Slide-Label-Renamer-3-Setup.exe')"
} else {
    Say "Inno Setup not found - making a .zip instead (install Inno Setup 6 for a proper installer)"
    $zipOut = Join-Path $Dist "Slide-Label-Renamer-3-windows.zip"
    Compress-Archive -Path $AppDir -DestinationPath $zipOut -Force
    Say "Done: $zipOut"
}
if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
