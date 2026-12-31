# T2 Fan Control

<picture><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.launchpad.net%2Fdevel%2F~asherley78%2F%2Barchive%2Fubuntu%2Ft2fan%2F%2Bbinarypub%2F257152063%3Fws.op%3DgetDownloadCount&amp;query=$&amp;label=0.1.0+downloads&amp;color=blue" alt="Downloads of 0.1.0 from Launchpad"></picture>

Fan control for Intel Macs on Ubuntu and Linux Mint, with or without Apple's
T2 chip.

[mbpfan](https://github.com/linux-on-mac/mbpfan) runs the fan of an Intel Mac
from the processor's temperature. On Macs with the T2 chip (2018 to 2020, and
the 2017 iMac Pro) it has nothing to work with, because Ubuntu's kernels have
no fan driver for them. T2 Fan Control:

- **adds the driver** those Macs need, without changing the kernel or its
  packages;
- **gives the fan back** to Apple's own control whenever mbpfan ends, crashes
  or stops working;
- **adds one command**, `t2fan`, to see what the fan is doing and to set
  mbpfan's temperatures.

> **Not yet run on a real Mac.** It is tested on real Ubuntu with a pretend
> Mac, and its driver on a virtual one. The driver's packager reports it
> working on a 2018 Mac mini (`Macmini8,1`).

## Install

On Ubuntu 24.04, Ubuntu 26.04 or Linux Mint 22:

```sh
sudo add-apt-repository ppa:asherley78/t2fan
sudo apt update
sudo apt install t2fan
```

That is all. mbpfan comes with it, and both start now and each time the Mac does.
To see what the fan is doing:

```sh
t2fan status
```

Before you install:

- **Other fan programs:** only one can run a fan, so apt removes `macfanctld` or
  t2linux's `t2fanrd` if either is there.
- **Download:** on a T2 Mac the driver is built on your Mac, so gcc and make come
  too. On the barest Ubuntu that is about 70 packages, 64 MB to download and
  200 MB on the disk. A usual desktop has many of them already.
- **Secure Boot:** the driver is not signed, so a T2 Mac needs Secure Boot off.

## Use

| Command | What it does |
|---|---|
| `t2fan status` | the fan, the temperature, the settings and what runs the fan |
| `t2fan status --json` | the main figures, the last hour, what has happened and what is wrong, for a program |
| `t2fan check` | what this Mac needs, changing nothing |
| `sudo t2fan auto` | Apple's own control |
| `sudo t2fan standard` | mbpfan with its own temperatures: 63, 66, 86 °C |
| `sudo t2fan cooler` | mbpfan, cooler and louder: 50, 55, 75 °C |
| `sudo t2fan set LOW HIGH MAX` | mbpfan with your own temperatures |

It starts with `standard`, or with the temperatures already in mbpfan's settings
if you had it before. A change takes effect at once and lasts until the next one,
restarts of the Mac included.

Below LOW the fan is at its least speed, above HIGH it speeds up as the
processor warms, and from MAX it is at full speed. MAX can be up to 50 °C above
LOW, or less for a fan with a small range of speeds. The settings are mbpfan's,
in `/etc/mbpfan.conf`, and `man t2fan` has the rest.

## Update

Updates come with your system's ordinary ones. After a kernel update the driver
is built again by itself as the Mac starts.

- If an update of mbpfan asks about `/etc/mbpfan.conf`, keep your version: it
  holds the temperatures you chose.
- Ubuntu turns off added repositories when it moves to a new release. Run the
  install commands again afterwards.

## Remove

```sh
sudo apt purge --autoremove t2fan
sudo add-apt-repository --remove ppa:asherley78/t2fan
```

The fan goes back to Apple's own control and the driver is removed. mbpfan
goes too, unless you had installed it yourself. It then keeps the temperatures you
chose here, and stays off after `auto`: run `sudo t2fan standard` first if you want
it as it came. To go back to another fan program, remove t2fan and mbpfan first.

## If something is wrong

`t2fan status` says what is wrong. While mbpfan cannot run, Apple's own control
has the fan.

**The driver is not running.** It needs the kernel's headers, which Ubuntu and
Linux Mint keep up to date beside the kernel. If they are missing:

```sh
sudo apt install linux-headers-$(uname -r)
sudo systemctl restart mbpfan
```

**The install was cut off,** as by a power cut. The first command may end by
saying that t2fan has to be installed again, and the second does that. Until then
apt may install nothing else:

```sh
sudo dpkg --configure -a
sudo apt install t2fan
```

