# SPDX-License-Identifier: GPL-2.0-only
#   make deb       build the package
#   make install   what the package build runs
#   make driver    build the driver for the running kernel, as a check
#   make test      run the tests
#   make clean     remove what the others made
VERSION = $(shell sed -n 's/^VERSION=//p' src/t2fan.sh)
KVER ?= $(shell uname -r)
KDIR ?= /lib/modules/$(KVER)/build
KCC ?= gcc
KBUILD = $(MAKE) -s -C $(KDIR) M=$(CURDIR)/driver CC=$(KCC)

.PHONY: driver install deb test clean

driver:
	$(KBUILD) modules

install:
	install -D -m 0755 src/t2fan.sh $(DESTDIR)/usr/sbin/t2fan
	install -D -m 0644 -t $(DESTDIR)/usr/lib/t2fan/driver \
	  driver/applesmc.c driver/compat.h driver/Kbuild driver/module-version.h
	install -D -m 0644 -t $(DESTDIR)/usr/lib/systemd/system \
	  systemd/t2fan.service systemd/t2fan-watch.service
	install -D -m 0644 systemd/mbpfan.service.d/t2fan.conf \
	  $(DESTDIR)/usr/lib/systemd/system/mbpfan.service.d/t2fan.conf

deb:
	dpkg-buildpackage -b -us -uc
	mv ../t2fan_$(VERSION)_all.deb .
	rm -f ../t2fan_$(VERSION)_*.buildinfo ../t2fan_$(VERSION)_*.changes

test:
	sh tests/run_all.sh

clean:
	rm -rf t2fan_*.deb debian/.debhelper debian/debhelper-build-stamp debian/files \
	  debian/*.debhelper debian/*.debhelper.log debian/*.substvars debian/t2fan \
	  tests/__pycache__
	[ ! -d $(KDIR) ] || $(KBUILD) clean
