@echo off
chcp 65001 >nul
cd /d "%~dp0"
title funkSTONKS – fertige Version bauen

rem Builds a version that runs without Python: dist\funkSTONKS\funkSTONKS.exe
rem plus folder. Hand over the whole "dist\funkSTONKS" folder (as a ZIP);
rem the recipient starts funkSTONKS.exe, the browser opens, the database is
rem created next to the EXE. None of the builder's data is included.
rem The PyInstaller options live in funkstonks\release.py - GitHub builds the
rem releases with the same call (.github\workflows\build.yml).

set "PY=py"
where py >nul 2>nul || set "PY=python"
if not exist ".venv\Scripts\python.exe" (
    %PY% -m venv .venv || (echo Python fehlt - von python.org installieren. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements-build.txt || (echo PyInstaller konnte nicht installiert werden. & pause & exit /b 1)
".venv\Scripts\python.exe" -m funkstonks.release build || (echo Build fehlgeschlagen. & pause & exit /b 1)
echo.
echo Fertig: dist\funkSTONKS\funkSTONKS.exe  (den Ordner dist\funkSTONKS als ZIP weitergeben)
pause
