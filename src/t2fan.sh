#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# t2fan: fan control for Intel Macs on Linux. See t2fan(8).
#
# mbpfan runs the fan. This adds the driver that Macs with Apple's T2 chip
# need, sets mbpfan's temperatures, shows what the fan is doing, and gives
# the fan back to Apple's own control whenever mbpfan ends or stops working.
set -u

VERSION=0.1.0
PATH=/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C   # as in many languages awk writes 1.5 with a comma
export PATH LC_ALL
unset POSIXLY_CORRECT   # with which systemctl takes an option for a unit

SOURCE=/usr/lib/t2fan/driver
STATE=/var/lib/t2fan
RECORD=/run/t2fan     # what the watch keeps for the status
LOCK=/run/t2fan.lock  # held by the command that is changing something
CONF=/etc/mbpfan.conf
MODULE=applesmc_t2
KERNEL=$(uname -r)
HEADERS=/lib/modules/$KERNEL/build
PLATFORM=/sys/devices/platform/applesmc.768   # the kernel's own driver
ACPI=/sys/bus/acpi/drivers/applesmc           # the T2 driver

# Every Mac with the T2 chip.
T2_MACS="iMac20,1 iMac20,2 iMacPro1,1 MacBookAir8,1 MacBookAir8,2 MacBookAir9,1
MacBookPro15,1 MacBookPro15,2 MacBookPro15,3 MacBookPro15,4 MacBookPro16,1
MacBookPro16,2 MacBookPro16,3 MacBookPro16,4 MacPro7,1 Macmini8,1"
PROVEN_T2="Macmini8,1"            # where the driver's packager reports it working

# mbpfan's LOW, HIGH and MAX temperatures, in degrees C.
STANDARD="63 66 86"
COOLER="50 55 75"
LOWEST=30
HIGHEST=90
WIDEST=50   # from LOW to MAX
SLOWEST=20  # seconds between two of mbpfan's looks at the heat
MBPFANS_LEAST=500    # RPM, unless its settings say less
MBPFANS_MOST=6500    # and unless they say more
TOO_FAST=16384       # RPM: the drivers take only a speed below this
# systemd's number for its message that a service was ended for want of memory.
ENDED_FOR_MEMORY="fe6faa94e7774663a0da52717891d8ef"

ok()   { printf '  [ OK ] %s\n' "$*"; }
info() { printf '  [INFO] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*"; }
die()  { printf 't2fan: %s\n' "$*" >&2; exit 1; }
row()  { printf '  %-16s %s\n' "$1" "$2"; }

# Read by the shell itself, as the watch does it very often.
first_line() { first=; { IFS= read -r first < "$1" || [ -n "$first" ]; } 2>/dev/null && printf '%s\n' "$first"; }
number()     { case "$1" in ''|*[!0-9]*|0[0-9]*) return 1 ;; esac; }
thousands()  { printf '%s' "$1" | sed -e ':a' -e 's/^\([0-9]*[0-9]\)\([0-9]\{3\}\)/\1,\2/;ta'; }
model()      { first_line "/sys/class/dmi/id/product_name"; }
driver_file() { printf '%s/%s/%s.ko' "$STATE" "$1" "$MODULE"; }

in_list() {   # in_list WORD LIST
  for item in $2; do [ "$item" = "$1" ] && return 0; done
  return 1
}

is_mac() { case "$(first_line "/sys/class/dmi/id/sys_vendor")" in Apple*) return 0 ;; esac; return 1; }
is_t2()  { in_list "$(model)" "$T2_MACS"; }

need_root() {
  [ "$(id -u)" -eq 0 ] || die "this needs root: sudo t2fan $*"
}

# The folder holding the fan's files, looked for where mbpfan looks.
fan_folder() {
  for d in "$PLATFORM" "$ACPI"/APP*; do
    for f in "$d"/fan*_manual; do
      [ -e "$f" ] && { printf '%s' "$d"; return 0; }
    done
  done
  return 1
}

fans() {   # the fans' numbers in folder $1
  for f in "$1"/fan*_manual; do
    [ -e "$f" ] || continue
    n=${f##*/fan}; printf '%s\n' "${n%_manual}"
  done | sort -n
}

# Gives every fan in folder $1 back to Apple's own control, and proves it. The
# chip can be too busy to answer, and can give the old answer for two seconds
# after a change, so it is asked for five, and told again only once meanwhile.
give_back() {
  told=
  for try in 1 2 3 4 5 6; do
    [ "$try" -ne 4 ] || told=
    kept=
    for n in $(fans "$1"); do
      in_list "$n" "$told" || { echo 0 > "$1/fan${n}_manual" && told="$told $n"; }
      in_list "$n" "$told" && [ "$(first_line "$1/fan${n}_manual")" = 0 ] || kept="$kept $n"
    done 2>/dev/null
    [ -n "$kept" ] || return 0
    [ "$try" -eq 6 ] || sleep 1
  done
  die "not back with Apple's own control: fan$kept. If sudo t2fan auto does not help, shut the Mac down"
}

# ---------------------------------------------------------------- the driver

# Linux 6.8 to 7.0. The tests build the driver for those Ubuntu has used.
kernel_supported() {
  major=${KERNEL%%.*}; minor=${KERNEL#*.}; minor=${minor%%[!0-9]*}
  number "$major" && number "$minor" || return 1
  [ $((major * 1000 + minor)) -ge 6008 ] && [ $((major * 1000 + minor)) -le 7000 ]
}

# Root builds with these files, so nobody else may be able to change them.
headers_are_roots() {
  owners=$(stat -L -c '%u %a' "$HEADERS" "$HEADERS/Makefile" "$HEADERS/include" "$HEADERS/scripts" 2>/dev/null) || return 1
  echo "$owners" | while read -r owner mode; do
    [ "$owner" -eq 0 ] && [ $((0$mode & 022)) -eq 0 ] || exit 1
  done
}

# The compiler the kernel was built with, where the kernel says.
compiler() {
  version=$(sed -n 's/^CONFIG_CC_VERSION_TEXT="[^"]*gcc-\([0-9][0-9]*\).*/\1/p' "$HEADERS/.config" 2>/dev/null)
  echo "gcc${version:+-$version}"
}

# What the T2 driver needs, one line each. Returns 1 if anything is missing.
driver_checks() {
  missing=0
  for place in "$STATE" "$STATE/$KERNEL"; do   # root writes and removes files there
    [ ! -L "$place" ] || { fail "$place is a link, which t2fan does not follow: sudo rm $place"; missing=1; }
  done
  if kernel_supported; then ok "Linux $KERNEL"
  else fail "Linux $KERNEL: the driver supports versions 6.8 to 7.0"; missing=1; fi
  if driver_ready; then ok "The driver is built for this kernel"
  elif [ ! -e "$HEADERS/Makefile" ]; then
    fail "Kernel headers are missing: sudo apt install linux-headers-$KERNEL"; missing=1
  elif ! headers_are_roots; then
    fail "Kernel headers in $HEADERS are incomplete, or can be changed by others than root: sudo apt install --reinstall linux-headers-$KERNEL"; missing=1
  else
    ok "Kernel headers"
    cc=$(compiler)
    if command -v "$cc" >/dev/null; then ok "The kernel's compiler, $cc"
    else fail "The kernel's compiler is missing: sudo apt install $cc"; missing=1; fi
  fi
  lockdown=$(first_line "/sys/kernel/security/lockdown")
  case "${lockdown:-[none]}" in
    *"[none]"*) ok "Kernel lockdown is off" ;;
    *) fail "Kernel lockdown is on, as it is with Secure Boot, so an unsigned driver cannot be loaded"; missing=1 ;;
  esac
  if [ "$(first_line "/sys/module/module/parameters/sig_enforce")" = Y ]; then
    fail "The kernel accepts only signed drivers, and this one is not signed"; missing=1
  else ok "Unsigned drivers are allowed"; fi
  return "$missing"
}

