#!/usr/bin/env python3
"""XZ2C GPT shrink tool (4096-byte logical sectors).
Read-only generator: 从 gpt_head.bin 生成缩小 system_a/system_b 后的新 GPT + relocate.sh。
用法示例（第一台三网通复现场景）：
  python xz2c_gpt_shrink.py --main gpt_head.bin --system-a-mib 6144 --system-b-mib 1024 --out-dir out
gpt_head.bin 的取法见教程第 4 章（dd bs=4096 count=34）。要求当前 system_a=16384 MiB。"""
import argparse
import os
import struct
import sys
import zlib

U = 4096          # logical sector size
HEAD_LEN = 34 * U
SECTORS_PER_MIB = 1048576 // U  # 256


def crc32(d):
    return zlib.crc32(d) & 0xFFFFFFFF


def main():
    ap = argparse.ArgumentParser(description='XZ2C GPT 缩容生成器（system_a/system_b 同时缩小）')
    ap.add_argument('--main', required=True, help='主 GPT 文件（gpt_head.bin，34×4096 字节）')
    ap.add_argument('--system-a-mib', type=int, default=6144, help='system_a 目标大小（MiB）')
    ap.add_argument('--system-b-mib', type=int, default=1024, help='system_b 目标大小（MiB）')
    ap.add_argument('--out-dir', default='gpt_shrink_out')
    args = ap.parse_args()
    MAIN, OUT = args.main, args.out_dir
    TARGET_A_MIB, TARGET_B_MIB = args.system_a_mib, args.system_b_mib
    os.makedirs(OUT, exist_ok=True)

    data = open(MAIN, 'rb').read()
    assert len(data) == HEAD_LEN
    hdr_raw = data[U:U + 512]
    assert hdr_raw[:8] == b'EFI PART', 'no primary header'
    hsize = struct.unpack('<I', hdr_raw[12:16])[0]
    cur_lba = struct.unpack('<Q', hdr_raw[24:32])[0]
    backup_lba = struct.unpack('<Q', hdr_raw[32:40])[0]
    first = struct.unpack('<Q', hdr_raw[40:48])[0]
    last = struct.unpack('<Q', hdr_raw[48:56])[0]
    entries_lba = struct.unpack('<Q', hdr_raw[72:80])[0]
    num = struct.unpack('<I', hdr_raw[80:84])[0]
    esize = struct.unpack('<I', hdr_raw[84:88])[0]

    # verify stored CRCs
    h0 = bytearray(hdr_raw[:hsize])
    h0[16:20] = b'\x00' * 4
    arr_off = entries_lba * U
    arr = data[arr_off:arr_off + num * esize]
    ok_h = crc32(bytes(h0)) == struct.unpack('<I', hdr_raw[16:20])[0]
    ok_a = crc32(arr) == struct.unpack('<I', hdr_raw[88:92])[0]
    print(f'entries={num} esize={esize} cur={cur_lba} backup={backup_lba} '
          f'first={first} last={last} entries_lba={entries_lba}')
    print(f'CRC header={ok_h} array={ok_a}')

    entries = []
    for i in range(num):
        e = arr[i * esize:(i + 1) * esize]
        if e[0:16] == b'\x00' * 16:
            continue
        start, end = struct.unpack('<QQ', e[32:48])
        flags = struct.unpack('<Q', e[48:56])[0]
        name = e[56:128].decode('utf-16-le', 'ignore').rstrip('\x00')
        entries.append(dict(idx=i, start=start, end=end, flags=flags, name=name))

    by_name = {e['name']: e for e in entries}
    sa = by_name['system_a']
    sa_mib = (sa['end'] - sa['start'] + 1) / SECTORS_PER_MIB
    print(f'system_a = {sa_mib:.2f} MiB (expect 16384)')
    assert abs(sa_mib - 16384) < 0.1, f'unexpected system_a size {sa_mib}'

    ua = by_name['userdata']
    sb = by_name['system_b']
    print(f'userdata {ua["start"]}..{ua["end"]}  '
          f'system_b {(sb["end"]-sb["start"]+1)/SECTORS_PER_MIB:.2f} MiB')

    a_sectors = TARGET_A_MIB * SECTORS_PER_MIB
    b_sectors = TARGET_B_MIB * SECTORS_PER_MIB
    delta_a = (sa['end'] - sa['start'] + 1) - a_sectors
    delta_b = (sb['end'] - sb['start'] + 1) - b_sectors
    print(f'delta_a={delta_a} sectors ({delta_a/SECTORS_PER_MIB:.2f} MiB)  '
          f'delta_b={delta_b} ({delta_b/SECTORS_PER_MIB:.2f} MiB)')
    assert delta_a > 0 and delta_b >= 0, (delta_a, delta_b)

    new_entries = []
    moves = []
    for e in entries:
        ne = dict(e)
        if e['name'] == 'system_a':
            ne['end'] = e['start'] + a_sectors - 1
        elif e['name'] == 'system_b':
            ne['start'] = e['start'] - delta_a
            ne['end'] = ne['start'] + b_sectors - 1
        elif e['name'] == 'userdata':
            # B-shrink frees space BEFORE userdata (B sits mid-disk, userdata last)
            ne['start'] = e['start'] - delta_a - delta_b
        elif e['start'] > sa['start'] and e['start'] < ua['start']:
            shift = delta_a
            if e['start'] > sb['start']:
                shift += delta_b
            ne['start'] = e['start'] - shift
            ne['end'] = e['end'] - shift
            moves.append((e['name'], e['start'], ne['start'],
                          e['end'] - e['start'] + 1))
        else:
            ne = e
        new_entries.append(ne)

    # layout sanity: range check (assert) + adjacency/gap (warn only, stock has gaps)
    sorted_e = sorted(new_entries, key=lambda x: x['start'])
    prev = None
    for e in sorted_e:
        assert e['start'] >= first and e['end'] <= last, f"{e['name']} out of range"
        if prev is not None:
            if e['start'] <= prev['end']:
                print(f'WARN overlap: {prev["name"]} {prev["end"]} >= {e["name"]} {e["start"]}')
            elif e['start'] != prev['end'] + 1:
                print(f'note gap: {prev["name"]} end {prev["end"]}, {e["name"]} start {e["start"]}')
        prev = e
    print(f'layout check done ({len(sorted_e)} partitions)')

    # build new primary head
    new_main = bytearray(data)
    for e in new_entries:
        o = arr_off + e['idx'] * esize
        struct.pack_into('<Q', new_main, o + 32, e['start'])
        struct.pack_into('<Q', new_main, o + 40, e['end'])
    new_arr = bytes(new_main[arr_off:arr_off + num * esize])
    new_h = bytearray(hdr_raw[:hsize])
    struct.pack_into('<I', new_h, 88, crc32(new_arr))
    struct.pack_into('<I', new_h, 16, 0)
    struct.pack_into('<I', new_h, 16, crc32(bytes(new_h)))
    new_main[U:U + hsize] = bytes(new_h)

    # backup GPT (5 blocks per doc write command): entries + header w/ own cur_lba + CRC
    backup_h = bytearray(new_h)
    struct.pack_into('<Q', backup_h, 24, backup_lba)
    struct.pack_into('<I', backup_h, 16, 0)
    struct.pack_into('<I', backup_h, 16, crc32(bytes(backup_h)))
    backup_blk = bytearray(5 * U)
    backup_blk[0:len(new_arr)] = new_arr
    backup_blk[4 * U:4 * U + hsize] = bytes(backup_h)

    open(OUT + '/gpt_main_new.bin', 'wb').write(bytes(new_main))
    open(OUT + '/gpt_backup_new.bin', 'wb').write(bytes(backup_blk))

    # relocate.sh
    lines = ['#!/system/bin/sh', 'set -e', 'FAIL=0']
    for name, old, new, sectors in moves:
        assert sectors % SECTORS_PER_MIB == 0 or sectors * U % U == 0
        lines.append(f'echo "MOVE {name} skip={old} seek={new} count={sectors}"')
        lines.append(f'dd if=/dev/block/sda of=/dev/block/sda bs=4096 '
                     f'skip={old} seek={new} count={sectors} 2>/dev/null '
                     f'|| FAIL=$((FAIL+1))')
    lines.append('echo "FAIL=$FAIL"')
    lines.append('echo RELOCATE_DONE')
    open(OUT + '/relocate.sh', 'w', newline='\n').write('\n'.join(lines) + '\n')

    print(f'moves={len(moves)}')
    for m in moves:
        print(f'  {m[0]:16s} {m[1]} -> {m[2]}  ({m[3]/SECTORS_PER_MIB:9.2f} MiB)')
    print('written:', OUT)


if __name__ == '__main__':
    main()
