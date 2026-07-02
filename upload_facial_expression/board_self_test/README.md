# ESP32-S3 Sense USB 自检固件

这个 sketch 用来单独测试 `ESP32-S3 Sense` / `Seeed XIAO ESP32S3 Sense` 主板本身，以及 Sense 扩展板上的摄像头和麦克风。

它不会初始化屏幕、舵机、扬声器、WiFi、文件系统或后端服务，所以适合你现在这种只接了“主板 + 摄像头 + 麦克风模块”的排查场景。

测试信息全部通过 USB 串口输出到电脑。ESP32 本身不连 WiFi、不访问网络；如果后续需要联网，由电脑端程序负责访问网络。

## 烧录

1. 用 Arduino IDE 打开 `board_self_test.ino`。
2. 开发板选择 `XIAO ESP32S3`、`Seeed XIAO ESP32S3`，或与你手上 ESP32-S3 Sense 对应的 S3 开发板。
3. 打开 PSRAM。摄像头测试建议必须开。
4. USB CDC On Boot 建议选择 `Enabled`，方便直接看串口。
5. 安装/确认 ESP32 Arduino core 自带的 `esp_camera` 和 `ESP_I2S` 可用。
6. 上传后打开串口监视器，波特率 `115200`。

## USB / 网络方式

这个自检固件没有任何 `WiFi.begin()`，也不会启动 WebServer、WebSocket 或 HTTP。

- ESP32 -> 电脑：通过 USB 串口输出启动信息、摄像头抓帧结果、麦克风音量数据。
- 电脑 -> 网络：由电脑自己联网，与 ESP32 无关。
- 当前自检只验证硬件是否正常，不通过 USB 传整张图片或完整音频流。

## 正常输出

启动后应该看到：

```text
[BOOT] PSRAM: FOUND
[CAM] init OK
[MIC] init OK
[TEST] setup complete
```

之后：

- 摄像头每 5 秒打印一次 `[CAM] capture OK`，包含分辨率和 JPEG 字节数。
- 麦克风每 1 秒打印一次 `[MIC] samples=... peak=... rms=...`。
- 对着麦克风说话、吹气或轻敲附近，`peak` 和 `rms` 应明显变化。

## 排查

- 如果 `[BOOT] PSRAM: NOT FOUND`：检查 Arduino IDE 里 PSRAM 是否打开，或开发板型号是否选错。
- 如果 `[CAM] init FAILED`：检查摄像头排线是否插紧、方向是否正确，确认买的是 ESP32-S3 Sense / XIAO ESP32S3 Sense。
- 如果 `[CAM] capture OK` 但字节数很小：检查镜头盖、排线、摄像头是否被遮挡。
- 如果 `[MIC] init FAILED` 或一直 `no samples read`：确认 Sense 扩展板连接良好，麦克风 PDM 引脚为 `GPIO42` 时钟和 `GPIO41` 数据。
- 如果麦克风 `peak/rms` 完全不变：尝试重新插拔扩展板，或换另一块 ESP32-S3 Sense 板交叉测试。
