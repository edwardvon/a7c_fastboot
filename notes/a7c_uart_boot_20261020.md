---
title: A7C（ILCE-7C）BootROM 串口引导 — 任意代码执行打通记录
date: 2026-10-20
target: Sony A7C / ILCE-7C / CXD90045 / ARM32 Thumb
status: 已验证（ROM `0x2007` 自证明 1 长 7 短；A3 载荷整链 1 长 48 短）
---

# A7C BootROM 串口引导：任意代码执行已打通

## 1. 结论

在 A7C 的 BootROM 秘密串口模式下，已完整跑通下面这条链：

```
token 认证 → 记录序列接收 → MEM_WRITE 写入 0xFE020000（任意字节）
→ SET_ENTRY 0xFE020001 → [0xFE00500C] → bx → SRAM 执行
→ 调用 ROM 灯码函数 0xFFFF0D0A(0x2007) → 实测 1 长 7 短
```

判据：`0x2007` 对应的 7 短，ROM 自身任何错误路径都产生不了（ROM 只会发
`0x1001 / 0x2000 / 0x2002 / 0x2003 / 0x2004 / 0x2005`，最短闪次数 ≤ 5）。
因此该灯码只可能来自我们写入 SRAM 并跳转执行的代码。

同时证明 **0xFE020000 在 A7C 上已映射、可写、可执行**（此前只有 7M4 的
CXD90057 用过该地址，A7C ROM 中并无引用）。

### 1.1 2026-10-21 补记：A3 载荷整链（1 长 48 短）

自证明之上又跑通了真实载荷路径：`selftest.a3`（镜像 5149 B → 线上 5219 B，
5 条记录，最大记录 4100 B = ROM 上限，entry `0xFE020041`），在
`--q 20833 --slow 12 --fast 129` 下上机灯码 **1 长 48 短**（`led_code(0x30)`）。

```
SET_UNLOCK → MEM_WRITE 4086 B → MEM_WRITE 1063 B → SET_ENTRY → SET_UNLOCK
```

同一镜像在 `--slow 11`（慢块 229.16 µs）下是 **1 长 4 短**（`0x2004`）：
慢块贴 ROM 同步窗口下沿，判决全落在 `0x3003`（"too early"，清零计数），
60 沿始终凑不满，timer A 1.45 s 到期即 `0x2004`。见 §3。

## 2. 物理链路与固件

| 项目   | 内容                                           |
| ---- | -------------------------------------------- |
| 发送端  | RP2040，固件 `a7c_uart_boot/a7c_uart_boot.ino`  |
| 接线   | GP28 → 470 Ω → 相机 USB-C 的 D-（不接 PC，只有一个 C 口） |
| 上电顺序 | 先开载波，再装电池                                    |
| 恢复   | 拔插电池即恢复正常开机                                  |

固件命令：`CMD_BLOB`（播一次记录块，不自动循环）、`CMD_CARRIER on/off`。

## 3. 时序参数（当前可用）

```
--q 20833 --slow 12 --fast 129    → 20.833 us/bit，48001 baud
TRANSMIT_START = 0.5 s（载波开后再发）
RECORD_GAP = 0.0144 s（记录间）
--interval 0.1 s（整组重放间隔，配合 --hold）
```

慢块 `slow × q` 必须落在 ROM 同步窗口 **909–1184 tick**。窗口数值是固件事实 [D]，
装配点 `0xFFFF0502`（`tmp/dis_full.txt`）：

```
+0x00 = 0x4A0 = 1184   ← 同步窗口上限
+0x04 = 0x38D =  909   ← 下限
+0x08 = 0x70A = 1802   ← 字节间窗口上限
+0x0C = 0x33E =  830   ← 字节间窗口下限
+0x1C = 位采样表指针（0xF2915000 bit5 二选一：
        bit5=1 → 0xFFFF2F84，bit5=0 → 0xFFFF2F58）
```

