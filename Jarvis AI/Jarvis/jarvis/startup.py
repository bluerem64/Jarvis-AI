"""Starting together with Windows: a shortcut in the person's Startup folder, where they can also remove it themselves."""

import os
import sys
from pathlib import Path

from . import win
from .config import ROOT

SHORTCUT = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/Jarvis.lnk"
QUIETLY = "--quietly"  # start without showing the panel


def is_on() -> bool:
    return SHORTCUT.exists()


def set_on(on: bool) -> None:
    if on:
        win.make_shortcut(str(SHORTCUT), str(Path(sys.executable).with_name("pythonw.exe")), f"-m jarvis {QUIETLY}", str(ROOT))
    else:
        SHORTCUT.unlink(missing_ok=True)
