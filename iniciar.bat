@echo off
title Descargador CMF
cd /d "%~dp0"
echo Verificando dependencias...
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo.
  echo No se pudo instalar las dependencias. Revisa que Python este instalado.
  pause
  exit /b 1
)
python app.py
pause
