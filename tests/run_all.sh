#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Every test that needs neither a Mac nor root.
set -eu
cd "$(dirname "$0")/.."
python3 -I -m unittest discover -s tests -v
shellcheck src/t2fan.sh debian/t2fan.postinst debian/t2fan.postrm \
  tests/run_all.sh tests/ci/build_driver.sh
echo "Every test that ran passed. Those skipped are named above."