**The fan is too fast or too slow after a sleep.** mbpfan up to version 2.5.0 may
count the temperatures from before the sleep until it is restarted. The status
says when the Mac has slept. This package has not been tried through a real sleep
yet.

```sh
sudo systemctl restart mbpfan
```

**The fan does not reach its full speed.** mbpfan takes 6,500 RPM as full speed
for a fan that can go faster. To use all of it, set `max_fan1_speed` in
`/etc/mbpfan.conf` to the fan's most, which the status shows (`max_fan2_speed`
for a second fan), and restart mbpfan.

**The chip did not take the fan back.** This is rare. `sudo journalctl -k` then
says that the fan "was not returned": shut the Mac down.

**To see what has happened:**

```sh
journalctl -u t2fan -u mbpfan -u t2fan-watch
```

## How it works

- **The driver.** The `t2fan` service builds it for the running kernel, once for
  each kernel, and loads it. mbpfan starts only after that. Nothing is added to
  the kernel's folders or to the initramfs, so it cannot stop a kernel update, and
  the Mac's start does not wait for it. Older Intel Macs use the kernel's own
  `applesmc` driver, and nothing is built.
- **The watch.** The `t2fan-watch` service looks at mbpfan every five seconds. If
  mbpfan has stopped working, has no temperature to read, or does not run the fan
  at full speed when the temperature is at MAX or above, it is ended, the fan goes
  back to Apple's own control, and mbpfan starts again. After ten starts in an
  hour, those by hand included, Apple keeps the fan until the next
  `t2fan standard`, `cooler` or `set`, or a restart of the Mac.
- **The highest temperature.** From 90 °C the fan must be at full speed whatever
  `/etc/mbpfan.conf` says. If a line there keeps it slower, mbpfan is stopped, the
  status names the line, and Apple's own control has the fan until you put it
  right and restart mbpfan.
- **The record.** The watch writes to the system's log when a setting or a service
  changes, and once an hour with the fan, the temperature, and the memory and
  processor time that mbpfan and the watch have used.

`man t2fan` says more of each, and which lines in `/etc/mbpfan.conf` are refused.

## Limits

- The driver supports Linux 6.8 to 7.0. The tests build it for the versions
  Ubuntu 24.04 and 26.04 have used (6.8, 6.11, 6.14, 6.17 and 7.0) and run it on
  6.8 alone, with a pretend chip.
- The package is tried on Ubuntu 24.04 and 26.04. Linux Mint 22 has Ubuntu 24.04's
  kernels and packages. It is tried only as Ubuntu 24.04 with Mint's name and
  settings for apt.
- On a T2 Mac the driver raises any lower speed to the least one the Mac gives.
  On an older Mac it is mbpfan that keeps to it, unless `min_fan1_speed` in its
  settings says less.
- A kernel made for T2 Macs, such as t2linux's, has a fan driver of its own. That
  one is used where it is found, and what is said here of this driver does not
  hold for it.
- mbpfan does not know how fast Apple's own control would run the fan, so a warm
  Mac's fan can be slower than Apple would have it. `cooler` starts it sooner.
- mbpfan goes by the processor alone. Where a Mac has a separate graphics chip,
  that can be hot while the processor is cool and the fan slow. For heavy
  graphics work, use `auto`.
- If the Mac loses power, or Linux crashes or hangs, the fan may keep its last
  speed, even through a restart, until mbpfan runs again or `sudo t2fan auto`
  gives it back. On a T2 Mac both need the driver, which recovery mode does not
  load: start the Mac as usual. On an older Mac in recovery mode t2fan gives the
  fan back in about half a minute.

## Work on the code

Nobody needs this to use t2fan. To build the package from a copy of this
repository, or to test a change:

```sh
make deb     # needs build-essential and debhelper
make test    # needs those, git, lintian, patch and shellcheck
```

The longer tests are not in this repository. Before each release they install, use,
break and remove the package on Ubuntu, and run the driver on a memory-checking
kernel with a pretend chip.

To report a security fault, see [SECURITY.md](SECURITY.md).

## Credits and licence

The driver is Linux's own `applesmc`, by Nicolas Boichat and others, with the
[t2linux](https://t2linux.org) patches by Paul Pawlowski, Aun-Ali Zaidi and
Orlando Chamberlain, kept up to date by Aditya Garg and others, as packaged by
[applesmc-t2-dkms](https://github.com/ajdailey/applesmc-t2-dkms). What is changed
here is in [driver/SOURCE.md](driver/SOURCE.md). mbpfan is a separate package,
by its own authors.

GPL-2.0-only, as Linux is. See [LICENSE](LICENSE).
