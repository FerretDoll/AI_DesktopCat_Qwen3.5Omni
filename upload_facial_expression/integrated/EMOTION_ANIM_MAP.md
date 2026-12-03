# 互动固件的情绪、屏幕与舵机

互动固件收到 `EXPR` 或 `EXPRSEQ` 后，用 `expressionToAnim` 选择屏幕素材，用 `emotionToBuiltinActionId` 选择关节动作。下面是八组表情均已写入时的映射。[固件实现](integrated.ino)

| 情绪 | 屏幕素材 | 内置动作 |
| --- | --- | --- |
| happy / excited / love | 5 开心 | 1 开心弹动 |
| sad / cry | 6 哭泣 | 2 难过低垂 |
| angry | 7 无语 | 3 生气凝视 |
| shy | 7 无语 | 4 害羞躲避 |
| fear | 6 哭泣 | 5 受惊后缩 |
| thinking | 待机候选 | 6 思考环顾 |
| confused | 7 无语 | 6 思考环顾 |
| listening | 待机候选 | 7 专注倾听 |
| surprised / surprise | 4 惊讶 | 8 惊讶抬头 |
| sleepy / boring | 8 无聊 | 9 无聊低垂 |
| speechless | 7 无语 | 10 无语停顿 |

表情 1、2、3 是三组待机画面。`pickIdleLikeAnim` 只在这三组中按权重选择。内置动作 11 至 20 用于 Wi-Fi 模式待机，调度和屏幕选帧各自运行。

USB 模式用 `FACE n` 同步桌面端的 PAD 表情。1–3 切回待机，4–8 在对应情绪持续时播放。调试台的 `ANIM n` 单次试播后回到当前状态。语音 `PLAY n VOICE` 在扬声器播放采样时驱动嘴型，素材来自 LittleFS 的四个 `mouth_*` 目录和 `mouth_mask.jpg`。手动调节关节使用 `SERVO` 或 `CENTER`。[USB 命令实现](usb_test.h)
