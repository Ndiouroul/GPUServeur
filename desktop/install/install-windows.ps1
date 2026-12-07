# Installe Y-GPU Desktop pour l'utilisateur courant (aucun droit administrateur requis).
#   powershell -ExecutionPolicy Bypass -File install\install-windows.ps1            → application + raccourci
#   powershell -ExecutionPolicy Bypass -File install\install-windows.ps1 -Service   → + démarrage à l'ouverture de session
param([switch]$Service)
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $env:LOCALAPPDATA "ygpu-desktop"
$py = (Get-Command py -ErrorAction SilentlyContinue)
if ($py) { & py -3 -m venv "$dest\venv" } else { & python -m venv "$dest\venv" }
& "$dest\venv\Scripts\pip.exe" install --quiet --upgrade "$src"
$exe = "$dest\venv\Scripts\ygpu-desktop.exe"
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Programs")) "Y-GPU Desktop.lnk"))
$lnk.TargetPath = $exe; $lnk.Description = "Ordinateur interne au service de Y-GPU"; $lnk.Save()
if ($Service) {
  $action = New-ScheduledTaskAction -Execute "$dest\venv\Scripts\ygpu-desktop-service.exe"
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
  $settings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
  Register-ScheduledTask -TaskName "Y-GPU Desktop" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
  Start-ScheduledTask -TaskName "Y-GPU Desktop"
  Write-Host "Service démarré à chaque ouverture de session."
}
Write-Host "Installé. Ouvrez « Y-GPU Desktop » depuis le menu Démarrer et collez le jeton fourni par Y-GPU."
