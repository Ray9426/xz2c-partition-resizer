# XZ2C 分区扩容工具 v5

日版 **Sony Xperia XZ2 Compact（`SO-05K` / `apollo`）** 的 `system` 分区扩容工具：读你 dump 出来的 GPT，把 `system_a` 或 `system_b` 的容量推到 16384 MiB（或 9648 MiB），中间分区顺移、空间从 `userdata` 头部切走，重算 CRC32，输出可直接 `dd` 写回的主/备 GPT 表 + 搬数据脚本 `relocate.sh` + 操作清单。

零依赖、纯标准库、不联网、不连接手机、不写手机分区——**只读本地文件，只写输出目录**。

> ⚠️ 扩容涉及分区表和 `userdata` 清空，**有变砖风险**。请先按「第 1 步」把 GPT 头尾与基带 EFS 备份到另一块盘。作者不对数据丢失负责。

## 它做什么 / 不做什么

做：

1. 读 `gpt_head.bin`，解析主 GPT（4096 B 逻辑扇区，128 项 × 128 B）
2. 把选中槽位的结束 LBA 往后推，中间分区整体顺移，从 `userdata` 头部切走同量空间
3. 重算分区项数组 CRC32 与主/备两份头 CRC32（不重算手机不认）
4. 输出 `gpt_main_new.bin`、`gpt_backup_new.bin`、`relocate.sh`、`flash_commands.txt`

不做：不连手机、不写分区、不删文件、不联网、不支持缩容（缩容会覆盖前面分区旧数据，实测起不来）。

## 快速开始

**方式 A（推荐，免安装）**：下载 Releases 里的 `XZ2C-partition-resizer_v5.exe`（7.16 MB，单文件），双击，按对话框一步步走。
PyInstaller 单文件打包，Windows Defender 可能误报，加信任即可。

**方式 B（源码，功能完全等价）**：装了 Python 3.8+ 后

```cmd
run.bat
:: 或
python xz2c_gpt_resizer.py
```

`exe` 与源码输出**逐字节一致**（A/B 双槽四件套 md5 全同，2026-11-10 实测）。

命令行（进阶）：

```cmd
python xz2c_gpt_resizer.py --main gpt_head.bin --print-only                                :: 只看表
python xz2c_gpt_resizer.py --main gpt_head.bin --slot a --system-mib 16384 --out-dir out   :: 扩 A 槽
python xz2c_gpt_resizer.py --main gpt_head.bin --slot b --system-mib 16384 --out-dir out   :: 扩 B 槽
```

- `--slot a|b`：默认 `a`
- `--system-mib` 小于当前值会被拒绝（不支持缩容）
- 目标 16384 = 装 LineageOS 22 等大包；9648 = 通用档

## 三条红线

1. **写完新表必须跑 `relocate.sh`**，否则开机约 8 秒复位循环。GPT 只改「分区从哪到哪」，不搬数据；`system` 变大后后面约 30 个分区整体后移，新位置是旧 `userdata` 残渣。漏跑必失败，补上后 130 s 正常开机（2026-11-08 实测）。
2. **改表前必须备份 GPT 头尾 + 基带 EFS**（`modemst1` / `modemst2` / `fsg` / `fsc`）。这是唯一退路。
3. **改表后 `userdata` 一定被清空**，先备份照片与文件；改表后要换 vbmeta（带两个 disable 参数）。

## 前提

| 前提 | 怎么确认 |
|---|---|
| 已解锁 BL | `fastboot getvar unlocked` 返回 `yes` |
| 能进 TWRP | `fastboot boot twrp.img` 后 `adb devices` 显示 `recovery` |
| 有 `gpt_head.bin` | 第 1 步 dump 出来 |
| Windows 64 位 | 双击 exe；或装 Python 跑源码 |

---

# 完整流程（顺序不能乱）

> ①备份 → ②生成 → ③写新表 → ④★搬数据 → ⑤重建 userdata → ⑥刷 vbmeta/boot → ⑦验收

## 第 1 步　备份 GPT 与 EFS（TWRP 里）

