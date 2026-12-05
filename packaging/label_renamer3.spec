# PyInstaller spec for Slide Label Renamer 3 (used by build_mac.sh and
# build_windows.ps1 — run those rather than this file directly).
#
# Expects, next to this file, prepared by the build script:
#   build/runtime/   a small Java runtime (made with jlink)
#   build/bftools/   bioformats_package.jar and logback.xml
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

HERE = Path(SPECPATH)
ROOT = HERE.parent
BUILD = HERE / "build"
NAME = "Slide Label Renamer 3"

# rapidocr adds its own folder to sys.path and imports its parts by name
# (e.g. "ch_ppocr_v3_det"), so its .py files must be there as real files,
# along with its models and config; collect_submodules pulls in what they use.
datas = collect_data_files("rapidocr_onnxruntime", include_py_files=True)
datas += [(str(BUILD / "bftools"), "bftools")]
binaries = collect_dynamic_libs("onnxruntime")
hidden = collect_submodules("rapidocr_onnxruntime") + ["PIL._tkinter_finder", "pyclipper",
                                                       "shapely", "shapely.geometry", "yaml"]

a = Analysis(
    [str(ROOT / "label_renamer3.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["matplotlib", "pandas", "scipy", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

icon = HERE / ("icon.icns" if sys.platform == "darwin" else "icon.ico")
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,                    # no terminal window
    icon=str(icon) if icon.exists() else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(icon) if icon.exists() else None,
        bundle_identifier="edu.lab.slidelabelrenamer3",
        info_plist={
            "CFBundleShortVersionString": "3.0",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
