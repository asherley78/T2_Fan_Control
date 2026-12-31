# SPDX-License-Identifier: GPL-2.0-only
"""The t2fan command against a pretend Mac: a folder, and stand-in programs."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
COMMAND = HERE / "src/t2fan.sh"
KERNEL = "6.8.0-50-generic"
MBPFAN_CONF = """[general]
#min_fan1_speed = 2000	# put the *lowest* value

# temperature units in celcius
low_temp = 63			# if temperature is below this, fans will run at minimum speed
high_temp = 66			# if temperature is above this, fan speed will gradually increase
max_temp = 86			# if temperature is above this, fans will run at maximum speed
polling_interval = 1	# default is 1 seconds
"""
# The stand-ins keep what they were asked, and find what to answer, in ROOT.
PROGRAMS = {
    "systemctl": """echo "$*" >> ROOT/systemctl.log
case "$1" in
  is-active) case "$*" in *t2fan.service) state=$(cat ROOT/building) ;; *) state=$(cat ROOT/active) ;; esac
    echo "$state"; [ "$state" = active ] ;;
  is-enabled) cat ROOT/enabled ;;
  show) case "$*" in *--timestamp=unix*) echo "@$(cat ROOT/since)" ;; *sleep.target)
      printf 'ActiveState=%s\\nActiveEnterTimestampMonotonic=0\\n\\nActiveState=inactive\\nActiveEnterTimestampMonotonic=%s\\n' "$(cat ROOT/active)" "$(cat ROOT/slept)" ;; *MainPID*) cat ROOT/pid ;; *NRestarts*) cat ROOT/restarts ;; *InvocationID*) cat ROOT/started ;; *) echo 0 ;; esac ;;
  stop) echo 0 > ROOT/pid ;;
  --quiet) [ "$2" != enable ] || [ ! -e ROOT/no-enable ] ;;
  reset-failed) rm -f ROOT/too-often ;;
  restart) [ ! -e ROOT/no-start ] && [ ! -e ROOT/too-often ] || exit 1
    case "$*" in *t2fan.service) mv ROOT/hidden-fan ROOT/sys/bus/acpi/drivers/applesmc/APP0001:00 ;; esac ;;
esac""",
    "make": """echo "$*" >> ROOT/make.log
env >> ROOT/make.env
[ ! -e ROOT/no-build ] || { echo "error: no such function"; exit 2; }
[ ! -e ROOT/slow-build ] || exit 124
for a in "$@"; do case "$a" in M=*) [ -e "${a#M=}/applesmc.c" ] && echo driver > "${a#M=}/applesmc_t2.ko" ;; esac; done""",
    # As the chip does, it shows no fan while the kernel's own driver is there.
    "insmod": """[ ! -e ROOT/no-load ] && [ ! -e ROOT/sys/module/applesmc_t2 ] || exit 1
mkdir -p ROOT/sys/module/applesmc_t2
[ -e ROOT/sys/module/applesmc ] || [ ! -e ROOT/hidden-fan ] ||
  mv ROOT/hidden-fan ROOT/sys/bus/acpi/drivers/applesmc/APP0001:00""",
    # The kernel's own driver can be removed only once it has finished starting.
    "rmmod": """echo "$*" >> ROOT/rmmod.log
[ "$1" != applesmc ] || [ "$(grep -cx applesmc ROOT/rmmod.log)" -gt 3 ] || exit 1
rm -rf "ROOT/sys/module/$1" """,
    "journalctl": 'case "$*" in "-b "*MESSAGE_ID=*_PID=1*) cat ROOT/kills ;; --sync) touch ROOT/synced ;; *) [ ! -e ROOT/synced ] || cat ROOT/journal ;; esac',
    "uname": "cat ROOT/kernel",
    "id": "echo 0",
    "stat": """case "$*" in *%Z*|*%U*) exec /usr/bin/stat "$@" ;; esac; cat ROOT/owners""",   # and complains without it, as for a missing file
    "udevadm": "",
    # Its file is open to root alone, as anybody who can open one can lock it.
    "flock": """case "$*" in
  9) [ -e /dev/fd/9 ] && ls -l ROOT/run/t2fan.lock | cut -c1-10 >> ROOT/locks
    [ ! -e ROOT/as-it-locks ] || . ROOT/as-it-locks ;;
  *) [ -e /dev/fd/9 ] && [ ! -e ROOT/changing ] ;;
esac""",
    # Keeps each length, runs what a test wants done then, and ends the watch at its last.
    "sleep": """echo "$1" >> ROOT/naps; n=$(($(wc -l < ROOT/naps)))
