<#
    InkEquals installer for Windows - one step, run it once.

    Usage:
      1. Install Python 3.13 from python.org (tick "Add python.exe to PATH").
      2. Download and unzip InkEquals, then right-click setup.ps1 -> "Run with PowerShell"
         (or:  powershell -ExecutionPolicy Bypass -File setup.ps1 )

    It creates a virtual environment, installs the dependencies, downloads the
    free offline OCR models (about 1.3 GB of downloads, once), builds
    InkEquals.exe, and adds Desktop and Start-menu shortcuts. No account or API
    key is needed. Safe to run again: finished steps are skipped or resumed.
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

$desktopOneNote = Test-Path "Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\onenote.exe"
$storeOneNote = Get-AppxPackage -Name "Microsoft.Office.OneNote" -ErrorAction SilentlyContinue
if ($desktopOneNote) { Ok "OneNote (Microsoft 365 desktop app) is installed" }
elseif ($storeOneNote) { Ok "OneNote for Windows 10 is installed" }
else { Warn "OneNote was not found. Install OneNote from Microsoft 365 or the Microsoft Store before using InkEquals." }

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
Step "Downloading the free offline OCR models (about 1.3 GB, once - this is the slow part)"
& $venvPython download_models.py
if ($LASTEXITCODE -ne 0) { Die "Model download did not finish. Check your internet and run setup.ps1 again - it resumes where it stopped." }
Ok "OCR models ready in models\"

# --- 6. Build InkEquals.exe ------------------------------------------------
Step "Building InkEquals.exe (a few minutes)"
& $venvPython -m pip install pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { Die "Could not install PyInstaller. Check your internet and run setup.ps1 again." }
$running = Get-Process InkEquals -ErrorAction SilentlyContinue
if ($running) {
    Warn "InkEquals is running; closing it so it can be rebuilt"
    $running | Stop-Process -Confirm:$false
    Start-Sleep -Seconds 2
}
& $venvPython build_app.py
if ($LASTEXITCODE -ne 0) { Die "Building the app failed - see the messages above." }
$appDir = Join-Path $PSScriptRoot "dist\InkEquals"
$appExe = Join-Path $appDir "InkEquals.exe"
Start-Process -FilePath $appExe -ArgumentList "--self-test" -WorkingDirectory $appDir -Wait
if ((Get-Content (Join-Path $appDir "inkequals.log") -Tail 5) -match "SELF-TEST PASSED") { Ok "InkEquals.exe built and its self-test passed" }
else { Warn "InkEquals.exe was built but its self-test did not pass - see dist\InkEquals\inkequals.log" }

# --- 7. Shortcuts ----------------------------------------------------------
Step "Adding Desktop and Start-menu shortcuts"
$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
foreach ($place in $places) {
    $shortcut = $shell.CreateShortcut((Join-Path $place "InkEquals.lnk"))
    $shortcut.TargetPath = $appExe
    $shortcut.Arguments = "--enabled"
    $shortcut.WorkingDirectory = $appDir
    $shortcut.IconLocation = "$appExe,0"
    $shortcut.Description = "InkEquals - solve handwritten equations in OneNote"
    $shortcut.Save()
}
Ok "Shortcuts created: Desktop and Start menu -> InkEquals"

Step "Done - InkEquals is installed"
Write-Host @"
  Start it with the InkEquals shortcut on your Desktop (it starts switched ON).

  1. Open OneNote and select a pen.
  2. Write an equation ending in '=' and lift the pen, e.g.   7 x 8 =    or    2x + 6 = 14 =
     The answer appears next to the '=' after 2-3 seconds, and your pen stays selected.
  3. The small ON/OFF switch over OneNote (or Ctrl+8) pauses it while you take notes.

  The app lives in: $appDir
"@ -ForegroundColor White

$start = Read-Host "Start InkEquals now? (Y/n)"
if ($start -notmatch '^[nN]') { Start-Process -FilePath $appExe -ArgumentList "--enabled" -WorkingDirectory $appDir }
