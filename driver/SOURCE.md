# Where the driver comes from

`applesmc.c` and `module-version.h` come from
[ajdailey/applesmc-t2-dkms](https://github.com/ajdailey/applesmc-t2-dkms),
release 0.2.1, tag `v0.2.1`, commit `99f7a72d36c8d8ced8f0ad3ec4a8facb83a1120f`.

There, `applesmc.c` is `drivers/hwmon/applesmc.c` from Linux 7.2.15 with
patches 3001 to 3009 of t2linux's
[linux-t2-patches](https://github.com/t2linux/linux-t2-patches), commit
`7214248ed18659d576cc3a7feda20329d1eefc6f` (by Paul Pawlowski, Aun-Ali Zaidi
and Orlando Chamberlain, kept up to date by Aditya Garg and others) and one patch
that hands the fan back to the T2 chip when the driver is removed.

| File as released there | sha256 |
|---|---|
| `applesmc.c` | `76359730d23fb4338ddd5e0d20d75b0cabc61868fdcffd7acde3d10ea3cba062` |
| `module-version.h` | `9e3a40973a39c6d9167851b09a0213318d2cd408f30b6574de96ffaea7fd6043` |

## What is changed here

`t2fan.patch` holds every change to `applesmc.c`:

- **Keyboard light:** setting its brightness used the wrong structure, and
  wrote to memory that was not the driver's.
- **Motion sensor:** reading it as an input device used a null pointer.
- **Start:** if the chip's number of keys changed while the driver was
  starting, its list of temperature sensors pointed at freed memory.
- **Setting a speed:** it is kept within the chip's own least and most for the
  fan, or the last it gave when it is too busy to say. The least speed itself
  can no longer be changed.
- **A busy chip:** the write that takes a fan, sets its speed or hands it back
  is tried three times.
- **Reading a speed:** one too large to be real is an error, not worked out
  with a shift the C language leaves undefined.
- **The kernel's log:** each kind of refusal by the chip is written there at most
  ten times in five seconds, as any user may read the driver's files.
- **Light sensor:** one that answers with less than the driver looks at showed
  bytes left on the kernel's stack.
- **Handing the fan back:** a fan that the chip gave no answer about was passed
  over. It is now written to as well, and the kernel's log says which fan was
  not handed back.
- **Removal:** the fan's files go before the fan is handed back, so nothing can
  take it again in between.

Each was undone in turn, and the memory test failed every time, but for the
light sensor's: that was found by reading, and no test shows it.

One thing is left as it was there: every read and write waits for its turn at the
chip, so many programs that read the driver's files at once slow down mbpfan's
writes. At worst mbpfan is taken to have stopped, and Apple's own control has the
fan.

To take a newer release, copy both files in, apply what is still needed of the
patch, and update the commit and the hashes here and the version in `Kbuild`.

`Kbuild` and `compat.h` are this project's: the build file, and what kernels
older than Linux 7.0 lack.