[ ! -e ROOT/nap-$n ] || . ROOT/nap-$n
[ "$n" != "$(cat ROOT/last-nap)" ] || kill $PPID""",
    "gcc-13": "",
    "timeout": 'echo "$1" >> ROOT/timeout.log; shift; exec "$@"',
}


class Mac:
    def __init__(self, model="Macmini8,1", loaded=True, kernel=KERNEL):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.write("sys/class/dmi/id/product_name", model)
        self.write("sys/class/dmi/id/sys_vendor", "Apple Inc.")
        self.write("etc/mbpfan.conf", MBPFAN_CONF)
        self.write("active", "active")
        self.write("building", "active")
        self.write("enabled", "enabled")
        self.write("slept", 0)
        self.write("pid", 0)
        self.write("restarts", 0)
        self.write("started", "one")
        self.write("since", 9999999999)
        (self.root / "journal").touch()
        (self.root / "kills").touch()
        (self.root / "run/t2fan").mkdir(parents=True)
        self.write("last-nap", 0)
        self.write("owners", "0 755\n0 644")
        self.write(f"lib/modules/{kernel}/build/Makefile", "")
        for name in ("applesmc.c", "Kbuild"):
            self.write(f"usr/lib/t2fan/driver/{name}", name)
        acpi = self.root / "sys/bus/acpi/drivers/applesmc"
        acpi.mkdir(parents=True)
        self.fan = acpi / "APP0001:00" if loaded else self.root / "hidden-fan"
        self.add_fan(self.fan, 1, "Exhaust")
        self.write("sys/class/hwmon/hwmon3/name", "coretemp")
        for n, (label, value) in enumerate((("Package id 0", 63000), ("Core 0", 61000),
                                            ("Core 1", 58000)), 1):
            self.write(f"sys/class/hwmon/hwmon3/temp{n}_label", label)
            self.write(f"sys/class/hwmon/hwmon3/temp{n}_input", value)
            self.write(f"sys/class/hwmon/hwmon3/temp{n}_crit", 100000)
        self.write("kernel", kernel)
        for name, text in PROGRAMS.items():
            self.write(f"bin/{name}", "#!/bin/sh\n" + text.replace("ROOT", str(self.root)))
            (self.root / "bin" / name).chmod(0o755)
        # The command itself, with every path in this folder.
        text = re.sub(r"(?<![\w/.-])/(?=(?:sys|etc|lib|usr/lib|var|proc|run|home|tmp)/)", f"{self.root}/",
                      COMMAND.read_text())
        self.write("t2fan", text.replace("\nPATH=", f"\nPATH={self.root}/bin:", 1))

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if str(value).endswith("\n") else f"{value}\n")

    @staticmethod
    def add_fan(folder, n, label):
        folder.mkdir(parents=True, exist_ok=True)
        for name, value in (("label", label), ("input", 2620), ("min", 1700), ("max", 4400),
                            ("output", 2600), ("manual", 1)):
            (folder / f"fan{n}_{name}").write_text(f"{value}\n")

    def read(self, name):
        path = self.root / name
        return path.read_text() if path.exists() else ""

    def builds(self):
        return len(self.read("make.log").splitlines())

    def run(self, *args, **env):
        return subprocess.run(["sh", str(self.root / "t2fan"), *args], capture_output=True,
                              text=True, env=dict(os.environ, **env), timeout=120)


# A run on GitHub is no run by root, so there it would be a failure.
NOT_AS_ROOT = unittest.skipIf(os.geteuid() == 0 and not os.environ.get("CI"), "root may do what this needs refused")


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform != "linux":
            raise unittest.SkipTest("the command needs Linux's own programs")

    def mac(self, *args, **kwargs):
        mac = Mac(*args, **kwargs)
        self.addCleanup(mac.dir.cleanup)
        return mac


class TestStatus(Case):
    def test_it_is_laid_out_in_five_parts(self):
        mac = self.mac()
        mac.write(f"var/lib/t2fan/{KERNEL}/applesmc_t2.ko", "driver")
        shown = [line[:18].strip() for line in mac.run().stdout.splitlines()]
        self.assertEqual(shown, ["Fan", "Fan 1", "Run By", "", "Temperature", "Processor", "Each Core", "",
                                 "Settings", "Temperatures", "Least Speed", "Rising", "Full Speed", "File", "",
                                 "Service", "mbpfan", "Since", "Restarted", "Driver", "Built For", "",
                                 "Mac", "Model", "Linux", "t2fan"])
        self.assertRegex(mac.run().stdout, rf"Built For +Linux {KERNEL}\n")

    def test_it_shows_the_fan_the_temperature_and_the_settings(self):
        got = self.mac().run()
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        out = got.stdout
        for text in ("2,620 RPM, 34% of its range (1,700 to 4,400), Exhaust",
                     "mbpfan, asking for 2,600 RPM", "63 C at its hottest, its limit is 100 C",
                     "61 58 C", "Standard", "below 63 C", "from 66 C", "from 86 C",
                     "running, starts with the Mac", "Macmini8,1, with the T2 chip", KERNEL):
            self.assertIn(text, out)

    def test_it_notices_a_sleep(self):
        mac = self.mac()
        self.assertNotIn("Slept", mac.run().stdout)
        mac.write("slept", 5000000)
        self.assertIn("sudo systemctl restart mbpfan", mac.run().stdout)

    def test_every_fan_is_shown(self):
        mac = self.mac("MacBookPro16,1")
        mac.add_fan(mac.fan, 2, "Right")
        mac.add_fan(mac.fan, 10, "Left")
        self.assertEqual(re.findall(r"^  Fan (\d+)", mac.run("status").stdout, re.M),
                         ["1", "2", "10"])

    def test_a_fan_under_its_least_speed_is_at_none_of_its_range(self):
        mac = self.mac()
        (mac.fan / "fan1_input").write_text("1600\n")
        self.assertIn("1,600 RPM, 0% of its range", mac.run().stdout)

    def test_it_says_why_apple_has_the_fan(self):
        mac = self.mac()
        (mac.fan / "fan1_manual").write_text("0\n")
        for enabled, active, why in (("disabled", "inactive", "you chose auto"),
                                     ("enabled", "failed", "mbpfan has failed"),
                                     ("enabled", "active", "mbpfan is running but has not taken it (if that lasts: sudo systemctl restart mbpfan)"),
                                     ("enabled", "activating", "mbpfan is starting"),
                                     ("enabled", "deactivating", "mbpfan is stopped"),
                                     ("enabled", "inactive", "mbpfan is stopped")):
            mac.write("enabled", enabled)
            mac.write("active", active)
            self.assertIn(f"Apple's own control: {why}", mac.run().stdout)

    def test_it_says_why_there_is_no_driver(self):
        mac = self.mac(loaded=False)
        self.assertIn("not known without a driver: the driver is not loaded", mac.run().stdout)
        mac.write("var/lib/t2fan/6.8.0-1-generic/build.log", "another kernel's")
        self.assertIn("the driver is not loaded", mac.run().stdout)
        makefile = mac.root / f"lib/modules/{KERNEL}/build/Makefile"
        makefile.unlink()
        self.assertIn("not known without a driver: Kernel headers are missing", mac.run().stdout)
        makefile.write_text("")
        mac.write(f"var/lib/t2fan/{KERNEL}/build.log", "error")
        self.assertIn("the driver did not build", mac.run().stdout)
        mac.write("building", "activating")
        self.assertIn("the driver is being built", mac.run().stdout)
        self.assertIn("the kernel's applesmc driver found no fan",
                      self.mac("Macmini6,1", loaded=False).run().stdout)
        other = self.mac("X1", loaded=False)
        other.write("sys/class/dmi/id/sys_vendor", "LENOVO")
        self.assertIn("this is not a Mac", other.run().stdout)

    def test_recovery_mode_is_a_reason_of_its_own(self):
        for line, there in (("ro recovery nomodeset", True), ("recovery", True), ("ro quiet x=recovery recovery-x", False)):
            mac = self.mac(loaded=False)
            mac.write("proc/cmdline", line)
            self.assertEqual("without a driver: Linux was started in recovery mode" in mac.run().stdout, there, line)
            self.assertEqual("at the next usual start of the Mac" in mac.run("check").stdout, there, line)
        mac = self.mac()
        mac.write("proc/cmdline", "ro recovery")
        got = mac.run("cooler")
        self.assertEqual((got.returncode, mac.read("etc/mbpfan.conf")), (1, MBPFAN_CONF))
        self.assertIn("recovery mode", got.stderr)

    def test_unreadable_files_are_said_so(self):
        mac = self.mac()
        (mac.fan / "fan1_input").write_text("\n")
        for f in (mac.root / "sys/class/hwmon/hwmon3").glob("temp*"):
            f.unlink()
        got = mac.run()
        self.assertIn("speed not readable", got.stdout)
        self.assertIn("temperature not readable", got.stdout)
        self.assertEqual(got.stderr, "")


    def test_only_the_processors_sensors_count(self):
        mac = self.mac()
        mac.write("sys/class/hwmon/hwmon4/name", "nvme")
        mac.write("sys/class/hwmon/hwmon4/temp1_input", 99000)
        self.assertRegex(mac.run().stdout, r"Processor +63 C at its hottest")

    def test_a_figure_the_file_does_not_give_is_mbpfans_own(self):
        rows = r"Temperatures +(.+)\n +Least Speed +below (\d+) C\n +Rising +from (\d+) C\n +Full Speed +from (\d+) C\n"
        mac = self.mac()
        for text, shown in (("[general]\n", ("Standard", "63", "66", "86")),
                            ("[general]\nlow_temp = 0\nhigh_temp = 70\n", ("Your Own", "63", "70", "86")),
                            ("[general]\nlow_temp = 50\nhigh_temp = 0\nmax_temp = 75\n", ("Your Own", "50", "66", "75"))):
            mac.write("etc/mbpfan.conf", text)
            self.assertEqual(re.search(rows, mac.run().stdout).groups(), shown)

    def test_a_fan_that_nothing_runs_is_said_so(self):
        mac = self.mac()
        mac.write("active", "failed")
        self.assertIn("nothing, so it stays at this speed: sudo t2fan auto", mac.run().stdout)

    def test_a_systemd_that_does_not_answer_is_said_so(self):
        mac = self.mac()
        for name in ("active", "enabled"):
            (mac.root / name).unlink()
        got = mac.run()
        self.assertEqual(got.returncode, 0)
        self.assertRegex(got.stdout, r"Run By +not readable")
        self.assertIn("not known, as systemd does not answer", got.stdout)
        (mac.fan / "fan1_manual").write_text("0\n")
        self.assertIn("Apple's own control: systemd does not say why", mac.run().stdout)


class TestStatusForAProgram(Case):
    def status(self, mac):
        got = mac.run("status", "--json")
        self.assertEqual((got.returncode, got.stderr, got.stdout.count("\n")), (0, "", 1))
        return json.loads(got.stdout)

    def test_it_says_everything(self):
        mac = self.mac("MacBookPro16,1")
        mac.add_fan(mac.fan, 2, "Right")
        fan = {"fan": 1, "name": "Exhaust", "run_by": "mbpfan", "least": 1700, "most": 4400,
               "speed": 2620, "target": 2600}
        self.assertEqual(self.status(mac), {
            "t2fan": re.search(r"^VERSION=(\S+)$", COMMAND.read_text(), re.M).group(1),
            "model": "MacBookPro16,1", "linux": KERNEL, "mode": "standard",
            "low": 63, "high": 66, "max": 86,
            "fans": [fan, dict(fan, fan=2, name="Right")],
            "temperature": 63, "limit": 100, "faults": [], "hour": None, "events": []})

    def test_the_mode(self):
        mac = self.mac()
        for args, mode in ((("cooler",), "cooler"), (("set", "55", "60", "80"), "set"), (("standard",), "standard")):
            mac.run(*args)
            self.assertEqual(self.status(mac)["mode"], mode)
        mac.run("auto")
        mac.write("enabled", "disabled")
        mac.write("active", "inactive")
        got = self.status(mac)
        self.assertEqual((got["mode"], got["fans"][0]["run_by"], got["faults"]), ("auto", "apple", []))

    def test_what_is_wrong_is_a_fault(self):
        mac = self.mac()
        (mac.fan / "fan1_label").write_text('a "b" \\ c\x07\n')
        (mac.fan / "fan1_input").write_text("\n")
        for f in (mac.root / "sys/class/hwmon/hwmon3").glob("temp*"):
            f.unlink()
        mac.write("active", "failed")
        mac.write("slept", 5)   # no matter to an mbpfan that is not running
        got = self.status(mac)
        self.assertEqual(got["fans"][0]["name"], 'a "b" \\ c')
        self.assertEqual((got["fans"][0]["speed"], got["temperature"], got["limit"]), (None, None, None))
        self.assertEqual([f.split(",")[0] for f in got["faults"]],
                         ["the speed of fan 1 is not readable", "nothing runs fan 1",
                          "the temperature is not readable"])
        (mac.fan / "fan1_manual").write_text("0\n")
        self.assertIn("fan 1 is with Apple's own control: mbpfan has failed (see: journalctl -u mbpfan)",
                      self.status(mac)["faults"])
        (mac.fan / "fan1_manual").write_text("\n")
        self.assertIn("what runs fan 1 is not readable", self.status(mac)["faults"])
        mac.write("active", "active")
        self.assertIn("the Mac has slept since mbpfan started, so it may have old temperatures or an old speed",
                      self.status(mac)["faults"])

    def test_without_a_driver(self):
        got = self.status(self.mac(loaded=False))
        self.assertEqual(got["fans"], [])
        self.assertEqual(got["faults"], ["the driver is not loaded (see: journalctl -u t2fan)"])


class TestWatch(Case):
    def watch(self, mac, naps):
        (mac.root / "naps").unlink(missing_ok=True)
        mac.write("last-nap", naps)
        got = mac.run("watch")
        self.assertEqual(got.stderr, "")
        return got.stdout.splitlines()

    def frozen(self, mac, pid=None):
        """A process to stand for an mbpfan that no longer finishes a round."""
        process = subprocess.Popen(["sleep", "60"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        mac.write("pid", process.pid if pid is None else pid)
        mac.write(f"proc/{process.pid}/status", "Name:\tmbpfan\nvoluntary_ctxt_switches:\t7\n"
                  "nonvoluntary_ctxt_switches:\t1")
        return process

    def test_the_log_has_each_change_once_and_no_mere_speeds(self):
        mac = self.mac()
        mac.write("nap-3", f"echo 3000 > '{mac.fan}/fan1_input'; echo 3000 > '{mac.fan}/fan1_output'; "
                  f"echo 70000 > '{mac.root}/sys/class/hwmon/hwmon3/temp1_input'")
        mac.write("nap-8", f"echo 0 > '{mac.fan}/fan1_manual'")
        lines = [json.loads(line) for line in self.watch(mac, 40)]
        self.assertEqual([line["fans"][0]["run_by"] for line in lines], ["mbpfan", "apple"])

    def test_the_log_has_a_line_when_mbpfan_has_started_again(self):
        mac = self.mac()
        mac.write("nap-8", f"echo two > '{mac.root}/started'")
        self.assertEqual(len(self.watch(mac, 40)), 2)

    def sentences(self, mac, change):
        mac.write("nap-3", change)
        return [line for line in self.watch(mac, 14) if not line.startswith("{")]

    def test_the_log_says_what_the_settings_were_and_are(self):
        conf = "'{}/etc/mbpfan.conf'"
        standard, auto = "Standard (63, 66, 86)", "Apple's own control"
        for change, was, now in (
                (f"sed -i.old s/=.63/=50/ {conf}", standard, "Your Own (50, 66, 86)"),
                (f"sed -i.old s/interval.=.1/interval=5/ {conf}", standard, f"{standard}, polling_interval 5"),
                (f"printf 'max_fan1_speed = 7200\\nmin_fan2_speed = 0\\n' >> {conf}", standard,
                 f"{standard}, max_fan1_speed 7200"),
                # mbpfan goes by the last of two lines, and by its own figure for a 0.
                (f"sed -i.old '/^polling/s/$/\\nmax_fan1_speed = 5000\\nmax_fan1_speed = 7200\\n"
                 f"polling_interval = 5\\npolling_interval = 0/' {conf}", standard, f"{standard}, max_fan1_speed 7200"),
                ("echo disabled > '{}/enabled'", standard, auto)):
            mac = self.mac()
            self.assertEqual(self.sentences(mac, change.format(mac.root)),
                             [f"The settings changed from {was} to {now}."])
        mac = self.mac()
        mac.write("enabled", "disabled")
        self.assertEqual(self.sentences(mac, f"echo enabled > '{mac.root}/enabled'"),
                         [f"The settings changed from {auto} to {standard}."])

    def test_the_log_says_nothing_of_a_line_that_mbpfan_does_not_read(self):
        mac = self.mac()
        self.assertEqual(self.sentences(
            mac, "printf '# low_temp = 40\\nmin_fan_speed = 2000\\nmaxi_fan1_speed = 7\\n[other]\\nlow_temp = 40\\n' "
                 f">> '{mac.root}/etc/mbpfan.conf'"), [])

    def test_a_change_that_is_put_back_is_not_in_the_log(self):
        mac = self.mac()
        mac.write("run/t2fan.lock", "")
        conf = mac.root / "etc/mbpfan.conf"
        mac.write("nap-10", f"cp '{conf}.old' '{conf}'; rm '{mac.root}/changing'")
        self.assertEqual(self.sentences(mac, f"touch '{mac.root}/changing'; sed -i.old s/=.63/=50/ '{conf}'"), [])

    def test_without_its_lock_nothing_is_changed(self):
        mac = self.mac()
        (mac.root / "run/t2fan.lock").mkdir(parents=True)
        got = mac.run("cooler")
        self.assertEqual((got.returncode, mac.read("etc/mbpfan.conf")), (1, MBPFAN_CONF))
        self.assertIn("t2fan.lock could not be used", got.stderr)

    def test_a_change_made_as_the_watch_restarts_is_in_the_log(self):
        mac = self.mac()
        self.watch(mac, 1)
        mac.run("cooler")
        self.assertEqual([line for line in self.watch(mac, 8) if line.startswith("The")],
                         ["The settings changed from Standard (63, 66, 86) to Cooler (50, 55, 75)."])
        self.assertEqual([line for line in self.watch(mac, 8) if line.startswith("The")], [])

    def test_after_a_change_the_log_has_the_status_too(self):
        mac = self.mac()
        mac.write("nap-3", f"echo polling_interval = 5 >> '{mac.root}/etc/mbpfan.conf'")
        self.assertEqual([line[:3] for line in self.watch(mac, 40)], ['{"t', "The", '{"t'])

    def test_each_of_many_changes_is_in_the_log(self):
        mac = self.mac()
        self.watch(mac, 1)
        for words in (["cooler"], ["cooler"], ["set", "55", "60", "80"]):
            mac.run(*words)
        conf = mac.root / "etc/mbpfan.conf"
        conf.write_text(conf.read_text().replace("= 80", "= 81"))   # by hand, just before a command
        mac.run("standard")
        got = [line for line in self.watch(mac, 2) if line.startswith("The")]
        self.assertEqual(got, [f"The settings changed from {was} to {now}." for was, now in (
            ("Standard (63, 66, 86)", "Cooler (50, 55, 75)"), ("Cooler (50, 55, 75)", "Your Own (55, 60, 80)"),
            ("Your Own (55, 60, 80)", "Your Own (55, 60, 81)"), ("Your Own (55, 60, 81)", "Standard (63, 66, 86)"))])

    def test_a_change_to_auto_is_in_the_log(self):
        mac = self.mac()
        self.watch(mac, 1)
        mac.write("bin/systemctl", mac.read("bin/systemctl") +
                  f"[ \"$1 $2\" != '--quiet disable' ] || echo disabled > '{mac.root}/enabled'")
        mac.run("auto")
        mac.write("enabled", "enabled")
        mac.run("standard")
        got = [line for line in self.watch(mac, 1) if line.startswith("The")]
        self.assertEqual(got, ["The settings changed from Standard (63, 66, 86) to Apple's own control.",
                               "The settings changed from Apple's own control to Standard (63, 66, 86)."])

    def test_a_change_just_before_auto_is_in_the_log(self):
        """By hand, or by another command that auto waited for."""
        for when in ("before", "as-it-locks"):
            mac = self.mac()
            self.watch(mac, 1)
            mac.write("bin/systemctl", mac.read("bin/systemctl") +
                      f"[ \"$1 $2\" != '--quiet disable' ] || echo disabled > '{mac.root}/enabled'")
            mac.write(when, f"sed -i s/=.63/=50/ '{mac.root}/etc/mbpfan.conf'")
            if when == "before":
                subprocess.run(["sh", str(mac.root / when)], check=True)
            mac.run("auto")
            self.assertEqual(mac.read("run/t2fan/changes").splitlines(),
                             ["The settings changed from Standard (63, 66, 86) to Your Own (50, 66, 86).",
                              "The settings changed from Your Own (50, 66, 86) to Apple's own control."])

    def test_a_change_by_a_command_is_in_the_log_at_the_next_look(self):
        mac = self.mac()
        mac.write("nap-1", f"echo 'The settings changed.' > '{mac.root}/run/t2fan/changes'")
        self.assertIn("The settings changed.", self.watch(mac, 2))

    def test_without_the_watch_the_command_writes_its_change_itself(self):
        mac = self.mac()
        shutil.rmtree(mac.root / "run/t2fan")
        mac.write("bin/logger", f"#!/bin/sh\necho \"$*\" >> '{mac.root}/logged'")
        (mac.root / "bin/logger").chmod(0o755)
        mac.run("cooler")
        self.assertEqual(mac.read("logged"),
                         "-t t2fan The settings changed from Standard (63, 66, 86) to Cooler (50, 55, 75).\n")

    def test_nobody_sees_half_a_record(self):
        mac = self.mac()
        mac.write("bin/mv", f"""#!/bin/sh