# One figure for the source and the driver built from it.
driver_sum() { cat "$SOURCE"/* "$(driver_file "$KERNEL")" | sha256sum | cut -d' ' -f1; }

# A driver is ready when it is the one built for this kernel from this source.
driver_ready() {
  [ -e "$(driver_file "$KERNEL")" ] && [ "$(first_line "$STATE/$KERNEL/sum")" = "$(driver_sum)" ]
}

build_driver() {
  log="$STATE/$KERNEL/build.log"
  mkdir -p "$STATE/$KERNEL" || return 1
  work=$(mktemp -d) || return 1
  trap 'rm -rf "$work"' EXIT
  cp "$SOURCE"/* "$work/" || return 1
  echo "Building the fan driver for Linux $KERNEL."
  # Nothing in root's environment may change the build, and t2fan.service
  # allows ten minutes for this and the loading.
  env -i PATH="$PATH" timeout 300 make -s -C "$HEADERS" M="$work" CC="$(compiler)" modules >"$log" 2>&1
  result=$?
  [ "$result" -ne 124 ] || echo "The build was stopped after 5 minutes." >> "$log"
  if [ "$result" -ne 0 ]; then tail -n 5 "$log"; return 1; fi
  if ! why=$( { install -m 0644 "$work/$MODULE.ko" "$(driver_file "$KERNEL")" &&
      driver_sum > "$STATE/$KERNEL/sum"; } 2>&1 ); then
    rm -f "$(driver_file "$KERNEL")"   # which may be half written
    echo "$why" | tee -a "$log"
    return 1
  fi
  rm -f "$log"
  # Drivers for kernels that are no longer installed, and nothing else.
  for old in "$STATE"/*/; do
    old=${old%/}
    if [ -L "$old" ] || [ -d "/lib/modules/${old##*/}" ]; then continue; fi
    rm -f "$old/$MODULE.ko" "$old/sum" "$old/build.log"
    rmdir "$old" 2>/dev/null
  done
  return 0
}

# The kernel's own applesmc tries T2 Macs too, and holds the chip's ports for
# some seconds before it gives up. The T2 driver cannot start until then. One
# that finds the fan is left alone. Early in a start it may not be loaded yet,
# so udev is first left to finish with the devices it has found.
wait_for_applesmc() {
  udevadm settle --timeout=30 2>/dev/null
  tries=0
  while [ -d /sys/module/applesmc ] && [ "$tries" -lt 40 ] && ! fan_folder >/dev/null; do
    rmmod applesmc 2>/dev/null
    sleep 0.5; tries=$((tries + 1))
  done
}

ALREADY="A driver for this fan is already loaded."

driver_load() {
  need_root driver-load
  mkdir -p "$STATE" || die "cannot use $STATE"
  # First, as a kernel whose own driver finds the fan needs none of the rest.
  ! is_t2 || wait_for_applesmc
  fan_folder >/dev/null && { echo "$ALREADY"; return; }
  if ! is_t2; then echo "Not a T2 Mac, so there is no driver to add."; return; fi
  checks=$(driver_checks) || { echo "$checks"; die "the driver was not added, so mbpfan cannot run the fan"; }
  driver_ready || ( build_driver ) ||
    die "the driver did not build, so mbpfan cannot run the fan"
  # More than once, as applesmc may turn up between the wait and the load.
  for attempt in 1 2 3; do
    wait_for_applesmc
    fan_folder >/dev/null && { echo "$ALREADY"; return; }
    [ ! -d "/sys/module/$MODULE" ] || rmmod "$MODULE"   # left by a start that was stopped
    insmod "$(driver_file "$KERNEL")" || {
      rm -f "$STATE/$KERNEL/sum"   # so that the next start builds it again
      die "the driver did not load, so mbpfan cannot run the fan"
    }
    fan_folder >/dev/null && { echo "The fan driver is loaded."; return; }
    rmmod "$MODULE" || die "the driver found no fan and could not be removed"
    [ "$attempt" -eq 3 ] || sleep 2
  done
  die "the driver found no fan and was removed (see: journalctl -k)"
}

driver_unload() {
  need_root driver-unload
  [ -d "/sys/module/$MODULE" ] || return 0
  rmmod "$MODULE" && echo "The fan driver is removed."
}

# Run by systemd when mbpfan ends, whatever ended it.
hand_back() {
  need_root hand-back
  d=$(fan_folder) || return 0
  give_back "$d"
  if [ "${SERVICE_RESULT:-success}" = success ]; then
    echo "The fan is back with Apple's own control."
  else
    echo "mbpfan failed ($SERVICE_RESULT). The fan is back with Apple's own control."
  fi
}

# -------------------------------------------------------------- the settings

# For sed: only the lines that mbpfan goes by, which are those under [general].
# With a setting above the first heading it goes by none of its file.
IN_GENERAL='/^[[:space:]]*\(#\|$\)/b
  /^[[:space:]]*\[.*\]/h
  x
  /^$/q
  /^[[:space:]]*\[general\]/!{
    x
    b
  }
  x'

