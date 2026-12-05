Galaxy M10 (SM-M105M, m10lte, Exynos 7870) on the J7 Prime XNU

The M10 has the same SoC as the J7 Prime, so it reuses the A5XELTE kernel configuration (4 KiB
pages, Cortex-A53, GICv2). What differs, and what this branch adds:

| | J7 Prime | Galaxy M10 |
|---|---|---|
| Panel / scanout | 1080x1920, 4320-byte rows at 0x67000000 | 720x1520, 2880-byte rows at 0x67000000 |
| First code after S-Boot | the XNU loader (BOOT) | U-Boot (exynos-mobile, BOOT); it chain-loads the loader with booti |
| Touch | Synaptics TD4300, I2C1 0x70 | S6D7AT0 TDDI (sec_ts protocol), I2C6 0x48 (not ported yet) |
| I2C1 | touch | LM3632 backlight at 0x11 (j7touch=0 keeps the J7 touch code off it) |
| Fuel gauge | S2MU004 at 0x3b, I2C0 | S2MU005 at 0x3b, I2C0 (j7fg=0 until checked) |
| Keys | GPA0-0 power, GPA2-0 vol+, GPA2-1 vol-, GPA1-7 home | same, no Home key |
| RAM | 3 GiB | 2 GiB; XNU keeps the 512 MiB window at 0x80000000 (second bank) |

Files

- `xnu/patches/0900-m10lte-panel.patch`: A5XELTE.h panel 720x1520 / 2880 bytes / 3 bootstrap blocks
  / 270 dpi, and the SweetHID panel size. With it the kernel is M10-only.
- `shim/m10lte/`: the J7 loader with the M10 panel geometry and banner ("GALAXY M10 XNU LOADER").
- `tools/mkadt_m10lte.py`: the J7 ADT generator with the M10 fbcon and canvas.
- `.github/workflows/m10-boot.yml`: builds `hakios-m10.img` (the arm64 Image with the embedded
  payload) from an xnu run built with machine_config A5XELTE on this branch.

Booting it

postmarketOS stays on the phone. Copy `hakios-m10.img` to the postmarketOS boot partition
(`/boot`), then pick the iOS entry in the m10lte U-Boot menu, which runs

    load blkmap 0:1 0x50000000 hakios-m10.img && booti 0x50000000 - ${fdtcontroladdr}

booti leaves the loader at 0x50000000 (Image flags bit 3), at EL1 with MMU and caches off, as
the loader requires. The payload is copied up to 0x80000000; nothing is written to storage
(the first milestone has no root: expect the loader banner, then the kernel's early text,
then a panic for the missing root). Default boot-args:
`debug=0xc serial=3 cpus=1 keepsyms=1 -noprogress j7hw=1 j7touch=0 j7fg=0 j7home=0 j7keys_layout=1`.
To get back: hold Power + Volume Down until the screen goes off, then choose postmarketOS.

## First boot (2026-12-01)

xnu run with `runner=macos-15-intel` (the arm64 macOS queue never picked the job up), then
m10-boot. On the phone: loader banner, then XNU through the BSD layer (SWEET permissive sandbox,
`SWEET HFS: hfs-627.100.6 registered`, `mcache: 1 CPU(s)`, `mbinit: done [64 MB ...]`, dlil and
lo0/gif0/stf0 attached), stopping at the root wait:
`Waiting on <dict>IOProviderClass IOMedia, Content Apple_HFS</dict>` (no root yet, as expected).

Keys: `J7 KEYS: no ALIVE layout matched ... keys disabled`. The ALIVE dump on the M10 is
GPA0 (+0x40) dat=0x27, GPA1 (+0x60) con=0x22 dat=0x2, GPA2 (+0x80) con=0 dat=0x73: Power GPA0-0
and Volume Up/Down GPA2-0/GPA2-1 idle high as on the J7 Prime, but the M10 has no Home key and
GPA1-7 idles low, which failed the layout check. Patch 0901 adds boot-arg `j7home=0` (only
Power/Volume, Home pin neither checked nor reported) and samples only the key pins; the M10
boot-args also force `j7keys_layout=1`. Expect `J7 KEYS: using GPA0=0x40 GPA1=0x60 GPA2=0x80`
and `J7 KEYS: key=N down=1/0` lines when the buttons are pressed (0 Power, 1 Vol+, 2 Vol-).