echo "${{2##*/}}" >> "{mac.root}/moved"
exec /bin/mv "$@" """)
        (mac.root / "bin/mv").chmod(0o755)
        self.services(mac, [(100, 1, 1, 1, 1)])
        self.assertEqual(sorted(set(mac.read("moved").splitlines())), ["events", "hour", "settings"])

    def test_the_status_has_the_last_hours_figures(self):
        mac = self.mac()
        mac.add_fan(mac.fan, 2, "Right")
        (mac.fan / "fan2_input").write_text("\n")
        self.watch(mac, 1)
        self.assertIsNone(json.loads(mac.run("status", "--json").stdout)["hour"])
        fans = " 0 null null null null 1 {} {} 2 null 0"
        lines = ["2026-01-02T03:00:00Z 60 0" + fans.format(900, 0), "2026-01-02T03:00:30Z 0 0" + fans.format("null", 0)]
        lines += ["2026-01-02T03:01:00Z 100 1" + fans.format(10000, 1)] * 20
        lines += ["2026-01-02T03:20:00Z 70 0" + fans.format(2000, 0)] * 97
        mac.write("run/t2fan/readings", "\n".join(lines))
        self.watch(mac, 1)
        hour = json.loads(mac.run("status", "--json").stdout)["hour"]
        self.assertEqual(hour.pop("from"), "2026-01-02T03:00:00Z")
        self.assertRegex(hour.pop("to"), r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        hour.pop("services")
        self.assertEqual(hour, {"temperature": {"low": 60, "high": 100, "average": 75}, "minutes_at_max": 10, "fans": [
            {"fan": 1, "low": 900, "high": 10000, "minutes_at_full": 10},
            {"fan": 2, "low": None, "high": None, "minutes_at_full": 0}]})
        self.assertEqual(mac.read("run/t2fan/readings"), "")

    @staticmethod
    def service_uses(mac, service, spent, current, **memory):
        group = f"sys/fs/cgroup/system.slice/{service}.service"
        mac.write(f"{group}/cpu.stat", f"usage_usec {spent}\nuser_usec 1")
        mac.write(f"{group}/memory.current", current)
        mac.write(f"{group}/memory.stat", "\n".join(f"{name} {value}" for name, value in memory.items()))

    def test_a_reading_has_what_each_service_uses_without_the_file_cache(self):
        mac = self.mac()
        mac.write("proc/uptime", "3600.75 7000.10")
        self.service_uses(mac, "mbpfan", 5000000000, 3000000, anon=1, file=1500000, shmem=100000, slab_reclaimable=200000)
        self.service_uses(mac, "t2fan-watch", 70, 5000, file=9000, shmem=0, slab_reclaimable=0)
        self.watch(mac, 1)
        self.assertEqual(mac.read("run/t2fan/readings").split()[3:8], ["3600", "5000000000", "1400000", "70", "0"])

    def services(self, mac, readings):
        """The services' figures of an hour that ends with these: the uptime, then the time used and the bytes held by mbpfan and the watch."""
        lines = ["2026-01-02T03:00:00Z 60 0 " + " ".join(map(str, one)) + " 1 1700 0" for one in readings]
        mac.write("run/t2fan/readings", "\n".join(lines[:1] * (119 - len(lines)) + lines))
        self.watch(mac, 1)
        return json.loads(mac.run("status", "--json").stdout)["hour"]["services"]

    def test_the_hour_has_what_each_service_used(self):
        mac = self.mac()
        mac.write("restarts", 3)
        mac.write("kills", "mbpfan.service\nanother.service\nmbpfan.service")
        self.assertEqual(self.services(mac, [(100, 1000000, 1048576, 0, 2097152), (200, 3000000, 3145728, 500000, 4194304),
                                             (300, 5000000, 1572864, 1000000, 4194304)]), [
            {"service": "mbpfan", "mb": None, "most": 3.0, "cpu": 2.0, "restarts": 3, "killed": 2},
            {"service": "t2fan-watch", "mb": None, "most": 4.0, "cpu": 0.5, "restarts": 3, "killed": 0}])

    def test_the_hour_has_the_memory_held_at_its_end(self):
        mac = self.mac()
        mac.write("proc/uptime", "400.00 1.00")
        self.service_uses(mac, "mbpfan", 6000000, 1572864, file=0)
        held = self.services(mac, [(300, 5000000, 3145728, 0, 0)])[0]
        self.assertEqual((held["mb"], held["most"], held["cpu"]), (1.5, 3.0, 1.0))

    def test_a_service_started_again_in_the_hour_never_makes_a_wild_figure(self):
        # Its count begins again at nothing: 1 s, then 2 s used in 200 s.
        again = self.services(self.mac(), [(100, 90000000, 1, 0, 1), (200, 1000000, 1, 0, 1), (300, 3000000, 1, 0, 1)])[0]
        self.assertEqual(again["cpu"], 1.5)

    def test_a_figure_that_cannot_be_read_is_null_and_never_a_nought(self):
        mac = self.mac()
        mac.write("restarts", "")
        (mac.root / "kills").unlink()
        nothing = {"mb": None, "most": None, "cpu": None, "restarts": None, "killed": None}
        self.assertEqual(self.services(mac, [("null",) * 5]),
                         [{"service": name, **nothing} for name in ("mbpfan", "t2fan-watch")])

    def test_a_service_that_was_down_counts_only_what_it_used(self):
        down = self.services(self.mac(), [(100, 0, 1, 0, 1), (200, "null", "null", 0, 1), (300, 2000000, 1048576, 0, 1)])[0]
        self.assertEqual((down["cpu"], down["most"]), (1.0, 1.0))

    def test_an_hour_that_is_empty_is_none(self):
        mac = self.mac()
        mac.write("run/t2fan/hour", "")
        self.assertIsNone(json.loads(mac.run("status", "--json").stdout)["hour"])

    def test_a_reading_is_written_whole_so_one_cut_short_leaves_no_half_line(self):
        mac = self.mac()
        mac.write("bin/tail", f"""[ -z "$(/usr/bin/tail -c 1 '{mac.root}/run/t2fan/readings' 2>/dev/null)" ] || echo >> '{mac.root}/halves'
exec /usr/bin/tail "$@" """)
        (mac.root / "bin/tail").chmod(0o755)
        self.watch(mac, 13)
        self.assertEqual(len(mac.read("run/t2fan/readings").splitlines()), 3)
        self.assertEqual(mac.read("halves"), "")

    def test_a_reading_says_when_the_mac_is_hot_and_the_fan_at_full_speed(self):
        for heat, asked, end in ((85000, 3959, "85 0 null null null null null 1 2620 0"),
                                 (86000, 3960, "86 1 null null null null null 1 2620 1")):
            mac = self.mac()
            mac.write("sys/class/hwmon/hwmon3/temp1_input", heat)
            (mac.fan / "fan1_output").write_text(f"{asked}\n")
            self.watch(mac, 1)
            self.assertEqual(mac.read("run/t2fan/readings").split(maxsplit=1)[1].strip(), end)

    def test_the_status_has_what_the_services_said(self):
        mac = self.mac()
        self.assertEqual(json.loads(mac.run("status", "--json").stdout)["events"], [])
        mac.write("journal", "2026-01-02T03:04:05+0000 t2fan[12]: mbpfan failed (signal). The \"fan\" is back.\n"
                  "2026-01-02T03:04:00+0000 t2fan[9]:   [FAIL] Kernel headers are missing")
        self.assertNotIn("events", self.watch(mac, 1)[0])
        self.assertEqual(json.loads(mac.run("status", "--json").stdout)["events"], [
            {"at": "2026-01-02T03:04:05Z", "what": 'mbpfan failed (signal). The "fan" is back.'},
            {"at": "2026-01-02T03:04:00Z", "what": "[FAIL] Kernel headers are missing"}])

    def test_the_log_has_a_line_every_hour(self):
        self.assertEqual(len(self.watch(self.mac(), 722)), 2)

    def test_an_mbpfan_that_does_nothing_is_ended(self):
        mac = self.mac()
        process = self.frozen(mac)
        self.assertEqual([line for line in self.watch(mac, 5) if "ended" in line],
                         ["mbpfan has done nothing for 10 seconds, so it is ended and started again."])
        self.assertEqual(process.wait(timeout=5), -9)

    def test_an_mbpfan_that_starts_later_is_watched_at_once(self):
        mac = self.mac()
        process = self.frozen(mac, pid=0)
        mac.write("nap-1", f"echo {process.pid} > '{mac.root}/pid'")
        self.watch(mac, 5)
        self.assertEqual(process.wait(timeout=5), -9)

    def test_a_long_pause_that_was_asked_for_is_waited_for(self):
        mac = self.mac()
        process = self.frozen(mac)
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("polling_interval = 1", "polling_interval = 20"))
        self.assertEqual(len(self.watch(mac, 10)), 1)
        self.assertIsNone(process.poll())

    def stopped(self, mac, naps):
        """What the watch says as it stops mbpfan for its settings, once."""
        said = [line for line in self.watch(mac, naps) if "is stopped" in line]
        self.assertEqual(len(said), 1)
        self.assertEqual(mac.read("systemctl.log").splitlines().count("stop mbpfan.service"), 1)
        return said[0]

    def test_no_setting_makes_the_watch_wait_for_long(self):
        mac = self.mac()
        process = self.frozen(mac)
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("polling_interval = 1", "polling_interval = 1000"))
        self.assertEqual(self.stopped(mac, 12), "mbpfan has done nothing for 50 seconds, so it is stopped until its "
                         f"settings are put right. In {mac.root}/etc/mbpfan.conf, polling_interval is 1000, but mbpfan "
                         "must look every 20 seconds or sooner.")
        self.assertEqual(process.wait(timeout=5), -9)

    def test_no_setting_keeps_the_fan_slow_on_a_hot_mac(self):
        for was, now, why in (("max_temp = 86", "max_temp = 860", "max_temp is 860, but from 90 C"),
                              ("max_temp = 86", "max_temp = " + "9" * 30, "max_temp is 999999999, but from 90 C"),
                              ("polling_interval = 1\t", "max_temp = 300\n", "max_temp is 300, but from 90 C"),
                              ("polling_interval = 1\t", "max_fan1_speed = 44000\n",
                               "max_fan1_speed is 44000, but no fan takes a speed of 16384 or more"),
                              ("polling_interval = 1\t", "max_fan1_speed = 1700\n",
                               "max_fan1_speed is 1700, but the full speed of fan 1 is 4400")):
            mac = self.mac()
            process = self.hot(mac, 1700)
            mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace(was, now))
            said = self.stopped(mac, 14)
            self.assertIn("no sign of full speed on a hot Mac for 10 seconds, so it is stopped", said)
            self.assertIn(why, said)
            self.assertEqual(process.wait(timeout=5), -9)

    def test_a_setting_that_is_not_safe_does_no_harm_on_a_cool_mac(self):
        mac = self.mac()
        process = self.hot(mac, 1700)
        mac.write("sys/class/hwmon/hwmon3/temp2_input", 89000)
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("max_temp = 86", "max_temp = 95"))
        self.assertFalse([line for line in self.watch(mac, 14) if "stopped" in line])
        self.assertIsNone(process.poll())
        self.assertIn("max_temp is 95, but from 90 C", mac.run().stdout)

    @NOT_AS_ROOT
    def test_settings_the_watch_cannot_read_are_mbpfans_own(self):
        """The watch and mbpfan have no right to a file that another user has closed."""
        for heat, ended in ((85000, False), (86000, True)):
            mac = self.mac()
            process = self.hot(mac, 1700)
            mac.write("sys/class/hwmon/hwmon3/temp2_input", heat)
            (mac.root / "etc/mbpfan.conf").chmod(0)
            said = self.watch(mac, 14)   # which complains of nothing
            self.assertEqual(any("hot Mac for 10 seconds, so it is ended and started again" in line for line in said), ended)
            self.assertEqual(process.poll() is not None, ended)
            self.assertEqual(mac.read("run/t2fan/readings").split()[2], "1" if ended else "0")
        mac = self.mac()
        self.assertEqual(self.sentences(mac, f"chmod 0 '{mac.root}/etc/mbpfan.conf'"),
                         ["The settings changed from Standard (63, 66, 86) to Not Known."])

    def test_a_pipe_in_the_place_of_the_settings_holds_nothing_up(self):
        mac = self.mac()
        conf = mac.root / "etc/mbpfan.conf"
        conf.unlink()
        os.mkfifo(conf)
        self.watch(mac, 7)
        why = f"{conf} is not safe: it is not a plain file of at most 64 KB, so t2fan does not read it"
        self.assertIn(why, json.loads(mac.run("status", "--json").stdout)["faults"])
        self.assertIn("nothing was changed, as ", mac.run("cooler").stderr)

    def test_settings_that_are_far_too_long_are_not_read(self):
        mac = self.mac()
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("86", "75") + "#" * 65536)
        got = json.loads(mac.run("status", "--json").stdout)
        self.assertEqual((got["max"], len(got["faults"])), (86, 1))

    def test_the_watch_gives_a_sign_of_life_while_systemd_waits_for_one(self):
        mac = self.mac()
        mac.write("bin/systemd-notify", f"#!/bin/sh\necho \"$*\" >> '{mac.root}/notified'")
        (mac.root / "bin/systemd-notify").chmod(0o755)
        self.watch(mac, 13)
        self.assertEqual(mac.read("notified"), "")
        mac.write("last-nap", 26)
        mac.run("watch", NOTIFY_SOCKET="/run/systemd/notify")
        self.assertEqual(mac.read("notified"), "WATCHDOG=1\n" * 3)

    def test_a_pause_written_with_a_zero_first_is_read(self):
        mac = self.mac()
        process = self.frozen(mac)
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("polling_interval = 1", "polling_interval = 08"))
        self.assertIn("mbpfan has done nothing for 25 seconds, so it is ended and started again.",
                      self.watch(mac, 9))
        self.assertEqual(process.wait(timeout=5), -9)

    def test_an_mbpfan_that_works_is_left_alone(self):
        mac = self.mac()
        process = self.frozen(mac)
        for n in range(1, 13):
            mac.write(f"nap-{n}", f"echo 'voluntary_ctxt_switches: {n}' > '{mac.root}/proc/{process.pid}/status'")
        self.assertEqual(len(self.watch(mac, 12)), 1)
        self.assertIsNone(process.poll())

    def hot(self, mac, asked):
        """An mbpfan that goes on with its rounds, on a Mac at 95 C."""
        process = self.frozen(mac)
        for n in range(1, 31):
            mac.write(f"nap-{n}", f"echo 'voluntary_ctxt_switches: {n}' > '{mac.root}/proc/{process.pid}/status'")
        mac.write("sys/class/hwmon/hwmon3/temp2_input", 95000)
        (mac.fan / "fan1_output").write_text(f"{asked}\n")
        return process

    def test_an_mbpfan_that_keeps_the_fan_slow_on_a_hot_mac_is_ended(self):
        mac = self.mac()
        process = self.hot(mac, 3959)
        self.assertIn("mbpfan has run fan 1 with no sign of full speed on a hot Mac for 10 seconds, "
                      "so it is ended and started again.", self.watch(mac, 10))
        self.assertEqual(process.wait(timeout=5), -9)

    def test_a_fan_on_a_hot_mac_that_gives_no_speed_is_not_trusted(self):
        for name in ("fan1_output", "fan1_max"):
            mac = self.mac()
            process = self.hot(mac, 4400)
            (mac.fan / name).write_text("\n")
            self.assertTrue(any("no sign of full speed" in line for line in self.watch(mac, 10)), name)
            self.assertEqual(process.wait(timeout=5), -9)

    def test_a_fan_that_a_failed_mbpfan_left_is_handed_back(self):
        for state, back in (("failed", "0\n"), ("inactive", "1\n"), ("activating", "1\n"), ("active", "1\n")):
            mac = self.mac()
            mac.write("active", state)
            self.watch(mac, 3)
            self.assertEqual((mac.fan / "fan1_manual").read_text(), back, state)
            if back == "0\n":   # once, and no more
                self.assertFalse([line for line in self.watch(mac, 9) if "has failed. The fan" in line])

    def test_a_fan_that_a_crash_left_is_handed_back_in_recovery_mode(self):
        for line, state, back in (("ro recovery", "inactive", "0\n"), ("ro recovery", "active", "1\n"), ("ro", "inactive", "1\n")):
            mac = self.mac()
            mac.write("proc/cmdline", line)
            mac.write("active", state)
            said = "mbpfan does not run in recovery mode. The fan is back with Apple's own control." in self.watch(mac, 3)
            self.assertEqual(((mac.fan / "fan1_manual").read_text(), said), (back, back == "0\n"), (line, state))

    @NOT_AS_ROOT
    def test_a_fan_the_chip_does_not_take_back_is_tried_again(self):
        mac = self.mac()
        mac.write("active", "failed")
        (mac.fan / "fan1_manual").chmod(0o444)
        mac.write("nap-8", f"chmod 644 '{mac.fan}/fan1_manual'")   # after the first five seconds of trying
        mac.write("last-nap", 14)
        got = mac.run("watch")
        self.assertIn("not back with Apple's own control: fan 1", got.stderr)
        self.assertIn("mbpfan has failed. The fan is back with Apple's own control.", got.stdout)
        self.assertEqual((mac.fan / "fan1_manual").read_text(), "0\n")

    def test_an_mbpfan_with_no_temperature_to_read_is_ended(self):
        mac = self.mac()
        process = self.hot(mac, 4400)
        shutil.rmtree(mac.root / "sys/class/hwmon/hwmon3")
        self.assertIn("mbpfan has run fan 1 with no temperature to read for 10 seconds, "
                      "so it is ended and started again.", self.watch(mac, 10))
        self.assertEqual(process.wait(timeout=5), -9)

    def test_a_fan_at_full_speed_on_a_hot_mac_is_left_alone(self):
        for asked, most, line in ((4300, 4400, ""), (3960, 4400, ""), (6500, 8100, ""), (3960, 4400, "max_fan1_speed = 3960"),
                                  (4400, 4400, "max_fan1_speed = 9000")):
            mac = self.mac()
            process = self.hot(mac, asked)
            (mac.fan / "fan1_max").write_text(f"{most}\n")
            mac.write("etc/mbpfan.conf", MBPFAN_CONF + line)
            self.assertEqual(len(self.watch(mac, 14)), 1, line)
            self.assertIsNone(process.poll())

    def test_a_mac_is_hot_from_the_max_that_was_set_and_0_is_mbpfans_own(self):
        for most, heat, ended in ((0, 85000, False), (0, 86000, True), (75, 74000, False), (75, 75000, True)):
            mac = self.mac()
            process = self.hot(mac, 1700)
            mac.write("sys/class/hwmon/hwmon3/temp2_input", heat)
            mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("max_temp = 86", f"max_temp = {most}"))
            self.assertEqual(any("so it is ended" in line for line in self.watch(mac, 14)), ended)
            self.assertEqual(process.poll() is not None, ended)

    def test_a_fan_that_mbpfan_is_still_speeding_up_is_left_alone(self):
        mac = self.mac()
        process = self.hot(mac, 1700)
        with (mac.root / "nap-2").open("a") as nap:
            nap.write(f"echo 4400 > '{mac.fan}/fan1_output'\n")
        self.assertEqual(len(self.watch(mac, 14)), 1)
        self.assertIsNone(process.poll())

    def test_a_slow_fan_that_mbpfan_does_not_run_is_no_matter(self):
        for readable in (True, False):
            mac = self.mac()
            process = self.hot(mac, 1700)
            (mac.fan / "fan1_manual").write_text("0\n")
            if not readable:
                shutil.rmtree(mac.root / "sys/class/hwmon/hwmon3")
            self.assertEqual(len(self.watch(mac, 14)), 1)
            self.assertIsNone(process.poll())

    def test_a_process_that_took_mbpfans_number_is_not_watched_for_long(self):
        mac = self.mac()
        other, process = self.frozen(mac), self.frozen(mac)
        mac.write("pid", other.pid)
        mac.write("nap-2", f"echo {process.pid} > '{mac.root}/pid'")   # the other has the old number
        self.watch(mac, 12)
        self.assertIsNone(other.poll())
        self.assertEqual(process.wait(timeout=5), -9)

    def test_only_mbpfan_is_ever_ended(self):
        mac = self.mac()
        process = self.frozen(mac)
        mac.write("nap-2", f"echo 1 > '{mac.root}/pid'")   # mbpfan is another process by now
        self.assertEqual(len(self.watch(mac, 12)), 1)
        self.assertIsNone(process.poll())


