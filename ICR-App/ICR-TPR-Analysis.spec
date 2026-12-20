# PyInstaller build recipe for the standalone ICR / TPR Analysis app.
#
# Build (from the repository root, with requirements + pyinstaller installed):
#     pyinstaller ICR-App/ICR-TPR-Analysis.spec --noconfirm
#
# Result: dist/ICR-TPR-Analysis/ICR-TPR-Analysis.exe (plus its _internal folder).
# Zip the whole dist/ICR-TPR-Analysis folder to hand it out.
#
# A folder build (not --onefile) is used on purpose: it starts in about a
# second instead of unpacking ~100 MB on every launch, and antivirus
# scanners flag it far less often.

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

APP_DIR = os.path.abspath(SPECPATH)
NAME = "ICR-TPR-Analysis"

datas = [(os.path.join(APP_DIR, "assets"), "assets")]
hiddenimports = []

# Dash loads its JavaScript bundles and component packages at runtime;
# collect them explicitly in addition to the contributed PyInstaller hooks.
for package in ("dash", "plotly"):
    datas += collect_data_files(package)
hiddenimports += collect_submodules("dash")

a = Analysis(
    [os.path.join(APP_DIR, "app.py")],
    pathex=[APP_DIR],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        # Large optional packages the app does not use.
        "tkinter",
        "matplotlib",
        "IPython",
        "notebook",
        "pytest",
        "kaleido",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    icon=os.path.join(APP_DIR, "assets", "favicon.ico"),
    # Keep the console: it shows the address and closing it stops the app.
    console=True,
    upx=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
