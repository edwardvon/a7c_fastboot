# RP2040 桥接固件

注入链路的 RP2040 侧。

桥接板负责三件事：给相机产生 BootROM 能识别的串行启动波形、在正确的上电窗口发送记录、把相机侧 UART 转成 USB 串口。

同一份源码编出两个版本，产物文件名不同，不要混用：

| 版本          | 产物                                           | 触发方式                                     |
| ----------- | -------------------------------------------- | ---------------------------------------- |
| **host**    | `prebuilt/a7c_uart_boot_host.uf2`（可公开预编译）    | 由主机控制：`a3push.py --cold` 发令、波形参数运行时下发    |
| **onboard** | `prebuilt/a7c_uart_boot_onboard.uf2`（可公开预编译） | 无主机：上电后等相机上电把线拉高，一次性注入内嵌的 `payload_w.a3` |

自己构建时产物落在 `firmware/build/a7c_uart_boot_host.uf2` 与 `firmware/build_onboard/a7c_uart_boot_onboard.uf2`。

`PING` 能区分两者：host 返回 `uart_boot 1`，onboard 返回 `uart_boot 2 onboard`。

## 1. 硬件与接线

一块 RP2040 板（示例为 Waveshare RP2040-Zero）加一块 USB-C 测试板：测试板插在相机 USB-C 口上把引脚引出，按下表接到 RP2040。

| USB-C 测试板      | 接到                  | 说明                                                                           |
| -------------- | ------------------- | ---------------------------------------------------------------------------- |
| A7（D−）         | RP2040 GP28         | 冷启动时同一脚兼作上电采样                                                                |
| A1 或 A12（GND）  | RP2040 GND          | 共地，必接；两脚接一个即可                                                                |
| A4 或 A9（VBUS）  | RP2040 5V           | USB VBUS；两脚接一个即可。RP2040 的 5V 脚是板载 USB 的 5V 直通，不是独立电源输入——RP2040 本身要另插 USB 线供电 |
| A5、B5（CC1/CC2） | 各经一只 5.1 kΩ 电阻到 GND | CC1、CC2 各用一只电阻分别下拉，不能共用一只；下拉后相机才会把该口识别为已插入的受电设备并给出 VBUS                      |

- 其余引脚（D+ 等）不接；本方案只取 D− 做单向发送与电平采样，不做 USB 枚举。
- 板载 RGB 灯在 GP16（WS2812），仅 onboard 构建会点亮。
- USB 串口与主机通信，固定 115200。

## 2. 固件构成

| 文件                                       | 作用                                                                      |
| ---------------------------------------- | ----------------------------------------------------------------------- |
| `firmware/a7c_uart_boot.ino`             | 固件主体：3 字节命令帧、carrier 波形、BLOB 发送、`CMD_TIMING` 运行时调波形；`-DONBOARD` 编出自动注入版 |
| `firmware/a7c_uart_boot_host.uf2`        | **预编译 host 定版**（开漏 `-DOPEN_DRAIN`）：可直接拖进 `RPI-RP2` 烧写，不必装工具链            |
| `firmware/a7c_serialboot.pio` / `.pio.h` | PIO 程序与生成的 C 头文件（拼帧时序）                                                  |
| `firmware/ws2812.pio` / `.pio.h`         | 板载 WS2812 的 PIO 波形，仅 onboard 构建使用                                       |
| `firmware/onboard_blob.h`                | `tools/gen_onboard_blob.py` 生成的记录流，只有 onboard 构建会包含                     |
| `firmware/build.ps1`                     | Windows 构建/烧写脚本（无需 `make`）：暂存 sketch 后调 `arduino-cli`                   |
| `firmware/Makefile`                      | 同一套流程的 `make` 版本（默认 FQBN `rp2040:rp2040:waveshare_rp2040_zero`）         |

## 3. 构建与烧录

### 3.1 现成固件

`prebuilt/` 下是两份可公开发布的定版（开漏，与 `build.ps1` 默认构建一致）：

| 文件                                   | 大小       | SHA256                                                             |
| ------------------------------------ | -------- | ------------------------------------------------------------------ |
| `prebuilt/a7c_uart_boot_host.uf2`    | 158208 B | `9c53e736bae6f48db0ee6d48f8731f509f10cc9ad5812d67a5cc11d873be863e` |
| `prebuilt/a7c_uart_boot_onboard.uf2` | 200192 B | `316da406b1317d131f30856bee265ba8ee33f49c60a20f47150623da3f05cc61` |

按住 BOOTSEL 上电、把对应 uf2 拖进 `RPI-RP2` 盘即可，3.2 / 3.3 的构建步骤可以跳过。`firmware/a7c_uart_boot_host.uf2` 是 host 固件的同内容副本（SHA256 一致）。

> onboard 固件内嵌的是生成时刻的 `out/payload_w.a3`；换了载荷要重新构建，`prebuilt/` 里那份仍是旧载荷。

### 3.2 从源码构建 host 版

```powershell
cd rp2040\firmware
arduino-cli core install rp2040:rp2040 --additional-urls https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json   # 仅首次
.\build.ps1                        # 编译，产物 build\a7c_uart_boot_host.uf2
.\build.ps1 -Port COM4             # 编译并烧写
```

