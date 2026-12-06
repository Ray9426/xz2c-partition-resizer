# -*- coding: utf-8 -*-
"""Split a big raw system.img into ~1.2 GiB chunks for TWRP adbd.
Background: on one SO-05K, `adb push` of a 3.5 GB file always crashed adbd
at ~59.8s with "failed to read copy response: EOF". Three chunks worked.

Usage:
    python 04_split_system.py <path-to-system.img> [output_dir]
Then follow the printed adb push / dd seek commands.
"""
import hashlib
import os
import sys

BLOCK = 4 * 1024 * 1024          # dd bs=4M
BLOCKS_PER_SEG = 300             # 300 * 4 MiB = 1,258,291,200 B per chunk
SEG = BLOCK * BLOCKS_PER_SEG

if len(sys.argv) < 2:
    print(__doc__)
    sys.exit(1)

src = sys.argv[1]
outdir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(src)), "c12_split")
os.makedirs(outdir, exist_ok=True)

total = os.path.getsize(src)
print("source : %s" % src)
print("size   : %d bytes" % total)

h = hashlib.sha256()
offset = 0
idx = 0
with open(src, "rb") as f:
    while offset < total:
        f.seek(offset)
        data = f.read(SEG)
        if not data:
            break
        h.update(data)
        name = "sys_part%d.img" % idx
        path = os.path.join(outdir, name)
        with open(path, "wb") as o:
            o.write(data)
        seek = offset // BLOCK
        print("  %-16s offset=%-12d bytes=%-12d -> dd seek=%d" % (name, offset, len(data), seek))
        offset += len(data)
        idx += 1

print("chunks : %d" % idx)
print("total  : %d bytes (match source: %s)" % (offset, offset == total))
print("sha256 : %s" % h.hexdigest())
print()
print("Next, in TWRP (each chunk: push, dd, then delete to free /sdcard):")
for j in range(idx):
    print('  adb push "%s" /sdcard/' % os.path.join(outdir, "sys_part%d.img" % j))
    print('  adb shell "dd if=/sdcard/sys_part%d.img of=/dev/block/bootdevice/by-name/system_a bs=4M seek=%d; sync; rm -f /sdcard/sys_part%d.img"'
          % (j, j * BLOCKS_PER_SEG, j))
print()
print("NOTE: seek is in units of bs=4M blocks, NOT bytes.")
