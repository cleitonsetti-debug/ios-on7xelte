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