NAMES='\(low\|high\|max\)_temp\|polling_interval\|m\(in\|ax\)_fan[0-9][0-9]*_speed'

# Into settings, a line for each: the name and its figure, of nine digits at the
# most. Of a pipe, or a file far too long for settings, nothing is read.
read_settings() {
  settings=; unread=; hidden=
  [ -e "$CONF" ] || return 0
  if [ ! -r "$CONF" ]; then hidden=1; return; fi
  if [ ! -f "$CONF" ] || [ "$(wc -c < "$CONF")" -gt 65536 ]; then unread=1; return; fi
  settings=$(sed -n -e "$IN_GENERAL" \
    -e "s/^[[:space:]]*\($NAMES\)[[:space:]]*=[[:space:]]*+\{0,1\}0*\([0-9]\{1,9\}\).*/\1 \4/p" "$CONF" 2>/dev/null)
}

# The last line of a name counts, as in mbpfan.
setting() {
  value=
  while read -r name amount; do [ "$name" != "$1" ] || value=$amount; done <<EOF
$settings
EOF
  echo "$value"
}

# The temperature mbpfan goes by: its own where the file has none, or 0.
mbpfans_temp() {   # mbpfans_temp KEY
  t=$(setting "$1")
  if [ "${t:-0}" -eq 0 ]; then
    case "$1" in low_temp) t=${STANDARD%% *} ;; max_temp) t=${STANDARD##* } ;; *) t=${STANDARD#* }; t=${t% *} ;; esac
  fi
  echo "$t"
}
shown_temp() { if [ -n "$hidden" ]; then echo null; else mbpfans_temp "$1"; fi; }   # shown_temp KEY

settings_name() {
  case "$(shown_temp low_temp) $(shown_temp high_temp) $(shown_temp max_temp)" in
    "$STANDARD") echo Standard ;;
    "$COOLER") echo Cooler ;;
    "null null null") echo "Not Known" ;;
    *) echo "Your Own" ;;
  esac
}

# All that mbpfan goes by, in words.
settings_words() {
  if [ "$(mode)" = auto ]; then echo "Apple's own control"; return; fi
  if [ -n "$hidden" ]; then settings_name; return; fi
  printf '%s (%s, %s, %s)' "$(settings_name)" "$(mbpfans_temp low_temp)" "$(mbpfans_temp high_temp)" "$(mbpfans_temp max_temp)"
  printf '%s\n' "$settings" | sed -n '/_temp/!s/ .*//p' | sort -u | while read -r key; do
    value=$(setting "$key")
    case "$key $value" in *" 0"|"polling_interval 1") ;; *) printf ', %s %s' "$key" "$value" ;; esac
  done
  echo
}

change() {   # change WAS IS: as a line, if there is one
  [ -z "$1" ] || [ "$1" = "$2" ] || echo "The settings changed from $1 to $2."
}

# Leaves the change since the settings were $1 for the watch to write in the
# system's log, as all that t2fan does is found under its services there.
note_change() {
  is=$(settings_words)
  line=$(change "$1" "$is")
  if [ -d "$RECORD" ]; then
    [ -z "$line" ] || echo "$line" >> "$RECORD/changes"
    echo "$is" | keep settings
  elif [ -n "$line" ]; then logger -t t2fan "$line"; fi 2>/dev/null
}

# The changes since the last look, by a command or by hand. None while a command
# is changing the settings, as it may yet put them back.
changes() (
  [ ! -e "$LOCK" ] || { exec 9< "$LOCK" && flock --nonblock --shared 9; } || exit 0
  if [ -e "$RECORD/changes" ]; then cat "$RECORD/changes"; rm "$RECORD/changes"; fi
  read_settings
  was=$(first_line "$RECORD/settings"); is=$(settings_words)
  [ "$was" != "$is" ] || exit 0
  change "$was" "$is"
  echo "$is" | keep settings
)

# Why mbpfan cannot read its settings, if so. It then goes by its own. It runs as
# root without root's right to read every file, and in a system without some folders.
out_of_reach() {
  file=$(readlink -m "$CONF")
  if [ -L "$CONF" ]; then
    case "$file" in /home/*|/root/*|/run/*|/tmp/*|/var/tmp/*) echo "it leads to $file, where mbpfan may not look"; return ;; esac
  fi
  [ ! -e "$file" ] || [ -n "$(find "$file" -maxdepth 0 \( -uid 0 -perm -u=r -o ! -uid 0 -gid 0 -perm -g=r \
    -o ! -uid 0 ! -gid 0 -perm -o=r \))" ] || echo "its owner and mode ($(stat -c '%U %a' "$file")) keep mbpfan from reading it"
}

# What in mbpfan's settings could keep a fan slow on a hot processor, a line each.
unsafe_settings() {
  [ -z "$hidden" ] || return 0
  [ -z "$unread" ] || echo "it is not a plain file of at most 64 KB, so t2fan does not read it"
  hot=$(mbpfans_temp max_temp)
  [ "$hot" -le "$HIGHEST" ] || echo "max_temp is $hot, but from $HIGHEST C the fan must be at full speed"
  every=$(setting polling_interval)
  [ "${every:-1}" -le "$SLOWEST" ] || echo "polling_interval is $every, but mbpfan must look every $SLOWEST seconds or sooner"
  d=$(fan_folder) && for n in $(fans "$d"); do
    most=$(setting "max_fan${n}_speed")
    if [ "${most:-0}" -ge "$TOO_FAST" ]; then
      echo "max_fan${n}_speed is $most, but no fan takes a speed of $TOO_FAST or more"; continue
    fi
    if [ "${most:-0}" -eq 0 ] || ! full=$(full_speed "$d" "$n"); then continue; fi
    [ $((most * 10)) -ge $((full * 9)) ] || echo "max_fan${n}_speed is $most, but the full speed of fan $n is $full"
  done
  return 0
}

wrong_settings() { out_of_reach; unsafe_settings; }   # a line each

# Changes the three figures in mbpfan's own file and nothing else in it.
write_settings() {   # write_settings LOW HIGH MAX
  [ -e "$CONF" ] || die "$CONF is missing"
  file=$(readlink -f "$CONF")
  for key in low_temp high_temp max_temp; do
    [ -n "$(setting $key)" ] || die "$CONF has no $key line that mbpfan would read, so it was left as it is"
  done
  # A copy first, which keeps the file's owner and mode.
  new=$(mktemp "$file.XXXXXX") || die "cannot write beside $CONF"
  if cp -p "$file" "$new" && sed -e "$IN_GENERAL" \
      -e "s/^\([[:space:]]*low_temp[[:space:]]*=[[:space:]]*\)+\{0,1\}[0-9][0-9]*/\1$1/" \
      -e "s/^\([[:space:]]*high_temp[[:space:]]*=[[:space:]]*\)+\{0,1\}[0-9][0-9]*/\1$2/" \
      -e "s/^\([[:space:]]*max_temp[[:space:]]*=[[:space:]]*\)+\{0,1\}[0-9][0-9]*/\1$3/" \
      "$file" > "$new" && mv "$new" "$file"; then read_settings; return; fi
  rm -f "$new"
  die "could not write $CONF"
}

