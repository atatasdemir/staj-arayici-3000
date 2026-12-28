# -*- mode: python ; coding: utf-8 -*-
# Single-file (--onefile) build -> dist/internhunt.exe
#   uv run --group build pyinstaller internhunt.spec --noconfirm --clean

from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH)
package = root / "src" / "internhunt"

# Unpacked under sys._MEIPASS; see config.assets_dir().
datas = [
    (str(package / "templates"), "internhunt/templates"),
    (str(package / "static"), "internhunt/static"),
]
example_config = root / "config.example.yaml"
if example_config.is_file():
    datas.append((str(example_config), "internhunt"))
# internhunt.__version__ reads the version from the package metadata.
datas += copy_metadata("internhunt")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.lifespan.on",
    # Adapters are imported by name at runtime (sources.ADAPTERS), so
    # PyInstaller's import scan cannot find them.
    *(
        f"internhunt.sources.{module.stem}"
        for module in sorted((package / "sources").glob("*.py"))
        if module.stem != "__init__"
    ),
]

a = Analysis(
    [str(root / "scripts" / "pyinstaller_entry.py")],
    pathex=[str(root / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="internhunt",
    console=True,
    upx=False,
)
