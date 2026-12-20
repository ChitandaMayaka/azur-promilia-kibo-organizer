# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir specification for Azur Promilia Kibo Auto-Organizer (Portable)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).resolve()

datas = []
binaries = []
hiddenimports = [
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr",
    "pythonnet",
    "clr_loader",
    "yaml",
    "mss",
    "mss.windows",
    "PIL._tkinter_finder",
]

# Collect RapidOCR ONNX models, dictionaries, and config
for pkg in ("rapidocr_onnxruntime",):
    p_datas, p_bins, p_hidden = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_hidden

# Collect ONNXRuntime native DLLs
binaries += collect_dynamic_libs("onnxruntime")
datas += collect_data_files("onnxruntime")

# Collect pywebview WebView2Loader.dll / Microsoft.Web.WebView2.*.dll + clr_loader / pythonnet DLLs
for pkg in ("webview", "clr_loader", "pythonnet"):
    p_datas, p_bins, p_hidden = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_hidden

# Deduplicate hiddenimports while preserving order
hiddenimports = list(dict.fromkeys(hiddenimports))

# Exclude heavy unrelated scientific / GUI frameworks to keep portable zip compact
excludes = [
    "matplotlib",
    "scipy",
    "pandas",
    "torch",
    "torchvision",
    "torchaudio",
    "tensorflow",
    "sklearn",
    "scikit-learn",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "wx",
    "IPython",
    "jupyter",
    "notebook",
    "pytest",
    "sphinx",
]

icon_path = ROOT / "assets" / "app_icon.ico"

a = Analysis(
    [str(ROOT / "gui.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="KiboOrganizer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # Keep UPX disabled to minimize false positives from antivirus engines
    console=False,  # Clean GUI executable (no black console window)
    disable_windowed_traceback=True,  # Never block headless runners with modal Win32 MessageBox
    uac_admin=True,  # Always launch elevated so Win32 SendInput works with admin game client
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_path) if icon_path.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="KiboOrganizer",
)
