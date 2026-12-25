@echo off
chcp 65001 > nul
cd /d "%~dp0"
if exist "dist\风暴之城-总督之手.exe" (
    start "" "dist\风暴之城-总督之手.exe"
) else (
    .venv\Scripts\python.exe run_advisor.py --mode qt
)
