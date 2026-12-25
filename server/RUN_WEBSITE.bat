@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title FLEX SOLVER - Local Website

echo ==========================================
echo             FLEX SOLVER
echo ==========================================
echo.
where py >nul 2>nul
if not errorlevel 1 (
  set "PYTHON=py -3"
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo Python is not installed or not added to PATH.
    echo Install Python 3.11+ from https://www.python.org/downloads/
    echo Select "Add Python to PATH" during installation.
    pause
    exit /b 1
  )
  set "PYTHON=python"
)

rem Keep user database and session key in the persistent data folder.
if not exist "data" mkdir "data"
set "FLEX_DATA_DIR=%CD%\data"

echo Checking/installing required packages...
%PYTHON% -m pip install --upgrade pip
%PYTHON% -m pip install -r requirements-web.txt
if errorlevel 1 (
  echo.
  echo Package installation failed. Check your internet connection and Python installation.
  pause
  exit /b 1
)
echo.
echo Starting FLEX SOLVER...
echo Local address: http://127.0.0.1:5000
echo Admin password: use the existing password from your original bot configuration.
echo Keep this window open while using the website.
echo Press Ctrl+C to stop the server.
echo.
%PYTHON% webapp.py
if errorlevel 1 (
  echo.
  echo FLEX SOLVER stopped with an error. Send a screenshot of this window.
)
pause