class TestSettings(Case):
    def test_cooler_changes_three_figures_and_nothing_else(self):
        mac = self.mac()
        got = mac.run("cooler")
        self.assertEqual(got.returncode, 0, got.stderr)
        want = (MBPFAN_CONF.replace("low_temp = 63", "low_temp = 50")
                .replace("high_temp = 66", "high_temp = 55").replace("max_temp = 86", "max_temp = 75"))
        self.assertEqual(mac.read("etc/mbpfan.conf"), want)
        self.assertIn("Cooler", mac.run().stdout)

    def test_standard_puts_mbpfans_own_file_back_exactly(self):
        mac = self.mac()
        mac.run("cooler")
        mac.run("standard")
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)
        self.assertEqual([p.name for p in (mac.root / "etc").iterdir()], ["mbpfan.conf"])

    def test_a_change_waits_for_one_that_another_is_making(self):
        for command in (("standard",), ("cooler",), ("set", "55", "60", "80"), ("auto",)):
            mac = self.mac()
            mac.run(*command)
            self.assertEqual(mac.read("locks"), "-rw-------\n", command)
        for command in ((), ("status",), ("status", "--json"), ("check",)):
            mac = self.mac()
            mac.run(*command)
            self.assertEqual(mac.read("locks"), "", command)

    def test_a_change_enables_and_restarts_mbpfan(self):
        mac = self.mac()
        mac.run("set", "55", "60", "80")
        log = mac.read("systemctl.log")
        self.assertIn("--quiet enable mbpfan.service", log)
        self.assertLess(log.index("reset-failed"), log.index("restart mbpfan.service"))
        self.assertIn("Your Own", mac.run().stdout)

    def test_a_change_brings_back_a_driver_removed_by_hand(self):
        for loaded, starts in ((False, 1), (True, 0)):
            for command in (("cooler",), ("set", "55", "60", "80")):
                mac = self.mac(loaded=loaded)
                got = mac.run(*command)
                self.assertEqual(got.returncode, 0)
                self.assertEqual("Adding the fan driver first." in got.stdout, not loaded)
                self.assertRegex(got.stdout, r"least speed below \d+ C, rising from \d+ C, full speed from \d+ C\.\n$")
                log = mac.read("systemctl.log")
                self.assertEqual(log.count("restart t2fan.service"), starts)
                self.assertGreater(log.index("restart mbpfan.service"), log.find("restart t2fan.service"))

    def test_an_mbpfan_that_ends_just_after_it_started_is_seen(self):
        mac = self.mac()
        mac.write("nap-1", f"echo 1 > '{mac.root}/restarts'")
        self.assertEqual(mac.run("cooler").returncode, 1)
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)

    def test_a_file_that_cannot_be_written_is_left_whole(self):
        mac = self.mac()
        mac.write("bin/mv", "exit 1")
        (mac.root / "bin/mv").chmod(0o755)
        self.assertIn("could not write", mac.run("cooler").stderr)
        self.assertEqual([(p.name, p.read_text()) for p in (mac.root / "etc").iterdir()], [("mbpfan.conf", MBPFAN_CONF)])
        (mac.root / "etc/mbpfan.conf").unlink()
        self.assertIn("etc/mbpfan.conf is missing", mac.run("cooler").stderr)

    def test_a_change_without_a_driver_to_add_changes_nothing(self):
        mac = self.mac(loaded=False)
        mac.write("no-start", "")
        for command in (("cooler",), ("set", "55", "60", "80")):
            self.assertIn("the fan driver could not be added, so the settings are as they were", mac.run(*command).stderr)
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)
        self.assertNotIn("mbpfan.service", mac.read("systemctl.log"))

    def test_a_change_is_put_back_even_if_it_is_interrupted(self):
        mac = self.mac()
        mac.write("restarts", 1)
        mac.write("nap-1", "for s in HUP INT TERM; do kill -$s $PPID; done")
        self.assertEqual(mac.run("cooler").returncode, 1)
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)

    def test_a_change_that_fails_puts_the_settings_back(self):
        for name, value in (("no-start", ""), ("active", "failed"), ("restarts", 1)):
            mac = self.mac()
            mac.write(name, value)
            got = mac.run("cooler")
            self.assertEqual(got.returncode, 1)
            self.assertIn("its settings are as they were", got.stderr)
            self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)
            log = mac.read("systemctl.log").splitlines()
            self.assertEqual([line for line in log if " enable" in line or line.split()[0] in ("restart", "stop")],
                             ["restart mbpfan.service"] * 2 if name != "active" else ["restart mbpfan.service", "stop mbpfan.service"])

    def test_a_driver_service_that_failed_too_often_is_started_all_the_same(self):
        mac = self.mac(loaded=False)
        mac.write("too-often", "")
        self.assertEqual(mac.run("cooler").returncode, 0)

    def test_an_mbpfan_that_was_stopped_stays_stopped_if_a_change_fails(self):
        mac = self.mac()
        mac.write("active", "inactive")
        self.assertEqual(mac.run("cooler").returncode, 1)
        log = mac.read("systemctl.log").splitlines()
        self.assertEqual([line for line in log if line.split()[0] in ("restart", "stop")],
                         ["restart mbpfan.service", "stop mbpfan.service"])

    def test_a_change_does_not_wait_for_a_driver_being_built(self):
        mac = self.mac(loaded=False)
        mac.write("building", "activating")
        self.assertIn("try again in a minute", mac.run("cooler").stderr)
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)
        self.assertNotIn("restart", mac.read("systemctl.log"))

    def test_the_figures_are_said_alike(self):
        for name in ("STANDARD", "COOLER"):
            low, high, most = re.search(rf'^{name}="(\d+) (\d+) (\d+)"$', COMMAND.read_text(), re.M).groups()
            self.assertIn(f"{low}, {high}, {most} °C", (HERE / "README.md").read_text())
            self.assertIn(f"{low}, {high} and {most} ", (HERE / "man/t2fan.8").read_text())
            self.assertIn(f"({low} {high} {most} C)", self.mac().run("help").stdout)

    def test_bad_temperatures_are_refused_with_the_reason(self):
        asked = "from 30 to 90 C"
        for args, why in ((("50", "55"), "three temperatures"), (("a", "55", "75"), asked),
                          (("-5", "55", "75"), asked), (("50", "0", "75"), asked), (("50", "0055x", "75"), asked),
                          (("", "55", "75"), asked), (("1e3", "55", "75"), asked),
                          (("9" * 20, "55", "75"), asked), (("20", "55", "75"), asked),
                          (("55", "55", "75"), "above LOW"), (("50", "75", "75"), "above HIGH"),
                          (("50", "55", "91"), asked),
                          (("30", "34", "81"), "at most 50 C above LOW"), (("50", "55", "75", "1"), "three")):
            mac = self.mac()
            got = mac.run("set", *args)
            self.assertEqual(got.returncode, 1, args)
            self.assertIn(why, got.stderr)
            self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)
            self.assertEqual(mac.read("systemctl.log"), "")

    def test_temperatures_too_far_apart_for_the_fan_are_refused(self):
        for least, most, line, wide, right in ((1700, 2900, "", "80", "78"), (6000, 7200, "", "65", "60"),
                                               (1700, 3200, "max_fan1_speed = 2900", "80", "78"),
                                               (1700, 4400, "min_fan1_speed = 3200", "80", "78"),
                                               (100, 1700, "", "80", "78")):
            mac = self.mac()
            mac.write("etc/mbpfan.conf", MBPFAN_CONF + line)
            (mac.fan / "fan1_min").write_text(f"{least}\n")
            (mac.fan / "fan1_max").write_text(f"{most}\n")
            got = mac.run("set", "30", "31", wide)
            self.assertEqual(got.returncode, 1, line)
            self.assertIn("MAX must be nearer to LOW (30): fan 1 has so small a range", got.stderr)
            self.assertNotIn("restart", mac.read("systemctl.log"))
            self.assertEqual(mac.run("set", "30", "31", right).returncode, 0, line)

    def test_the_range_is_looked_at_once_the_driver_is_there(self):
        mac = self.mac(loaded=False)
        (mac.fan / "fan1_max").write_text("2900\n")
        self.assertIn("MAX must be nearer to LOW (30)", mac.run("set", "30", "31", "80").stderr)
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)

    def test_a_fan_that_does_not_say_its_speeds_is_said_so(self):
        for name in ("min", "max"):
            mac = self.mac()
            (mac.fan / f"fan1_{name}").write_text("\n")
            self.assertIn("the range of speeds of fan 1 could not be read", mac.run("set", "55", "60", "80").stderr)

    def test_a_figure_may_have_a_nought_before_it(self):
        self.assertIn("below 55 C, rising from 60 C, full speed from 80 C", self.mac().run("set", "055", "060", "080").stdout)

    def test_a_change_beside_a_setting_that_is_not_safe_is_refused(self):
        for line, why in (("max_fan1_speed = 1700", "max_fan1_speed is 1700"), ("polling_interval = 21", "polling_interval is 21")):
            mac = self.mac()
            mac.write("etc/mbpfan.conf", MBPFAN_CONF + line)
            got = mac.run("cooler")
            self.assertEqual((got.returncode, mac.read("etc/mbpfan.conf")), (1, f"{MBPFAN_CONF}{line}\n"))
            self.assertIn(why, got.stderr)
            self.assertIn("Not Safe", mac.run().stdout)
        mac = self.mac()
        mac.write("etc/mbpfan.conf", MBPFAN_CONF.replace("= 86", "= 860"))
        self.assertIn("max_temp is 860", mac.run().stdout)
        self.assertEqual(mac.run("standard").returncode, 0)   # which puts it right
        self.assertEqual(mac.read("etc/mbpfan.conf"), MBPFAN_CONF)

    def test_only_a_most_well_under_the_fans_own_is_not_safe(self):
        for most, named in ((3900, True), (3959, True), (3960, False), (4400, False), (16383, False), (16384, True)):
            mac = self.mac()
            mac.write("etc/mbpfan.conf", f"{MBPFAN_CONF}max_fan1_speed = {most}")
            self.assertEqual(f"max_fan1_speed is {most}, but" in mac.run().stdout, named, most)

    def test_what_another_command_did_meanwhile_is_looked_at(self):
        mac = self.mac()
        mac.write("as-it-locks", f"echo polling_interval = 60 >> '{mac.root}/etc/mbpfan.conf'")
        got = mac.run("cooler")
        self.assertEqual((got.returncode, mac.read("etc/mbpfan.conf")), (1, f"{MBPFAN_CONF}polling_interval = 60\n"))

    def test_a_file_that_mbpfan_cannot_read_is_not_safe(self):
        """mbpfan's service has no /home, and no right to files that other users have closed."""
        for place, mode, why in (("home/me/mbpfan.conf", 0o644, "where mbpfan may not look"),
                                 ("run/user/1000/mbpfan.conf", 0o644, "where mbpfan may not look"),
                                 ("usr/lib/mbpfan.conf", 0o600, "600) keep mbpfan from reading it"),
                                 ("usr/lib/mbpfan.conf", 0o644, "")):
            mac = self.mac()
            conf, file = mac.root / "etc/mbpfan.conf", mac.root / place
            mac.write(place, MBPFAN_CONF)
            file.chmod(mode)
            if os.geteuid() == 0:
                os.chown(file, 1000, 1000)
            conf.unlink()
            conf.symlink_to(file)
            self.assertEqual("Not Safe" in mac.run().stdout, bool(why))
            self.assertEqual("is not safe: it" in mac.run("status", "--json").stdout, bool(why))
            got = mac.run("cooler")
            self.assertEqual((got.returncode, mac.read(place) == MBPFAN_CONF), (1, True) if why else (0, False))
            self.assertIn(why, got.stderr)
            self.assertTrue(conf.is_symlink())

    def test_an_mbpfan_that_will_not_start_with_the_mac_is_said_so(self):
        mac = self.mac()
        mac.write("no-enable", "")
        got = mac.run("cooler")
        self.assertEqual(got.returncode, 1)
        self.assertIn("mbpfan is running but could not be set to start with the Mac", got.stderr)

    def test_the_last_of_two_lines_counts_as_in_mbpfan(self):
        mac = self.mac()
        mac.write("etc/mbpfan.conf", MBPFAN_CONF + "low_temp = 40\n")
        self.assertIn("below 40 C", mac.run().stdout)

    def test_only_what_mbpfan_reads_of_its_file_counts(self):
        rest = "\n[other]\nlow_temp = 40\nhigh_temp = 45\nmax_temp = 60\n"
        mac = self.mac()
        mac.write("etc/mbpfan.conf", "# low_temp = 30\n\n" + MBPFAN_CONF.replace("= 63", "= +63") + rest)
        self.assertRegex(mac.run().stdout, r"Temperatures +Standard\n")
        self.assertEqual(mac.run("cooler").returncode, 0)
        self.assertRegex(mac.run().stdout, r"Temperatures +Cooler\n")
        got = mac.read("etc/mbpfan.conf")
        self.assertTrue(got.startswith("# low_temp = 30\n\n[general]\n") and got.endswith(rest), got)
        above = "low_temp = 40\n" + MBPFAN_CONF.replace("= 86", "= 80")
        for text in (above, MBPFAN_CONF.replace("= 86", "= 80").replace("[general]", "[General]")):
            mac.write("etc/mbpfan.conf", text)
            self.assertRegex(mac.run().stdout, r"Temperatures +Standard\n")
            self.assertIn("that mbpfan would read", mac.run("cooler").stderr)
            self.assertEqual(mac.read("etc/mbpfan.conf"), text)

    def test_the_status_says_when_mbpfan_has_settings_from_before(self):
        mac = self.mac()
        self.assertNotIn("Changed", mac.run().stdout)
        mac.write("since", 1)
        self.assertRegex(mac.run().stdout, r"Changed +since mbpfan started, .*\n.*sudo systemctl restart mbpfan\n")
        mac.write("active", "inactive")
        self.assertNotIn("Changed", mac.run().stdout)

    def test_another_computer_is_refused(self):
        mac = self.mac()
        mac.write("sys/class/dmi/id/sys_vendor", "Dell Inc.")
        for words in (["cooler"], ["set", "55", "60", "80"]):
            got = mac.run(*words)
            self.assertEqual((got.returncode, got.stdout), (1, ""))
            self.assertIn("this is not a Mac", got.stderr)
        self.assertNotIn("restart", mac.read("systemctl.log"))

    def test_the_file_keeps_its_mode(self):
        mac = self.mac()
        (mac.root / "etc/mbpfan.conf").chmod(0o640)
        mac.run("cooler")
        self.assertEqual((mac.root / "etc/mbpfan.conf").stat().st_mode & 0o777, 0o640)

    @NOT_AS_ROOT
    def test_settings_that_only_root_can_read_are_not_guessed(self):
        mac = self.mac()
        mac.run("cooler")
        (mac.root / "etc/mbpfan.conf").chmod(0)
        said = mac.run()
        self.assertRegex(said.stdout, r"Temperatures +Not Known\n +only root can read them: sudo t2fan status\n +File")
        self.assertEqual(said.stderr, "")
        figures = json.loads(mac.run("status", "--json").stdout)
        self.assertEqual([figures[name] for name in ("mode", "low", "high", "max")], ["unknown", None, None, None])

    def test_systemctl_takes_its_options_as_it_usually_does(self):
        mac = self.mac()
        systemctl = mac.read("bin/systemctl")
        mac.write("bin/systemctl", systemctl.replace("\n", "\n[ -z \"${POSIXLY_CORRECT+set}\" ] || exit 1\n", 1))
        got = mac.run("status", POSIXLY_CORRECT="1")
        self.assertRegex(got.stdout, r"mbpfan +running, starts with the Mac\n")
        self.assertEqual(mac.run("cooler", POSIXLY_CORRECT="1").returncode, 0)

    def test_the_language_of_the_mac_changes_no_figure(self):
        mac = self.mac()
        mac.write("bin/awk", f"#!/bin/sh\necho \"$LC_ALL\" >> '{mac.root}/languages'\nexec /usr/bin/awk \"$@\"")
        (mac.root / "bin/awk").chmod(0o755)
        self.assertEqual(mac.run("status", "--json", LC_ALL="de_DE.UTF-8").returncode, 0)
        self.assertEqual(set(mac.read("languages").split()), {"C"})

    def test_a_file_without_the_lines_is_left_alone(self):
        mac = self.mac()
        mac.write("etc/mbpfan.conf", "[general]\nlow_temp = 63\n")
        self.assertEqual(mac.run("cooler").returncode, 1)
        self.assertEqual(mac.read("etc/mbpfan.conf"), "[general]\nlow_temp = 63\n")

    def test_auto_stops_mbpfan_and_proves_the_fan_went_back(self):
        mac = self.mac()
        mac.add_fan(mac.fan, 2, "Right")
        self.assertIn("Apple's own control", mac.run("auto").stdout)
        self.assertEqual([(mac.fan / f"fan{n}_manual").read_text() for n in (1, 2)], ["0\n"] * 2)
        (mac.fan / "fan1_manual").unlink()
        (mac.fan / "fan1_manual").symlink_to("/dev/null")   # a chip that never takes it
        (mac.fan / "fan2_manual").write_text("1\n")
        self.assertIn("fan 1. If sudo t2fan auto does not help, shut the Mac down", mac.run("hand-back").stderr)
        self.assertEqual((mac.fan / "fan2_manual").read_text(), "0\n")
        self.assertIn("--quiet disable --now mbpfan.service", mac.read("systemctl.log"))

    def test_auto_says_when_the_fan_could_not_be_checked(self):
        mac = self.mac(loaded=False)
        got = mac.run("auto")
        self.assertEqual((got.returncode, got.stdout), (1, ""))
        self.assertIn("the fan could not be checked without its driver", got.stderr)
        self.assertIn("--quiet disable --now mbpfan.service", mac.read("systemctl.log"))


