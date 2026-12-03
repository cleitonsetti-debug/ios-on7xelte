#!/usr/bin/env python3
"""iOS root as a FILE inside postmarketOS on the Galaxy M10 (XNU emmcroot=FILE).

postmarketOS keeps USERDATA. The HFS+/HFSX root volume lives in one file of the
postmarketOS root file system, preceded by a 64 KiB header that tells XNU where
the file's blocks are on the eMMC (bsd/dev/a5xelte_emmc.c, emmcroot=FILE).

  sudo python3 m10-ios-root.py write FILE < volume.img   stream a raw volume into a new FILE
  sudo python3 m10-ios-root.py finalize FILE              map the extents, write the header, verify
  sudo python3 m10-ios-root.py check FILE [--full]        verify again (header, extents, raw sectors)
  sudo python3 m10-ios-root.py unlock FILE                drop the immutable flag (before deleting FILE)
  python3 m10-ios-root.py newlog FILE                     a 4 MiB console-log file (then finalize it: emmclogfile=)
  sudo python3 m10-ios-root.py readlog FILE OUT.txt       decode the console log XNU wrote there (a5log=1)
  python3 m10-ios-root.py bootargs IMAGE 'boot args'      rewrite the XNU boot-args in hakios-m10.img

Header (little endian, 64 KiB, file offset 0):
  0x00 magic "M10IOSF1"   0x08 u32 version=1      0x0c u32 header_sectors=128
  0x10 u64 file_sectors   0x18 u32 nextents       0x1c u32 flags=0
  0x20 u64 USERDATA first LBA                     0x28 u64 USERDATA sectors
  0x30 u32 CRC32(extents) 0x34 u32 CRC32(bytes 0x00..0x33)
  0x40 extents[]: u32 logical_sector, u32 absolute_lba, u32 sectors, u32 0

Nothing here writes to a raw device: the volume and the header are written
through the file system, and the raw eMMC is only read, to prove that the
sectors XNU will use hold exactly the file's bytes.
"""
import argparse
import fcntl
import os
import random
import stat
import struct
import sys
import zlib

MAGIC = b"M10IOSF1"
HDR_SECTORS = 128
HDR_BYTES = HDR_SECTORS * 512
EXT_OFF = 0x40
MAX_EXTENTS = (HDR_BYTES - EXT_OFF) // 16
CHUNK = 4 << 20

FS_IOC_FIEMAP = 0xC020660B
FS_IOC_GETFLAGS = 0x80086601
FS_IOC_SETFLAGS = 0x40086602
FS_IMMUTABLE_FL = 0x10
FIEMAP_FLAG_SYNC = 0x1
FIEMAP_EXTENT_LAST = 0x1
FIEMAP_EXTENT_MERGED = 0x1000
FIEMAP_OK_FLAGS = FIEMAP_EXTENT_LAST | FIEMAP_EXTENT_MERGED


def die(msg):
    sys.exit("ERRO: " + msg)


def read_sys(path):
    with open(path) as f:
        return f.read().strip()


