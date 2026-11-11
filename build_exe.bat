@echo off
title Compilar Descargador CMF
cd /d "%~dp0"

echo ============================================================
echo   Compilando DescargadorCMF.exe
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo [X] No se encontro Python.
  echo     Instalalo desde python.org marcando "Add Python to PATH".
  pause
  exit /b 1
)

echo [1/3] Instalando dependencias...
python -m pip install --quiet --disable-pip-version-check -r requirements.txt pyinstaller
if errorlevel 1 (
  echo [X] Fallo la instalacion de dependencias.
  pause
  exit /b 1
)

echo [2/3] Empaquetando (esto tarda 2-4 minutos)...
python -m PyInstaller DescargadorCMF.spec --noconfirm --clean
if errorlevel 1 (
  echo [X] Fallo el empaquetado.
  pause
  exit /b 1
)

echo [3/3] Listo.
echo.
echo   El ejecutable quedo en:  dist\DescargadorCMF.exe
echo   Es un solo archivo: se puede copiar y repartir tal cual.
echo.
pause