class TestDriver(Case):
    def test_it_is_built_once_and_loaded(self):
        mac = self.mac(loaded=False)
        (mac.root / "tmp").mkdir()
        got = mac.run("driver-load", TMPDIR=str(mac.root / "tmp"))
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertEqual(got.stdout, f"Building the fan driver for Linux {KERNEL}.\nThe fan driver is loaded.\n")
        self.assertEqual(list((mac.root / "tmp").iterdir()), [])
        self.assertFalse((mac.root / f"var/lib/t2fan/{KERNEL}/build.log").exists())
        self.assertIn(KERNEL, mac.run().stdout)
        self.assertEqual(mac.run("driver-unload").stdout, "The fan driver is removed.\n")
        self.assertFalse((mac.root / "sys/module/applesmc_t2").exists())
        self.assertEqual(mac.run("driver-unload").stdout, "")
        (mac.root / "sys/bus/acpi/drivers/applesmc/APP0001:00").rename(mac.root / "hidden-fan")
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual(mac.builds(), 1)

    def test_a_built_driver_needs_no_headers_or_compiler(self):
        mac = self.mac(loaded=False)
        mac.run("driver-load")
        mac.run("driver-unload")
        (mac.root / "sys/bus/acpi/drivers/applesmc/APP0001:00").rename(mac.root / "hidden-fan")
        (mac.root / f"lib/modules/{KERNEL}/build/Makefile").unlink()
        self.assertIn("The driver is built for this kernel", mac.run("check").stdout)
        got = mac.run("driver-load")
        self.assertEqual((got.returncode, mac.builds()), (0, 1), got.stderr)

    def test_a_new_source_is_built_again(self):
        mac = self.mac(loaded=False)
        mac.run("driver-load")
        (mac.root / "sys/bus/acpi/drivers/applesmc/APP0001:00").rename(mac.root / "hidden-fan")
        mac.write("usr/lib/t2fan/driver/applesmc.c", "changed")
        mac.run("driver-load")
        self.assertEqual(mac.builds(), 2)

    def test_only_drivers_of_removed_kernels_go(self):
        mac = self.mac(loaded=False)
        for version in ("6.8.0-1-generic", "6.8.0-49-generic"):
            mac.write(f"var/lib/t2fan/{version}/applesmc_t2.ko", "old")
        (mac.root / "lib/modules/6.8.0-49-generic").mkdir()
        mac.run("driver-load")
        self.assertEqual(sorted(p.name for p in (mac.root / "var/lib/t2fan").iterdir()), ["6.8.0-49-generic", KERNEL])

    def test_nothing_but_its_own_files_is_ever_removed(self):
        mac = self.mac(loaded=False)
        mac.write("var/lib/t2fan/6.8.0-1-generic/applesmc_t2.ko", "old")
        mac.write("var/lib/t2fan/6.8.0-1-generic/photo", "mine")
        mac.write("mine/build.log", "mine")
        mac.write("var/lib/t2fan/the-last/photo", "mine")   # and no failure, for a folder that stays
        (mac.root / "var/lib/t2fan/other").symlink_to(mac.root / "mine")
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual((mac.read("var/lib/t2fan/6.8.0-1-generic/photo"), mac.read("mine/build.log")), ("mine\n", "mine\n"))
        self.assertFalse((mac.root / "var/lib/t2fan/6.8.0-1-generic/applesmc_t2.ko").exists())

    def test_nothing_is_built_through_a_link(self):
        for place in ("var/lib/t2fan", f"var/lib/t2fan/{KERNEL}"):
            mac = self.mac(loaded=False)
            mac.write("mine/photos/one", "mine")
            shutil.rmtree(mac.root / "var/lib/t2fan", ignore_errors=True)
            (mac.root / place).parent.mkdir(parents=True, exist_ok=True)
            (mac.root / place).symlink_to(mac.root / "mine")
            got = mac.run("driver-load")
            self.assertEqual((got.returncode, mac.builds()), (1, 0))
            self.assertIn(f"{place} is a link, which t2fan does not follow", got.stdout)
            self.assertEqual([str(p.relative_to(mac.root / "mine")) for p in (mac.root / "mine").rglob("*") if p.is_file()], ["photos/one"])

    def test_a_failure_leaves_the_fan_with_apple(self):
        for what, why in (("no-build", "did not build"), ("no-load", "did not load")):
            mac = self.mac(loaded=False)
            mac.write(what, "")
            got = mac.run("driver-load")
            self.assertEqual(got.returncode, 1)
            self.assertIn(why, got.stderr)
            self.assertIn("so mbpfan cannot run the fan", got.stderr)

    def test_a_driver_that_cannot_be_kept_leaves_the_reason_and_no_part_of_it(self):
        mac = self.mac(loaded=False)
        mac.write("bin/install", 'echo part > "$4"; echo "No space left on device" >&2; exit 1')
        (mac.root / "bin/install").chmod(0o755)
        self.assertIn("did not build", mac.run("driver-load").stderr)
        self.assertEqual([p.name for p in (mac.root / f"var/lib/t2fan/{KERNEL}").iterdir()], ["build.log"])
        self.assertIn("No space left on device", mac.read(f"var/lib/t2fan/{KERNEL}/build.log"))

    def test_a_driver_that_finds_no_fan_is_removed(self):
        mac = self.mac(loaded=False)
        (mac.root / "hidden-fan").rename(mac.root / "gone")
        self.assertEqual(mac.run("driver-load").returncode, 1)
        self.assertEqual(mac.read("rmmod.log"), "applesmc_t2\n" * 3)

    def test_a_driver_left_by_a_start_that_was_stopped_is_removed_first(self):
        mac = self.mac(loaded=False)
        (mac.root / "sys/module/applesmc_t2").mkdir(parents=True)
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual(mac.read("rmmod.log"), "applesmc_t2\n")

    def test_the_kernels_own_driver_is_waited_for_and_removed(self):
        mac = self.mac(loaded=False)
        (mac.root / "sys/module/applesmc").mkdir(parents=True)
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual(mac.read("rmmod.log"), "applesmc\n" * 4)

    def test_a_start_has_twenty_seconds_for_the_kernels_own_driver_and_three_tries(self):
        mac = self.mac(loaded=False)
        (mac.root / "sys/module/applesmc").mkdir(parents=True)
        mac.write("bin/rmmod", f"""#!/bin/sh
[ "$1" != applesmc ] && rm -r "{mac.root}/sys/module/$1" """)
        self.assertEqual(mac.run("driver-load").returncode, 1)
        wait = ["0.5"] * 40
        self.assertEqual(mac.read("naps").split(), wait + wait + ["2"] + wait + ["2"] + wait)

    def test_a_kernels_own_driver_that_has_the_fan_is_left_alone(self):
        # The last two are on a kernel that the T2 driver does not support.
        for when, kernel in (("before", KERNEL), ("during the build", KERNEL), ("during the wait", KERNEL),
                             ("during the wait", "7.3.0-5-t2"), ("as udev loads it", "7.3.0-5-t2")):
            mac = self.mac(loaded=when == "before", kernel=kernel)
            if when in ("before", "during the wait"):
                (mac.root / "sys/module/applesmc").mkdir(parents=True)
            shows = f"\nmkdir -p '{mac.root}/sys/module/applesmc'; mv '{mac.root}/hidden-fan' '{mac.root}/sys/bus/acpi/drivers/applesmc/APP0001:00'\n"
            if when == "during the build":
                mac.write("bin/make", mac.read("bin/make") + shows)
            if when == "during the wait":
                mac.write("nap-2", shows)
            if when == "as udev loads it":
                mac.write("bin/udevadm", f'[ "$1" = settle ] || exit 1{shows}')
            got = mac.run("driver-load")
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIn("already loaded", got.stdout)
            self.assertEqual(mac.builds(), int(when == "during the build"))
            self.assertTrue((mac.root / "sys/module/applesmc").exists(), when)
            self.assertFalse((mac.root / "sys/module/applesmc_t2").exists(), when)

    def test_it_is_built_with_the_kernels_own_compiler(self):
        for version, want in (("13", "CC=gcc-13"), ("99", None)):
            mac = self.mac(loaded=False)
            mac.write(f"lib/modules/{KERNEL}/build/.config",
                      f'CONFIG_CC_VERSION_TEXT="x86_64-linux-gnu-gcc-{version} (Ubuntu) 1"')
            got = mac.run("driver-load")
            if want:
                self.assertIn(want, mac.read("make.log").split())
            else:
                self.assertIn("sudo apt install gcc-99", got.stdout)
                self.assertEqual(mac.builds(), 0)

    def test_only_kernels_in_its_range(self):
        for kernel, good in (("6.8.0-50-generic", True), ("6.17.0-1-generic", True), ("7.0.0-1", True),
                             ("5.15.0-9-generic", False), ("6.7.9", False), ("7.1.0", False),
                             ("10.0", False), ("linux-6.8", False), ("6", False)):
            got = self.mac(loaded=False, kernel=kernel).run("check")
            self.assertEqual("supports versions 6.8 to 7.0" not in got.stdout, good, kernel)
            self.assertEqual(got.stderr, "", kernel)

    def test_headers_others_can_change_are_not_used(self):
        for owners in ("1000 755\n0 644", "0 755\n1000 644", "0 775\n0 644", "0 755\n0 646",
                       "0 755\n0 644\n0 755\n1000 755"):
            mac = self.mac(loaded=False)
            mac.write("owners", owners)
            got = mac.run("driver-load")
            self.assertEqual(got.returncode, 1, owners)
            self.assertIn("can be changed by others than root", got.stdout)
            self.assertEqual(mac.builds(), 0)
        mac = self.mac(loaded=False)
        (mac.root / "owners").unlink()
        got = mac.run("check")
        self.assertIn("are incomplete", got.stdout)
        self.assertEqual((got.returncode, got.stderr), (1, ""))
        self.assertEqual(mac.run("driver-load").returncode, 1)
        self.assertEqual(mac.builds(), 0)

    def test_roots_environment_does_not_reach_the_build(self):
        mac = self.mac(loaded=False)
        self.assertEqual(mac.run("driver-load", KCFLAGS="-DEVIL", MAKEFLAGS="-k").returncode, 0)
        self.assertIn("PATH=", mac.read("make.env"))
        self.assertNotIn("KCFLAGS", mac.read("make.env"))
        self.assertNotIn("MAKEFLAGS", mac.read("make.env"))

    def test_a_changed_driver_is_built_again_not_loaded(self):
        mac = self.mac(loaded=False)
        mac.run("driver-load")
        (mac.root / "sys/bus/acpi/drivers/applesmc/APP0001:00").rename(mac.root / "hidden-fan")
        mac.write(f"var/lib/t2fan/{KERNEL}/applesmc_t2.ko", "not what was built")
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual(mac.builds(), 2)

    def test_a_driver_the_kernel_refuses_is_built_again(self):
        mac = self.mac(loaded=False)
        mac.write("no-load", "")
        self.assertEqual(mac.run("driver-load").returncode, 1)
        (mac.root / "no-load").unlink()
        self.assertEqual(mac.run("driver-load").returncode, 0)
        self.assertEqual(mac.builds(), 2)

    def test_a_build_that_takes_too_long_is_said_so(self):
        mac = self.mac(loaded=False)
        mac.write("slow-build", "")
        self.assertIn("stopped after 5 minutes", mac.run("driver-load").stdout)
        self.assertEqual(mac.read("timeout.log"), "300\n")

    def test_what_forbids_an_unsigned_driver_stops_it(self):
        for name, value, why in (("sys/kernel/security/lockdown", "none [integrity]", "Secure Boot"),
                                 ("sys/module/module/parameters/sig_enforce", "Y", "signed")):
            mac = self.mac(loaded=False)
            mac.write(name, value)
            got = mac.run("driver-load")
            self.assertEqual(got.returncode, 1)
            self.assertIn(why, got.stdout)
            self.assertEqual(mac.builds(), 0)

    def test_an_older_mac_needs_nothing(self):
        mac = self.mac("Macmini6,1", loaded=False)
        got = mac.run("driver-load")
        self.assertEqual(got.returncode, 0)
        self.assertEqual(mac.builds(), 0)

    def test_the_kernels_own_driver_is_used_when_it_is_there(self):
        mac = self.mac("Macmini6,1", loaded=False)
        mac.add_fan(mac.root / "sys/devices/platform/applesmc.768", 1, "Exhaust")
        self.assertIn("the kernel's own applesmc", mac.run().stdout)
        self.assertEqual(mac.run("check").returncode, 0)