# ---------------------------------------------------------------- device chain
def disk_and_offset(path, allow_file_disk=False):
    """Whole disk under PATH's file system and the fs device's first sector on it.

    Walks partition -> parent disk and loop -> backing block device (with its
    offset) until the real disk. On the M10: loop0p2 -> loop0 -> mmcblk0p26
    -> mmcblk0."""
    st = os.stat(path)
    sysdir = os.path.realpath("/sys/dev/block/%d:%d" % (os.major(st.st_dev), os.minor(st.st_dev)))
    offset = 0
    chain = []
    for _ in range(16):
        name = os.path.basename(sysdir)
        if os.path.exists(os.path.join(sysdir, "partition")):
            start = int(read_sys(os.path.join(sysdir, "start")))
            chain.append("%s(start %d)" % (name, start))
            offset += start
            sysdir = os.path.dirname(sysdir)
            continue
        backing = os.path.join(sysdir, "loop", "backing_file")
        if os.path.exists(backing):
            bf = read_sys(backing)
            loff = int(read_sys(os.path.join(sysdir, "loop", "offset")))
            if loff % 512:
                die("%s: loop offset %d is not sector aligned" % (name, loff))
            chain.append("%s(loop offset %d -> %s)" % (name, loff, bf))
            offset += loff // 512
            bst = os.stat(bf)
            if stat.S_ISBLK(bst.st_mode):
                sysdir = os.path.realpath("/sys/dev/block/%d:%d" % (os.major(bst.st_rdev), os.minor(bst.st_rdev)))
                continue
            if not allow_file_disk:
                die("%s is backed by a regular file (%s): its sectors cannot be mapped to the eMMC" % (name, bf))
        chain.append(name)
        lbs = int(read_sys(os.path.join(sysdir, "queue", "logical_block_size")))
        if lbs != 512:
            die("/dev/%s has %d-byte sectors (512 expected)" % (name, lbs))
        return "/dev/" + name, offset, " -> ".join(chain)
    die("device chain too deep")


def gpt_partition(disk, want="USERDATA"):
    """(first_lba, sectors) of the GPT entry named WANT, with both CRCs checked."""
    with open(disk, "rb", buffering=0) as f:
        f.seek(512)
        hdr = f.read(512)
        if hdr[:8] != b"EFI PART":
            die("%s: no GPT header" % disk)
        hsize = struct.unpack_from("<I", hdr, 12)[0]
        hcrc = struct.unpack_from("<I", hdr, 16)[0]
        h = bytearray(hdr[:hsize])
        h[16:20] = b"\0\0\0\0"
        if zlib.crc32(bytes(h)) != hcrc:
            die("%s: GPT header CRC mismatch" % disk)
        entry_lba, n, esize = struct.unpack_from("<QII", hdr, 72)
        ecrc = struct.unpack_from("<I", hdr, 88)[0]
        f.seek(entry_lba * 512)
        table = f.read(n * esize)
        if zlib.crc32(table) != ecrc:
            die("%s: GPT entries CRC mismatch" % disk)
    found = None
    for i in range(n):
        e = table[i * esize:(i + 1) * esize]
        name = e[56:128].decode("utf-16-le").split("\0")[0]
        if name == want:
            first, last = struct.unpack_from("<QQ", e, 32)
            found = (first, last - first + 1)
    if not found:
        die("%s: GPT has no %s entry" % (disk, want))
    return found


# ---------------------------------------------------------------- extents
def fiemap(fd, size):
    """[(logical_byte, physical_byte, length)] of the whole file, flags checked."""
    out = []
    start = 0
    while start < size:
        count = 256
        req = struct.pack("<QQIIII", start, size - start, FIEMAP_FLAG_SYNC, 0, count, 0)
        buf = bytearray(req + b"\0" * (56 * count))
        fcntl.ioctl(fd, FS_IOC_FIEMAP, buf, True)
        mapped = struct.unpack_from("<I", buf, 20)[0]
        if mapped == 0:
            break
        last = False
        for i in range(mapped):
            lo, ph, ln, _, _, flags = struct.unpack_from("<QQQQQI", buf, 32 + 56 * i)
            if flags & ~FIEMAP_OK_FLAGS:
                die("extent at %d has flags %#x (unwritten/delalloc/encoded): write the whole file first" % (lo, flags))
            out.append((lo, ph, ln))
            start = lo + ln
            last = bool(flags & FIEMAP_EXTENT_LAST)
        if last:
            break
    return out


