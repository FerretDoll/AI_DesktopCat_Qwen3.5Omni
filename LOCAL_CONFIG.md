# 本地密钥与网络配置

仓库不提供默认 API Key。USB 硬件测试不需要密钥，也不需要 Wi-Fi 配置。

## 从网页管理 AI 接口

打开本机的[大模型设置](http://127.0.0.1:8081/settings)，在「连接凭据」中填写百炼 API Key。课堂实时对话、课件配音、教师与机器人实时语音、机器人图文与情绪各有一页配置。每项服务可以使用通用密钥，也可填写专用密钥。自定义 OpenAI 兼容网关使用该网关自己的密钥。

保存后重新开麦即可使用新的课堂配置。课件配音在下次运行配音脚本时读取设置，原版 Wi-Fi 服务在重启时读取设置。已保存的密钥只显示配置状态，清除操作需勾选后保存。启动环境中显式定义的字段在网页上显示为只读。

## 手动设置 API Key

安装原 AI 后端依赖后，在项目根目录运行：

```sh
python upload_facial_expression/integrated/server/configure_local.py
```

输入你自己的 DashScope API Key。输入不会显示或打印；配置只保存到本机的 `upload_facial_expression/integrated/server/.env`，已有的其他配置项会保留。

也可以复制同目录的 `.env.example` 为 `.env`，手动填写：

```dotenv
DASHSCOPE_API_KEY=
```

服务固定读取该文件，不依赖启动时的工作目录。显式设置的 `DASHSCOPE_API_KEY` 环境变量优先；修改配置后重启 AI 服务。不设置密钥时不创建云端客户端，调用 AI 功能会提示先配置密钥。

`.env` 已被 Git 忽略，配置脚本将其权限设为仅当前用户读写（Windows 权限行为由文件系统决定）。不要截图、复制或提交真实密钥。模板中的密钥保持为空。

## 教师成人音视频联调

课堂里的「千问演示」使用 `qwen3.8-omni-flash-realtime` 和 `Tina` 音色。优先配置北京业务空间及同地域的 Key。展示机只配置北京 Key 时也已通过北京公共网关完成语音实测。如果其他账号在公共网关提示无权限，请配置其所属业务空间的 `DASHSCOPE_WORKSPACE_ID`。固定课堂台词已预先配音，播放时可以断网。[阿里云实时接入说明](https://help.aliyun.com/zh/model-studio/omni-realtime-websocket-access)

本机课堂和数字孪生可以离线运行。访问 `/teacher-realtime` 时，服务会读取同一个本地配置文件。使用北京地域的 `qwen3.8-omni-flash-realtime` 时填写 `DASHSCOPE_API_KEY` 和 `DASHSCOPE_WORKSPACE_ID`；二者应来自同一业务空间。页面显示配置是否齐全，老师确认并点击开始后才建立云端会话。

讲解员也可以在页面的「实时模型」中选择「千问 3.5 Omni Plus · 国内旧接口」。这个选择仅对当前联调生效，使用本机已配置且具有该模型访问权限的 Key。若要把 3.5 配成默认值，请同时设置 `QWEN_REALTIME_MODEL=qwen3.5-omni-plus-realtime` 和 `QWEN_REALTIME_WS_URL=wss://dashscope.aliyuncs.com/api-ws/v1/realtime`。URL 填到 `/realtime`，服务会追加模型名。[阿里云实时接口说明](https://help.aliyun.com/zh/model-studio/realtime)

## Wi-Fi 配置（仅旧 Wi-Fi 模式需要）

将 `upload_facial_expression/integrated/wifi_config.example.h` 复制为同目录的 `wifi_config.local.h`，填写 SSID、密码和电脑服务地址后重新编译固件。该本地文件被 Git 忽略。没有本地配置时使用空值；默认 USB 模式不使用这些配置。

## 已泄露密钥

此前硬编码的密钥已出现在 Git 历史中。删除当前文件中的值不等于撤销密钥，也不会删除旧提交、其他克隆或 fork 中的副本。请到阿里云 DashScope 控制台撤销/轮换已公开的密钥，再手动填写新密钥。

本次源码修复不强制重写历史。历史清理涉及提交 SHA 改写、分支/标签强推和协作者重新同步，需单独安排；即使清理历史也必须撤销旧密钥。