## Root as a file inside postmarketOS (emmcroot=FILE, patch 0902)

postmarketOS owns USERDATA (p26, LBA 6782976, 54280192 sectors): `loop0` maps the whole partition
(offset 0), `loop0p1` is pmOS_boot (vfat, start 2048) and `loop0p2` pmOS_root (ext4, 4 KiB
blocks, start 999424). The Android SYSTEM partition (2448 MiB) is too small for the ~9 GiB iOS root, so
the root volume is a file of the postmarketOS root file system:

- `tools/m10-ios-root.py write FILE < volume.img` writes a 64 KiB header area plus the raw HFS+/HFSX
  volume through the file system; `finalize FILE` gets the extents with FIEMAP (no unwritten, delalloc
  or encoded extents), turns them into absolute eMMC sectors (loop0p2 start + loop offset + USERDATA
  start), checks them against the GPT USERDATA entry, writes the header (magic `M10IOSF1`, CRCs,
  extent list), re-reads the extents, compares the file with the raw `/dev/mmcblk0` sectors and sets
  the immutable flag (`unlock` removes it). It prints `EMMCFILE=<first sector>`.
- XNU: `rd=emmcroot0 emmcroot=FILE emmcfile=<first sector>`. The driver re-checks the GPT, both CRCs,
  that the extents cover the file exactly, stay inside USERDATA and do not overlap, and that the
  header was made for the same USERDATA range. The root device is the file minus the header.
  `emmcwrite` does not apply; writes need `emmcfilewrite=1` and an HFS+ volume header, and every
  written sector is checked again against the extent list (never the header).
- `tools/m10-ios-root.py bootargs /boot/hakios-m10.img '...'` rewrites the payload's cmdline[608]
  (SWEETXNU at 0x2010, field +0x48) in place, keeping `hakios-m10.img.antes`.

Tested off-device: a GPT disk image with a pmOS-style USERDATA, a real ext4 with the tool's FIEMAP
path, and the driver code compiled against a disk-file backend: full reads match, header and
non-file sectors refuse writes, writes land only in the file's blocks, e2fsck is clean afterwards
and the file shows the writes; a synthetic 776-extent file reads back exactly; overlapping,
out-of-partition, bad-CRC, wrong-partition and short extent lists are rejected (root device size 0).

First on-device step: a 32 MiB empty journaled HFSX (`M10TEST`, mkfs.hfsplus -s -J), read-only.
Expect `A5XELTE eMMC: FILE root at sector N: ... read-only`, `BSD root: emmcroot0`, the HFS mount,
then the panic for the missing /sbin/launchd.

### Results (2026-12-02)

- 32 MiB HFSX test file, read-only: `BSD root: emmcroot0`, then the HFS journal had to be created at
  first mount and the write was refused (`do_jnl_io: strategy err 0x1e`), so the mount failed.
- Same file with `emmcfilewrite=1`: `FILE root at sector 34914304: 1 extents, 65536 sectors (32 MiB)
  writable`, `journal start/end pointers reset`, `hfs: mounted M10TEST`, then the expected
  `exec of /sbin/launchd failed, errno 2`. Back in postmarketOS `check` passed and exactly 21 bytes
  of the file had changed.
- iOS 16.7.16 root (ios-root in a private repository, `size_mb=11264`, `runner=macos-15-intel`,
  23 min) streamed into `~/ios-root.img`: launchd starts the daemons (`exec backboardd`,
  `mediaserverd`, `configd`, `powerd`, ...), `logd_helper` is caught burning CPU on one core, and
  later the screen is a loop of `exec bluetoothd` / `exec fairplayd.H2` / `exec xpcproxy`
  (relaunches without the hardware, as on the other ports).