# One change at a time: the next waits for this one to end. Only root can open
# the file, so no other user can hold it.
alone() {
  { (umask 077 && : >> "$LOCK") && exec 9< "$LOCK" && flock 9; } || die "$LOCK could not be used"
}

# mbpfan works out its speeds only as it starts, so a reload is not enough.
start_mbpfan() {
  systemctl reset-failed mbpfan.service 2>/dev/null
  systemctl restart mbpfan.service || return 1
  # It reads its settings, and may refuse them, after it has started. systemd
  # then starts it again, so it must be running and never have been restarted.
  sleep 1
  systemctl is-active --quiet mbpfan.service && [ "$(about mbpfan.service NRestarts)" = 0 ]
}

# Neither the driver nor mbpfan is started then.
in_recovery() { is_mac && first_line /proc/cmdline | grep -Eq '(^| )recovery( |=|$)'; }

# Adds the T2 driver if it is not there, as after it was removed by hand.
add_driver() {
  is_mac || die "this is not a Mac (it is: $(model)), so t2fan does nothing here"
  ! in_recovery || die "Linux was started in recovery mode, where mbpfan does not run: restart the Mac as usual first"
  [ "$(systemctl is-active t2fan.service)" != activating ] ||
    die "the driver is still being built for Linux $KERNEL: try again in a minute (see: t2fan status)"
  is_t2 && ! fan_folder >/dev/null || return 0
  echo "Adding the fan driver first. This can take a minute."
  systemctl reset-failed t2fan.service 2>/dev/null
  systemctl restart t2fan.service ||
    die "the fan driver could not be added, so the settings are as they were (see: t2fan status)"
}

run_mbpfan() {   # run_mbpfan COMMAND LOW HIGH MAX
  need_root "$1"
  alone
  read_settings   # as another command may have changed them meanwhile
  add_driver
  # Its own line for max_temp is about to be put right.
  unsafe=$(wrong_settings | sed '/^max_temp/d')
  [ -z "$unsafe" ] || die "nothing was changed, as $CONF is not safe as it is:
$unsafe"
  note_change "$(first_line "$RECORD/settings")"   # one made by hand just before
  was=$(settings_words)
  # From here a change is finished or put back, even if the terminal goes away.
  trap '' HUP INT TERM
  before="$(setting low_temp) $(setting high_temp) $(setting max_temp)"
  running=$(systemctl is-active mbpfan.service)
  write_settings "$2" "$3" "$4"
  if ! start_mbpfan; then
    # shellcheck disable=SC2086   # three figures
    write_settings $before
    if [ "$running" = active ]; then start_mbpfan; else systemctl stop mbpfan.service; fi
    die "mbpfan did not start, so its settings are as they were (see: t2fan status)"
  fi
  systemctl --quiet enable mbpfan.service; result=$?
  note_change "$was"
  [ "$result" -eq 0 ] || die "mbpfan is running but could not be set to start with the Mac"
  echo "$(settings_name): least speed below $2 C, rising from $3 C, full speed from $4 C."
}

# The full speed of fan $2 in folder $1, as far as mbpfan goes by itself.
full_speed() {
  full=$(first_line "$1/fan$2_max"); number "$full" || return 1
  [ "$full" -le "$MBPFANS_MOST" ] || full=$MBPFANS_MOST
  echo "$full"
}

# What mbpfan takes as the least and the most speed of fan $2 in folder $1.
# Returns 1 if the fan does not say.
mbpfans_least() {
  least=$(setting "min_fan$2_speed")
  if [ "${least:-0}" -eq 0 ]; then
    least=$(first_line "$1/fan$2_min"); number "$least" || return 1
    [ "$least" -ge "$MBPFANS_LEAST" ] || least=$MBPFANS_LEAST
  fi
  echo "$least"
}
mbpfans_most() {
  most=$(setting "max_fan$2_speed")
  if [ "${most:-0}" -eq 0 ]; then full_speed "$1" "$2"; else echo "$most"; fi
}

