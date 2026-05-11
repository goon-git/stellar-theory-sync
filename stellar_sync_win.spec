# stellar_sync_win.spec
# ---------------------
# PyInstaller spec file for Windows.
# Produces a single-folder build packaged into a zip for distribution.
#
# Usage (from the project folder in a Windows terminal):
#   pyinstaller stellar_sync_win.spec
#
# In GitHub Actions this is run automatically — see .github/workflows/build.yml

import os
import shutil
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# ── Locate ffmpeg ─────────────────────────────────────────────────────────────
# On GitHub Actions, ffmpeg is installed via a setup step and on PATH.
# Locally on Windows it may be in a variety of places; PATH fallback handles it.
FFMPEG_PATH  = shutil.which("ffmpeg")
FFPROBE_PATH = shutil.which("ffprobe")

if not FFMPEG_PATH:
    raise RuntimeError(
        "ffmpeg not found on PATH.\n"
        "Install from https://ffmpeg.org/download.html and add to PATH."
    )
if not FFPROBE_PATH:
    # Try same directory as ffmpeg
    FFPROBE_PATH = os.path.join(os.path.dirname(FFMPEG_PATH), "ffprobe.exe")
    if not os.path.isfile(FFPROBE_PATH):
        raise RuntimeError(
            f"ffprobe not found. Expected alongside ffmpeg at {FFPROBE_PATH}."
        )

print(f"[stellar_sync_win.spec] Bundling ffmpeg  from: {FFMPEG_PATH}")
print(f"[stellar_sync_win.spec] Bundling ffprobe from: {FFPROBE_PATH}")

# ── Hidden imports ────────────────────────────────────────────────────────────
hidden_imports = (
    collect_submodules("librosa")
    + collect_submodules("soundfile")
    + collect_submodules("scipy")
    + collect_submodules("scipy.signal")
    + collect_submodules("sklearn")
    + collect_submodules("numba")
    + [
        "soundfile",
        "scipy.signal",
        "scipy._lib.array_api_compat.numpy.fft",
        "sklearn.utils._cython_blas",
        "sklearn.neighbors.typedefs",
        "sklearn.neighbors._typedefs",
        "sklearn.utils._weight_vector",
        "pkg_resources.py2_warn",
        "tkinter",
        "tkinter.filedialog",
        "PIL._tkinter_finder",
    ]
)

# ── Data files ────────────────────────────────────────────────────────────────
datas = (
    collect_data_files("librosa")
    + collect_data_files("soundfile")
)

# ── Analysis ──────────────────────────────────────────────────────────────────
a = Analysis(
    ["sync_gui.py"],
    pathex=["."],
    binaries=[
        (FFMPEG_PATH,  "."),
        (FFPROBE_PATH, "."),
    ],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "IPython",
        "jupyter",
        "notebook",
        "sphinx",
        "pytest",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StellarTheorySync",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,                  # no console window
    disable_windowed_traceback=False,
    icon=None,                      # set to "icon.ico" if you create one
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="StellarTheorySync",
)
