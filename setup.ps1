<#
    InkEquals one-shot setup for Windows.

    Usage:
      1. Unzip InkEquals, then right-click setup.ps1 -> "Run with PowerShell"
         (or:  powershell -ExecutionPolicy Bypass -File setup.ps1 )

    It creates a virtual environment, installs dependencies, creates
    config.json, downloads the free offline OCR models (~420 MB, once),
    and runs the diagnostics. No account or API key is needed.
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Ok($text)   { Write-Host "    [ok] $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    [!]  $text" -ForegroundColor Yellow }
function Die($text)  { Write-Host "`n[x] $text" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

Write-Host "InkEquals setup" -ForegroundColor White
Write-Host "Folder: $PSScriptRoot"

# --- 1. Sanity checks ------------------------------------------------------
Step "Checking prerequisites"

if (-not (Test-Path ".\main.py")) {
    Die "main.py is not in this folder. Put setup.ps1 next to main.py and run it again."
}

# Find a real Python. "python" may be the Microsoft Store placeholder in
# WindowsApps, which only opens the Store, so prefer the py launcher's newest
# install and skip the placeholder.
$pythonExe = $null
$launcher = Get-Command py -ErrorAction SilentlyContinue
if ($launcher) {
    $found = (& $launcher.Source -3 -c "import sys; print(sys.executable)" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $found) { $pythonExe = $found.Trim() }
}
if (-not $pythonExe) {
    $candidate = Get-Command python -ErrorAction SilentlyContinue
    if ($candidate -and $candidate.Source -notmatch '\\WindowsApps\\') { $pythonExe = $candidate.Source }
}
if (-not $pythonExe) {
    Die "Python was not found. Install Python 3.10 or newer from https://www.python.org/downloads/windows/ and tick 'Add python.exe to PATH' during setup."
}

$versionText = (& $pythonExe -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
$version = [version]$versionText
if ($version -lt [version]"3.10") {
    Die "Python $versionText found, but InkEquals needs 3.10 or newer."
}
Ok "Python $versionText at $pythonExe"

if ([Environment]::OSVersion.Platform -ne "Win32NT") {
    Die "InkEquals targets Windows (OneNote for Windows 10)."
}
Ok "Windows detected"

$oneNote = Get-AppxPackage -Name "Microsoft.Office.OneNote" -ErrorAction SilentlyContinue
if ($oneNote) { Ok "OneNote for Windows 10 is installed ($($oneNote.Version))" }
else { Warn "Could not find the OneNote for Windows 10 Store app. InkEquals targets that version; the OneNote 2016/365 desktop app uses a different window class, which you can add to window_guard.class_names in config.json later." }

# --- 2. Virtual environment ------------------------------------------------
Step "Creating the virtual environment (venv\)"
if (Test-Path ".\venv\Scripts\python.exe") {
    Ok "venv already exists - reusing it"
} else {
    & $pythonExe -m venv venv
    if (-not (Test-Path ".\venv\Scripts\python.exe")) { Die "Virtual environment creation failed." }
    Ok "venv created"
}
$venvPython = Resolve-Path ".\venv\Scripts\python.exe"

# --- 3. Dependencies -------------------------------------------------------
Step "Installing dependencies (this takes a minute)"
& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Die "pip install failed. Check your internet connection or any proxy settings, then run setup.ps1 again." }
Ok "All packages installed"

# --- 4. Config -------------------------------------------------------------
Step "Creating config.json"
if (Test-Path ".\config.json") {
    Ok "config.json already exists - leaving your settings alone"
} else {
    Copy-Item ".\config.example.json" ".\config.json"
    Ok "config.json created from config.example.json"
}

# --- 5. Offline OCR models -------------------------------------------------
Step "Downloading the free offline OCR models (~420 MB, once)"
& $venvPython download_models.py
if ($LASTEXITCODE -ne 0) { Warn "Model download did not finish. Run setup.ps1 again (or: venv\Scripts\python.exe download_models.py) - it resumes." }
else { Ok "TexTeller and Pix2Text-MFR ready in models\" }

# --- 6. Diagnostics --------------------------------------------------------
Step "Running diagnostics"
& $venvPython main.py --diagnose

Step "Done"
Write-Host @"
Next steps:

  1. Start it:            .\venv\Scripts\pythonw.exe main.py   (no console window)
     or, to watch the log: .\venv\Scripts\python.exe main.py

  2. Open OneNote, write an equation ending in '=' with your pen and lift it.
     Try these in order:  7 x 8 =      v = 12      1/2 m v^2 =      2x + 6 = 14 =

  3. Click the ON/OFF switch over OneNote (or press Ctrl+8) to arm or pause it.
     Pause it before taking ordinary notes.

  If the crop looks wrong, run:
     .\venv\Scripts\python.exe main.py --capture-test
  and open the PNG in captures\ - your equation should sit against the right edge.
  Delete it afterwards; normal solving never saves screenshots.
"@ -ForegroundColor White

Read-Host "Press Enter to close"
