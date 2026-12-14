@echo off
title NVR SOC CENTER - Web Server
color 0b
echo ==============================================================================
echo           HE THONG QUAN LY GIAM SAT NVR DAHUA TAP TRUNG (SOC CENTER)
echo ==============================================================================
echo.
echo [*] Dang khoi chay FastAPI Server tai dia chi: http://localhost:3000
echo [*] Tai khoan Super Admin mac dinh:
echo     - Username: superadmin
echo     - Password: SuperAdmin@Secure2026!
echo.
echo Nhan CTRL + C de dung server bat cu luc nao.
echo ==============================================================================
echo.

python -m uvicorn src.main:app --host 0.0.0.0 --port 8001
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Khong the khoi chay. Vui long kiem tra Python va moi truong ao.
    pause
)

