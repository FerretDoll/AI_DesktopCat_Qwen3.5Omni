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

## 2. 启动电脑测试台

macOS 可以直接双击项目根目录的 `start_usb_test.command` 启动；首次使用会安装基础依赖。

也可以在项目根目录运行：

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python usb_test_server.py
```

Windows 激活命令为 `.venv\Scripts\activate`。

打开 <http://127.0.0.1:8081/hardware>，第一个标签是「连接设备」，默认进入「笔记本模拟」。点击「让小猫开心一下」可同时看到屏幕表情与四路关节动作。「舵机」提供互动固件的动作清单和自动待机开关，「表情屏幕」可选八组烧录素材，也能预演纯色和文字。摄像头与麦克风在操作对应控件时申请浏览器权限。

连接实物时，在同一标签选择「连接机器人」，选择 USB 串口并连接。屏幕菜单会列出固件报告已写入的表情。切回笔记本会停止测试并释放串口。首页为早教课堂，两种页面共用本机 8081 端口。

## 3. 逐项测试

1. 检查 PSRAM、摄像头、麦克风、音频输出、文件系统初始化结果。
2. 摄像头：开始预览、观察方向和刷新、保存画面。
3. 麦克风：测音量，录制 3 秒有效 PCM，先在电脑上回听。预览占用带宽时，收集 3 秒音频可能需要更久；录音不是连续实时流。
4. 扬声器：短提示音，再播放刚才的录音到知学侠机器人。回放按小块传输，当前用于验声，可能存在块间间隙。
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
- 中文字体缺失：macOS 使用系统黑体/苹方，Windows 使用微软雅黑；Linux 安装 Noto Sans CJK。
- 识别不可用：安装可选依赖，并检查模型文件存在。
- 连接中断：停止当前测试，重新选择串口连接。

## 开发验证

```sh
python -m unittest discover -s tests -v
node --test tests/test_firmware_motion.js tests/test_face_player.mjs tests/test_laptop_io.mjs
```

USB 协议：请求为 `<id> <命令>\n`；应答为 `@USB <id> <类型> <字节数>\n` 加精确长度的二进制负载和一个换行。SCREEN 先等待 READY，再发送 240×284 的小端 RGB565；音频为 16 kHz、单声道、16-bit 小端 PCM。电脑端串行执行请求，避免图像、音频与日志混帧。
