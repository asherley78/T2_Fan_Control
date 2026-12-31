#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Builds the driver for the newest Ubuntu 24.04 kernel of a series, with the
# compiler that built the kernel, and fails on any warning.
# Usage: tests/ci/build_driver.sh SERIES   (for example 6.8)
set -eu
cd "$(dirname "$0")/../.."
headers=$(apt-cache search --names-only "^linux-headers-$1\.0-[0-9]+-generic$" |
  cut -d' ' -f1 | sort -V | tail -n 1)
if [ -z "$headers" ]; then
  echo "Ubuntu has no $1 headers." >&2
  exit 1
fi
kernel=${headers#linux-headers-}
sudo apt-get install -y -qq "$headers" >/dev/null
compiler=gcc-$(sed -n 's/^CONFIG_CC_VERSION_TEXT="[^"]*gcc-\([0-9]*\).*/\1/p' "/lib/modules/$kernel/build/.config")
sudo apt-get install -y -qq "$compiler" >/dev/null
echo "Building the driver for $kernel with $compiler."
log=$(mktemp)
rm -f driver/*.ko
make driver KVER="$kernel" KCC="$compiler" 2>&1 | tee "$log"
test -e driver/applesmc_t2.ko
# Kbuild also warns of another build of the same compiler or pahole.
if grep 'warning:' "$log" | grep -v -e 'the compiler differs' -e pahole; then exit 1; fi
modinfo -F vermagic driver/applesmc_t2.ko
