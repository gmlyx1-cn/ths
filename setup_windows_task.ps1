# ==============================================================================
# 注册 Windows 定时任务（如不用 WorkBuddy 本地定时任务，也可作为原生保底）：
# - 每个交易日 08:25（盘前）构建快照
# - 每个交易日 15:10（盘后）自动读取同花顺自选股并刷新快照
# 用法：在 PowerShell 中运行 .\setup_windows_task.ps1
# ==============================================================================
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python).Source
$BuildScript = Join-Path $ProjectDir "scripts\build_snapshot.py"
$SyncScript  = Join-Path $ProjectDir "scripts\sync_ths_watchlist.py"

$ActionMorning = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$BuildScript`"" -WorkingDirectory $ProjectDir
$ActionClose   = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$SyncScript`"" -WorkingDirectory $ProjectDir

$TriggerMorning = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 08:25AM
$TriggerClose   = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 03:10PM

Register-ScheduledTask -TaskName "AShareTerminal_Morning" -Action $ActionMorning -Trigger $TriggerMorning -Description "A股短线终端每日08:25盘前行情资讯快照" -Force
Register-ScheduledTask -TaskName "AShareTerminal_CloseSyncTHS" -Action $ActionClose -Trigger $TriggerClose -Description "A股短线终端每日15:10自动读取同花顺自选股" -Force

Write-Host "[OK] 已成功注册 08:25 盘前快照 与 15:10 同花顺自选同步定时任务！" -ForegroundColor Green