set_own() {
  need_root "set ${*:-LOW HIGH MAX}"
  [ $# -eq 3 ] || die "give three temperatures, for example: sudo t2fan set 55 60 80"
  own=
  for asked in "$@"; do
    t=${asked#"${asked%%[!0]*}"}   # 055 is 55
    own="$own $t"
    if ! number "$t" || [ ${#t} -gt 3 ] || [ "$t" -lt "$LOWEST" ] || [ "$t" -gt "$HIGHEST" ]; then
      die "\"$asked\" must be a whole number from $LOWEST to $HIGHEST C: a cooler processor needs no more fan, and a hotter one is near its limit"
    fi
  done
  # shellcheck disable=SC2086   # three figures
  set -- $own
  [ "$2" -gt "$1" ] || die "HIGH must be above LOW ($1)"
  [ "$3" -gt "$2" ] || die "MAX must be above HIGH ($2)"
  # mbpfan changes the speed by a whole number for each degree, which would be 0.
  [ $(($3 - $1)) -le "$WIDEST" ] ||
    die "MAX must be at most $WIDEST C above LOW ($1): over a wider range mbpfan may not change the fan's speed"
  add_driver   # without it the fan's range is not known
  d=$(fan_folder) && for n in $(fans "$d"); do
    if ! least=$(mbpfans_least "$d" "$n") || ! most=$(mbpfans_most "$d" "$n"); then
      die "the range of speeds of fan $n could not be read: try again"
    fi
    [ $((most - least)) -ge $((($3 - $1) * ($3 - $1 + 1) / 2)) ] ||
      die "MAX must be nearer to LOW ($1): fan $n has so small a range of speeds that mbpfan may not change its speed"
  done
  run_mbpfan "set $*" "$@"
}

auto() {
  need_root auto
  alone
  read_settings
  note_change "$(first_line "$RECORD/settings")"
  was=$(settings_words)
  systemctl --quiet disable --now mbpfan.service || die "mbpfan could not be stopped"
  note_change "$was"
  d=$(fan_folder) ||
    die "mbpfan is off, now and after a restart, but the fan could not be checked without its driver (see: t2fan status)"
  give_back "$d"
  echo "The fan is with Apple's own control, now and after a restart."
}

# ----------------------------------------------------------------- the status

why_apple() {
  if in_recovery; then echo "Linux was started in recovery mode"; return; fi
  if ! fan_folder >/dev/null; then
    if ! is_mac; then echo "this is not a Mac"
    elif ! is_t2; then echo "the kernel's applesmc driver found no fan"
    elif ! reason=$(driver_checks); then
      printf '%s\n' "$reason" | sed -n 's/^  \[FAIL\] //p' | head -n 1
    elif [ -e "$STATE/$KERNEL/build.log" ]; then
      if [ "$(systemctl is-active t2fan.service 2>/dev/null)" = activating ]; then
        echo "the driver is being built for Linux $KERNEL"
      else echo "the driver did not build (see $STATE/$KERNEL/build.log)"; fi
    else echo "the driver is not loaded (see: journalctl -u t2fan)"; fi
    return
  fi
  case "$(systemctl is-enabled mbpfan.service 2>/dev/null) $(systemctl is-active mbpfan.service 2>/dev/null)" in
    disabled*) echo "you chose auto" ;;
    *" ") echo "systemd does not say why" ;;
    *failed) echo "mbpfan has failed (see: journalctl -u mbpfan)" ;;
    *" activating") echo "mbpfan is starting" ;;
    *" active") echo "mbpfan is running but has not taken it (if that lasts: sudo systemctl restart mbpfan)" ;;
    *) echo "mbpfan is stopped" ;;
  esac
}

# What runs fan $2 of folder $1: mbpfan, apple, or nothing if mbpfan has ended
# and the fan is still at the speed it asked for.
runs_fan() {
  case "$(first_line "$1/fan$2_manual")" in
    0) echo apple ;;
    1) case "$(systemctl is-active mbpfan.service 2>/dev/null)" in
        active) echo mbpfan ;; '') echo unknown ;; *) echo nothing ;;
      esac ;;
    *) echo unknown ;;
  esac
}

show_fans() {
  if ! d=$(fan_folder); then
    row "Run By" "not known without a driver: $(why_apple)"
    return
  fi
  for n in $(fans "$d"); do
    label=$(first_line "$d/fan${n}_label" | sed 's/[[:space:]]*$//')
    now=$(first_line "$d/fan${n}_input")
    low=$(first_line "$d/fan${n}_min"); high=$(first_line "$d/fan${n}_max")
    if number "$now" && number "$low" && number "$high" && [ "$high" -gt "$low" ]; then
      share=$(( (now - low) * 100 / (high - low) ))
      [ "$share" -ge 0 ] || share=0
      row "Fan $n" "$(thousands "$now") RPM, $share% of its range ($(thousands "$low") to $(thousands "$high"))${label:+, $label}"
    else row "Fan $n" "speed not readable${label:+, $label}"; fi
    case "$(runs_fan "$d" "$n")" in
      mbpfan) target=$(first_line "$d/fan${n}_output")
        row "Run By" "mbpfan${target:+, asking for $(thousands "$target") RPM}" ;;
      apple) row "Run By" "Apple's own control: $(why_apple)" ;;
      nothing) row "Run By" "nothing, so it stays at this speed: sudo t2fan auto gives it back" ;;
      *) row "Run By" "not readable" ;;
    esac
  done
}

read_temperature() {   # into hottest, limit and cores
  hottest=0; limit=; cores=
  for h in /sys/class/hwmon/hwmon*; do
    [ "$(first_line "$h/name")" = coretemp ] || continue
    for f in "$h"/temp*_input; do
      t=$(first_line "$f"); number "$t" || continue
      t=$((t / 1000)); [ "$t" -gt "$hottest" ] && hottest=$t
      case "$(first_line "${f%_input}_label")" in Core*) cores="$cores $t" ;; esac
      crit=$(first_line "${f%_input}_crit"); number "$crit" && limit=$((crit / 1000))
    done
  done
}

show_temperature() {
  read_temperature
  if [ "$hottest" -eq 0 ]; then row Processor "temperature not readable"; return; fi
  row Processor "$hottest C at its hottest${limit:+, its limit is $limit C}"
  [ -z "$cores" ] || row "Each Core" "${cores# } C"
}

show_driver() {
  if [ -d "/sys/module/$MODULE" ]; then
    row Driver "$MODULE $(first_line "/sys/module/$MODULE/version"), added by t2fan"
  elif fan_folder >/dev/null; then row Driver "the kernel's own applesmc"
  else row Driver "none loaded"; fi
  built=
  for f in "$STATE"/*/"$MODULE.ko"; do
    [ -e "$f" ] || continue
    k=${f%/*}; built="$built ${k##*/}"
  done
  [ -z "$built" ] || row "Built For" "Linux$built"
}

about() { systemctl show -p "$2" --value "$1"; }   # about UNIT PROPERTY

# After a sleep mbpfan may still have the processor's files from before it open,
# as its own commit d3399e0 describes. 2.4.0 also takes the fan again without
# setting its speed.
slept() {   # since the mbpfan that is running started
  systemctl show -p ActiveState -p ActiveEnterTimestampMonotonic mbpfan.service sleep.target 2>/dev/null | awk -F= '
    $1 == "ActiveState" { state[++n] = $2 }
    $1 == "ActiveEnterTimestampMonotonic" { since[++m] = $2 }
    END { exit !(state[1] == "active" && since[2] + 0 > since[1] + 0) }'
}

show_service() {
  state=$(systemctl is-active mbpfan.service 2>/dev/null)
  case "$state" in active) state=running ;; '') row mbpfan "not known, as systemd does not answer"; return ;; esac
  case "$(systemctl is-enabled mbpfan.service 2>/dev/null)" in
    enabled) boot="starts with the Mac" ;; *) boot="does not start with the Mac" ;;
  esac
  row mbpfan "$state, $boot"
  if [ "$state" = running ]; then
    row Since "$(about mbpfan.service ActiveEnterTimestamp)"
    row Restarted "$(about mbpfan.service NRestarts) times after a crash"
    if slept; then
      row Slept "since mbpfan started, so it may have old temperatures or an old speed;"
      row "" "to put that right: sudo systemctl restart mbpfan"
    fi
  fi
}

