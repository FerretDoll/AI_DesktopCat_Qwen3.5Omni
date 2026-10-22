# 本地密钥与网络配置

仓库不提供默认 API Key。USB 硬件测试不需要密钥，也不需要 Wi-Fi 配置。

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

## Wi-Fi 配置（仅旧 Wi-Fi 模式需要）

将 `upload_facial_expression/integrated/wifi_config.example.h` 复制为同目录的 `wifi_config.local.h`，填写 SSID、密码和电脑服务地址后重新编译固件。该本地文件被 Git 忽略。没有本地配置时使用空值；默认 USB 模式不使用这些配置。

## 已泄露密钥

此前硬编码的密钥已出现在 Git 历史中。删除当前文件中的值不等于撤销密钥，也不会删除旧提交、其他克隆或 fork 中的副本。请到阿里云 DashScope 控制台撤销/轮换已公开的密钥，再手动填写新密钥。

本次源码修复不强制重写历史。历史清理涉及提交 SHA 改写、分支/标签强推和协作者重新同步，需单独安排；即使清理历史也必须撤销旧密钥。