## Console log in a second file (patch 0903)

With `emmcroot=FILE`, `a5log=1 emmclogfile=<sector>` sends patch 0110's 4 MiB console ring to a
second M10IOSF1 file instead of SYSTEM: `m10-ios-root.py newlog ~/ios-log.img`, `finalize` it, put
its `EMMCFILE` in `emmclogfile=`, and after the iOS boot `readlog ~/ios-log.img out.txt` decodes
it. The log file's extents are checked like the root's and must not overlap them; log writes are
checked against the log file's list (never its header). Off-device: 8193 log sectors written
through the guard, header and root-with-root-read-only writes refused, overlapping files
rejected, e2fsck clean, `readlog` decodes the ring.

### Results (2026-12-02/04)

- `a5fb_noconsole=1`: the Apple logo drawn by backboardd (720x1520 surfaces, `SWEET FB: swap`).
- `cpus=8`: `8/8 CPUs initialized` (cpu4..7 MPIDR 0x100..0x103, PSCI CPU_ON rc=0).
- `j7nospawn=bluetoothd,fairplayd.H2,...`: the respawn loop is gone; PosterBoard runs (one SIGTRAP,
  relaunched), the lock screen and the home screen appear, Power/Volume reach SpringBoard and
  animations run at up to 17 fps. Slow: CPU at 900 MHz (bootloader setting; raising it needs a
  voltage change, not done), no GPU, first-boot work.

## Touch (patch 0904, `m10touch=1`)

The panel's TDDI controller speaks Samsung sec_ts (Linux `s6sy761` commands) on I2C6
(0x13890000, S3C2440 layout), address 0x48, attention on GPA0-6 (active low); supplies LDO30/LDO34
are the panel's, already on. The driver sets only the I2C6 clock gate (CMU_PERI 0x810 bit 19, plus
bit 3) if clear and GPC2-0/1 to I2C function with no pull; reads boot status (0x55, expects 0x20,
software reset 0x12 only otherwise), device id (0x52), panel info (0x23, scales to 720x1520),
clears the event stack (0x62), sets touch function (0x30 = 1) and sense on (0x10). A worker polls the
attention line every 8 ms (and reads anyway every ~200 ms), reads one event (0x60) plus the rest
(0x61) and feeds `sweet_hid_touch()` with press/move/release. Transactions use a repeated START
in Linux i2c-s3c2410's register order (`m10touch_rs=0` falls back to STOP + START).
Checked off-device against a model of the controller and of the chip: the bus sequence
(`S(90) W55 Sr(91) R20n P`, multi-byte reads NACK the last byte), the event decoding and the
register writes (only GPC2-0/1 nibbles change). Keep `j7touch=0`: the J7 touch bus (I2C1) is the
M10's backlight bus.

## Faster storage (patch 0905)

The first lock-screen boot took about 25 minutes. Two causes in the driver:

- `emmcfast=1` was only read by the opt-in probe (`emmcprobe=1`), so on the root path every read
  was a single-sector CMD17. The tuning boot-args are now read on the root path too.
- every write was a single-sector CMD24 followed by a wait for the card's program time.
  `emmcfastw=1` adds CMD25 multi-block PIO writes with auto-stop (one busy wait per run); every
  sector of a run passes the same write check first, and a failed run is rewritten with CMD24.
  `emmcrun=N` (1..256, default 32) sets the run for reads and writes; runs never cross a FILE
  extent.

`A5XELTE eMMC: io rd N cmd K KiB T ms, wr ...` is printed every 10 s while I/O happens
(`emmcstats=0` turns it off). Off-device: 4x300-sector writes over a 776-extent file with
`emmcrun=128/256` read back exactly and change no sector outside the file.

## Touch result and a Home key (patch 0906)

`m10touch=1` works on the first try: `boot status 0x20`, `device id ac 7a 70`, `panel info max
x=720 y=1520 tx=18`, and swipes from the bottom edge reach SpringBoard (`SWEET HID: touch 0 down
at 368,1469 ... up at 262,24 edge`), followed by animations at up to 24 fps.