# mbpfan reads its settings only as it starts.
outdated() {
  [ "$(systemctl is-active mbpfan.service 2>/dev/null)" = active ] || return 1
  since=$(systemctl show --timestamp=unix -p ActiveEnterTimestamp --value mbpfan.service); since=${since#@}
  edited=$(stat -L -c %Z "$CONF" 2>/dev/null)
  number "$since" && number "$edited" && [ "$edited" -gt "$since" ]
}

status() {
  echo "Fan"
  show_fans
  echo
  echo "Temperature"
  show_temperature
  echo
  echo "Settings"
  row Temperatures "$(settings_name)"
  if [ -n "$hidden" ]; then
    row "" "only root can read them: sudo t2fan status"
  else
    row "Least Speed" "below $(mbpfans_temp low_temp) C"
    row Rising "from $(mbpfans_temp high_temp) C"
    row "Full Speed" "from $(mbpfans_temp max_temp) C"
  fi
  row File "$CONF"
  if outdated; then
    row Changed "since mbpfan started, so it still goes by the ones before;"
    row "" "to use these: sudo systemctl restart mbpfan"
  fi
  wrong_settings | while IFS= read -r line; do row "Not Safe" "$line"; done
  echo
  echo "Service"
  show_service
  show_driver
  echo
  echo "Mac"
  if is_t2; then row Model "$(model), with the T2 chip"; else row Model "$(model)"; fi
  row Linux "$KERNEL"
  row t2fan "$VERSION"
}

# ------------------------------------------------- the status for a program

figure() { if number "$1"; then printf '%s' "$1"; else printf null; fi; }
quoted() { printf '"%s"' "$(printf '%s' "$1" | tr -cd ' -~' | sed 's/["\\]/\\&/g')"; }

mode() {
  if [ "$(systemctl is-enabled mbpfan.service 2>/dev/null)" = disabled ]; then echo auto; return; fi
  case "$(settings_name)" in Standard) echo standard ;; Cooler) echo cooler ;; "Not Known") echo unknown ;; *) echo set ;; esac
}

faults() {   # one line each; uses what read_temperature found
  if d=$(fan_folder); then
    for n in $(fans "$d"); do
      number "$(first_line "$d/fan${n}_input")" || echo "the speed of fan $n is not readable"
      case "$(runs_fan "$d" "$n")" in
        apple) [ "$(mode)" = auto ] || echo "fan $n is with Apple's own control: $(why_apple)" ;;
        nothing) echo "nothing runs fan $n, which stays at its last speed" ;;
        unknown) echo "what runs fan $n is not readable" ;;
      esac
    done
  else why_apple; fi
  [ "$hottest" -gt 0 ] || echo "the temperature is not readable"
  wrong_settings | sed "s|^|$CONF is not safe: |"
  if slept; then echo "the Mac has slept since mbpfan started, so it may have old temperatures or an old speed"; fi
}

figures_json() {   # all but the watch's record, and the last brace
  read_temperature
  printf '{"t2fan":"%s","model":%s,"linux":%s,"mode":"%s","low":%s,"high":%s,"max":%s,"fans":[' \
    "$VERSION" "$(quoted "$(model)")" "$(quoted "$KERNEL")" "$(mode)" \
    "$(shown_temp low_temp)" "$(shown_temp high_temp)" "$(shown_temp max_temp)"
  if d=$(fan_folder); then
    comma=
    for n in $(fans "$d"); do
      printf '%s{"fan":%s,"name":%s,"run_by":"%s"' "$comma" "$n" \
        "$(quoted "$(first_line "$d/fan${n}_label" | sed 's/[[:space:]]*$//')")" "$(runs_fan "$d" "$n")"
      printf ',"least":%s,"most":%s' "$(figure "$(first_line "$d/fan${n}_min")")" "$(figure "$(first_line "$d/fan${n}_max")")"
      printf ',"speed":%s,"target":%s}' "$(figure "$(first_line "$d/fan${n}_input")")" "$(figure "$(first_line "$d/fan${n}_output")")"
      comma=,
    done
  fi
  [ "$hottest" -gt 0 ] || hottest=
  printf '],"temperature":%s,"limit":%s,"faults":[' "$(figure "$hottest")" "$(figure "$limit")"
  hottest=${hottest:-0}
  comma=
  faults | while IFS= read -r fault; do printf '%s%s' "$comma" "$(quoted "$fault")"; comma=,; done
  printf ']'
}

last_hour() { hour=$(first_line "$RECORD/hour"); echo "${hour:-null}"; }

status_json() {
  figures_json
  printf ',"hour":%s,"events":[%s]}\n' "$(last_hour)" "$(first_line "$RECORD/events")"
}

# ------------------------------------------------------------- the watching

# How often mbpfan, as process $1, has gone to sleep and so finished a round.
rounds() { sed -n 's/^voluntary_ctxt_switches:[[:space:]]*//p' "/proc/$1/status" 2>/dev/null; }

# How many looks, five seconds apart, may find mbpfan where it was: never more
# than ten, whatever its settings say.
patience() {
  every=$(setting polling_interval); every=${every:-1}
  [ "$every" -le "$SLOWEST" ] || every=$SLOWEST
  echo $(( (2 * every + 10) / 5 ))
}

