@echo off
title Hospital Management System - WhatsApp Bridge
echo ========================================================
echo   HOSPITAL MANAGEMENT SYSTEM (HMS)
echo   Starting Local WhatsApp Web Bridge (Port 3000)...
echo ========================================================
echo.
cd /d "%~dp0"
if exist "whatsapp_bridge" cd /d "%~dp0whatsapp_bridge"
if not exist node_modules (
    echo [Setup] Installing WhatsApp Bridge Node dependencies...
    call npm install
)
node server.js
pause
