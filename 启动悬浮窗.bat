@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动《风暴之城》桌面置顶悬浮窗 HUD...
".venv\Scripts\python.exe" run_advisor.py --mode hud
pause