# Whether fan $2 of folder $1 has been told to run at mbpfan's full speed. A chip
# may change a speed a little, so nine tenths counts. One that gives no speed
# gives no sign of it. With a third argument, a lower full speed that mbpfan's
# settings give does not count.
at_full_speed() {
  asked=$(first_line "$1/fan$2_output"); chips=$(first_line "$1/fan$2_max")
  number "$asked" && number "$chips" || return 1
  if [ $# -eq 3 ]; then full=$(full_speed "$1" "$2"); else full=$(mbpfans_most "$1" "$2"); fi
  [ "$full" -le "$chips" ] || full=$chips
  [ $((asked * 10)) -ge $((full * 9)) ]
}

# How mbpfan fails a fan it runs, if it does. Without a temperature it can read,
# it keeps the last one and its speed. With the processor at MAX or above it asks
# for full speed once, and never again if the chip refused that. From HIGHEST the
# fan must be at full speed, whatever mbpfan's settings say.
failing() {
  read_temperature
  hot=$(mbpfans_temp max_temp); any=
  [ "$hottest" -lt "$HIGHEST" ] || { hot=$HIGHEST; any=any; }
  { [ "$hottest" -eq 0 ] || [ "$hottest" -ge "$hot" ]; } && d=$(fan_folder) || return 1
  for n in $(fans "$d"); do
    [ "$(runs_fan "$d" "$n")" = mbpfan ] || continue
    if [ "$hottest" -eq 0 ]; then echo "run fan $n with no temperature to read"; return; fi
    at_full_speed "$d" "$n" $any || { echo "run fan $n with no sign of full speed on a hot Mac"; return; }
  done
  return 1
}

# Whether a fan is still at the speed that mbpfan asked for, and mbpfan will not
# run again. It has failed for good, and the chip took no answer while the fan was
# being handed back; or Linux crashed, and is now in recovery mode. A speed that a
# person set by hand is not told from it there.
left_behind() {
  case $(systemctl is-active mbpfan.service 2>/dev/null) in
  failed) why="has failed" ;;
  inactive) in_recovery || return 1; why="does not run in recovery mode" ;;
  *) return 1 ;;
  esac
  d=$(fan_folder) || return 1
  for n in $(fans "$d"); do [ "$(runs_fan "$d" "$n")" != nothing ] || return 0; done
  return 1
}

# What a service has used, by the kernel's own count: the processor time in
# microseconds, and the memory it holds in bytes, without the files that the
# kernel keeps only while there is room.
used() {
  group=/sys/fs/cgroup/system.slice/$1.service
  cat "$group/cpu.stat" "$group/memory.stat" "$group/memory.current" 2>/dev/null | awk '
    { found[$1] = $2 }
    NF == 1 { all = $1 }
    END {
      time = "usage_usec" in found ? found["usage_usec"] : "null"
      held = all - found["file"] + found["shmem"] - found["slab_reclaimable"]
      if (held < 0) held = 0
      print time, (all != "" && "file" in found) ? sprintf("%.0f", held) : "null"
    }'
}

# One line of figures: the time, the temperature and whether it is at MAX, the
# seconds since the Mac started and what mbpfan and the watch have used, then each
# fan's number, its speed and whether it has been told to run at full speed.
reading() {
  read_temperature
  hot=0; [ "$hottest" -lt "$(mbpfans_temp max_temp)" ] || hot=1
  up=$(first_line /proc/uptime)
  printf '%s %s %s %s %s %s' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$hottest" "$hot" \
    "$(figure "${up%%.*}")" "$(used mbpfan)" "$(used t2fan-watch)"
  if d=$(fan_folder); then
    for n in $(fans "$d"); do
      if at_full_speed "$d" "$n"; then told=1; else told=0; fi
      printf ' %s %s %s' "$n" "$(figure "$(first_line "$d/fan${n}_input")")" "$told"
    done
  fi
  echo
}

# How often mbpfan and the watch were started again, and how often Linux ended
# each for want of memory, as systemd wrote in its log: process 1, as anyone may
# write the rest. The kernel's own log has the kills in containers too, under the
# same names.
service_counts() {
  printf '%s %s ' "$(figure "$(about mbpfan.service NRestarts)")" "$(figure "$(about t2fan-watch.service NRestarts)")"
  if ended=$(journalctl -b -q -o cat --output-fields=UNIT "MESSAGE_ID=$ENDED_FOR_MEMORY" \
      _PID=1 UNIT=mbpfan.service UNIT=t2fan-watch.service 2>/dev/null); then
    printf '%s\n' "$ended" | awk '{ count[$1]++ } END { print count["mbpfan.service"] + 0, count["t2fan-watch.service"] + 0 }'
  else echo "null null"; fi
}

# An hour of those lines as one figure each. What was not readable is left out.
hour_json() {
  awk -v counts="$(service_counts)" '
    function minutes(lines) { return int(lines / 2 + 0.5) }   # one each 30 seconds
    function seen(what, value) {
      if (!(what in low) || value < low[what]) low[what] = value
      if (!(what in high) || value > high[what]) high[what] = value
    }
    function range(what) {
      if (!(what in low)) return "\"low\":null,\"high\":null"
      return "\"low\":" low[what] ",\"high\":" high[what]
    }
    function service(n, time, held) {   # a count that went back began again
      if (time != "null") {
        if (n in time_was) {
          spent[n] += time + 0 < time_was[n] + 0 ? time : time - time_was[n]
          passed[n] += $4 - up_was[n]
        }
        time_was[n] = time; up_was[n] = $4
      }
      holds[n] = held
      if (held != "null" && held + 0 > most[n] + 0) most[n] = held
    }
    function megabytes(bytes) {
      return bytes == "" || bytes == "null" ? "null" : sprintf("%.1f", bytes / 1048576)
    }
    function percent(n) {   # of one core
      return passed[n] > 0 ? sprintf("%.2f", spent[n] / passed[n] / 10000) : "null"
    }
    NR == 1 { from = $1 }
    { service(1, $5, $6); service(2, $7, $8) }
    $2 > 0 { seen("heat", $2 + 0); sum += $2; count++ }
    {
      to = $1; hot += $3
      for (i = 9; i < NF; i += 3) {
        if (!($i in full)) order[++fans] = $i
        if ($(i + 1) != "null") seen($i, $(i + 1) + 0)
        full[$i] += $(i + 2)
      }
    }
    END {
      average = count ? int(sum / count + 0.5) : "null"
      printf "{\"from\":\"%s\",\"to\":\"%s\",", from, to
      printf "\"temperature\":{%s,\"average\":%s},", range("heat"), average
      printf "\"minutes_at_max\":%d,\"fans\":[", minutes(hot)
      for (i = 1; i <= fans; i++) {
        n = order[i]
        printf "%s{\"fan\":%s,%s,\"minutes_at_full\":%d}", comma, n, range(n), minutes(full[n])
        comma = ","
      }
      printf "],\"services\":["
      split("mbpfan t2fan-watch", name)
      split(counts, count_of)   # both restarts, then both kills
      for (n = 1; n <= 2; n++) {
        printf "%s{\"service\":\"%s\",\"mb\":%s,", (n > 1 ? "," : ""), name[n], megabytes(holds[n])
        printf "\"most\":%s,\"cpu\":%s,", megabytes(most[n]), percent(n)
        printf "\"restarts\":%s,\"killed\":%s}", count_of[n], count_of[n + 2]
      }
      print "]}"
    }' "$RECORD/readings"
}

