import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LaptopIOTests(unittest.TestCase):
    def test_laptop_controls_stay_off_usb_and_hardware_progress(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is required')
        completed = subprocess.run(
            [node, '--test', str(ROOT / 'tests' / 'test_laptop_io.mjs')],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