def sector_extents(raw, base, size):
    """Byte extents -> merged sector extents [logical, absolute_lba, count] covering the file."""
    ext = []
    pos = 0
    for lo, ph, ln in raw:
        if lo % 512 or ph % 512 or ln % 512:
            die("extent not sector aligned")
        if lo != pos:
            die("hole in the file at byte %d (a sparse file is not allowed)" % pos)
        ln = min(ln, size - lo)
        pos = lo + ln
        lsec, psec, n = lo // 512, base + ph // 512, ln // 512
        if ext and ext[-1][0] + ext[-1][2] == lsec and ext[-1][1] + ext[-1][2] == psec:
            ext[-1][2] += n
        else:
            ext.append([lsec, psec, n])
        if pos >= size:
            break
    if pos != size:
        die("the extents cover %d of %d bytes" % (pos, size))
    for e in ext:
        if e[1] > 0xffffffff or e[2] > 0xffffffff:
            die("extent beyond 32-bit sectors")
    return ext


def build_header(ext, file_sectors, part):
    table = b"".join(struct.pack("<IIII", l, p, n, 0) for l, p, n in ext)
    h = bytearray(HDR_BYTES)
    struct.pack_into("<8sIIQIIQQI", h, 0, MAGIC, 1, HDR_SECTORS, file_sectors,
                     len(ext), 0, part[0], part[1], zlib.crc32(table))
    struct.pack_into("<I", h, 0x34, zlib.crc32(bytes(h[:0x34])))
    h[EXT_OFF:EXT_OFF + len(table)] = table
    return bytes(h)


def check_extents(ext, file_sectors, part):
    if not ext or len(ext) > MAX_EXTENTS:
        die("%d extents (1..%d allowed): the file is too fragmented" % (len(ext), MAX_EXTENTS))
    if ext[0][0] != 0 or ext[0][2] < HDR_SECTORS:
        die("the first 64 KiB of the file are not contiguous; delete it and write it again")
    pos = 0
    for l, p, n in ext:
        if l != pos or n == 0 or p < part[0] or p + n > part[0] + part[1]:
            die("extent %d+%d at %d is outside USERDATA %d+%d" % (l, n, p, part[0], part[1]))
        pos += n
    if pos != file_sectors:
        die("extents cover %d of %d sectors" % (pos, file_sectors))
    s = sorted(ext, key=lambda e: e[1])
    for a, b in zip(s, s[1:]):
        if a[1] + a[2] > b[1]:
            die("overlapping extents")


# ---------------------------------------------------------------- verification
def drop_caches():
    try:
        os.sync()
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("3\n")
    except OSError:
        pass


