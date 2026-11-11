# -*- mode: python ; coding: utf-8 -*-
"""
Receta de PyInstaller para generar DescargadorCMF.exe (un solo archivo).

Se usa desde build_exe.bat, o a mano con:
    pyinstaller DescargadorCMF.spec --noconfirm
"""

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    # Estos archivos viajan DENTRO del .exe y se leen vía sys._MEIPASS
    datas=[
        ('interfaz.html', '.'),
        ('descargar_memorias_cmf.py', '.'),
        ('descargar_eeff_cmf.py', '.'),
        ('buscador_cmf.py', '.'),
        ('ejemplo_emisores.csv', '.'),
    ],
    hiddenimports=['bs4', 'soupsieve', 'requests', 'charset_normalizer', 'idna', 'certifi',
                   'difflib', 'unicodedata'],
    hookspath=[],
    runtime_hooks=[],
    # tkinter NO se excluye: lo usa el boton "Examinar..." (selector nativo de carpetas)
    excludes=['matplotlib', 'numpy', 'pandas', 'PIL', 'PySide6', 'PyQt5'],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='DescargadorCMF',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,          # deja visible la ventana con el log del servidor
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icono.ico',
    version='version_exe.txt',
)
