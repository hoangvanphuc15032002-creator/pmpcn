@echo off
title NVR SOC CENTER - Background Worker (arq)
color 0a
echo ==============================================================================
echo             TIEN TRINH QUET NEN TU DONG NVR & TELEGRAM ALERT (ARQ)
echo ==============================================================================
echo.
echo [*] Dang khoi chay tien trinh arq worker...
echo [*] Yeu cau Redis server dang chay tai 127.0.0.1:6379
echo.
python -m arq src.worker.WorkerSettings
pause

