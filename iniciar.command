#!/bin/bash
cd "$(dirname "$0")" || exit 1
echo "Verificando dependencias..."
python3 -m pip install --quiet --disable-pip-version-check -r requirements.txt
python3 app.py
