@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   A股短线监控终端 (方案B · 早盘快照生成)
echo ============================================================
python scripts\build_snapshot.py
if errorlevel 1 (
    echo [WARN] 实时联网抓取部分受限，自动以离线降级快照模式补齐...
    python scripts\build_snapshot.py --demo
)
echo [OK] 快照已更新，正在用 Edge 打开 V3 终端...
start msedge "%~dp0frontend\index.html"
pause