def compare(fpath, disk, ext, file_sectors, full=False, samples=256):
    """Read the same bytes through the file system and from the raw disk."""
    drop_caches()
    checks = []
    for l, p, n in ext:
        k = min(n, 8)
        checks.append((l, p, k))
        if n > 8:
            checks.append((l + n - 8, p + n - 8, 8))
    rnd = random.Random(0x4d3130)
    for _ in range(samples):
        e = ext[rnd.randrange(len(ext))]
        off = rnd.randrange(e[2])
        k = min(8, e[2] - off)
        checks.append((e[0] + off, e[1] + off, k))
    if full:
        checks = []
        for l, p, n in ext:
            for o in range(0, n, CHUNK // 512):
                k = min(CHUNK // 512, n - o)
                checks.append((l + o, p + o, k))
    bad = 0
    with open(fpath, "rb", buffering=0) as f, open(disk, "rb", buffering=0) as d:
        try:
            os.posix_fadvise(d.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except (AttributeError, OSError):
            pass
        for i, (l, p, k) in enumerate(checks):
            a = os.pread(f.fileno(), k * 512, l * 512)
            b = os.pread(d.fileno(), k * 512, p * 512)
            if a != b:
                bad += 1
                if bad <= 5:
                    print("  DIFERENTE: setor %d do arquivo / setor %d do disco" % (l, p))
            if full and i % 64 == 0:
                print("  conferindo %d%%" % (100 * l // file_sectors), end="\r", flush=True)
    if bad:
        die("%d of %d regions differ between the file and the raw disk" % (bad, len(checks)))
    print("  %d regioes conferidas no disco cru: iguais" % len(checks))


def set_immutable(fd, on):
    flags = bytearray(8)
    fcntl.ioctl(fd, FS_IOC_GETFLAGS, flags, True)
    v = struct.unpack("<q", flags)[0] & 0xffffffff
    v = (v | FS_IMMUTABLE_FL) if on else (v & ~FS_IMMUTABLE_FL)
    fcntl.ioctl(fd, FS_IOC_SETFLAGS, struct.pack("<q", v))


# ---------------------------------------------------------------- commands
def cmd_write(a):
    if os.path.exists(a.file):
        die("%s already exists (use unlock and delete it first)" % a.file)
    os.makedirs(os.path.dirname(os.path.abspath(a.file)), exist_ok=True)
    src = sys.stdin.buffer
    fd = os.open(a.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, b"\0" * HDR_BYTES)
        total = 0
        while True:
            chunk = src.read(CHUNK)
            if not chunk:
                break
            os.write(fd, chunk)
            total += len(chunk)
            if total % (256 << 20) < len(chunk):
                print("  %d MiB" % (total >> 20), end="\r", flush=True)
        pad = (-total) % 4096
        if pad:
            os.write(fd, b"\0" * pad)
        os.fsync(fd)
    finally:
        os.close(fd)
    if total < 1 << 20:
        os.unlink(a.file)
        die("only %d bytes arrived on stdin" % total)
    print("\n  gravado: %d MiB de volume + 64 KiB de cabecalho" % (total >> 20))
    with open(a.file, "rb") as f:
        f.seek(HDR_BYTES + 1024)
        sig = f.read(2)
    print("  assinatura do volume: %r %s" % (sig, "(HFS ok)" if sig in (b"H+", b"HX") else "(NAO e HFS+)"))


def mapping(a):
    disk, base, chain = disk_and_offset(a.file, a.test_disk_ok)
    part = gpt_partition(disk)
    size = os.stat(a.file).st_size
    if size % 512 or size <= HDR_BYTES:
        die("file size %d" % size)
    fd = os.open(a.file, os.O_RDONLY)
    try:
        raw = fiemap(fd, size)
    finally:
        os.close(fd)
    ext = sector_extents(raw, base, size)
    check_extents(ext, size // 512, part)
    return disk, base, chain, part, size, ext


def cmd_finalize(a):
    disk, base, chain, part, size, ext = mapping(a)
    print("  caminho: %s" % chain)
    print("  disco %s, USERDATA setores %d..%d, sistema de arquivos comeca no setor %d" % (disk, part[0], part[0] + part[1] - 1, base))
    print("  arquivo: %d MiB em %d pedacos" % (size >> 20, len(ext)))
    hdr = build_header(ext, size // 512, part)
    fd = os.open(a.file, os.O_RDONLY)
    try:
        set_immutable(fd, False)
    finally:
        os.close(fd)
    fd = os.open(a.file, os.O_RDWR)
    try:
        if os.pread(fd, HDR_BYTES, 0) != b"\0" * HDR_BYTES and os.pread(fd, 8, 0) != MAGIC:
            die("the first 64 KiB of the file are not a header area (wrong file?)")
        os.pwrite(fd, hdr, 0)
        os.fsync(fd)
    finally:
        os.close(fd)
    _, _, _, _, _, ext2 = mapping(a)
    if ext2 != ext:
        die("the extents moved while the header was written; run finalize again")
    compare(a.file, disk, ext, size // 512)
    fd = os.open(a.file, os.O_RDONLY)
    try:
        set_immutable(fd, True)
    finally:
        os.close(fd)
    print("  arquivo protegido contra apagar/mudar (chattr +i)")
    print("EMMCFILE=%d" % ext[0][1])


def cmd_check(a):
    disk, base, chain, part, size, ext = mapping(a)
    with open(a.file, "rb") as f:
        hdr = f.read(HDR_BYTES)
    if hdr != build_header(ext, size // 512, part):
        die("the header does not match the file's current extents: run finalize")
    compare(a.file, disk, ext, size // 512, full=a.full)
    print("  ok: %d pedacos, cabecalho certo" % len(ext))
    print("EMMCFILE=%d" % ext[0][1])


def cmd_unlock(a):
    fd = os.open(a.file, os.O_RDONLY)
    try:
        set_immutable(fd, False)
    finally:
        os.close(fd)
    print("  protecao removida de %s" % a.file)


LOG_RING = 4 << 20


def cmd_newlog(a):
    if os.path.exists(a.file):
        die("%s already exists" % a.file)
    fd = os.open(a.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        write_all(fd, b"\0" * (HDR_BYTES + 512 + LOG_RING + 3584))
        os.fsync(fd)
    finally:
        os.close(fd)
    print("  arquivo de registro criado: %s (agora rode finalize nele)" % a.file)


def cmd_readlog(a):
    drop_caches()
    with open(a.file, "rb") as f:
        f.seek(HDR_BYTES)
        data = f.read(512 + LOG_RING)
    if len(data) != 512 + LOG_RING:
        die("log file too short")
    magic, version, size, total, seq = struct.unpack_from("<8sIIQQ", data)
    if magic != b"A5XLOG1\0" or version != 1 or size != LOG_RING or not seq:
        die("no A5XLOG1 record yet (the iOS boot did not flush the log)")
    ring = data[512:]
    raw = ring[:total] if total <= size else ring[total % size:] + ring[:total % size]
    with open(a.output, "w") as o:
        o.write(raw.decode("utf-8", "replace").replace("\r", ""))
    print("  gravacao #%d; %d bytes escritos; %d bytes recuperados%s" % (
        seq, total, len(raw), " (os mais antigos foram sobrescritos)" if total > size else ""))


def cmd_bootargs(a):
    """Rewrite cmdline[608] of the SWEETXNU payload embedded at 0x2010 of the M10 Image."""
    args = a.args.encode()
    if len(args) >= 608:
        die("boot-args too long")
    d = bytearray(open(a.image, "rb").read())
    if d[56:60] != b"ARMd" or d[0x2000:0x2008] != b"J7XNPAY1":
        die("%s is not a hakios-m10 image" % a.image)
    p = 0x2010
    ver, nsegs = struct.unpack_from("<II", d, p + 8)
    if d[p:p + 8] != b"SWEETXNU" or ver != 1 or not 1 <= nsegs <= 32:
        die("no SWEETXNU payload at 0x2010")
    old = bytes(d[p + 0x48:p + 0x48 + 608]).split(b"\0")[0]
    print("  antes:  " + old.decode())
    d[p + 0x48:p + 0x48 + 608] = args.ljust(608, b"\0")
    out = a.output or a.image
    if out == a.image and not os.path.exists(a.image + ".antes"):
        with open(a.image + ".antes", "wb") as f:
            f.write(open(a.image, "rb").read())
    tmp = out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(d)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, out)
    print("  depois: " + args.decode())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("write", "finalize", "check", "unlock"):
        s = sub.add_parser(name)
        s.add_argument("file")
        s.add_argument("--test-disk-ok", action="store_true", help=argparse.SUPPRESS)
        if name == "check":
            s.add_argument("--full", action="store_true", help="compare every sector")
    s = sub.add_parser("newlog")
    s.add_argument("file")
    s = sub.add_parser("readlog")
    s.add_argument("file")
    s.add_argument("output")
    s = sub.add_parser("bootargs")
    s.add_argument("image")
    s.add_argument("args")
    s.add_argument("-o", "--output")
    a = ap.parse_args()
    {"write": cmd_write, "finalize": cmd_finalize, "check": cmd_check,
     "unlock": cmd_unlock, "bootargs": cmd_bootargs, "newlog": cmd_newlog,
     "readlog": cmd_readlog}[a.cmd](a)


if __name__ == "__main__":
    main()
