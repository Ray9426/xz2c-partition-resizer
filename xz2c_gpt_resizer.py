# -*- coding: utf-8 -*-
"""
xz2c_gpt_resizer.py — 日版 Sony XZ2 Compact (apollo / SO-05K) system 分区扩容工具（v5）

用法一（双击 XZ2C分区扩容工具_v5.exe，或双击 扩容工具v5.bat）：弹出 Windows 原生对话框，一步步引导：选 GPT → 确认当前状态
      → 选扩哪个槽（system_a / system_b）→ 选目标大小（一键推荐）→ 生成四件套 → 给出完整清单。
用法二（命令行）：
      python xz2c_gpt_resizer.py --main gpt_head.bin --slot a --system-mib 16384 --out-dir out
      python xz2c_gpt_resizer.py --main gpt_head.bin --print-only

核心逻辑：读取主 GPT → 把 system_a（或 system_b）结束 LBA 向后扩 → 中间分区顺移
→ 从 userdata 头部切空间 → 重算分区项数组 CRC 与主/备两份头 CRC
→ 输出主/备 GPT 二进制 + relocate.sh + 操作清单。

只读写本地文件，绝不连接手机、绝不写盘。GUI 用 Windows 原生 Win32 API（ctypes），
零第三方依赖，无需 tkinter。

v5 改动：
- 支持 system_a / system_b 双槽扩容（GUI 加槽位选择、CLI 加 --slot）
- 已实测验证：A 槽输出与第一台真机已验证表逐字节一致；B 槽输出与第三台真机已验证表逐字节一致
v4 改动（保姆级）：
- 全程分阶段引导、目标大小一键推荐（16384 = 刷 LOS22 用，9648 = 通用）
- 生成后弹「完整操作清单」而非只甩一个 txt；错误信息全部白话化
"""

import os
import struct
import sys
import zlib

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
    try:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

SSZ = 4096
ENT_SIZE = 128
SIG = b'EFI PART'
MIN_SYSTEM_MIB = 3648
MAX_SYSTEM_MIB = 16384
DEFAULT_SYSTEM_MIB = 9648


def crc32(b):
    return zlib.crc32(b) & 0xFFFFFFFF


