# SPDX-License-Identifier: GPL-2.0-only
"""The driver is the released one, with the changes in t2fan.patch and no more."""

import hashlib
import re
import subprocess
import unittest
from pathlib import Path

DRIVER = Path(__file__).resolve().parent.parent / "driver"
SOURCE = (DRIVER / "SOURCE.md").read_text()


class TestDriverSource(unittest.TestCase):
    def test_every_change_is_in_the_patch(self):
        recorded = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", SOURCE))
        released = subprocess.run(["patch", "-s", "-R", "-o", "-", str(DRIVER / "applesmc.c"),
                                   str(DRIVER / "t2fan.patch")], capture_output=True, check=True)
        for name, data in (("applesmc.c", released.stdout),
                           ("module-version.h", (DRIVER / "module-version.h").read_bytes())):
            self.assertEqual(hashlib.sha256(data).hexdigest(), recorded[name], name)

    def test_the_version_names_the_release(self):
        release = re.search(r"release ([\d.]+),", SOURCE).group(1)
        self.assertIn(f"'\"{release}+t2fan", (DRIVER / "Kbuild").read_text())

    def test_the_authors_notices_are_kept(self):
        text = (DRIVER / "applesmc.c").read_text()
        for author in ("2007 Nicolas Boichat", "2010 Henrik Rydberg", "2019 Paul Pawlowski"):
            self.assertIn(f"Copyright (C) {author}", text)


if __name__ == "__main__":
    unittest.main()