class TestHandBack(Case):
    def test_every_fan_goes_back_after_a_crash(self):
        mac = self.mac("MacBookPro16,1")
        mac.add_fan(mac.fan, 2, "Right")
        self.assertIn("mbpfan failed (signal)", mac.run("hand-back", SERVICE_RESULT="signal").stdout)
        for n in (1, 2):
            self.assertEqual((mac.fan / f"fan{n}_manual").read_text(), "0\n")

    @NOT_AS_ROOT
    def test_a_fan_that_stays_is_a_failure(self):
        mac = self.mac()
        (mac.fan / "fan1_manual").chmod(0o444)
        got = mac.run("hand-back")
        self.assertEqual(got.returncode, 1)
        self.assertIn("fan 1. If sudo t2fan auto", got.stderr)

    @NOT_AS_ROOT
    def test_a_write_that_fails_is_not_taken_for_done(self):
        mac = self.mac()
        (mac.fan / "fan1_manual").write_text("0\n")   # the chip's answer from before
        (mac.fan / "fan1_manual").chmod(0o444)
        self.assertEqual(mac.run("hand-back").returncode, 1)

    def test_a_chip_that_gives_the_old_answer_after_every_write_is_waited_for(self):
        mac = self.mac()
        manual = mac.fan / "fan1_manual"
        manual.unlink()
        os.mkfifo(manual)

        def chip():   # told once, then asked three times
            self.told = manual.read_text()
            for answer in "110":
                manual.write_text(answer + "\n")
                time.sleep(0.2)   # in which the command lets go of it
        threading.Thread(target=chip, daemon=True).start()
        self.assertEqual(mac.run("hand-back").returncode, 0)
        self.assertEqual((self.told, mac.read("naps")), ("0\n", "1\n1\n"))

    def test_a_chip_that_lost_what_it_was_told_is_told_again(self):
        mac = self.mac()
        manual = mac.fan / "fan1_manual"
        manual.unlink()
        manual.symlink_to("/dev/null")
        mac.write("nap-3", f"rm '{manual}'; echo 1 > '{manual}'")
        self.assertEqual(mac.run("hand-back").returncode, 0)
        self.assertEqual(manual.read_text(), "0\n")

    def test_no_fan_is_no_failure(self):
        self.assertEqual(self.mac(loaded=False).run("hand-back").returncode, 0)