**tick 宽度（2026-10-22 深夜 去腐）**：**具体值未定案**。硬事实只有两条：① 四个窗口常量 [D]（见上）；
② 真机两档结果 [M]（`slow=11` 失败、`slow=12` 成功）夹出 **ROM 期 tick ∈ (252, 275] ns，3.64–3.97 MHz，1 MHz 被排除**（推导见本段末）。
下面这段旧推导**与真机结果自相矛盾**，仅作历史记录保留：

- ~~**248 ns ≈ 4.03 MHz**——主口径。~~**「84 tick = 1 位」是固件可见事实**，不是假设：
  `0xFFFF0616` 的循环用**相邻表项**逐个采 8 个数据位（`r0 = 4 + r4*4` 取
  `table[1..8]`），表项步长即位周期 [D]。我们的位周期是 20833 ns 且 48 位记录能
  正确解码（解锁魔数需逐字节匹配）⇒ `84 tick = 20833 ns` ⇒ **tick ≈ 248 ns**。
  该口径给出窗口 **225.4–293.6 µs**，与真机标定自洽。
  ⚠️ **但已被真机排除**：若 tick=248 ns，`slow=11` 的 229.16 µs = 924 tick > 909 下限，应当成功，实测却失败
  ⇒ 248 ns 偏小。「84 tick = 1 位」这条前提本身可能有误（表项步长未必等于一个 tick）。
- **500 ns（2 MHz）**——`sched_clock`（`0x6011FEB0`）硬编码
  `delta × 0xFA000000 >> 23`，即 `delta × 500 ns`，属 **Linux 期** [D]。
- ROM 与内核初始化 `0xF2403000` 写的是同一预分频：ROM `0x30/0x10/0x1030`
  （`0xFFFF0E7C`、`0xFFFF0E96`），内核 `0x00/0x11/0x1031`（`0x60120044`），
  只差 bit0 ⇒ 不存在「ROM 一套 / 内核一套」[D]。
- 内核自身矛盾：timer proc 打印按 `count / 1e6`（1 MHz，`0x60125330`）[D]。
- `4 MHz` 在 `avcam.bin`、`utimer.ko`、vmlinux 数据表中均未找到。

下表以**真机结果**为准，不依赖 tick 换算：

| slow | 慢块宽度 | 结果 |
|---|---|---|
| 11 | 229.16 µs（高于下限 1.65%） | ❌ 真机 1 长 4 短（`0x2004`） |
| **12** | **250.0 µs** | ✅ 2026-10-21 真机 1 长 48 短 |
| 13 | 270.8 µs | 在窗内，未上机 |
| 14 | 291.7 µs（低于上限 0.65%） | 不可用 |

字节间窗口 830–1802 tick（按 252–275 ns 换算 ≈ 209–496 µs），11 位帧 250 µs 余量充足。

**tick 的实测夹逼（2026-10-22）**：ROM 用 `0xffff0f32(timeout)` 等下一个边沿，
超时就返回 `-1`。下限判定是"边沿来得太早"：

```
0xffff0836  ldr r0,[r7,#4]   ; 909  → 同步相位最小边沿间隔
0xffff086e  bl  0xffff0f32
0xffff0876  movweq r0,#0x3003          ; 早于 909 tick ⇒ "太早"
0xffff0730  ldrd sb,r7,[fp,#0xc]       ; 830 → 数据相位最小间隔
0xffff075e  cmp r0,#0
0xffff0762  movweq r0,#0x3003
```

⇒ `slow=11`(229.16 µs) 失败 ⇒ **tick > 252 ns**（时钟 < 3.97 MHz）；
`slow=12`(250.0 µs) 成功 ⇒ **tick ≤ 275 ns**（时钟 ≥ 3.64 MHz）。
即 **ROM 期 tick ∈ (252, 275] ns，时钟 ≈ 3.64–3.97 MHz**。
这条同时**排除 1 MHz**：若 tick=1 µs，数据相位 830 tick = 830 µs > 我们 250 µs 的
帧周期，每个边沿都判 `0x3003`，48 kbaud 不可能成功。
与 `sched_clock` 的 2 MHz 仍不一致（Linux 侧时钟可能被切/分频），但**不影响 ROM 期配置**。

