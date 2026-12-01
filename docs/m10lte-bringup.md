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
`debug=0xc serial=3 cpus=1 keepsyms=1 -noprogress j7hw=1 j7touch=0 j7fg=0`.
To get back: hold Power + Volume Down until the screen goes off, then choose postmarketOS.