# --------------------------------------------------------------------------- #
# 核心（GUI 与 CLI 共用）
# --------------------------------------------------------------------------- #
class Gpt:
    def __init__(self, raw, base_lba=0, label='GPT'):
        self.raw = raw
        self.base_lba = base_lba
        self.label = label
        off = raw.find(SIG)
        if off < 0:
            raise ValueError('未找到 "EFI PART"，这不是有效的 GPT 文件')
        (_, self.rev, self.hsize, self.hcrc, _,
         self.cur, self.backup, self.first, self.last,
         self.dguid, self.entlba, self.nent, self.esize,
         self.acrc) = struct.unpack('<8sIIIIQQQQ16sQIII', raw[off:off + 92])
        self.hdr_off = off
        self.intra = off - (self.cur - base_lba) * SSZ
        self.arr_off = (self.entlba - base_lba) * SSZ + self.intra
        self.array = bytearray(raw[self.arr_off:self.arr_off + self.nent * self.esize])
        if len(self.array) != self.nent * self.esize:
            raise ValueError(f'分区项数组不完整：需要 {self.nent * self.esize} B，'
                             f'实际 {len(self.array)} B')
        self.arr_sectors = max(1, (self.nent * self.esize + SSZ - 1) // SSZ)
        d = self.backup - (self.last + 1)
        if 1 <= d <= 16:
            self.arr_sectors = d

    def check(self):
        hb = bytearray(self.raw[self.hdr_off:self.hdr_off + self.hsize])
        hb[16:20] = b'\x00' * 4
        return (crc32(bytes(hb)) == self.hcrc,
                crc32(bytes(self.array)) == self.acrc)

    def entries(self):
        out = []
        for i in range(self.nent):
            e = self.array[i * self.esize:(i + 1) * self.esize]
            if e[0:16] == b'\x00' * 16:
                continue
            start, end, attr = struct.unpack('<QQQ', e[32:56])
            name = e[56:128].decode('utf-16-le', 'replace').split('\x00')[0]
            out.append(dict(num=i + 1, name=name, start=start, end=end,
                            attr=attr, raw=bytes(e)))
        return out

    def puts(self, items):
        for it in items:
            i = it['num'] - 1
            struct.pack_into('<QQ', self.array, i * self.esize + 32, it['start'], it['end'])

    def array_crc(self):
        return crc32(bytes(self.array))

    def build_header(self, cur, backup, entlba, array_crc):
        h = bytearray(self.hsize)
        struct.pack_into('<8sIIIIQQQQ16sQIII', h, 0, SIG, self.rev, self.hsize, 0, 0,
                         cur, backup, self.first, self.last, self.dguid,
                         entlba, self.nent, self.esize, array_crc)
        struct.pack_into('<I', h, 16, crc32(bytes(h)))
        return bytes(h)

    def _arr_padded(self):
        return bytes(self.array).ljust(self.arr_sectors * SSZ, b'\x00')

    def main_bin(self):
        mbr = self.raw[0:SSZ] if self.base_lba == 0 else b'\x00' * SSZ
        bk_lba = self.last + 1 + self.arr_sectors
        hdr = self.build_header(1, bk_lba, 2, self.array_crc())
        return mbr + hdr.ljust(SSZ, b'\x00') + self._arr_padded()

    def backup_bin(self):
        bk_lba = self.last + 1 + self.arr_sectors
        arr_lba = self.last + 1
        hdr = self.build_header(bk_lba, 1, arr_lba, self.array_crc())
        return self._arr_padded() + hdr.ljust(SSZ, b'\x00')


def mib(sectors):
    return sectors * SSZ // 1024 // 1024


def build_new_tables(raw_main, system_mib, slot='a'):
    """返回 (main_bin, backup_bin, info, report_lines)；slot: 'a' 或 'b'"""
    g = Gpt(raw_main, 0, 'main')
    hok, aok = g.check()
    sys_name = 'system_' + slot
    lines = [f'分区项 CRC: 头 {"OK" if hok else "BAD"} / 数组 {"OK" if aok else "BAD"}']
    parts = g.entries()
    idx = {p['name']: p for p in parts}
    for k in ('system_a', 'system_b', 'userdata', 'rddata'):
        if k in idx:
            p = idx[k]
            lines.append(f'{k}: LBA {p["start"]}..{p["end"]} = {mib(p["end"]-p["start"]+1)} MiB')
    if not (hok and aok):
        raise ValueError('GPT 头或分区项数组 CRC 校验失败，源文件可能不完整/损坏，已停止。')
    if sys_name not in idx or 'userdata' not in idx:
        raise ValueError(f'表里找不到 {sys_name} / userdata，不是 XZ2C 的分区表。')

    sx = idx[sys_name]
    ud = idx['userdata']
    if sx['start'] > ud['start']:
        raise ValueError(f'{sys_name} 在 userdata 之后，布局不是本工具支持的类型，已停止。')
    cur_sectors = sx['end'] - sx['start'] + 1
    cur_mib = mib(cur_sectors)
    delta = system_mib * 256 - cur_sectors

    if delta == 0:
        raise ValueError(f'目标大小 {system_mib} MiB 与当前 {cur_mib} MiB 相同，无需改动。')
    if delta < 0:
        raise ValueError('本工具只做扩容（把 system 变大）。\n\n'
                         '缩容会让 userdata 的新起点向前覆盖前面那些分区的旧位置，'
                         '搬数据方向相反、极易互相踩踏；实测缩容后系统也起不来。'
                         '要缩容请改用「重刷回原分区表 + 重刷镜像」的方案。')

    sx_new = dict(sx); sx_new['end'] = sx['end'] + delta
    moved = []
    for p in parts:
        if p['start'] > sx['end'] and p['end'] < ud['start']:
            q = dict(p); q['start'] = p['start'] + delta; q['end'] = p['end'] + delta
            moved.append(q)
    if not moved:
        raise ValueError(f'{sys_name} 与 userdata 之间没有可顺移的分区，'
                         f'这张表的布局不是本工具支持的类型，已停止。')
    ud_new = dict(ud); ud_new['start'] = ud['start'] + delta

    new_parts = []
    moved_by_num = {m['num']: m for m in moved}
    for p in parts:
        if p['name'] == sys_name:
            new_parts.append(sx_new)
        elif p['name'] == 'userdata':
            new_parts.append(ud_new)
        elif p['num'] in moved_by_num:
            new_parts.append(moved_by_num[p['num']])
        else:
            new_parts.append(p)

    s = sorted(new_parts, key=lambda x: x['start'])
    errs = []
    for i in range(len(s) - 1):
        if s[i]['end'] >= s[i + 1]['start']:
            errs.append(f'重叠: {s[i]["name"]} 与 {s[i+1]["name"]}')
    for p in s:
        if p['start'] < g.first or p['end'] > g.last:
            errs.append(f'越界: {p["name"]}')
        if p['end'] < p['start']:
            errs.append(f'负大小: {p["name"]}')
    if mib(ud_new['end'] - ud_new['start'] + 1) < 1024:
        errs.append(f'userdata 剩余过小: {mib(ud_new["end"]-ud_new["start"]+1)} MiB')
    if errs:
        raise ValueError('校验失败：' + '；'.join(errs))

    g.puts(new_parts)
    main_bin = g.main_bin()
    backup_bin = g.backup_bin()

    hok1, aok1 = Gpt(main_bin, 0, 'new-main').check()
    hok2, aok2 = Gpt(backup_bin, g.last + 1, 'new-backup').check()
    if not all((hok1, aok1, hok2, aok2)):
        raise ValueError('生成物 CRC 自检失败，请反馈此问题。')

    lines.append('')
    lines.append(f'{sys_name}: {cur_mib} -> {system_mib} MiB'
                 f'  ({"扩容" if delta > 0 else "缩小"} {abs(delta) * SSZ // 1048576} MiB)')
    lines.append(f'  LBA {sx["start"]}..{sx["end"]} -> {sx_new["start"]}..{sx_new["end"]}')
    lines.append(f'顺移 {len(moved)} 个分区（{"..".join((moved[0]["name"], moved[-1]["name"]))} 等）')
    lines.append(f'userdata: {mib(ud["end"]-ud["start"]+1)} -> {mib(ud_new["end"]-ud_new["start"]+1)} MiB（起点后移）')
    lines.append('rddata: 不动')
    lines.append('')
    lines.append(f'⚠ 关键：上面这 {len(moved)} 个分区的**数据不会跟着表移动**，')
    lines.append('   必须用随附的 relocate.sh 把数据从旧 LBA 搬到新 LBA，否则开机约 8 秒复位。')
    lines.append('')
    lines.append('生成成功，CRC 自检全部通过。')

    old_by_num = {p['num']: p for p in parts}
    moved_info = [(m['name'], old_by_num[m['num']]['start'], m['start'],
                   m['end'] - m['start'] + 1) for m in moved]
    info = dict(seek=g.last + 1, arr_sectors=g.arr_sectors,
                main_count=2 + g.arr_sectors, backup_count=1 + g.arr_sectors,
                moved=moved_info, delta=delta)
    return main_bin, backup_bin, info, lines


def write_relocate_script(outdir, moved_info, sys_name):
    """生成 relocate.sh：把被顺移分区的数据从旧 LBA 搬到新 LBA。"""
    L = ['#!/system/bin/sh',
         '# 由 XZ2C 分区扩容工具生成（v5）',
         f'# 作用：把「因 {sys_name} 变大而整体后移」的分区数据，从旧 LBA 搬到新 LBA',
         '# 前提：新 GPT 已写入，手机在 TWRP（有 root）',
         '# 执行：adb push relocate.sh /tmp/ && adb shell sh /tmp/relocate.sh',
         'DEV=/dev/block/sda',
         'BS=4096',
         'FAIL=0']
    for name, old, new, n in moved_info:
        if name == 'userdata':
            L.append(f'# skip {name}: 起点变了，稍后直接 mke2fs 重建')
            continue
        if name == 'fsmetadata':
            L.append(f'printf "  {"fsmetadata(zero)":<16} seq->{new}  "; '
                     f'dd if=/dev/zero of=$DEV bs=$BS seek={new} count={n} conv=notrunc 2>/dev/null '
                     f'&& echo OK || {{ echo FAIL; FAIL=1; }}')
            continue
        L.append(f'printf "  {name:<16} {old} -> {new}  "; '
                 f'dd if=$DEV of=$DEV bs=$BS skip={old} seek={new} count={n} conv=notrunc 2>/dev/null '
                 f'&& echo OK || {{ echo FAIL; FAIL=1; }}')
    L += ['sync',
          'echo "FAIL=$FAIL"',
          'echo RELOCATE_DONE',
          '# 搬完务必核对（与本机备份的 md5 比对）：',
          '#   modemst1 modemst2 fsg fsc keystore frp misc 以及 *_b',
          '#   adb shell "dd if=/dev/block/bootdevice/by-name/modemst1 bs=4096 2>/dev/null | md5sum"']
    p = os.path.join(outdir, 'relocate.sh')
    open(p, 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')
    return p


# --------------------------------------------------------------------------- #
# Windows 原生 GUI（ctypes，无 tkinter 依赖）
# --------------------------------------------------------------------------- #
def _win_dialog():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    comdlg32 = ctypes.windll.comdlg32

    MB_OK = 0x0
    MB_ICONINFO = 0x40
    MB_ICONERROR = 0x10
    MB_YESNO = 0x4
    MB_ICONQUESTION = 0x20
    IDYES = 6

    def msgbox(text, title='XZ2C 扩容工具', flags=None):
        if flags is None:
            flags = MB_OK
        user32.MessageBoxW(0, text, title, flags)

    def errbox(text):
        msgbox(text, '出错了', MB_OK | MB_ICONERROR)

    def yesno(text):
        return user32.MessageBoxW(0, text, '确认', MB_YESNO | MB_ICONQUESTION) == IDYES

    # ---- 文件选择（GetOpenFileNameW）----
    def pick_file():
        buf = ctypes.create_unicode_buffer(1024)
        class OPENFILENAME(ctypes.Structure):
            _fields_ = [
                ('lStructSize', wintypes.DWORD),
                ('hwndOwner', wintypes.HWND),
                ('hInstance', wintypes.HINSTANCE),
                ('lpstrFilter', wintypes.LPCWSTR),
                ('lpstrCustomFilter', wintypes.LPWSTR),
                ('nMaxCustFilter', wintypes.DWORD),
                ('nFilterIndex', wintypes.DWORD),
                ('lpstrFile', wintypes.LPWSTR),
                ('nMaxFile', wintypes.DWORD),
                ('lpstrFileTitle', wintypes.LPWSTR),
                ('nMaxFileTitle', wintypes.DWORD),
                ('lpstrInitialDir', wintypes.LPCWSTR),
                ('lpstrTitle', wintypes.LPCWSTR),
                ('Flags', wintypes.DWORD),
                ('nFileOffset', wintypes.WORD),
                ('nFileExtension', wintypes.WORD),
                ('lpstrDefExt', wintypes.LPCWSTR),
                ('lCustData', wintypes.LPARAM),
                ('lpfnHook', wintypes.LPVOID),
                ('lpTemplateName', wintypes.LPCWSTR),
            ]
        ofn = OPENFILENAME()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAME)
        flt = 'GPT 文件 (*.bin;*.img)\0*.bin;*.img\0所有文件 (*.*)\0*.*\0\0'
        ofn.lpstrFilter = flt
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = 1024
        ofn.lpstrTitle = '选择主 GPT 文件（gpt_head.bin）'
        ofn.Flags = 0x00080000 | 0x00001000  # OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST
        if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return buf.value
        return None

    # ---- 简单文本输入框（自绘小对话框，带两个推荐按钮）----
    def input_dialog(title, prompt, default, presets=None):
        class _InDlg:
            def __init__(self):
                self.result = None
                self._run(title, prompt, default, presets)

            def _wndproc(self, hwnd, msg, wparam, lparam):
                WM_COMMAND = 0x0111
                WM_CLOSE = 0x0010
                if msg == WM_COMMAND:
                    cid = wparam & 0xFFFF
                    if cid == 1:  # OK
                        n = user32.GetWindowTextLengthW(self.edit)
                        b = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(self.edit, b, n + 1)
                        self.result = b.value
                        user32.DestroyWindow(hwnd)
                        return 0
                    elif cid == 2:  # Cancel
                        self.result = None
                        user32.DestroyWindow(hwnd)
                        return 0
                    elif cid >= 10:  # preset buttons
                        user32.SetWindowTextW(self.edit, self.presets[cid - 10][1])
                        return 0
                elif msg == WM_CLOSE:
                    self.result = None
                    user32.DestroyWindow(hwnd)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            def _run(self, title, prompt, default, presets):
                self.presets = presets or []
                WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND,
                                             wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
                self.proc = WNDPROC(self._wndproc)
                clsname = 'XZ2CInputDlg3'
                class WNDCLASS(ctypes.Structure):
                    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', WNDPROC),
                                ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                                ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HICON),
                                ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
                                ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]
                wc = WNDCLASS()
                wc.lpfnWndProc = self.proc
                wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
                wc.hCursor = user32.LoadCursorW(0, 32512)  # IDC_ARROW
                wc.hbrBackground = 16
                wc.lpszClassName = clsname
                user32.RegisterClassW(ctypes.byref(wc))

                n_presets = len(self.presets)
                hwnd = user32.CreateWindowExW(
                    0, clsname, title, 0x80C80000,
                    0, 0, 360, 200 if n_presets else 160, 0, 0, wc.hInstance, 0)
                sw = user32.GetSystemMetrics(0); sh = user32.GetSystemMetrics(1)
                user32.SetWindowPos(hwnd, 0, (sw - 360) // 2, (sh - 200) // 2, 0, 0, 0x0001)

                user32.CreateWindowExW(0, 'STATIC', prompt, 0x50000000 | 0x0001,
                                       10, 12, 340, 20, hwnd, 0, wc.hInstance, 0)
                self.edit = user32.CreateWindowExW(
                    0x200, 'EDIT', default, 0x50010080 | 0x0001 | 0x0004,
                    10, 40, 340, 24, hwnd, 0, wc.hInstance, 0)
                # preset 按钮
                for i, (lbl, _) in enumerate(self.presets):
                    user32.CreateWindowExW(0, 'BUTTON', lbl, 0x50010000 | 0x0001,
                                           10 + i * 170, 72, 160, 28, hwnd, 10 + i, wc.hInstance, 0)
                # OK / Cancel
                by = 110 if n_presets else 78
                user32.CreateWindowExW(0, 'BUTTON', '确定', 0x50010000 | 0x0001,
                                       160, by, 88, 28, hwnd, 1, wc.hInstance, 0)
                user32.CreateWindowExW(0, 'BUTTON', '取消', 0x50010000 | 0x0001,
                                       258, by, 88, 28, hwnd, 2, wc.hInstance, 0)

                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))

        d = _InDlg()
        return d.result

    # ---- 主流程 ----
    msgbox('XZ2C system 分区扩容工具  v5（双槽）\n\n'
           '这个工具会帮你把手机 system 分区「变大」，好装得下更大的系统（比如 LineageOS 22）。\n'
           'v5 支持扩 system_a（A 槽，日常用）或 system_b（B 槽，给备份系统腾地方）。\n\n'
           '⚠ 先确认两件事已经做完：\n'
           '  1) 手机已经解锁 BL（fastboot getvar unlocked = yes）\n'
           '  2) 已经备份了 GPT 分区表 和 基带 EFS（这是退路！）\n\n'
           '如果还没备份，先关掉本工具，去跑「备份」那一步，'
           '备份成功后再回来。\n\n'
           '下一步：选择你备份出来的主 GPT 文件（gpt_head.bin）。',
           'XZ2C 分区扩容工具 v5', MB_OK | MB_ICONINFO)

    src = pick_file()
    if not src:
        msgbox('未选择文件，已退出。')
        return

    # 读取并校验，显示当前状态
    try:
        raw = open(src, 'rb').read()
        g = Gpt(raw, 0, os.path.basename(src))
        hok, aok = g.check()
        idx = {e['name']: e for e in g.entries()}
        sa = idx.get('system_a')
        sb = idx.get('system_b')
        if not sa and not sb:
            errbox('该文件里没有 system_a / system_b 分区，可能不是 XZ2C 的 GPT。')
            return
        crc_txt = f'CRC 头{"OK" if hok else "BAD"} / 数组{"OK" if aok else "BAD"}'
        if not (hok and aok):
            if not yesno(f'检测到 CRC 校验失败（{crc_txt}）。\n'
                         f'这通常表示文件损坏，继续可能得到错误结果。\n\n仍要继续吗？'):
                return
        a_txt = f'system_a = {mib(sa["end"]-sa["start"]+1)} MiB' if sa else 'system_a = 无'
        b_txt = f'system_b = {mib(sb["end"]-sb["start"]+1)} MiB' if sb else 'system_b = 无'
        info = (f'已读取：{os.path.basename(src)}\n'
                f'{a_txt}\n{b_txt}\n'
                f'CRC：{crc_txt}\n\n'
                f'接下来选择要扩哪个槽。')
        msgbox(info, '第 1 步完成：已加载 GPT', MB_OK | MB_ICONINFO)
    except Exception as e:
        errbox(f'读取 GPT 失败：\n{e}')
        return

    # 选槽位
    if not sa:
        slot = 'b'
    elif not sb:
        slot = 'a'
    else:
        slot = 'a' if yesno('要扩哪个槽？\n\n'
                            '「是」= system_a（A 槽，日常系统）\n'
                            '「否」= system_b（B 槽，备份系统）') else 'b'
    sys_name = 'system_' + slot
    sx = idx[sys_name]
    cur = mib(sx['end'] - sx['start'] + 1)

    # 输入目标大小（带一键推荐）
    while True:
        presets = [('刷 LOS22 → 16384', '16384'), ('通用 → 9648', '9648')]
        v = input_dialog(f'第 2 步：{sys_name} 扩到多大',
                         f'当前 {sys_name} = {cur} MiB，要扩到多大（MiB）？可直接点下面按钮：',
                         str(DEFAULT_SYSTEM_MIB), presets)
        if v is None:
            msgbox('已取消。')
            return
        v = v.strip()
        if not v.isdigit():
            errbox('请输入纯数字（单位 MiB）。')
            continue
        sz = int(v)
        if sz < MIN_SYSTEM_MIB or sz > MAX_SYSTEM_MIB:
            errbox(f'目标大小需在 {MIN_SYSTEM_MIB} ~ {MAX_SYSTEM_MIB} MiB 之间。')
            continue
        if sz == cur:
            errbox(f'目标 {sz} MiB 与当前相同，无需改动。')
            continue
        break

    # 生成
    outdir = os.path.dirname(src) or '.'
    try:
        main_bin, backup_bin, info2, lines = build_new_tables(raw, sz, slot)
    except ValueError as e:
        errbox(str(e))
        return

    mp = os.path.join(outdir, 'gpt_main_new.bin')
    bp = os.path.join(outdir, 'gpt_backup_new.bin')
    open(mp, 'wb').write(main_bin)
    open(bp, 'wb').write(backup_bin)

    seek = info2['seek']
    reloc = write_relocate_script(outdir, info2['moved'], sys_name)
    cmds = (
        '# ================= XZ2C 扩容：执行顺序（务必按 1-5 做完） =================\n'
        '# 前提：手机在 TWRP；GPT 头尾与 EFS(modemst1/2 fsg fsc) 已备份到电脑\n'
        '\n'
        '# 1) 写入新分区表\n'
        'adb push "gpt_main_new.bin" /tmp/\n'
        'adb push "gpt_backup_new.bin" /tmp/\n'
        f'adb shell "dd if=/tmp/gpt_main_new.bin   of=/dev/block/sda bs=4096 count={info2["main_count"]}"\n'
        f'adb shell "dd if=/tmp/gpt_backup_new.bin of=/dev/block/sda bs=4096 seek={seek} count={info2["backup_count"]}"\n'
        'adb shell "sync; blockdev --rereadpt /dev/block/sda"\n'
        '# 若提示 busy（有分区挂载着）：重启回 recovery 再继续\n'
        f'adb shell "blockdev --getsize64 /dev/block/bootdevice/by-name/{sys_name}"\n'
        '\n'
        '# 2) ★ 搬数据：把被顺移分区的数据从旧 LBA 搬到新 LBA\n'
        '#    ★ 跳过这一步 = 开机约 8 秒复位循环（新位置是旧 userdata 残渣）\n'
        'adb push "relocate.sh" /tmp/\n'
        'adb shell "sh /tmp/relocate.sh"\n'
        '# 必须看到 FAIL=0 和 RELOCATE_DONE；然后逐个 md5 与备份比对：\n'
        '#   adb shell "dd if=/dev/block/bootdevice/by-name/modemst1 bs=4096 2>/dev/null | md5sum"\n'
        '\n'
        '# 3) 重建 userdata（起点变了，必须格式化，数据会丢）\n'
        'adb shell "mke2fs -t ext4 -F -F /dev/block/bootdevice/by-name/userdata"\n'
        '\n'
        '# 4) vbmeta + boot（顺序不能反；进 fastboot 后执行）\n'
        f'# fastboot flash vbmeta_{slot} vbmeta.img --disable-verity --disable-verification\n'
        f'# fastboot flash boot_{slot}   boot.img\n'
        '# fastboot reboot\n'
        '\n'
        '# 5) 可选：让 /system 的文件系统也吃满新容量（下次刷 system 镜像会被冲掉）\n'
        f'# adb shell "e2fsck -f -y /dev/block/bootdevice/by-name/{sys_name} && '
        f'resize2fs /dev/block/bootdevice/by-name/{sys_name}"\n'
    )
    open(os.path.join(outdir, 'flash_commands.txt'), 'w', encoding='utf-8').write(cmds)

    summary = '\n'.join(lines)
    msgbox(f'{summary}\n\n已保存到：\n{outdir}\n  gpt_main_new.bin\n  gpt_backup_new.bin\n'
           f'  relocate.sh        ← 必须执行（搬数据）\n  flash_commands.txt\n\n'
           f'──────── 接下来在 TWRP 里做的事 ────────\n'
           f'① 写新表：dd 写入 gpt_main_new.bin / gpt_backup_new.bin\n'
           f'② ★搬数据：sh relocate.sh（漏了会开机 8 秒复位！）\n'
           f'③ 格式化 userdata（mke2fs）\n'
           f'④ 刷 vbmeta_{slot}（带 disable）再刷 boot_{slot}，重启\n\n'
           f'每一步的具体命令都在 flash_commands.txt 里，'
           f'也可以看《使用说明.md》第 4~7 步。',
           '生成完成 ✓', MB_OK | MB_ICONINFO)