class TestWords(Case):
    def test_check_fails_when_something_is_missing(self):
        mac = self.mac(loaded=False)
        got = mac.run("check")
        self.assertEqual(got.returncode, 0)
        self.assertIn("[ OK ] A Mac: Macmini8,1", got.stdout)
        self.assertIn("[ OK ] Kernel headers", got.stdout)
        self.assertIn("is not built for this kernel yet", got.stdout)
        (mac.root / f"lib/modules/{KERNEL}/build/Makefile").unlink()
        self.assertEqual(mac.run("check").returncode, 1)
        got = self.mac("Macmini6,1", loaded=False).run("check")
        self.assertEqual(got.returncode, 1)
        self.assertIn("applesmc driver found no fan", got.stdout)

    def test_every_mac_with_the_chip_is_known(self):
        for model in ("iMac20,1", "iMac20,2", "iMacPro1,1", "MacBookAir8,1", "MacBookAir8,2", "MacBookAir9,1",
                      "MacBookPro15,1", "MacBookPro15,2", "MacBookPro15,3", "MacBookPro15,4", "MacBookPro16,1",
                      "MacBookPro16,2", "MacBookPro16,3", "MacBookPro16,4", "MacPro7,1", "Macmini8,1"):
            self.assertIn(f"{model}, with the T2 chip", self.mac(model).run().stdout)
        self.assertNotIn("with the T2 chip", self.mac("MacBookPro14,1").run().stdout)

    def test_check_says_which_models_are_unproven(self):
        self.assertNotIn("has not been shown", self.mac().run("check").stdout)
        self.assertIn("has not been shown", self.mac("MacBookPro16,1").run("check").stdout)

    def test_unknown_words_are_refused(self):
        mac = self.mac()
        for words in (["quiet"], ["quiet", "now"], ["cooler", "now"], ["status", "--bogus"]):
            got = mac.run(*words)
            self.assertEqual(got.returncode, 2)
            self.assertIn(f"not understood: {' '.join(words)}", got.stderr)
        self.assertEqual(mac.read("systemctl.log"), "")

    def test_the_manual_and_the_help_name_the_same_commands(self):
        text = COMMAND.read_text()
        words = set(re.findall(r"^  (?:sudo )?t2fan ([a-z]+)", text, re.MULTILINE))
        self.assertEqual(words, {"status", "check", "auto", "standard", "cooler", "set", "help", "version"})
        manual = (HERE / "man/t2fan.8").read_text()
        for word in words:
            self.assertRegex(manual, rf"(?m)^\.BI? {word}\b")

    def test_it_says_its_version(self):
        said = self.mac().run("version").stdout.split()[-1]
        self.assertEqual(said, re.search(r"^VERSION=(\S+)$", COMMAND.read_text(), re.M).group(1))

    @NOT_AS_ROOT
    def test_a_change_needs_root(self):
        for word in ("auto", "standard", "cooler", "set 50 60 70", "set 1",
                     "driver-load", "driver-unload", "hand-back", "watch"):
            got = subprocess.run(["sh", str(COMMAND), *word.split()], capture_output=True, text=True,
                                 timeout=30)
            self.assertEqual(got.returncode, 1)
            self.assertIn(f"sudo t2fan {word}", got.stderr)


if __name__ == "__main__":
    unittest.main()
