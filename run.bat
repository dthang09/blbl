@echo off
title BiliDownloader Launcher
cd /d "%~dp0"

echo =======================================================
echo               BiliDownloader Launcher
echo =======================================================
echo.

echo [1/3] Kiem tra va tao moi truong ao Python (venv)...
if not exist "venv" (
    echo Dang khoi tao moi truong ao venv...
    python -m venv venv
    if errorlevel 1 (
        echo [Loi] Khong the tao venv. Vui long kiem tra lai phien ban Python.
        pause
        exit /b
    )
)

echo.
echo [2/3] Kich hoat moi truong ao va cai dat thu vien...
call venv\Scripts\activate
python -m pip install --upgrade pip
pip install fastapi uvicorn yt-dlp websockets jinja2
if errorlevel 1 (
    echo [Loi] Cai dat cac thu vien bi loi.
    pause
    exit /b
)

echo.
echo [3/3] Dang khoi chay ung dung va mo trinh duyet...
start http://127.0.0.1:8000

python app.py
if errorlevel 1 (
    echo [Loi] Khong the khoi chay app.py.
    pause
)

pause