# --------------------------------------------------------------------------- #
# 命令行
# --------------------------------------------------------------------------- #
def run_cli(argv):
    import argparse
    ap = argparse.ArgumentParser(description='XZ2C system 分区扩容（命令行，v5 双槽）')
    ap.add_argument('--main', required=True, help='主 GPT 文件路径')
    ap.add_argument('--slot', choices=('a', 'b'), default='a',
                    help='扩哪个槽：a = system_a（默认），b = system_b')
    ap.add_argument('--system-mib', type=int, help='目标 system 大小（MiB）')
    ap.add_argument('--out-dir', default='gpt_out')
    ap.add_argument('--print-only', action='store_true', help='只打印表信息，不生成')
    a = ap.parse_args(argv)

    raw = open(a.main, 'rb').read()
    if a.print_only:
        g = Gpt(raw, 0, os.path.basename(a.main))
        hok, aok = g.check()
        print(f'扇区/项: {SSZ}B / {g.nent}项×{g.esize}B  主表LBA{g.entlba} 备份LBA{g.backup}')
        print(f'可用 {g.first}..{g.last}  CRC 头{"OK" if hok else "BAD"}/数组{"OK" if aok else "BAD"}')
        for p in g.entries():
            if p['name'] in ('system_a', 'system_b', 'userdata', 'rddata'):
                print(f'  {p["name"]:<10} #{p["num"]:<3} {p["start"]:>9}..{p["end"]:<9} '
                      f'{mib(p["end"]-p["start"]+1):>6} MiB')
        return 0
    if not a.system_mib:
        print('需要 --system-mib（或加 --print-only 只看表）')
        return 2
    try:
        main_bin, backup_bin, info, lines = build_new_tables(raw, a.system_mib, a.slot)
    except ValueError as e:
        print('错误：', e)
        return 1
    os.makedirs(a.out_dir, exist_ok=True)
    open(os.path.join(a.out_dir, 'gpt_main_new.bin'), 'wb').write(main_bin)
    open(os.path.join(a.out_dir, 'gpt_backup_new.bin'), 'wb').write(backup_bin)
    seek = info['seek']
    sys_name = 'system_' + a.slot
    write_relocate_script(a.out_dir, info['moved'], sys_name)
    cmds = (f'# TWRP 里按顺序执行：\n'
            f'# 1) 写新表\n'
            f'dd if=gpt_main_new.bin of=/dev/block/sda bs=4096 count={info["main_count"]}\n'
            f'dd if=gpt_backup_new.bin of=/dev/block/sda bs=4096 seek={seek} count={info["backup_count"]}\n'
            f'sync; blockdev --rereadpt /dev/block/sda\n'
            f'# 2) ★ 搬数据（不跑这步会开机 8 秒复位）\n'
            f'sh relocate.sh\n'
            f'# 3) 重建 userdata（数据会丢）\n'
            f'mke2fs -t ext4 -F -F /dev/block/bootdevice/by-name/userdata\n'
            f'# 4) 进 fastboot：\n'
            f'# fastboot flash vbmeta_{a.slot} vbmeta.img --disable-verity --disable-verification\n'
            f'# fastboot flash boot_{a.slot} boot.img && fastboot reboot\n')
    open(os.path.join(a.out_dir, 'flash_commands.txt'), 'w', encoding='utf-8').write(cmds)
    print('\n'.join(lines))
    print(f'输出: {a.out_dir}/gpt_main_new.bin , gpt_backup_new.bin , relocate.sh , flash_commands.txt')
    return 0


if __name__ == '__main__':
    if len(sys.argv) > 1:
        sys.exit(run_cli(sys.argv[1:]))
    else:
        _win_dialog()
