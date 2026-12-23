"""Starting with Windows, tried out in a temporary folder instead of the real Startup folder."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import startup
from jarvis.config import ROOT


class StartupTest(unittest.TestCase):
    def test_turning_it_on_and_off(self):
        with tempfile.TemporaryDirectory(prefix="jarvis test & 'quotes' ") as folder:
            link = Path(folder) / "Jarvis.lnk"
            with mock.patch.object(startup, "SHORTCUT", link):
                self.assertFalse(startup.is_on())
                startup.set_on(True)
                self.assertTrue(startup.is_on())
                read = ("$l = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK);"
                        "$l.TargetPath; $l.Arguments; $l.WorkingDirectory")
                found = subprocess.run(["powershell.exe", "-NoProfile", "-Command", read], capture_output=True, text=True,
                                       env={**startup.os.environ, "LINK": str(link)}, timeout=20).stdout.split("\n")
                target, arguments, workplace = (line.strip() for line in found[:3])
                self.assertEqual((Path(target).name, arguments, Path(workplace)), ("pythonw.exe", "-m jarvis --quietly", ROOT))
                self.assertTrue(Path(target).exists())
                startup.set_on(False)
                self.assertFalse(startup.is_on())
                startup.set_on(False)  # already off

    def test_real_folder_exists(self):
        self.assertTrue(startup.SHORTCUT.parent.is_dir())


if __name__ == "__main__":
    unittest.main()