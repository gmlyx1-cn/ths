@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   A股短线监控终端 (方案B · 15:10 收盘同花顺自选同步)
echo ============================================================
python scripts\sync_ths_watchlist.py
echo [INFO] 正在根据最新自选池重建盘后快照...
python scripts\build_snapshot.py
if errorlevel 1 (
    python scripts\build_snapshot.py --demo
)
echo [OK] 收盘同步完成！同步载荷已写入 data\watchlist_sync_payload.json
pause
