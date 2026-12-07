# Exécutable Windows autonome (sans Python sur le poste cible) : dist\ygpu-desktop.exe
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
python -m venv .build-venv
& .build-venv\Scripts\pip.exe install --quiet "pyinstaller>=6,<7" .
& .build-venv\Scripts\pyinstaller.exe --noconfirm --onefile --windowed --name ygpu-desktop --paths . install\launch.py
Write-Host "Exécutable : $root\dist\ygpu-desktop.exe (ygpu-desktop.exe --headless pour le mode service)"