- 只需要 `arduino-cli`（1.x）+ PowerShell；脚本固定开漏（与预编译定版一致）。有 `make` 的机器也可以用 `make build DEFINES=-DOPEN_DRAIN` / `make flash PORT=COM4`，不加 `DEFINES` 会编成推挽波形，注入用不了。
- `arduino-cli` 1.x 要求 sketch 目录名与主 `.ino` 同名，所以脚本会先把 `a7c_uart_boot.ino`、`a7c_serialboot.pio.h`（onboard 另加 `onboard_blob.h`）暂存到 `build_sketch\a7c_uart_boot\` 再编译；源码仍只在 `firmware\` 里维护，暂存目录可随时删。
- 默认板型 `waveshare_rp2040_zero`，换板子改 `Makefile` 的 `FQBN`（`build.ps1` 里同名变量）。
- 波形参数由主机每次运行时用 `CMD_TIMING` 下发，固件里的编译期默认值不参与实际注入。

### 3.3 构建 onboard 版

```powershell
cd rp2040\firmware
.\build.ps1 -Onboard             # 按需重新生成 onboard_blob.h，产物 build_onboard\a7c_uart_boot_onboard.uf2
.\build.ps1 -Onboard -Port COM4  # 编译并烧写
```

- 脚本固定带 `-DOPEN_DRAIN -DONBOARD`；缺开漏时 carrier 永远拉不低，自动注入不可能成功（源码里用 `#error` 拦住了）。
- 触发时序、灯语和换载荷见 [5. onboard 自动注入](#5-onboard-自动注入)。

## 4. 固件自检

烧写后用 `tools/host_control.py` 直接验证桥接板，不涉及相机镜像（命令在仓库根执行）：

```powershell
python tools\host_control.py [-p COM4] <命令>
```

| 命令                             | 作用                                          |
| ------------------------------ | ------------------------------------------- |
| `ping`                         | 握手，确认串口与固件都在跑（同时显示版本）                       |
| `reset`                        | 复位桥接板                                       |
| `carrier on\|off [--hold [秒]]` | 打开/关闭 carrier；`--hold` 持续刷新（不填值 = 到 Ctrl+C） |
| `blob <hex\|@file>`            | 直接发一段原始记录                                   |
| `baud <rate>`                  | 切换相机侧 UART 波特率，`0` = 关                      |
| `uart <hex\|@file>`            | 透传数据（需 `UART_TX` 固件构建）                      |
| `monitor [--duration]`         | 录制相机侧 UART 输出                               |

> `host_control.py push --cold` 是旧版盲发流程，在 A7C 上不可靠（表现为失败灯码）。注入请统一用 `a3push.py --cold`，见 [3. 载荷注入](../tools/README.md#3-载荷注入)。
>
> 烧的是 onboard 版时 `ping` 会因版本串不同而报错，这是预期的：onboard 版本来就不给主机流程用。

## 5. onboard 自动注入

onboard 版把 `a3push.py --cold` 的等待与发送搬进固件：上电后自己武装 carrier，等相机上电把数据线拉高，然后一次性把 `out/payload_w.a3` 的 8 条记录（19756 B）发完，全程不需要 PC。

### 5.1 触发时序

与 `--cold` 完全一致：

| 阶段  | 行为                                                            |
| --- | ------------------------------------------------------------- |
| 上电后 | 开漏 carrier 常开，数据线必须先连续读低 300 ms 才武装（防误注入已开机的相机）               |
| 触发  | 每轮循环采样 GP28，读到高 = 相机上电                                        |
| 等待  | 保持 carrier 硬等 500 ms（主机 `TRANSMIT_START`）                     |
| 发送  | 8 条记录，19756 B，约 4.6 s；每条结束等 PIO 完成再隔 14.4 ms（主机 `RECORD_GAP`） |
| 收尾  | 100 ms 后停 carrier、引脚交还 INPUT；一次性，要重试请复位桥接板                    |

### 5.2 灯语（板载 WS2812，GP16）

| 灯色         | 含义                      |
| ---------- | ----------------------- |
| 蓝色慢闪（1 Hz） | 未武装：数据线还没连续读低 300 ms    |
| 绿色慢闪（1 Hz） | 已武装，等相机上电把线拉高           |
| 绿色快闪（4 Hz） | 注入中：0.5 s 等待 + 发送 8 条记录 |
| 绿色常亮       | 注入完成，carrier 已释放（保持到复位） |
| 紫色常亮       | 主机命令接管，自动模式已退出          |
| 红色常亮       | 内部错误（记录超长）              |

- 标准 WS2812 800 kHz 时序，跑在 pio1 上，不占用 carrier 的 pio0；换板子时改 `LED_PIN`（默认 16）。
- 亮度压到 24/255，避免贴近桌面时刺眼。

### 5.3 主机接管与台架触发

- 波形参数写死为硬件已验证值（`q=20833 ns`、`slow=12`、`fast=129`），不依赖 `CMD_TIMING`。
- `SENSE` / `PULL` 仍可用；`PULL 1` 可把线人为拉高，当作不接相机时的台架触发。
- 一旦收到 `CARRIER`/`BLOB`/`BAUD`/`TIMING`/`PROBE`/`SNIFF`，固件退出自动模式（紫灯），把线交给主机。

### 5.4 换载荷

把新的 A3 容器替换掉 `out/payload_w.a3` 后：

```powershell
.\build.ps1 -Onboard          # onboard_blob.h 比 .a3 旧时会自动重新生成
```

也可以单独跑生成器：`python tools\gen_onboard_blob.py`（`--check` 只校验不写）。生成器负责重算 8 条记录的 CRC 与入口地址，固件侧不做任何解析。