## 4. token 认证

来源：`logs/read_B0.bin.bin`（boot0 只读采样）。

```
EXBL，[0x7c] = 0x27800
V = 0x8CB102DC          ← 认证值
C = 0xA86DA25E
crc32(d[0x200:0x208]) == 0xFFFFFFFF   ← token 合法性已满足
```

ROM 侧判据（`0xFFFF100A`）：

```
crc32(token, 8) 必须 == -1
V（记录传入）必须 == U（ROM 读到的值），否则灯码 0x2002
```

## 5. 记录格式

与 `ILCE-7M4-RE/scripts/push_payload.py` 完全一致：

```python
body = struct.pack("<IHI", 10 + len(payload), rtype, value) + payload
record = body + struct.pack("<I", zlib.crc32(body))
```

| type     | 字段                 | 行为                                           |
| -------- | ------------------ | -------------------------------------------- |
| `0x0000` | value(4B)          | `*(caller_arg) = value`；置 `[0xFE010004] = 1` |
| `0xFFFF` | value(4B)          | `[0xFE00500C] = value`；置 `[0xFE010008] = 1`  |
| 其他       | addr(4B) + payload | 把 UART 收到的字节**直接**读进 addr                    |

约束（ROM `0xFFFF0802`）：

- `len ≤ 0x1000`（payload 单条 ≤ 4086 B），超限灯码 `0x2004`
- MEM\_WRITE 记录 `len ≥ 0xa`，否则灯码 `0x2005`
- `check != crc32(body)` → 灯码 `0x2003`
- 组关闭规则：ROM **只在读到与组首 type 相同的记录时关组**（`0xFFFF0B2E`
  `cmp sl,r0`），故首条与末条 type 必须相同；相邻两条同类型（如两条 MEM_WRITE）
  完全合法，不会提前关组
- MEM\_WRITE 的地址**没有任何合法性检查**（`0xFFFF05BC` 把字节直写 dest），
  目标未映射即当场挂死，现象＝不闪灯、不开机

## 6. 已验证的灯码与判定

| 灯码       | 含义      | 用途                            |
| -------- | ------- | ----------------------------- |
| `0x2005` | 1 长 5 短 | 组已关闭且 SET_ENTRY 跳到 `0xFFFF0FF4`、入口**返回**后才报（`0xFFFF0FF4`）；另有载荷 A3 CRC 失败也用此码，故只证明跳转发生，不证明载荷跑通 |
| `0x2003` | 1 长 3 短 | 校验和错误（**也是**自证明曾用过的码，有歧义）     |
| `0x2004` | 1 长 4 短 | 四个出口：组关闭时 flag0\|flag1 全 0（`0xffff0b66`）、记录 `len > 0x1000`（`0xffff09ee`）、字节读取超时（`0xffff07fa`）、同步 60 沿在 timer A 1.45 s 内凑不满（`0xffff099a`） |
| `0x2002` | 1 长 2 短 | token 不匹配                     |
| `0x1001` | 0 长 1 短 | 只有 `[0xFE010004]` 置位、未置 entry |
| `0x2007` | 1 长 7 短 | **本次自证明专用**，ROM 不可能产生         |
| `0x2030` | 1 长 48 短 | 载荷 `led_code(0x30)`；2026-10-21 `selftest.a3` 成功标志 |

灯码函数 `0xFFFF0D0A`（r0 = code，永不返回）：
长闪次数 = `((code >> 12) & 0xF) - 1`，短闪次数 = `code & 0xFFF`，
末尾 8,000,000 周期延时后无限重复。