The userland is an iPhone 8 Plus: its lock screen opens with the Home button, which the M10 does
not have. `m10homekey=1|2` (with `j7home=0`) reports Volume Up or Volume Down as Home.


## DMA reads (patch 0907)

With patch 0905 the M10 reaches the lock screen in about 3 minutes, and the I/O statistics show
the storage is still the bottleneck: reads run at about 15 MB/s, and the eMMC is busy 65 to 98 %
of each 10 s window (`io rd 3485 cmd 145560 KiB 9509 ms`). That is the polled PIO loop: the CPU
reads the FIFO 32 bits at a time and the host stops the card clock when it falls behind (HTO).

`emmcdma=1` (opt-in; it also turns `emmcfast` on) moves CMD18 reads to the host's own DMA engine
(IDMAC). The host reports 64-bit descriptors (HCON bit 27) and U-Boot hands it over in IDMAC mode
(`ctrl=2000000`), so the DMA path and the SMU in front of it already work. The sequence follows
Linux dw_mmc (`idmac_init`, `prepare_desc`, `start_dma`, `stop_dma`) and dw_mmc-exynos
(exynos7870 SMU):

- a static 128 KiB bounce buffer and 32 chained descriptors (one per 4 KiB, FD on the first, LD
  on the last); physical addresses from `ml_vtophys`, checked page by page;
- clean+invalidate of the descriptors and the buffer before the transfer, invalidate after it;
- `IDINTEN` stays 0 (no interrupt reaches XNU); completion is DTO + CMD_DONE on the card side and
  every descriptor closed (OWN cleared) on the engine side;
- FIFOTH is set like Linux `dw_mci_adjust_fifoth()` (burst 32, RX 31, TX 32) for the transfer
  and restored afterwards; writes stay PIO;
- the SMU is only written (Linux values) if it is not already open (`emmcdmasmu=0` refuses);
- before switching on, a self-test reads runs of 7, 9 and 256 sectors at two places of the root
  with DMA and with PIO and compares them; the first `emmcdmaverify=N` runs (default 16) are
  compared again; a DMA error falls back to PIO for that request, a mismatch or three errors
  turn DMA off; `emmcdmasleep=us` (default 50) sleeps between completion polls.

Off-device the real driver runs against a register-level model of the host and the IDMAC with a
write-back cache model: 400 random strategy reads match the disk (physical addresses above
4 GiB, so des5/des7 matter), and removing any one of the cache operations makes the self-test
fail. Injected DU, card errors, hangs, stuck OWN bits and data corruption all end in correct data.

**Device result.** It works on the first try: `DMA host ctrl=0 bmod=282 fifoth=201f0020
idsts=0/3 ... mps=0/0/f1` (the SMU was already open, nothing was written), `DMA closes descriptors
without RI (idsts=0)` (with IDINTEN at 0 the RI bit does not latch, so completing on the OWN bits
was needed), `self-test 6 runs ok`, `reads DMA`; the 16 verified runs matched and there were no
DMA errors. Reads went from 14.7 to 33.5 MB/s: in the first 13 ten-second windows the boot read
2574 MiB instead of 1639. With `m10homekey=2`, Volume Down arrives as HID usage 0x40 (Menu) and
unlocks the iPhone 8 Plus lock screen: the home screen and its icons are up.

## Where the CPU goes (patch 0908)

The UI is drawn by the CPU (900 MHz, no GPU), at 3 to 10 frames per second. Before changing the
renderer, `bsd/dev/a5xelte_top.c` measures who uses the CPU: every `a5top=N` seconds (default 10,
`0` = off; started with the log file) one line names the six biggest CPU users of the interval
(user + system time from `fill_taskprocinfo`, summed over all cores), their pageins, the process
that read the most from storage, and kernel_task separately:

`A5XELTE TOP 10.0s: cpu 15.1s/80s pi 1086: backboardd 7.2s 31pi, SpringBoard 3.0s, ...; most pi searchd 812pi; kernel 2.1s`
