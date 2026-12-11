# RP2040 桥接固件

注入链路的 RP2040 侧。

桥接板负责三件事：给相机产生 BootROM 能识别的串行启动波形、在正确的上电窗口发送记录、把相机侧 UART 转成 USB 串口。固件只需烧写一次。

## 1.1 硬件与接线

| 信号         | 引脚   | 说明                      |
| ---------- | ---- | ----------------------- |
| `MULTI_TX` | GP28 | 发往相机的数据；冷启动时同一引脚也用作上电采样 |
| USB 串口     | —    | 与主机通信，固定 115200         |

- 桥接板与相机必须共地。

### 相机侧的引脚定义、详细接线方式不在本文档范围内说明。

## 1.2 固件构成

| 文件                                       | 作用                                                                   |
| ---------------------------------------- | -------------------------------------------------------------------- |
| `firmware/a7c_uart_boot.ino`             | Arduino 固件：3 字节命令帧、carrier 波形、BLOB 发送、`CMD_TIMING` 运行时调波形            |
| `firmware/a7c_uart_boot.ino.uf2`         | **预编译定版固件**（开漏 `-DOPEN_DRAIN`）：可直接拖进 `RPI-RP2` 烧写，不必装工具链       |
| `firmware/a7c_serialboot.pio` / `.pio.h` | PIO 程序与生成的 C 头文件（拼帧时序）                                               |
| `firmware/ws2812.pio` / `.pio.h`         | 板载 RGB 灯（RP2040-Zero 的 WS2812 在 GP16）的 PIO 波形，仅 onboard 构建使用       |
| `firmware/onboard_blob.h`                | `tools/gen_onboard_blob.py` 生成的记录流，只有 `-DONBOARD` 构建会包含                |
| `firmware/build.ps1`                     | Windows 构建/烧写脚本（无需 `make`）：暂存 sketch 后调 `arduino-cli`                  |
| `firmware/Makefile`                      | 同一套流程的 `make` 版本（默认 FQBN `rp2040:rp2040:waveshare_rp2040_zero`）      |

## 1.3 构建与烧录

目录里已带编好的 `a7c_uart_boot.ino.uf2`（开漏定版，158208 B，SHA256 `9c53e736bae6f48db0ee6d48f8731f509f10cc9ad5812d67a5cc11d873be863e`）。只用现成固件时，按住 BOOTSEL 上电、把 uf2 拖进 `RPI-RP2` 盘即可，下面的构建步骤可以跳过。

```powershell
cd rp2040\firmware
arduino-cli core install rp2040:rp2040 --additional-urls https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json   # 仅首次
.\build.ps1                        # 普通固件（推挽 carrier）
.\build.ps1 -Port COM4             # 编译并烧写
.\build.ps1 -Onboard -Port COM4    # onboard 版：无主机自动注入，见 1.5
```

- 只需要 `arduino-cli`（1.x）+ PowerShell；有 `make` 的机器也可以用 `make build` / `make flash PORT=COM4`，目标完全等价。
- `arduino-cli` 1.x 要求 sketch 目录名与主 `.ino` 同名，所以 `build.ps1` 会先把 `a7c_uart_boot.ino`、`a7c_serialboot.pio.h`（以及 onboard 的 `onboard_blob.h`）暂存到 `build_sketch\a7c_uart_boot\` 再编译；源码仍只在 `firmware\` 里维护，暂存目录可随时删。
- 默认板型 `waveshare_rp2040_zero`，换板子改 `Makefile` 里的 `FQBN`（`build.ps1` 里同名变量）。
- 波形参数由主机每次运行时用 `CMD_TIMING` 下发，固件里的编译期默认值不参与实际注入。

## 1.4 固件自检

烧写后用 `tools/host_control.py` 直接验证桥接板，不涉及相机镜像（命令在仓库根执行）：

```powershell
python tools\host_control.py [-p COM4] <命令>
```

| 命令                             | 作用                                          |
| ------------------------------ | ------------------------------------------- |
| `ping`                         | 握手，确认串口与固件都在跑                               |
| `reset`                        | 复位桥接板                                       |
| `carrier on\|off [--hold [秒]]` | 打开/关闭 carrier；`--hold` 持续刷新（不填值 = 到 Ctrl+C） |
| `blob <hex\|@file>`            | 直接发一段原始记录                                   |
| `baud <rate>`                  | 切换相机侧 UART 波特率，`0` = 关                      |
| `uart <hex\|@file>`            | 透传数据（需 `UART_TX` 固件构建）                      |
| `monitor [--duration]`         | 录制相机侧 UART 输出                               |

> `host_control.py push --cold` 是旧版盲发流程，在 A7C 上不可靠（表现为失败灯码）。注入请统一用 `a3push.py --cold`，见 [3. 载荷注入](../tools/README.md#3-载荷注入)。

## 1.5 onboard 构建（无主机自动注入）

`-DONBOARD` 构建把 `a3push.py --cold` 的等待与发送都搬进固件：上电后自己武装 carrier，等相机上电把数据线拉高，然后一次性把 `out/payload_w.a3` 的 8 条记录发完，不需要 PC。

```powershell
cd rp2040\firmware
.\build.ps1 -Onboard             # 按需重新生成 onboard_blob.h 后编译到 build_onboard\
.\build.ps1 -Onboard -Port COM4  # 编译并烧写
```

触发时序（与 `--cold` 完全一致）：

| 阶段 | 行为 |
|---|---|
| 上电后 | 开漏 carrier 常开，数据线必须先连续读低 300 ms 才武装（防误注入已开机的相机） |
| 触发 | 每轮循环采样 GP28，读到高 = 相机上电 |
| 等待 | 保持 carrier 硬等 500 ms（主机 `TRANSMIT_START`） |
| 发送 | 8 条记录，19756 B，约 4.6 s；每条结束等 PIO 完成再隔 14.4 ms（主机 `RECORD_GAP`） |
| 收尾 | 100 ms 后停 carrier、引脚交还 INPUT；一次性，要重试请复位桥接板 |

板载 WS2812（GP16）的状态提示：

| 灯色 | 含义 |
|---|---|
| 蓝色慢闪（1 Hz） | 未武装：数据线还没连续读低 300 ms |
| 绿色慢闪（1 Hz） | 已武装，等相机上电把线拉高 |
| 绿色快闪（4 Hz） | 注入中：0.5 s 等待 + 发送 8 条记录 |
| 绿色常亮 | 注入完成，carrier 已释放（保持到复位） |
| 紫色常亮 | 主机命令接管，自动模式已退出 |
| 红色常亮 | 内部错误（记录超长） |

- 灯是标准的 WS2812 800 kHz 时序，用 `ws2812.pio` 在 pio1 上跑，不占用 carrier 的 pio0；换板子时改 `LED_PIN`（默认 16）。
- 亮度按 24/255 压过，避免贴近桌面时刺眼。

- 波形参数写死为硬件已验证值（`q=20833 ns`、`slow=12`、`fast=129`），不依赖 `CMD_TIMING`。
- `PING` 返回 `uart_boot 2 onboard`；`SENSE` / `PULL` 仍可用，`PULL 1` 可把线拉高当作台架触发（不接相机）。
- 一旦收到 `CARRIER`/`BLOB`/`BAUD`/`TIMING`/`PROBE`/`SNIFF`，固件退出自动模式，交给主机接管。
- 换载荷后重跑 `.\build.ps1 -Onboard` 即可（检测到 `out/payload_w.a3` 比 `onboard_blob.h` 新会自动重新生成），也可手动 `python tools\gen_onboard_blob.py`（`--check` 只校验不写）。

