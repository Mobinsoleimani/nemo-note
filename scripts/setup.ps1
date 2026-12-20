# Nemo-Note setup (Windows)
#
# Installs Python (via winget if missing), creates the virtual environment,
# installs dependencies, downloads the ASR model, and checks for ffmpeg.
# Students do not need any Python knowledge for this.
#
# Usage:
#   Double-click  setup.bat  (in the project folder), or run:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
#
# Options:
#   -NoNotebookLM   skip the optional NotebookLM extras

param(
    [switch]$NoNotebookLM
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Ok($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "  [!] $msg"  -ForegroundColor Yellow }
function Fail($msg) { Write-Host "  [X] $msg"  -ForegroundColor Red }

# Work from the repository root (parent of scripts\)
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Find-Python {
    # Returns @{ Exe; PrefixArgs; Version } for the first usable Python 3.10+, else $null
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "py"; PrefixArgs = @("-3") }
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            # Note: the Microsoft Store alias stub fails --version and is skipped below.
            $candidates += @{ Exe = $cmd.Source; PrefixArgs = @() }
        }
    }
    foreach ($c in $candidates) {
        $ver = & $c.Exe @($c.PrefixArgs + @("--version")) 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $ver) { continue }
        if ($ver -match "Python (\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 10)) {
                return @{ Exe = $c.Exe; PrefixArgs = $c.PrefixArgs; Version = ($ver | Select-Object -First 1).Trim() }
            }
        }
    }
    return $null
}

function Install-PythonViaWinget {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        Fail "Python 3.10+ was not found and winget is unavailable on this system."
        Write-Host "  Please install Python manually from https://www.python.org/downloads/"
        Write-Host "  (tick 'Add python.exe to PATH' during installation), then re-run setup."
        return $false
    }
    Write-Host ""
    $answer = Read-Host "Python 3.10+ was not found. Install Python 3.12 now via winget? (Y/N)"
    if ($answer -notmatch "^[Yy]") {
        Fail "Python is required. Install it from https://www.python.org/downloads/ and re-run setup."
        return $false
    }
    Step "Installing Python 3.12 via winget (this may take a few minutes)..."
    & winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
    if ($LASTEXITCODE -ne 0) {
        Fail "winget installation failed."
        Write-Host "  Please install Python manually from https://www.python.org/downloads/ and re-run setup."
        return $false
    }
    # A fresh install may not be on PATH in this session; probe common locations.
    $py = Find-Python
    if (-not $py) {
        $localAppData = [Environment]::GetFolderPath("LocalApplicationData")
        $guess = Get-ChildItem -Path (Join-Path $localAppData "Programs\Python\Python3*\python.exe") -ErrorAction SilentlyContinue |
                 Sort-Object Name -Descending | Select-Object -First 1
        if ($guess) { $py = @{ Exe = $guess.FullName; PrefixArgs = @(); Version = "" } }
    }
    if (-not $py) {
        Fail "Python was installed but could not be located in this session."
        Write-Host "  Close this window, open a new terminal in the project folder, and re-run setup."
        return $false
    }
    $script:PythonFound = $py
    Ok "Python found: $($py.Exe)"
    return $true
}

try {
    Write-Host "============================================"
    Write-Host " Nemo-Note setup (Windows)"
    Write-Host "============================================"

    # 1. Python -------------------------------------------------------------
    Step "Checking Python (3.10 or newer required)..."
    $py = Find-Python
    if (-not $py) {
        if (-not (Install-PythonViaWinget)) { exit 1 }
        $py = $script:PythonFound
    }
    $verText = if ($py.Version) { " ($($py.Version))" } else { "" }
    Ok "Using Python: $($py.Exe)$verText"

    # 2. Virtual environment -------------------------------------------------
    Step "Creating virtual environment (.venv)..."
    & $py.Exe @($py.PrefixArgs + @("-m", "venv", ".venv"))
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the virtual environment."; exit 1 }
    $Vpy = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Vpy)) { Fail "Virtual environment python was not found after creation."; exit 1 }
    Ok "Virtual environment ready."

    # 3. Core dependencies ----------------------------------------------------
    Step "Installing core dependencies (sherpa-onnx ASR + web server)..."
    & $Vpy -m pip install --upgrade pip wheel --quiet --disable-pip-version-check
    & $Vpy -m pip install -r requirements.txt --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) {
        Fail "Dependency installation failed."
        Write-Host "  Most common cause: no internet connection. Check your network and re-run setup."
        exit 1
    }
    Ok "Core dependencies installed."

    # 4. NotebookLM extras (optional) -----------------------------------------
    if (-not $NoNotebookLM) {
        Step "Installing NotebookLM extras (optional)..."
        & $Vpy -m pip install -r requirements-notebooklm.txt --quiet --disable-pip-version-check
        if ($LASTEXITCODE -ne 0) {
            Warn "NotebookLM extras failed - the app still works; NotebookLM sync will be disabled."
        } else {
            Ok "NotebookLM CLI installed."
            # Sign-in uses a browser already on the student's system: a
            # Chrome/Edge sign-in window, or — for any other installed browser
            # (Firefox, Brave, ...) — a one-time local import of that browser's
            # Google session. No browser is ever downloaded unless the student
            # explicitly opts in (NOTEBOOKLM_LOGIN_BROWSER=chromium).
            Ok "Sign-in will use a browser already on this computer — no extra download needed."
        }
    } else {
        Warn "Skipping NotebookLM extras (-NoNotebookLM). Transcription works fully without it."
    }

    # 5. ASR model -------------------------------------------------------------
    Step "Checking the Shenava ASR model (~140 MB download if missing)..."
    & $Vpy (Join-Path $Root "scripts\download_models.py")
    if ($LASTEXITCODE -ne 0) {
        Fail "Model download failed."
        Write-Host "  Check your internet connection, or download manually from:"
        Write-Host "  https://huggingface.co/Reza2kn/Shenava-Koochik-v1.5-RNNT-sherpa-onnx"
        exit 1
    }

    # 6. ffmpeg ------------------------------------------------------------------
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
        Warn "ffmpeg not found. WAV/MP3/FLAC/OGG recordings work without it."
        Warn "For M4A/MP4/WebM recordings install ffmpeg:  winget install ffmpeg"
    } else {
        Ok "ffmpeg found."
    }

    Write-Host ""
    Write-Host "============================================"
    Ok "Setup complete!"
    Write-Host ""
    Write-Host "  To start the app:  double-click  run.bat"
    Write-Host "  Your browser will open at http://127.0.0.1:8000"
    Write-Host ""
    exit 0
}
catch {
    Write-Host ""
    Fail "Unexpected error: $($_.Exception.Message)"
    exit 1
}