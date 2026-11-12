param(
  [Parameter(Mandatory=$true)][string]$Python,
  [Parameter(Mandatory=$true)][string]$EnvFile,
  [string]$TaskName = 'PsycodeAgent'
)
$ErrorActionPreference = 'Stop'
$Python = (Resolve-Path $Python).Path
$EnvFile = (Resolve-Path $EnvFile).Path
$User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$Launcher = Join-Path (Split-Path $EnvFile) 'start-agent.ps1'
# El .env y el launcher quedan bajo la cuenta con acceso al micrófono, en un directorio privado.
icacls (Split-Path $EnvFile) /inheritance:r /grant:r "${User}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
$EscapedPython = $Python.Replace("'", "''")
$EscapedEnv = $EnvFile.Replace("'", "''")
@"
`$env:PSYCODE_ENV_FILE = '$EscapedEnv'
& '$EscapedPython' -m psycode_agent supervise
exit `$LASTEXITCODE
"@ | Set-Content -Path $Launcher -Encoding UTF8
$Action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -File `"$Launcher`""
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Write-Output "Configurado $TaskName para $User. Verificar el micrófono con diagnose antes de habilitar captura institucional."
