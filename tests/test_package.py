# SPDX-License-Identifier: GPL-2.0-only
"""The package holds what it should, and its versions agree."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
FILES = {
    "./usr/sbin/t2fan",
    "./usr/lib/t2fan/driver/applesmc.c",
    "./usr/lib/t2fan/driver/compat.h",
    "./usr/lib/t2fan/driver/Kbuild",
    "./usr/lib/t2fan/driver/module-version.h",
    "./usr/lib/systemd/system/t2fan.service",
    "./usr/lib/systemd/system/t2fan-watch.service",
    "./usr/lib/systemd/system/mbpfan.service.d/t2fan.conf",
    "./usr/share/doc/t2fan/README.md", "./usr/share/doc/t2fan/SOURCE.md",
    "./usr/share/doc/t2fan/changelog",
    "./usr/share/doc/t2fan/copyright",
    "./usr/share/lintian/overrides/t2fan",
    "./usr/share/man/man8/t2fan.8",
}


def needs(program):   # on GitHub a program that is missing is a failure
    return unittest.skipUnless(shutil.which(program) or os.environ.get("CI"), f"needs {program}")


@needs("dh")
class TestPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory()
        cls.source = Path(cls.work.name, "t2fan")
        shutil.copytree(HERE, cls.source, ignore=shutil.ignore_patterns(".git", "*.deb"))
        built = subprocess.run(["make", "-s", "deb"], cwd=cls.source, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, timeout=300)
        if built.returncode:
            raise AssertionError(built.stdout)
        cls.deb = next(cls.source.glob("t2fan_*_all.deb"))

    @classmethod
    def tearDownClass(cls):
        cls.work.cleanup()

    def test_it_holds_exactly_its_files_and_all_are_roots(self):
        out = subprocess.run(["dpkg-deb", "-c", str(self.deb)], capture_output=True, text=True,
                             check=True).stdout.splitlines()
        self.assertEqual({line.split()[-1].removesuffix(".gz") for line in out
                          if not line.startswith("d")}, FILES)
        self.assertEqual([line for line in out if "root/root" not in line], [])

    def test_it_brings_what_it_needs_and_takes_no_other_fan_program_beside_it(self):
        for field, names in (("Depends", "gcc, kmod, make, mbpfan"), ("Conflicts", "macfanctld, t2fanrd")):
            out = subprocess.run(["dpkg-deb", "-f", str(self.deb), field], capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), names)

    @needs("lintian")
    def test_lintian_finds_nothing(self):
        got = subprocess.run(["lintian", "--display-info", "--display-experimental", "--pedantic", "--fail-on",
                              "error,warning,info,pedantic,experimental", str(self.deb)],
                             capture_output=True, text=True, timeout=300)
        self.assertEqual((got.returncode, got.stdout), (0, ""))


class TestVersions(unittest.TestCase):
    def test_the_command_the_changelog_and_the_manual_agree(self):
        version = re.search(r"^VERSION=(\S+)$", (HERE / "src/t2fan.sh").read_text(), re.M).group(1)
        self.assertIn(f"t2fan ({version}) ", (HERE / "debian/changelog").read_text())
        self.assertIn(f'"t2fan {version}"', (HERE / "man/t2fan.8").read_text())


class TestTheInstallThatPeopleRead(unittest.TestCase):
    def test_the_readme_installs_with_apt_from_the_owners_repository(self):
        owner = re.search(r"^Homepage: https://github\.com/([^/]+)/", (HERE / "debian/control").read_text(), re.M).group(1)
        readme = (HERE / "README.md").read_text()
        self.assertEqual(re.findall(r"```sh\n(.*?)```", readme, re.S)[0].splitlines(),
                         [f"sudo add-apt-repository ppa:{owner}/t2fan", "sudo apt update", "sudo apt install t2fan"])
        self.assertEqual(set(re.findall(r"ppa:\S+", readme)), {f"ppa:{owner}/t2fan"})


if __name__ == "__main__":
    unittest.main()
