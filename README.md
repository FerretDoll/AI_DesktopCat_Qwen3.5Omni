# 知学侠的发现小屋

## 启动学院展示

双击 `start_usb_test.command`。要直接与小猫视频聊天，在互动课堂选择「视频对话」，或直接打开[课堂视频模式](http://127.0.0.1:8081/?activity=video)，点击「开始视频通话」预览摄像头，再点「打开麦克风」开始对话。再次点击即可静音。要体验儿歌、唐诗和成语接龙，打开[互动课堂与 3D 小猫](http://127.0.0.1:8081/)。未组装机器人时选择「使用笔记本」。三个页面右上角都有「切换页面」菜单。

- **自由对话**。这是进入课堂时默认的活动。点击「麦克风对话」开启连续收音。试着说「动动耳朵」「唱儿歌」「背唐诗」或「成语接龙」。小猫说话时可以插话。下方按轮显示双方字幕，再点麦克风即可关闭。也可以点击活动或打字。
- **视频对话**。3D 小猫与摄像头预览同屏，小猫会随倾听、思考和回复切换表情与动作。双方字幕在下方。「小猫的声音」提供龙杰力豆男童声、龙铃女童声和原有音色。每次切换都会播放同一句问候，也可以点「试听」重听。
- **连接机器人**。本机活动可以使用 USB 板载采集和播放。固件按次收音，网页上的小猫按固件动作配方预演。需要查看实机确认角度时打开机器人调试台。

| 页面 | 用途 |
| --- | --- |
| [课堂](http://127.0.0.1:8081/) | 3D 模型、双工麦克风、字幕和本地小游戏在同一页。结束体验会清空本场记录。 |
| [大模型设置](http://127.0.0.1:8081/settings) | 管理通用和服务专用 API Key、业务空间、模型、接口地址和音色。教师面板和数字孪生调试台均有入口。 |
| [数字孪生调试台](http://127.0.0.1:8081/hardware) | 从「连接设备」选择笔记本模拟或机器人。可以预演固件动作和八组表情，调试摄像头、麦克风及扬声器，查看调试记录。 |

调试台的机身、头壳、双耳、前爪、尾巴和颈架来自项目的 [3D 打印原件](3Dprint.3mf)。网页加载[离线装配模型](web/twin/printed.glb)。已对照爆炸图装入 10 个打印件，另一个内支架 `c.obj` 的位置待实物核对。四个关节在本地即可预演，方向与中位可在装机后校准。模型可用 `python3 scripts/export_twin.py` 重新生成。课堂与三维屏幕使用[项目自带的小猫表情](upload_facial_expression/表情)。

自由对话的 35 段问候、儿歌、唐诗、成语和课堂提示已用千问「龙杰力豆」男童声配好。网页和 USB 扬声器都能离线播放。[试听与重制方法](docs/小猫的本地语音.md)

在新电脑上建议使用 Python 3.12。首次准备中文语音时，在项目根目录运行以下命令。约 44 MB 的模型仅需下载一次，准备完成后可以断网开课。缺少模型或麦克风时可由教师代录。

```sh
python3 -m venv .venv-classroom
.venv-classroom/bin/python -m pip install -r requirements-classroom.txt
.venv-classroom/bin/python scripts/prepare_speech.py
.venv-classroom/bin/python usb_test_server.py
```

Windows 可用 `py -3.12 -m venv .venv-classroom`，再把上面命令中的解释器换成 `.venv-classroom\Scripts\python.exe`。语音模型也可以通过环境变量 `VOSK_MODEL_PATH` 指向已安装的中文 Vosk 模型目录。

人脸识别的深度模型是可选的。把 [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) 的 `face_detection_yunet_2023mar.onnx` 和 [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) 的 `face_recognition_sface_2021dec.onnx` 下载到项目根目录的 `.models/`。两者均可加载时会启用端侧深度识别，仅有 YuNet 时使用 YuNet 检测和 LBPH 匹配，两者都没有则使用 Haar + LBPH。模型不纳入 Git。

在具身桌宠的「设置 → 身份」可按正视、微左、微右三个角度录入，也可单帧补采。采集过程只保留本机特征模板，不保存原始照片。

## USB 安装与硬件测试

本教程适合第一次使用 Arduino 的用户。按顺序完成后，你可以在电脑网页中测试摄像头、麦克风、扬声器、屏幕、四路舵机和手部跟随。

**当前主流程只使用 USB 数据线，不需要给 ESP32 配 Wi-Fi，也不需要 API Key。** 电脑首次安装软件和依赖时需要联网。烧录、启动服务、连接网页是三个不同步骤，缺一不可。

> 本文按当前本地代码编写。USB／Wi-Fi 固件已在 ESP32 Arduino core 3.3.8 下编译通过；电脑端已通过自动测试。尚未完成连接实物后的整机验收，接线和实际效果仍需逐项确认。

## 目录

1. [先了解要做什么](#1-先了解要做什么)
2. [准备硬件并接线](#2-准备硬件并接线)
3. [下载完整项目](#3-下载完整项目)
4. [安装 Arduino IDE](#4-安装-arduino-ide)
5. [安装 ESP32 开发板支持和库](#5-安装-esp32-开发板支持和库)
6. [配置开发板并烧录](#6-配置开发板并烧录)
7. [安装 Python 并启动测试台](#7-安装-python-并启动测试台)
8. [连接设备并逐项测试](#8-连接设备并逐项测试)
9. [写入表情素材](#9-写入表情素材)
10. [下次如何启动](#10-下次如何启动)
11. [常见问题](#11-常见问题)
12. [可选：原 Wi-Fi 和 AI 功能](#12-可选原-wi-fi-和-ai-功能)

## 1. 先了解要做什么

整个流程是：

```text
安装 Arduino IDE → 安装开发板和库 → 通过 USB 烧录固件
→ 安装 Python → 启动电脑端测试服务 → 打开网页 → 选择串口 → 测试
```

| 名称 | 用来做什么 |
|---|---|
| Arduino IDE | 把程序编译后写入 ESP32，即“烧录” |
| 固件 | 写进 ESP32、负责读取传感器和控制硬件的程序 |
| Python 服务 | 在电脑上运行，连接 USB 设备并提供测试网页 |
| 串口 | 电脑与开发板通信的接口，如 Windows 的 `COM5`、macOS 的 `/dev/cu.usbmodem…` |
| 项目根目录 | 放着本 README、`requirements.txt` 和 `usb_test_server.py` 的文件夹 |
| LittleFS | ESP32 内部存放表情图片的区域；不是电脑上的文件夹 |

当前代码的舵机是 **4 路 GPIO 直接输出 PWM**，分别控制左耳、右耳、转头和点头。本教程不需要 PCA9685、STS3032 或四腿总线舵机。

USB 课堂通过 `MIC` 采集语音、通过 `PLAY` 播放小猫的回复。硬件测试在独立页面运行。翻译、云端历史分析等原 Wi-Fi 应用仍按第 12 节启动。

## 2. 准备硬件并接线

### 2.1 硬件清单

| 硬件 | 要求 |
|---|---|
| 主板 | Seeed Studio XIAO ESP32S3 **Sense**，带摄像头和麦克风扩展板；本文按 8 MB Flash 版本配置 |
| USB 线 | 支持数据传输的 USB-C 线；只能充电的线无法烧录 |
| 屏幕 | SPI 接口 ST7789；当前程序显示区域为 **240 × 284**，行偏移为 36，购买前核对实际屏幕规格 |
| 音频模块 | MAX98357A I2S 功放及匹配的小喇叭 |
| 舵机 | 4 个普通位置式 PWM 舵机，按机械结构选型；不要用连续旋转舵机替代 |
| 供电与连接 | 合适的外部舵机电源、杜邦线和可靠的公共地连接 |

如果目前只有 Sense 主板，可以先测试摄像头和麦克风；未接的屏幕、功放或舵机不要标记为通过。部分模块没有硬件反馈，“初始化正常”并不等于外设已接好。

先断电接线。舵机不要从主板的 3.3 V 引脚取电；按舵机规格提供外部电源，并把外部电源 GND 与主板 GND 相连。第一次测试可先不装舵盘或卸下机械负载，确认方向后再装配。

### 2.2 当前固件接线表

**下表以 `integrated.ino` 中的 GPIO 数字为准。D 编号和 GPIO 编号不是同一个数字，例如 D0 是 GPIO1。** 不要按旧版本接线图接 PCA9685 或四腿舵机。

#### ST7789 屏幕

| 屏幕引脚 | XIAO 接口 | 对应代码 |
|---|---|---|
| CS | D1 / GPIO2 | `TFT_CS = 2` |
| DC | D2 / GPIO3 | `TFT_DC = 3` |
| SCK / CLK | D8 / GPIO7 | `TFT_SCLK = 7` |
| MOSI / SDA / DIN | D10 / GPIO9 | `TFT_MOSI = 9` |
| RST / RES | 按屏幕说明接硬件复位；若与主板同步复位，可接主板 RST/EN | 当前 `TFT_RST = -1`，程序不驱动独立复位脚 |
| VCC、GND | 按模块规格供电，共地 | SPI 信号电平为 3.3 V |
| BL / BLK（如有） | 按屏幕模块说明连接背光 | 当前没有独立背光 GPIO |

屏幕上的 `SDA` 在这里指 SPI 数据输入，不是 I²C 的 SDA。不要把所有不同型号的 ST7789 屏幕当作可直接互换；尺寸或偏移不一致会出现裁切、黑边或错位。

#### MAX98357A 功放与喇叭

| 功放引脚 | XIAO 接口 |
|---|---|
| BCLK | D5 / GPIO6 |
| LRC / LRCLK / WS | D4 / GPIO5 |
| DIN | D0 / GPIO1 |
| VIN、GND | 按模块额定供电连接，共地 |
| 喇叭输出 + / − | 接喇叭两端，不接到主板 GPIO |

若模块有 `SD/EN`、`GAIN`，按该模块说明设置为启用状态。当前功放引脚与板载麦克风引脚不同，不使用旧说明中的 42/41 共用方案。

#### 四路舵机

| 网页名称 | 通道 | 信号线接 XIAO | 网页测试范围 |
|---|---|---|---|
| 左耳 | CH0 | D9 / GPIO8 | 50–130° |
| 右耳 | CH1 | D6 / GPIO43 | 50–130° |
| 转头 | CH2 | D7 / GPIO44 | 50–130° |
| 点头 | CH3 | D3 / GPIO4 | 70–96° |

每个舵机还有电源线和地线，不能只接信号线。网页显示的是程序下发的目标角度，不是传感器测得的位置。固件含方向映射，首次用小步移动确认方向。

摄像头和麦克风使用 Sense 扩展板，不需要另外占用上表中的引脚。板载麦克风为 GPIO42 时钟、GPIO41 数据。

## 3. 下载完整项目

已有本地项目文件夹的用户直接使用当前文件夹，不要重新下载覆盖本地修改。

新电脑可打开 [项目 GitHub 仓库](https://github.com/FerretDoll/AI_DesktopCat_Qwen3.5Omni)，点击绿色 **Code → Download ZIP**，解压到容易找到的位置，例如桌面。也可以使用 Git：

```sh
git clone https://github.com/FerretDoll/AI_DesktopCat_Qwen3.5Omni.git
```

解压后确认有这些文件：

```text
项目根目录/
├── README.md
├── requirements.txt                  # USB 测试台基础依赖
├── requirements-usb-vision.txt       # 手部识别的可选依赖
├── usb_test_server.py                # 本教程启动的服务
├── desktopcat/usb.py                 # 电脑端串口协议与设备驱动
├── start_usb_test.command            # macOS 双击启动入口
├── web/                             # 测试网页，不能删
└── upload_facial_expression/
    ├── integrated/
    │   ├── integrated.ino           # 本教程烧录的主固件
    │   ├── usb_test.h               # USB 协议，必须和主固件放在一起
    │   ├── partitions.csv           # Flash 分区表
    │   └── server/                  # 原 Wi-Fi / AI 后端
    ├── flash_files/                 # 普通表情写入工具
    └── mouth_flash_files/           # 嘴部素材工具
```

**如果下载包没有 `usb_test_server.py` 或 `usb_test.h`，说明拿到的版本尚未包含 USB 测试功能。先取得含这些文件的版本，再继续。** 不要拿旧版 `server/app.py` 代替本教程的测试服务。

## 4. 安装 Arduino IDE

1. 打开 [Arduino 官方下载页](https://www.arduino.cc/en/software/)，下载 **Arduino IDE 2**。
2. 按电脑系统选择安装包，不要选择 Arduino Cloud 或只下载命令行工具。
3. Windows：运行下载的安装程序，按向导完成安装。
4. macOS：选择适合 Intel 或 Apple Silicon（M 系列）电脑的安装包，打开后把 Arduino IDE 拖入“应用程序”，再从“应用程序”启动。
5. 首次打开等待 IDE 初始化完成。若询问是否安装所需组件或设备驱动，按官方安装流程完成。

菜单名称可能因语言不同而略有差异。下文同时写中文和英文名称。安装界面可参考 [Arduino 官方安装说明](https://docs.arduino.cc/software/ide-v2/tutorials/getting-started/ide-v2-downloading-and-installing/)。

## 5. 安装 ESP32 开发板支持和库

### 5.1 安装开发板支持

1. Windows/Linux：打开 **文件 → 首选项（File → Preferences）**；macOS：打开 **Arduino IDE → Settings / Preferences**。
2. 找到 **附加开发板管理器网址（Additional boards manager URLs）**，添加下面一行；已有其他网址时另起一行，不要覆盖原内容：

   ```text
   https://espressif.github.io/arduino-esp32/package_esp32_index.json
   ```

3. 保存设置。
4. 打开左侧 **开发板管理器（Boards Manager）**，或 **工具 → 开发板 → 开发板管理器**。
5. 搜索 `esp32`，找到作者为 **Espressif Systems** 的开发板包。
6. 本项目已编译验证的版本是 **3.3.8**，新手建议先选这个版本安装。不要使用 2.x；当前固件使用 3.x 的 I2S 和 PWM 接口。
7. 等待安装完成。下载失败时先解决网络问题，不要在“未安装完成”的状态继续烧录。

开发板官方入门说明：[Seeed XIAO ESP32S3](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/)。

### 5.2 安装项目需要的库

打开左侧 **库管理器（Library Manager）**，或 **工具 → 管理库（Manage Libraries）**，逐个搜索并安装：

| 库管理器中搜索的名称 | 作者 / 识别信息 | 本机编译使用的版本 |
|---|---|---|
| Adafruit GFX Library | Adafruit | 1.12.6 |
| Adafruit ST7735 and ST7789 Library | Adafruit | 1.11.0 |
| Adafruit BusIO | Adafruit；通常作为依赖安装 | 1.17.4 |
| ArduinoWebsockets | Gil Maimon，注意不是另一个名为 WebSockets 的库 | 0.5.4 |
| JPEGDEC | Larry Bank / bitbank2 | 1.8.4 |

出现依赖安装提示时，选择 **安装全部（Install all）**。如果新版编译报错，可在库管理器选择上表中的已验证版本重试。

`WiFi.h`、`ESP_I2S.h`、`esp_camera.h`、`LittleFS.h`、`SPI.h`、`HTTPClient.h` 已随 ESP32 开发板包提供，不要额外寻找同名第三方库。

当前固件不需要安装 `ESP32Servo`、`Adafruit PWM Servo Driver Library` 或 `SCServo`。虽然当前只使用 USB，原网络模式的代码仍参与编译，因此 `ArduinoWebsockets` 依然需要安装。

## 6. 配置开发板并烧录

### 6.1 打开正确的程序

在 Arduino IDE 点击 **文件 → 打开（File → Open）**，选择：

```text
upload_facial_expression/integrated/integrated.ino
```

不要只把这个 `.ino` 文件复制到另一个空文件夹。必须保留同目录的 `usb_test.h` 和 `partitions.csv`。

代码开头应有：

```cpp
#define USB_TEST_MODE 1
```

保持为 `1`。本教程不需要修改 Wi-Fi、电脑 IP 或 API Key。

### 6.2 选择开发板和端口

1. 用 USB 数据线把主板连接到电脑。
2. 在顶部开发板选择器或 **工具 → 开发板** 中选择 **XIAO_ESP32S3 / XIAO ESP32S3**。不要选择普通 ESP32 Dev Module。
3. 在 **工具 → 端口（Port）** 中选择接入主板后新增的端口。
4. Windows 通常显示 `COM…`；macOS 通常显示 `/dev/cu.usbmodem…`；Linux 通常显示 `/dev/ttyACM…`。
5. 不确定哪个端口时，拔掉板子看哪个消失，再插回来确认。不要选择 Bluetooth 或 debug-console。

### 6.3 设置工具菜单

先选好开发板，再检查 **工具（Tools）** 菜单中的以下选项：

| 选项 | 本教程设置 |
|---|---|
| Board | XIAO_ESP32S3 |
| USB CDC On Boot | **Enabled** |
| USB Mode | **Hardware CDC and JTAG** |
| Upload Mode | **UART0 / Hardware CDC** |
| PSRAM | **OPI PSRAM** |
| Flash Size | **8MB / 64Mb** |
| Flash Mode | QIO 80MHz（默认） |
| CPU Frequency | 240MHz（默认） |
| Upload Speed | 第一次建议 115200；稳定后可提高到 921600 |
| Erase All Flash Before Sketch Upload | **Disabled** |
| Partition Scheme | 保留 8MB 默认项；实际使用同目录 `partitions.csv`，见下文 |
| 其余选项 | 保持默认 |

PSRAM 是摄像头、图像和表情缓冲区使用的内存；选 Disabled 可能导致屏幕传图或摄像头失败。USB CDC 是烧录后电脑继续通过 USB 通信所需的设置。

### 6.4 分区表不要改来改去

ESP32 core 3.3.8 的构建流程会优先使用 sketch 目录中的 `partitions.csv`。因此，不必因为菜单里没有“Custom”就去换另一种分区方案。

本项目主固件与两个素材写入工具附带的分区布局一致：

| 区域 | 起始位置 | 大小 |
|---|---|---|
| 程序 `app0` | `0x10000` | `0x280000`，2.5 MiB |
| 文件系统 `spiffs` | `0x290000` | `0x560000`，5.375 MiB |

`spiffs` 是分区表中的标签，程序实际用 LittleFS 访问。请保留这些 CSV 文件，并始终使用同一布局。更换布局可能使已有表情无法读取；**不要开启整片擦除**。编译摘要中的“最大程序空间”可能仍来自菜单设置，不能只凭这一行判断 CSV 是否生效。

### 6.5 编译和上传

1. 点击左上角 **✓ 验证（Verify）**。首次编译时间较长，等待底部输出完成。
2. 如果报错，先看本文第 11 节。不要在编译失败时继续点上传。
3. 编译通过后，点击 **→ 上传（Upload）**。
4. 等待进度完成，看到上传完成提示或 `Hard resetting…` 一类结尾信息。
5. 若未自动运行，按一下主板 **RESET**。

屏幕接好且兼容时，应显示：

```text
USB TEST READY
```

也可以临时打开 **工具 → 串口监视器（Serial Monitor）**，选择 **115200**，按 RESET，查看启动信息，正常应出现：

```text
[USB] test firmware ready; open http://127.0.0.1:8081
```

**确认后关闭串口监视器窗口/面板，释放串口。** IDE 可以保持打开，但串口监视器不能与网页测试台同时占用设备。

新板没有表情文件系统时，可能显示 `[FS] LittleFS init failed`。主固件不会自动清空存储；先测试其他硬件，第 9 节再初始化并写入表情。

### 6.6 上传失败、一直 Connecting 时

1. 确认没有其他程序占用串口。
2. 按住主板 **BOOT**，按一下 **RESET**，再松开 BOOT，让主板进入下载模式。
3. 等待端口重新出现，重新选择端口，再上传。
4. 上传后按 RESET 回到正常运行模式；端口编号有可能改变。
5. 仍失败时换数据线、换 USB 接口、暂时不用扩展坞，并把上传速度降到 115200。

## 7. 安装 Python 并启动测试台

**下面操作在电脑终端中进行，不是在 Arduino IDE 的代码窗口或串口监视器里。** 命令可以一行一行复制执行，不要复制代码框的围栏标记。

### 7.1 安装 Python

打开 [Python 官方下载页](https://www.python.org/downloads/)，安装 Python 3。USB 测试台本机已在 **Python 3.14** 下运行验证，可先安装这个系列提供的正式安装包。原 Wi-Fi / AI 服务另建议 Python 3.12，见第 12 节。不要使用 Python 2。

- Windows：安装时选择将 Python 加入 PATH（安装器提供此选项时）。安装完成后重新打开 PowerShell。
- macOS：使用官方 macOS 安装包，完成后打开“终端”。不要把系统自带的旧 Python 当作项目环境。
- Linux：安装 Python 3、pip 和 venv；Debian/Ubuntu 可用 `sudo apt install python3 python3-venv python3-pip`。

检查是否安装成功：

Windows PowerShell：

```powershell
py -3 --version
```

macOS / Linux：

```sh
python3 --version
```

看到 `Python 3.x.x` 再继续。如果 Windows 没有 `py` 命令，但 `python --version` 能正确显示 Python 3，可把下文创建环境的 `py -3` 换成 `python`。

### 7.2 进入项目根目录

Windows：在资源管理器打开项目文件夹，在地址栏输入 `powershell` 并回车。新终端应位于这个文件夹；输入 `dir`，确认能看到 `usb_test_server.py`。

macOS：打开“终端”，输入 `cd `（末尾带空格），把解压后的项目文件夹拖进终端，再按回车。输入 `ls`，确认能看到 `usb_test_server.py`。

Linux：打开终端，用 `cd /你的项目路径` 进入项目根目录。

### 7.3 Windows：安装依赖并运行

以下命令在项目根目录执行。直接使用虚拟环境里的 Python，无需修改 PowerShell 执行策略：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe usb_test_server.py
```

`.venv` 是项目专用 Python 环境，不需要手动打开其中的文件。安装失败时先解决网络或 Python 问题，不要跳过安装步骤。

### 7.4 macOS / Linux：安装依赖并运行

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python usb_test_server.py
```

macOS 也可以在安装好 Python 后，双击项目根目录的 `start_usb_test.command`。它会创建环境并安装基础依赖。如果双击失败，使用上面的终端命令即可。

### 7.5 打开正确的网址

终端出现类似下面的信息，表示电脑端服务已启动：

```text
Running on http://127.0.0.1:8081
```

保持终端窗口打开，在**同一台电脑**的浏览器中访问：

**[http://127.0.0.1:8081/hardware](http://127.0.0.1:8081/hardware)**

应看到标题“USB 硬件测试”、串口选择框和测试卡片。网址属于当前电脑，不是公开网站，不能拿另一台手机访问。

不要双击 `web/index.html` 代替启动服务；网页按钮需要 Python 服务才能通信。也不要同时运行原来的 `integrated/server/app.py`，两者都使用 8081 端口。

## 8. 连接设备并逐项测试

### 8.1 连接

1. 确认 ESP32 仍通过 USB 连接，且已烧录第 6 节的固件。
2. 确认 Arduino 串口监视器已关闭。
3. 在调试页的「连接设备」标签中选择「连接机器人」，点击「刷新」，选择设备串口并连接。
4. 等待出现“已连接 · 固件握手成功”。页面中的硬件控制会变为可用。
5. 查看 PSRAM、摄像头、麦克风、音频输出和文件系统状态。

“网页能打开”只代表电脑服务启动成功；“固件握手成功”才表示电脑与 ESP32 能通信。

### 8.2 建议测试顺序

| 顺序 | 页面操作 | 如何判断 |
|---|---|---|
| 1. 摄像头 | 点击“开始预览”，移动手掌，再点“保存当前画面” | 画面会更新，能看清物体，图片能保存 |
| 2. 麦克风 | 点击“开始测音量”，对板子说话 | 音量条与输入电平随声音变化 |
| 3. 录音 | 点击“录制 3 秒音频”，完成后用网页播放器回听 | 电脑扬声器能播放板载麦克风录到的声音 |
| 4. 扬声器 | 先点“播放短提示音”，再点“播放刚才的录音” | 声音来自接在 MAX98357A 上的小喇叭 |
| 5. 屏幕 | 点击红绿蓝白黑按钮，再点“显示文字” | 板上屏幕颜色正确，能看到中文；此时无需表情素材 |
| 6. 舵机 | 分别点各通道的 `−` / `+`，最后测试“四路回中位” | 对应舵机移动，没有卡死、持续抖动或带错通道 |
| 7. 表情 | 完成第 9 节后，选择表情并点“播放表情” | 屏幕播放对应素材 |
| 8. 手部跟随 | 按下一节安装依赖后测试 | 先看到手部关键点，再观察头部跟随 |

每个模块观察正常后点击“我已确认正常”，异常则点“标记异常”。最后点击“导出报告”，保存测试结果和日志。网页的“设备已确认”只是命令回执，不能代替你观察屏幕、声音和运动。

注意：

- 舵机滑块在松开后发送，`−` / `+` 每次移动 2°；启动和回中位可能让多个舵机移动。
- “录制 3 秒”是收集 3 秒的有效音频数据；同时预览时可能等待更久。当前 USB 音频分块传输，回放可能有间隙，主要用于验证硬件。
- “停止所有测试”会停止预览、录音、回放、跟随和动画刷新，舵机保持当前位置；它不是断电按钮。当前短音频块或一次抓帧结束后才处理停止命令。
- 未写表情时，下拉框显示“未发现表情素材”，这不代表屏幕损坏。

### 8.3 安装并测试手部跟随

先确保摄像头和转头、点头舵机分别正常。停止电脑端服务：回到运行服务的终端，按 **Ctrl+C**，然后安装可选依赖。

Windows：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-usb-vision.txt
.\.venv\Scripts\python.exe usb_test_server.py
```

macOS / Linux：

```sh
.venv/bin/python -m pip install -r requirements-usb-vision.txt
.venv/bin/python usb_test_server.py
```

刷新网页并重新连接，然后：

1. 点击“仅识别手部”，把手放进摄像头画面。
2. 确认画面出现手部关键点；此时不会驱动舵机。
3. 点击“开启头部跟随”，缓慢左右、上下移动手。
4. 点击“停止跟随”结束；没有检测到手时，头部保持当前位置。

识别使用电脑上的 MediaPipe 和仓库里的 `hand_landmarker.task`，不需要配置云端 API Key。手动操作舵机会关闭自动跟随。

## 9. 写入表情素材

**这一步不是首次连接的前提。先测通摄像头、声音、屏幕纯色和舵机，再做素材写入。** 单独烧录主固件不会自动把电脑上的视频写进 ESP32。

当前普通表情流程为：仓库 MP4 → JPEG 帧 → 分批头文件 → 写入固件 → LittleFS。它会临时替换 ESP32 上运行的主程序，完成后必须烧回 `integrated.ino`。

### 9.1 准备素材并生成头文件

1. 在网页点击“断开”，关闭串口监视器等占用串口的程序。
2. 项目中的 `upload_facial_expression/表情/` 应有 `1.mp4` 到 `8.mp4`。
3. 在项目根目录打开终端，安装 OpenCV，并依次运行转换工具。

Windows：

```powershell
.\.venv\Scripts\python.exe -m pip install opencv-python
.\.venv\Scripts\python.exe upload_facial_expression/flash_files/video_to_jpeg_frames.py
.\.venv\Scripts\python.exe upload_facial_expression/flash_files/generate_all_headers.py
```

macOS / Linux：

```sh
.venv/bin/python -m pip install opencv-python
.venv/bin/python upload_facial_expression/flash_files/video_to_jpeg_frames.py
.venv/bin/python upload_facial_expression/flash_files/generate_all_headers.py
```

第一个工具按当前配置为每段视频生成约 40 张 `284 × 240` JPEG；固件会按现有旋转逻辑显示到 `240 × 284` 屏幕。它会重新生成对应输出文件夹，**不要把自己唯一的手工素材放在输出目录里**。

生成结果应类似：

```text
upload_facial_expression/data/anim1/0001.jpg
upload_facial_expression/data/anim1/0002.jpg
...
upload_facial_expression/flash_files/batch_1.h
upload_facial_expression/flash_files/batch_2.h
...
```

看终端输出确认实际批次数。当前写入工具支持批次 **1–7**；如果自己增加素材后超过 7 批，需先减少帧数/文件数量或扩展写入工具，不能直接把批次号改为 8。

### 9.2 写入第一批

1. Arduino IDE 打开 `upload_facial_expression/flash_files/flash_files.ino`。
2. 将文件顶部的 `#define BATCH_NUMBER 7` 改为 `#define BATCH_NUMBER 1`。
3. 按第 6 节选择同一开发板、CDC、PSRAM 和 Flash 设置，保留此目录的 `partitions.csv`，整片擦除仍为 Disabled。
4. 点击上传。
5. 上传成功后打开串口监视器，波特率 115200。
6. **仅首次初始化或确定要清空旧素材时**，在输入框发送 `F`，等待格式化完成。这会删除已有全部表情和嘴部素材。
7. 再单独发送 `W`，等待显示本批次写入完成，并确认失败数量为 0。

不要把 `F` 和 `W` 合并成一条命令。已有素材只想追加时不要发送 `F`；写入工具挂载失败时也可能尝试格式化，因此务必使用一致的分区布局。

### 9.3 写入其余批次

对每个实际生成的批次重复：

1. 关闭串口监视器。
2. 把 `BATCH_NUMBER` 改为下一个数字：2、3……。
3. 重新上传 `flash_files.ino`。
4. 打开串口监视器，**只发送 `W`**。
5. 等待写入完成，确认没有失败。

后续批次不要再发送 `F`，否则前面写进去的素材会被清空。

### 9.4 烧回主固件并验证

所有批次完成后：

1. 关闭串口监视器。
2. 重新打开 `upload_facial_expression/integrated/integrated.ino`，保持 `USB_TEST_MODE = 1`。
3. 按原设置上传；保留原分区表，不开启整片擦除。
4. 必要时按 RESET。
5. 回到测试网页，刷新端口并重新连接。
6. 检查文件系统状态和表情下拉框，选择素材，点击“播放表情”。

如果忘记烧回主固件，网页会握手超时，因为素材写入工具不支持 USB 测试协议。

### 9.5 嘴部素材（可跳过）

嘴部动画主要用于原 AI 说话效果，当前 USB 页面没有单独的嘴型测试入口。基础硬件测试和普通表情不要求完成这一步。

需要时，先用同一虚拟环境依次运行：

```text
upload_facial_expression/mouth_flash_files/video_to_jpeg_frames.py
upload_facial_expression/mouth_flash_files/generate_mouth_headers.py
```

调用方式与 9.1 相同：在脚本路径前加 Windows 的 `.\.venv\Scripts\python.exe` 或 macOS/Linux 的 `.venv/bin/python`。

输入视频来自该目录的 `anime/`，输出到 `data/mouth_small_open`、`mouth_big_open`、`mouth_wide`、`mouth_round`，生成 `mouth_batch_*.h`。打开 `mouth_flash_files.ino`，把当前批次号改为 1，按实际批次依次上传并发送 `W`；**不要发送 `F`**。完成后同样烧回主固件。自定义嘴部素材的详细说明见 [素材说明](upload_facial_expression/README.md)。

## 10. 下次如何启动

固件和素材只要没有被覆盖，断电后仍会保留，不需要每天重新烧录。

1. 接好硬件供电，用 USB 把 ESP32 连到电脑。
2. 关闭 Arduino 串口监视器。
3. macOS 双击 `start_usb_test.command`；或在项目根目录执行：

   Windows：

   ```powershell
   .\.venv\Scripts\python.exe usb_test_server.py
   ```

   macOS / Linux：

   ```sh
   .venv/bin/python usb_test_server.py
   ```

4. 打开 [测试网页](http://127.0.0.1:8081/hardware)，刷新串口并连接。
5. 使用结束后，网页点击“停止所有测试”和“断开”，回到终端按 Ctrl+C 停止服务，再断电。

## 11. 常见问题

| 现象 | 检查与处理 |
|---|---|
| Arduino 找不到 XIAO ESP32S3 | 确认装的是 Espressif Systems 的 ESP32 包，等待安装完成后重开 IDE |
| 编译提示 `ESP_I2S.h: No such file` | 检查是否选错开发板或使用了 ESP32 core 2.x，切换到 3.3.8 |
| 编译提示 `Adafruit_GFX.h`、`ArduinoWebsockets.h`、`JPEGDEC.h` 缺失 | 按第 5 节安装对应库；注意库名称不要装错 |
| 编译提示 `usb_test.h` 缺失 | 使用完整项目，确认它与 `integrated.ino` 在同一目录 |
| 素材程序提示 `batch_7.h` 缺失 | 先生成头文件，并把首次写入的批次号改成 1；只选已生成的批次 |
| Arduino 上传卡在 Connecting | 按 6.6 进入下载模式，重新选择端口，降低上传速度 |
| macOS 提示 `ctags: bad CPU type in executable` | 是开发工具架构问题。本机曾遇到旧 Intel 版 ctags；检查 IDE 架构，按 macOS 提示安装 Rosetta 或修复相应 Arduino 工具，不是接线错误 |
| 网页没有串口 | 换数据线、重新插拔，确认 CDC On Boot=Enabled；网页只列 USB 串口，不列蓝牙端口 |
| 串口被占用 / Access denied | 关闭 Arduino 串口监视器、其他串口程序和另一份测试服务，再连接 |
| Linux 无权访问串口 | 检查串口所属用户组；Debian/Ubuntu 常用 `dialout`，将当前用户加入对应组后注销并重新登录 |
| 网页打开了但握手超时 | 确认烧的是 integrated USB 模式，而不是 `board_self_test`、素材写入程序或 Wi-Fi 模式；按 RESET 后重新选端口 |
| PSRAM 未就绪 | 在 Arduino 工具菜单选 OPI PSRAM，重新编译上传 |
| 摄像头初始化失败 / 没画面 | 断电后检查 Sense 扩展板和摄像头排线，再查 PSRAM；不要只检查电脑网络 |
| 麦克风无输入 | 确认是 Sense 扩展板，说话时观察电平；先停止视频预览后单独测试 |
| 播放器有声，但小喇叭没声 | 播放器使用电脑扬声器；再点功放测试按钮，检查 D5/D4/D0 和功放供电、启用引脚 |
| 屏幕白屏、偏移、裁切 | 核对 CS=D1、DC=D2、SCK=D8、MOSI=D10，以及屏幕分辨率、偏移、复位和背光接法 |
| 屏幕中文提示缺字体 | macOS 使用系统黑体/苹方，Windows 使用微软雅黑；Linux 安装 Noto Sans CJK |
| 没有表情 / 文件系统未就绪 | 完成第 9 节；不要为了消除报错随意开启整片擦除 |
| 舵机不动、抖动或主板重启 | 核对通道、外部供电和共地，先卸下机械负载单测；不要从 3.3 V 引脚给舵机供电 |
| 网页无法访问 | 确认 Python 服务还在运行，且网址为同机 `http://127.0.0.1:8081` |
| `Address already in use` / 端口 8081 被占用 | 在原来的服务终端按 Ctrl+C，关闭旧 Wi-Fi 后端或重复启动的测试服务；再启动一份 |
| Python 提示找不到脚本/requirements.txt | 终端没有位于项目根目录；重新执行第 7.2 节 |
| `ModuleNotFoundError` | 用本项目 `.venv` 中的 Python 安装依赖并运行，不要混用系统 Python |
| MediaPipe 无可用安装包 | 确认 Python/操作系统架构受支持；优先尝试 Python 3.12 的独立环境。基础硬件测试不依赖 MediaPipe |
| 安装包下载失败 | 检查联网和代理，重试对应安装步骤；不要关闭 HTTPS 证书验证，也不要把下载失败误认为代码编译错误 |

排查时保留终端/Arduino 输出中的第一条错误及附近几行，并导出网页测试报告。分享日志前不要包含自己的 API Key 或 Wi-Fi 密码。

## 12. 可选：原 Wi-Fi 和 AI 功能

这部分不属于本教程的 USB 验收流程。只想测试硬件可以停在上一节。

需要恢复原 Wi-Fi 功能时：

1. 停止 USB 测试服务。
2. 按 [本地配置说明](LOCAL_CONFIG.md) 创建 `wifi_config.local.h`，填写自己的 Wi-Fi 和电脑地址。
3. 把主固件 `USB_TEST_MODE` 改为 `0` 后重新烧录。
4. 为 `upload_facial_expression/integrated/server/` 安装该目录自己的 `requirements.txt`；建议单独使用 Python 3.12 环境，原服务使用的 `audioop` 不随 Python 3.13+ 提供。
5. 按本地配置说明运行 `configure_local.py` 手动设置自己的 API Key，再启动原 `app.py`。

密钥只保存在 Git 忽略的 `.env` 中；不要把密钥或 Wi-Fi 密码写回源代码。曾经公开的密钥需要到提供方控制台撤销或轮换。

## 相关文件与参考

- [项目代码架构与开发顺序](docs/项目代码架构.md)
- [USB 测试简版说明](USB_TESTING.md)
- [本地 API Key 与 Wi-Fi 配置](LOCAL_CONFIG.md)
- [主固件](upload_facial_expression/integrated/integrated.ino)
- [USB 电脑端服务](usb_test_server.py)
- [3D 打印模型](3Dprint.3mf)
- [Arduino IDE 下载](https://www.arduino.cc/en/software/)
- [Arduino IDE 安装说明](https://docs.arduino.cc/software/ide-v2/tutorials/getting-started/ide-v2-downloading-and-installing/)
- [Seeed XIAO ESP32S3 官方入门](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/)
- [Espressif Arduino-ESP32 安装说明](https://docs.espressif.com/projects/arduino-esp32/en/latest/installing.html)

旧版外观和装配图片保存在 `docs/images/`，仅作为结构参考；其中的接线或物料可能对应旧硬件，当前接线请以上文和固件常量为准。