```cmd
adb shell "dd if=/dev/block/sda of=/sdcard/gpt_head.bin bs=4096 count=34"
adb shell "dd if=/dev/block/sda of=/sdcard/gpt_tail.bin bs=4096 skip=15620062 count=34"
adb pull /sdcard/gpt_head.bin
adb pull /sdcard/gpt_tail.bin
```

基带 EFS：

```cmd
for %P in (modemst1 modemst2 fsg fsc modem_a) do adb exec-out "dd if=/dev/block/bootdevice/by-name/%P bs=1M 2>/dev/null" > %P.img
```

> `skip=15620062` 是 64 GB 版的值；容量不同时先 `adb shell "blockdev --getsize64 /dev/block/sda"` 得 B，`skip = B/4096 - 34`。
> `gpt_head.bin` 应为 139264 字节（34 × 4096）。**备份务必拷到另一块盘。**

## 第 2 步　生成新表

双击 exe（或 `python xz2c_gpt_resizer.py`）：

1. 确认「已解锁 + 已备份」两个前提
2. 选 `gpt_head.bin`
3. 看状态框：当前两槽大小 + CRC 校验，**必须 OK**，BAD 说明文件坏了，重 dump
4. 选槽：「是」= 扩 `system_a`，「否」= 扩 `system_b`
5. 选大小：`刷 LOS22 → 16384` 或 `通用 → 9648`
6. 拿到四件套与操作清单

> 扩 B 槽的典型场景：A 槽已在跑系统，想给 B 槽腾空间装大镜像。B 槽扩完同样必须搬数据。

## 第 3 步　写新表（TWRP 里）

```cmd
adb push gpt_main_new.bin /tmp/
adb push gpt_backup_new.bin /tmp/
adb shell "dd if=/tmp/gpt_main_new.bin   of=/dev/block/sda bs=4096 count=6"
adb shell "dd if=/tmp/gpt_backup_new.bin of=/dev/block/sda bs=4096 seek=15620091 count=5"
adb shell "sync; blockdev --rereadpt /dev/block/sda"
```

- `Device or resource busy`：有分区还挂着，重启回 recovery 再写
- 验：`adb shell "blockdev --getsize64 /dev/block/bootdevice/by-name/system_a"` 应等于 `目标MiB × 1048576`

## 第 4 步　★ 搬数据（最容易漏）

```cmd
adb push relocate.sh /tmp/
adb shell "sh /tmp/relocate.sh"
```

- 每行 `OK`，最后出现 `FAIL=0` 和 `RELOCATE_DONE` 才算成功
- 搬完逐个核对 md5：

```cmd
for %P in (modemst1 modemst2 fsg fsc keystore frp misc) do @echo %P & adb shell "dd if=/dev/block/bootdevice/by-name/%P bs=4096 2>/dev/null | md5sum"
```

任何一项与备份不一致 → 停止，用第 1 步的 GPT 头尾写回原表重来。

## 第 5 步　重建 userdata

```cmd
adb shell "mke2fs -t ext4 -F -F /dev/block/bootdevice/by-name/userdata"
```

起点变了，旧 ext4 对不上；此步清空数据。**别用 `make_f2fs`**（原厂 A8 不认 f2fs）。

## 第 6 步　vbmeta + boot（顺序不能反）

```cmd
fastboot flash vbmeta_a vbmeta.img --disable-verity --disable-verification
fastboot flash boot_a   boot.img
fastboot reboot
```

扩 B 槽把 `_a` 换成 `_b`。先 vbmeta 再 boot；进了 corrupt 状态 `fastboot boot` 会失效。

## 第 7 步　验收

```cmd
fastboot getvar partition-size:system_a    :: 应为目标 MiB
adb shell "getprop sys.boot_completed"     :: 应为 1
adb shell "df -h /data"                    :: 应接近新的 userdata 容量
```

`df -h /system` 不会变大，这是正常的（容器变大、镜像里的 ext4 没变）。要让文件系统吃满（只在往 `/system` 塞东西时需要）：

```cmd
adb shell "umount /system 2>/dev/null"
adb shell "e2fsck -f -y /dev/block/bootdevice/by-name/system_a"
adb shell "resize2fs /dev/block/bootdevice/by-name/system_a"
```