## 7. 关键 ROM 地址

| 地址           | 作用                                              | <br /> |
| ------------ | ----------------------------------------------- | :----- |
| `0xFFFF0802` | 记录解析 + CRC 校验                                   | <br /> |
| `0xFFFF05BC` | UART 字段读取器（dest/len/flag/crc 指针，无地址校验）          | <br /> |
| `0xFFFF100A` | token 判据链                                       | <br /> |
| `0xFFFF0F48` | 主状态机（收完 → 检查 flag → 跳转）                         | <br /> |
| `0xFFFF013C` | 跳转入口：`r0 = [0xFE00500C]`，`bx r0`（Thumb，须 \`addr | 1\`）   |
| `0xFFFF0D0A` | 灯码函数（死循环）                                       | <br /> |
| `0xFFFF0DB2` | 另一个灯辅助函数                                        | <br /> |
| `0xFFFF0C40` | 日志缓冲（`0xFE006000`）刷出                            | <br /> |

已知 SRAM 使用点：`0xFE000600`、`0xFE001200`、`0xFE005000`（+0xC = entry）、
`0xFE006000`（日志缓冲）、`0xFE00B000`（收包/工作缓冲）、
`0xFE010000–0xFE010300`（全局变量）、`0xFE030000`（+8 状态字）、
`0xFE040200`（token 映像，长 0x27800）。

`[0xFE010014]` 的来源仍未定位；ROM 栈位置未知（反汇编里没有 `sp` 初始化指令）。

## 8. 已验证载荷

### 8.1 `b .`（占位，区分「活着」与「死掉」能力弱）

```
0xFE020000: FE E7     b .
entry = 0xFE020001
```

### 8.2 自证明（最终版，返回 1 长 7 短）

```
0xFE020000: 02 48     ldr r0, [pc, #8]    ; = 0x00002007
0xFE020002: 03 49     ldr r1, [pc, #12]   ; = 0xFFFF0D0B
0xFE020004: 08 47     bx  r1
0xFE020006: 00 BF     nop
0xFE020008: 00 BF     nop
0xFE02000A: 00 BF     nop
0xFE02000C: 07 20 00 00
0xFE020010: 0B 0D FF FF

payload = 02480349084700BF00BF00BF072000000B0DFFFF   (20 B)
entry   = 0xFE020001
```

位置无关备用版（14 B，无字面量，同样已用 capstone 复核）：

```
movs r0, #0x20 ; lsls r0, r0, #8 ; adds r0, #3
movs r1, #0xf2 ; lsls r1, r1, #8 ; adds r1, #0xf4 ; mvns r1, r1 ; bx r1
= 2020000203 30F2210902F431C9430847
```

### 坑：Thumb 手工编码

- `LDR (literal)` T1 的立即数**以字为单位**（`imm8 << 2` 才是字节偏移），
  写成 `4808` 想表达「+8 字节」实际是 +32 字节。
- `BX` 的 Rm 在 bit\[6:3]，`bx r1` = `0x4708`（字节 `08 47`），
  写成 `0x4748` 会变成 `bx r9`，直接跳飞。
- 上线前一律用 capstone 反汇编复核（venv 已装 capstone 5.0.7）。

## 9. 载荷的组织方式

### 9.1 源码与构建

`a7c_payload/` 下按阶段拆文件，全部编进同一个 64 KB 窗口：

| 文件 | 作用 |
|---|---|
| `src/start.S` | `_start`：先 `blx 0xFFFF0E97` 让 ROM 初始化 timer，再置栈、清 `.bss`、进 `main` |
| `src/main.c` | 启动顺序：先闪 2 下 → `a3_verify()` → 等 D- 静默 → PHY → DWC3 → ep0 → 3 慢闪 → `usb_gadget_run()` |
| `src/a3.c` | A3 容器双 CRC 校验（位运算 CRC-32，与 `zlib.crc32` 同多项式） |
| `src/led.c` | `led_code()` / `led_raw()` / `led_blink()` |
| `src/usb_phy.c`、`src/dwc3.c`、`src/usb.c`、`src/fastboot.c` | 阶段 B：PHY、控制器、gadget、fastboot 协议 |
| `src/timer.c`、`src/libc.c` | `mdelay`/`timer_ticks`、`memcpy/memset` 等最小运行时 |

构建：`build.ps1`（`arm-none-eabi-gcc -mthumb -march=armv7-a -O2 -nostdlib`，
链接脚本 `payload.ld`）。`-Selftest` 加 `-DSELFTEST`，产出只做容器校验的
`out/selftest.a3`；不带参数产出完整 `out/payload.a3`。两条产物都由
`tools/a3image.py --verify` 封装 A3 头并回读校验。

### 9.2 镜像布局（A3 容器）

`payload.ld` 把全部段放进 `ESRAM 0xFE020000, 64K`，并 `ASSERT(.text == ORIGIN+64)`：

| 偏移 | 内容 |
|---|---|
| `+0x00` | 32 B A3 头：magic `'A3C1'`、version 1、hdr_size 32、load `0xFE020000`、image_size、entry_off 64、payload_crc、hdr_crc |
| `+0x20` | 32 B 全 0 guard：入口点下方一次 `push` 只会压到这里，不会碰到 `+0x1c` 的 `hdr_crc` |
| `+0x40` | `_start`（`entry = 0xFE020040`，Thumb 形式 `0xFE020041`） |
| 之后 | `.text` / `.rodata` / `.data` / `.bss`(NOLOAD) / `.stack`(4 KB, NOLOAD) |

`payload_crc` 覆盖 `[0x20, image_size)`，`hdr_crc` 覆盖 `[0, 0x1c)`。运行时
`a3_verify()` 按同一多项式重算，返回 `1` magic / `2` 头字段 / `3` 头 CRC /
`4` 载荷 CRC / `5` 尺寸。非 SELFTEST 构建用 `led_raw(0x4000|(1+err))` 报
**3 长 + n 短**，与 ROM 的 1 长 n 短 区分开；SELFTEST 构建成功点 `led_code(0x30)`
= **1 长 48 短**。

### 9.3 记录分块

`tools/a3push.py` 把整个 `.a3` 文件按 **4086 B** 切块（`4086 + 10 B 头 + 4 B CRC
= 4100 B`，正好等于 RP2040 固件的 `MAX_RECORD`）：

```
[SET_UNLOCK(0x8CB102DC)]
  MEM_WRITE 0xFE020000 + off  ← 每块 4086 B，最后一块可短
  ...
[SET_ENTRY(entry)]            ← entry 取自镜像 +0x14 的 entry_off，再 |1
[SET_UNLOCK(0x8CB102DC)]
```

- 组首末都是 `SET_UNLOCK`，因为 ROM 只在读到与组首 type 相同的记录时关组；
  两条相邻 `MEM_WRITE` 完全合法。
- 每条记录都由固件单独 `CMD_BLOB` 播出、自带 60 沿前导，记录间留
  `RECORD_GAP = 14.4 ms`。
- 组内不允许出现 >293.6 µs 的静默，否则 ROM 直接 `0x3001` 正常开机。

当前两条镜像都落在 2 块 / 5 条记录：

| 镜像 | 文件 | 记录数 | 线上 | 最大记录 |
|---|---|---|---|---|
| `selftest.a3` | 5149 B | 5 | 5219 B | 4100 B |
| `payload.a3` | 5333 B | 5 | 5403 B | 4100 B |

整轮约 1.2–1.35 s，小于 timer A 的 1.45 s。镜像一旦超过 4086 B 就多一块
`MEM_WRITE`，但仍在同一组内，不需要拆组。

### 9.4 上机推送

```
# 只打印记录计划（不发送）
.venv\Scripts\python.exe a7c_payload\tools\a3push.py a7c_payload\out\selftest.a3

# 插电池触发，整组只发一次
.venv\Scripts\python.exe a7c_payload\tools\a3push.py a7c_payload\out\selftest.a3 --send --cold

# 整组重播，插电池时刻随意（结果只看灯码）
.venv\Scripts\python.exe a7c_payload\tools\a3push.py a7c_payload\out\selftest.a3 --send --cold --stream 15
```

`--cold` 在载波上电后轮询 GP28，检测到 D- 被拉高（相机上电）再等 0.5 s 发整组；
`--stream` 每轮重发完整组，靠"轮长 < 1.45 s"保证 ROM 进入监听后必有一组落在窗内。

> **2026-10-22 订正（重要）**：`--stream` **不是**通用“可靠路径”，只适用于 ≤1.5 s 就结束的验证
> （`selftest.a3` 那种只验容器、不跑硬件的镜像）。
>
> 一旦载荷要活过约 2 秒，`--stream` 会在载荷接管 CPU 之后继续往相机送记录，几秒内必然把载荷
> 复位，随后 ROM 重新监听又会吃到半截记录，吐出 `0x2004`（1 长 4 快闪）或 `0x1001`（1 长 1 快闪）
> 并永远循环 —— 看上去和“载荷自己死掉”一模一样，极易误判。
>
> 实测（同构建 A/B）：`--stream` 下 4 快闪之后几秒必死；同一份 `trace.a3` 改用 `--cold` 单发，
> 1 Hz 秒表一直跑到人看累为止。
>
> **结论：任何带 USB / 长延时的载荷一律 `--cold` 单发。** `--cold` 的操作顺序与 `--stream` 不同：
> 先 Enter 武装载波（此时电池不在机内），看到 `ARMED: baseline low` 再插电池。

## 10. 复现命令

```powershell
# 关载波 / 清理
.\.venv\Scripts\python.exe tmp\a7c_push.py --port COM3 --stop

# 自证明（装电池前执行，随后装电池观察灯码）
.\.venv\Scripts\python.exe tmp\a7c_push.py --port COM3 --q 20833 --slow 12 --fast 129 --hold 90 `
  --record "0x0:0x8cb102dc,0x1:0xfe020000:02480349084700BF00BF00BF072000000B0DFFFF,0xffff:0xfe020001,0x0:0x8cb102dc"
```

记录序列固定为：`type0(V) → MEM_WRITE → SET_ENTRY → type0(V)`
（首末 type 相同才能正常收尾）。

注意：必须用项目 venv 的 `python.exe`（需 `pyserial 3.5`）。
上机结束务必确认无残留 python 进程并 `--stop`，否则 COM3 被占。

## 11. 能力与限制

已获得：

- 向 SRAM 写任意数据（单条 ≤ 4086 B，可分块）
- 在 SRAM 任意地址以 Thumb 执行
- 调用 ROM 内任意函数（需满足其寄存器/上下文约定）

限制：

- 只有单向信道：无回传，只能靠灯码观测
- 载荷若 `b .` 或调用死循环函数，ROM 永不返回，无法观测寄存器/栈
- 尚无 UART 发送能力（下一步）
- RAM 载荷断电即失，相机侧无落盘残留

## 12. 下一步

1. **UART 回传通道**：逆 `0xFFFF0C40` 日志刷新路径 / `0xF2915000` 发送寄存器，
   做一个能把内存字节发回 PC 的载荷，用于 dump 栈指针、`[0xFE010014]` 等未知量。
2. SRAM 布局测绘：确认 `0xFE020000` 之外的页（`0xFE030000`、`0xFE00B000` 等）
   的映射范围与可执行性。
3. 载荷加载器：分块 MEM\_WRITE + 校验，支持 KB 级代码。

