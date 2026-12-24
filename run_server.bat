@echo off
title NVR SOC CENTER - Web Server
color 0b
echo ==============================================================================
echo           HE THONG QUAN LY GIAM SAT NVR DAHUA TAP TRUNG (SOC CENTER)
echo ==============================================================================
echo.
echo [*] Dang khoi chay FastAPI Server tai dia chi: http://localhost:8001
echo [*] Truy cap trong mang LAN qua IP may chu:      http://^<IP-MAY-CHU^>:8001
echo [*] Tai khoan quan tri duoc cau hinh trong file .env (mac dinh: superadmin)
echo.
echo Nhan CTRL + C de dung server bat cu luc nao.
echo ==============================================================================
echo.

python -m uvicorn src.main:app --host 0.0.0.0 --port 8001
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Khong the khoi chay. Vui long kiem tra Python va moi truong ao.
    pause
)