# The last ten things that t2fan's services said, the newest first. Not
# everyone can read them in the system's log.
events_json() {
  comma=
  journalctl --sync
  journalctl -b -q --no-hostname --utc -o short-iso -n 10 -g '^(?!\{| *\[ OK)' -t t2fan \
      -u t2fan.service -u mbpfan.service -u t2fan-watch.service |
    while read -r at _ what; do
      printf '%s{"at":"%sZ","what":%s}' "$comma" "${at%+*}" "$(quoted "$what")"; comma=,
    done
}

keep() { cat > "$RECORD/$1.new" && mv "$RECORD/$1.new" "$RECORD/$1"; }   # never seen half written

# Run by systemd all the time. An mbpfan that has stopped working is ended, so
# that the fan goes back to Apple's own control and mbpfan starts again, unless
# its settings are what keeps the fan slow. The status goes to the system's log
# when a service has started again, when more than a speed or a temperature in it
# has changed, and once an hour. So does each change of the settings, by a
# command or by hand.
watch() {
  need_root watch
  pid=0; round=; still=0; fails=0; looks=0; said=
  while :; do
    last=$round
    round=$(rounds "$pid")
    [ -n "$round" ] || pid=$(about mbpfan.service MainPID); pid=${pid:-0}
    if [ -n "$round" ] && [ "$round" = "$last" ]; then still=$((still + 1)); else still=0; fi
    if [ "$fails" -gt 0 ] || [ $((looks % 6)) -eq 0 ]; then
      read_settings
      if how=$(failing); then fails=$((fails + 1)); else fails=0; fi
    fi
    wrong=
    if [ $((still + fails)) -eq 0 ]; then :
    elif [ "$still" -ge "$(patience)" ]; then wrong="mbpfan has done nothing for $((still * 5)) seconds"
    elif [ "$fails" -gt "$(patience)" ]; then wrong="mbpfan has $how for $(((fails - 1) * 5)) seconds"
    fi
    if [ -n "$wrong" ]; then
      if [ "$pid" -gt 0 ] && [ "$(about mbpfan.service MainPID)" = "$pid" ]; then
        unsafe=$(unsafe_settings | head -n 1)
        if [ -n "$unsafe" ]; then echo "$wrong, so it is stopped until its settings are put right. In $CONF, $unsafe."
        else echo "$wrong, so it is ended and started again."; fi
        kill -KILL "$pid"
        [ -z "$unsafe" ] || systemctl stop mbpfan.service
      fi
      pid=0; still=0; fails=0
    fi
    if [ -e "$RECORD/changes" ] || [ $((looks % 6)) -eq 0 ]; then
      change=$(changes)
      [ -z "$change" ] || { echo "$change"; said=; }
    fi
    if [ $((looks % 6)) -eq 0 ]; then
      # Without this for two minutes, systemd starts a watch that hangs again.
      [ -z "${NOTIFY_SOCKET:-}" ] || systemd-notify WATCHDOG=1
      if left_behind; then
        ( give_back "$d" ) && echo "mbpfan $why. The fan is back with Apple's own control."
      fi
      line=$(reading); echo "$line" >> "$RECORD/readings"   # at once, so never half a line
      if [ "$(wc -l < "$RECORD/readings")" -ge 120 ]; then   # one each 30 seconds
        hour_json | keep hour
        rm "$RECORD/readings"
      fi
      now=$(figures_json)
      steady=$(printf '%s' "$now" | sed 's/"\(speed\|target\|temperature\)":[0-9]*//g'
        systemctl show -p InvocationID --value mbpfan.service t2fan.service)
      if [ "$steady" != "$said" ] || [ "$looks" -ge 720 ]; then
        events_json | keep events
        printf '%s,"hour":%s}\n' "$now" "$(last_hour)"
        said=$steady; looks=0
      fi
    fi
    looks=$((looks + 1))
    sleep 5
  done
}

check() {
  wrong=0
  if is_mac; then ok "A Mac: $(model)"; else fail "Not a Mac: $(model)"; wrong=1; fi
  if fan_folder >/dev/null; then ok "A fan driver is loaded, so nothing more is needed"
  elif is_t2; then
    driver_checks || wrong=1
    driver_ready || info "The driver is not built for this kernel yet; the service builds it $(if in_recovery; then echo "at the next usual start of the Mac"; else echo "as it starts"; fi)"
  elif [ "$wrong" -eq 0 ]; then
    fail "The kernel's applesmc driver found no fan: sudo modprobe applesmc"; wrong=1
  fi
  if is_t2 && ! in_list "$(model)" "$PROVEN_T2"; then
    info "The driver has not been shown working on this model yet, only on $PROVEN_T2"
  fi
  return "$wrong"
}

usage() {
  cat <<EOF
Fan control for Intel Macs.

  t2fan status                  the fan, the temperature and what runs the fan
  t2fan status --json           the main figures and what is wrong, for a program
  t2fan check                   what this Mac needs, changing nothing
  sudo t2fan auto               Apple's own control
  sudo t2fan standard           mbpfan, with its own temperatures ($STANDARD C)
  sudo t2fan cooler             mbpfan, cooler and louder ($COOLER C)
  sudo t2fan set LOW HIGH MAX   mbpfan, with your own temperatures
  t2fan help                    this summary
  t2fan version                 the version

Below LOW the fan is at its least speed, above HIGH it speeds up as the
processor warms, and from MAX it is at full speed. A choice lasts until you
make another. See also: man t2fan
EOF
}

read_settings
# shellcheck disable=SC2086   # the settings are three figures
case "${*:-status}" in
  status) status ;;
  "status --json") status_json ;;
  check) check ;;
  auto) auto ;;
  standard) run_mbpfan standard $STANDARD ;;
  cooler) run_mbpfan cooler $COOLER ;;
  set|"set "*) shift; set_own "$@" ;;
  driver-load) driver_load ;;
  driver-unload) driver_unload ;;
  hand-back) hand_back ;;
  watch) watch ;;
  help|--help|-h) usage ;;
  version|--version) echo "t2fan $VERSION" ;;
  *) echo "t2fan: not understood: $*" >&2; usage >&2; exit 2 ;;
esac
