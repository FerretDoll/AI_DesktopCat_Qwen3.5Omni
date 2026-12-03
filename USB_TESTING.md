# 知学侠机器人 USB 测试台

电脑通过一根 USB 数据线与 ESP32 通信；ESP32 不连接 Wi-Fi。舵机仍需要合适的外部供电并与 ESP32 共地。

## 1. 烧录

打开 `upload_facial_expression/integrated/integrated.ino`，同目录的 `usb_test.h` 必须保留。

Arduino IDE 选择：

- 开发板：XIAO ESP32S3。
- USB CDC On Boot：Enabled。
- PSRAM：OPI PSRAM。
- Flash：8 MB，沿用项目 `partitions.csv`；不要启用 Erase All Flash。
- `USB_TEST_MODE` 默认是 `1`。这是本地硬件测试模式，不启动 Wi-Fi 或自动动作。

烧录后关闭串口监视器，避免占用串口。屏幕应显示 `USB TEST READY`。
程序不会自动格式化 LittleFS；文件系统未就绪会显示异常。动画素材需要沿用仓库中的素材写入流程，单独烧录程序不会补齐动画。

部署包附带固件源码。执行下方编译命令后，产物位于 `build/usb/`，并沿用主 README 和当前源码的功放接线（BCLK GPIO6、LRCLK GPIO5、DIN GPIO1）。如果实机使用旧版共线接法，先按实际接线核对 `I2S_SPK_BCLK_PIN`、`I2S_SPK_LRCK_PIN` 和 `I2S_SPK_DIN_PIN`，再用对应参数编译；不要用默认产物覆盖不同接线的板子。USB 模式无论采用哪种接线，都先停 PDM，再启动 I²S 输出，等 DMA 播完后才恢复收音。

本机只编译、不烧录的命令：

```sh
"/Applications/Arduino IDE.app/Contents/Resources/app/lib/backend/resources/arduino-cli" \
  compile --fqbn esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default,PSRAM=opi,PartitionScheme=custom \
  --build-property compiler.cpp.extra_flags=-DUSB_TEST_MODE=1 \
  --output-dir build/usb upload_facial_expression/integrated
```

## 2. 启动电脑测试台

macOS 可双击项目根目录的 `start_usb_test.command`。首次启动会安装基础依赖和 SQLCipher，新装设备会创建加密数据库。

也可以在项目根目录运行：

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python usb_test_server.py
```

Ubuntu 精简系统需先安装 OpenCV 的系统库。[Linux 安装步骤](README.md#7-安装-python-并启动测试台)

打开 <http://127.0.0.1:8081/hardware>，第一个标签是「连接设备」，默认进入「笔记本模拟」。点击「让小猫开心一下」可同时看到屏幕表情与四路关节动作。「舵机」提供互动固件的动作清单和自动待机开关，「表情屏幕」可选八组烧录素材，也能预演纯色和文字。摄像头与麦克风在操作对应控件时申请浏览器权限。

连接实物时，在同一标签选择「连接机器人」，选择 USB 串口并连接。屏幕菜单会列出固件报告已写入的表情。切回笔记本会停止测试并释放串口。首页为早教课堂，两种页面共用本机 8081 端口。

## 3. 逐项测试

1. 检查 PSRAM、摄像头、麦克风、音频输出、文件系统初始化结果。
2. 摄像头：开始预览、观察方向和刷新、保存画面。
3. 麦克风：在实时通话中同时打开机器人画面和麦克风。对着镜头移动并连续念一句话，检查画面仍刷新，收音没有丢字。
4. 扬声器：播放短提示音，并在视频通话中让机器人回一段较长的语音。检查画面在播放期间持续更新、没有插帧断音，且麦克风在最后一段音频播完后才恢复。
5. 屏幕：逐个点击五种纯色，显示中文文字，再播放已有表情素材。
6. 舵机：分别小步移动左耳、右耳、转头、点头。目标范围为前三路 50–130°、点头 70–96°；显示的是指令目标而非实测角度。
7. 每项观察后点击“我已确认正常”或“标记异常”，最后在「记录」标签内导出 JSON 报告。

“停止所有测试”停止预览、录音、回放、跟随和表情刷新，保持舵机当前位置，不是断电。正在执行的小音频块或一次抓帧结束后处理停止命令。

## 4. 可选手部跟随

```sh
python -m pip install -r requirements-usb-vision.txt
```

重启测试台，点击“仅识别手部”，看到画面上的关键点后再点击“开启头部跟随”。使用仓库已有的 `hand_landmarker.task`，无需云端 API Key。未检测到手时保持原位，手动舵机操作会关闭自动跟随。

## 功能边界

调试页提供 USB 硬件测试、本地 MediaPipe 跟随和 3D 姿态预演。课堂页可独占串口，使用板载相机、麦克风和扬声器做颜色教学。请先从调试页断开再进课堂。翻译和云端历史分析沿用原 Wi-Fi 应用。

如需恢复原 Wi-Fi 应用，把 `USB_TEST_MODE` 改为 `0`，重新烧录，按 `upload_facial_expression/integrated/server` 的原流程启动。不要同时运行两套服务。

## 故障定位

- 找不到串口：确认数据线支持数据传输，检查 USB CDC 设置，烧录后重新插拔。
- 握手超时：确认烧录的是 integrated 的 USB 模式；`board_self_test` 只输出日志，不支持此协议。
- 串口占用：关闭 Arduino 串口监视器及其他串口程序。
- 屏幕传图失败：检查 PSRAM 是否启用。
- 中文字体缺失时，检查部署包内的 `desktopcat/assets/report-font/NotoSansSC-Regular.ttf` 是否存在。
- 识别不可用：安装可选依赖，并检查模型文件存在。
- 连接中断：停止当前测试，重新选择串口连接。

## 开发验证

以下前端测试命令使用 Node.js 24。

```sh
python -m unittest discover -s tests -v
node --test tests/test_firmware_motion.js tests/test_face_player.mjs tests/test_laptop_io.mjs
node --test tests/test_usb_media.mjs tests/test_video_chat_gate.mjs
```

USB 仍使用 `usb-test-1` 帧格式。旧固件可直接配合新后端使用，预览不会再被网页整段禁用，但旧固件的录音、取图、播音仍可能互相插队。具备 `buffered_media` 状态标记的新固件会后台缓存 PCM 和最新 JPEG，串口调度器在播放、录音、画面和控制之间保留轮转机会，`WAIT` 不占用串口等待。旧 `MIC` 与 `SCREEN` 命令仍可用，新后端会协商 `MIC POLL`、`DRAIN` 以及带分块确认的 `SCREEN STREAM`。

默认独立引脚的 ESP32-S3 会报告 `full_duplex: true`，可在回复播音期间持续取麦和预览。打断发送优先级最高的 `STOPAUDIO`，丢弃待播缓冲并在短 DMA 尾部淡出。改接到共享引脚时仍为半双工。实机验收时，先在不同音量下只让机器人播音，确认不会自停，再在播音中开口，确认扬声器停下、句首仍可识别。已录入主人时，另用非主人声音验证不会打断。