# 回滚

```cmd
adb push gpt_head.bin /tmp/ & adb push gpt_tail.bin /tmp/
adb shell "dd if=/tmp/gpt_head.bin of=/dev/block/sda bs=4096 count=34"
adb shell "dd if=/tmp/gpt_tail.bin of=/dev/block/sda bs=4096 seek=15620062 count=34"
adb shell "sync; blockdev --rereadpt /dev/block/sda"
```

搬移是「复制」不是「剪切」，旧位置数据还在，**只回滚 GPT 也能回到改表前状态**；若新布局已跑过系统，EFS 可能已更新，一并写回备份最稳。

# 常见问题

**开机品牌标 → 约 8 秒自动重启循环？** 100% 是没跑完第 4 步。别刷机、别格式化，回 TWRP 跑 `relocate.sh` 再核 md5。

**`relocate.sh` 中途 FAIL 或断电？** 不会变砖。重进 TWRP 再跑（`dd` 幂等），或回滚 GPT。

**能不能只搬小分区、B 槽那 4 个大分区不搬？** 可以，A 槽能正常开机（实测），代价是 B 槽内容变垃圾。

**双击 exe 没反应 / 报毒？** PyInstaller 误报，加信任；或改用 `run.bat` 跑源码。

**提示 CRC 校验失败 / 不是 XZ2C 的分区表？** 前者 GPT 不完整（`count=34` 漏了）；后者表里没有 `system_a` / `userdata`，选错文件或不是 apollo。

**提示「本工具只做扩容」？** 目标比当前小。缩容不支持（`userdata` 新起点会覆盖前面分区旧数据，实测起不来），要缩容请写回原表并重刷镜像。

**改了分区就能装一加平板 C16 的系统？** 不能。分区只是容器，能不能跑取决于 SDM845 内核与驱动；扩容的意义是装得下更大的**同平台** GSI。

**安全吗？** 不联网、不读写手机、只写输出目录，纯本地计算。

# 技术说明

- 逻辑扇区 **4096 字节**（不是 512），1 MiB = 256 扇区
- 主 GPT 在 LBA0~5，备份在盘尾；分区项 128 字节，**只改偏移 32~55（起止 LBA）**，分区名与 GUID 不动
- GPT 头两处 CRC32：头自身 + 分区项数组，改一个分区要重算两处
- 采用「就地尾部扩张」：`system_a` 起点不动、只推终点，系统镜像不用搬；代价是后面约 30 个分区整体后移，数据必须搬（`relocate.sh`），`userdata` 被切头、必须重建

### 已验证

| 验证项 | 结果 |
|---|---|
| 9648 → 3648（缩回原厂） | 与原厂表逐项吻合 |
| 3648 → 9648 往返 | 生成主表与真机现存表**逐字节一致** |
| 9648 → 16384 真机全程 | 生成表 md5 `cb4c703a967b502e028f87e3e12ec72c`，与手工验证过的表一致；操机 **130 s `boot_completed=1`** |
| v5 A 槽（3648 → 16384） | 主/备 GPT 与 v4 真机验证输出逐字节一致；`relocate` 29 行 dd 参数逐行一致 |
| v5 B 槽（3647.99 → 16384） | 主 GPT 与真机写入并验证的表逐字节一致；`relocate` 19 行 dd 参数逐行一致 |
| v5 exe ≡ v5 源码 | A/B 双槽四件套 md5 全同，`--print-only` 正常 |
| 缩容请求 | 明确拒绝并给出原因 |

# 仓库内容

```
xz2c_gpt_resizer.py   v5 主工具（Win32 对话框 GUI + 命令行，纯标准库）
xz2c_gpt_shrink.py    缩容版生成器（实验性，仅供回退研究，见文件头说明）
tools/split_system.py 大 system.img 切段工具（TWRP adbd 传大文件会断，切 1.2 GiB 一段）
run.bat               Windows 源码启动器
```

# 许可

MIT，见 [LICENSE](LICENSE)。改自用随意，转载注明来源即可。刷机有风险，自行承担。
