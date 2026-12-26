@echo off
chcp 65001 >nul
title Interruptor CentinelaYouTube (Segundo Plano)
setlocal

:: Auto-elevacion UAC requerida por Windows para modificar la tarea programada CentinelaYouTube
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$taskName = 'CentinelaYouTube';" ^
  "$wd = 'E:\DEVELOPER\AI\FACTORY SOFTWARE\TESTING\bot_llamadas_telegram';" ^
  "$vbs = Join-Path $wd 'ejecutar_centinela_oculto.vbs';" ^
  "$t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue;" ^
  "if (-not $t) { Write-Host 'ERROR: No se encontro la tarea programada CentinelaYouTube.' -ForegroundColor Red; exit 2 }" ^
  "$curExec = ($t.Actions | Select-Object -First 1).Execute;" ^
  "if ($curExec -notmatch 'wscript') {" ^
  "  $act = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument ('//B //Nologo \"' + $vbs + '\"') -WorkingDirectory ($wd + '\');" ^
  "  Set-ScheduledTask -TaskName $taskName -Action $act | Out-Null;" ^
  "  Write-Host '  [OK] Tarea convertida a MODO OCULTO (sin ventana negra cada 15 min).' -ForegroundColor Cyan;" ^
  "  $t = Get-ScheduledTask -TaskName $taskName;" ^
  "}" ^
  "if ($t.State -eq 'Disabled') {" ^
  "  Enable-ScheduledTask -TaskName $taskName | Out-Null;" ^
  "  Write-Host '';" ^
  "  Write-Host '============================================================' -ForegroundColor Green;" ^
  "  Write-Host '  [ ACTIVO ]  CentinelaYouTube ENCENDIDO (Segundo Plano)' -ForegroundColor Green;" ^
  "  Write-Host '  Se ejecuta oculto cada 15 min SIN mostrar ventana negra.' -ForegroundColor Gray;" ^
  "  Write-Host ('  Log: ' + (Join-Path $wd 'centinela_oculto.log')) -ForegroundColor DarkGray;" ^
  "  Write-Host '============================================================' -ForegroundColor Green;" ^
  "} else {" ^
  "  Disable-ScheduledTask -TaskName $taskName | Out-Null;" ^
  "  Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'centinela_youtube\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };" ^
  "  Write-Host '';" ^
  "  Write-Host '============================================================' -ForegroundColor Yellow;" ^
  "  Write-Host '  [ APAGADO ]  CentinelaYouTube DESACTIVADO' -ForegroundColor Yellow;" ^
  "  Write-Host '  No volvera a correr hasta que vuelvas a usar este interruptor.' -ForegroundColor Gray;" ^
  "  Write-Host '============================================================' -ForegroundColor Yellow;" ^
  "}"

echo.
pause
