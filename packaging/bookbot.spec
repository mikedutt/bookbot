# PyInstaller recipe for the portable one-file app.  Build:  pyinstaller packaging/bookbot.spec
# PyInstaller can't cross-compile: run this on Windows to get Bookbot.exe.
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root)],
    datas=[(str(root / "bookbot" / "static"), "bookbot/static")],
    hiddenimports=collect_submodules("uvicorn") + collect_submodules("bookbot"),
    excludes=["tkinter", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="Bookbot",
    console=True,  # the window shows the address and is how you quit; also needed for pipeline commands
    upx=False,     # UPX-packed exes trip antivirus scanners more often
)
