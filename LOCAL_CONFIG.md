# 本地密钥与网络配置

仓库不提供默认 API Key。USB 硬件测试不需要密钥，也不需要 Wi-Fi 配置。

## 从网页管理 AI 接口

打开本机的[大模型设置](http://127.0.0.1:8081/settings)，在「连接凭据」中填写百炼 API Key。课堂实时对话、课件配音、Wi-Fi 机器人实时语音、机器人图文与情绪各有一页配置。每项服务可以使用通用密钥，也可填写专用密钥。自定义 OpenAI 兼容网关使用该网关自己的密钥。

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

`.env` 已被 Git 忽略，配置脚本将其权限设为仅当前用户读写。不要截图、复制或提交真实密钥。模板中的密钥保持为空。

## 视频对话与课堂语音

互动课堂里的「视频对话」默认使用 `qwen3.8-omni-flash-realtime`。配置了百炼通用或语音合成密钥时，默认选用龙杰力豆男童声。优先配置北京业务空间及同地域的 Key。展示机只配置北京 Key 时也已通过北京公共网关完成语音实测。如果其他账号在公共网关提示无权限，请配置其所属业务空间的 `DASHSCOPE_WORKSPACE_ID`。固定课堂台词已预先配音，播放时可以断网。[阿里云实时接入说明](https://help.aliyun.com/zh/model-studio/omni-realtime-websocket-access)

在「大模型设置 → 课堂实时对话」可更改模型、音色、转写模型、实时地址和专用密钥，新的视频通话会读取这些设置。视频通话接通时只申请摄像头。点击「打开麦克风」后才申请麦克风并上传音视频。静音会释放麦克风，摄像头继续本地预览，小猫可以说完已有的回复。「小猫的声音」可为本次视频通话选择音色，切换后继续沿用同一会话。童声使用 `qwen-audio-3.1-tts-flash` 合成，使用语音合成接口及密钥。内置音色的试听样句随项目提供。

## Wi-Fi 配置（仅旧 Wi-Fi 模式需要）

将 `upload_facial_expression/integrated/wifi_config.example.h` 复制为同目录的 `wifi_config.local.h`，填写 SSID、密码和电脑服务地址后重新编译固件。该本地文件被 Git 忽略。没有本地配置时使用空值；默认 USB 模式不使用这些配置。

## 本地数据库加密与备份

新装设备首次运行时，`output/embodied_memory.db` 默认使用 SQLCipher 4，覆盖学习与互动记录、人脸和声纹特征、伙伴偏好及家长管控。常规安装会安装驱动。启动服务和设置家长验证码使用同一份数据库与密钥。

自动密钥保存在当前操作系统账号的配置目录，默认为 `~/.config/desktopcat/default-database.key`。设置绝对路径的 `XDG_CONFIG_HOME` 时使用该目录。可以用 `python -c "from desktopcat.database import default_key_path; print(default_key_path())"` 查看本机路径。更换设备时，使用原密钥读取备份。现有加密库缺少对应密钥时，启动会提示恢复密钥。

已有明文库会继续打开以保留学习记录。在「设置 → 偏好与数据」可查看当前状态。准备迁移时，在项目根目录生成专用密钥。

```sh
.venv-classroom/bin/python -m desktopcat.database new-key "$HOME/.config/desktopcat/database.key"
```

已有数据时，先停止本地服务，再生成加密副本。原数据库保留，可用于切换前的回退。

```sh
.venv-classroom/bin/python -m desktopcat.database copy \
  output/embodied_memory.db output/embodied_memory.encrypted.db \
  --key-file "$HOME/.config/desktopcat/database.key"
```

在 `upload_facial_expression/integrated/server/.env` 中填写两个文件的绝对路径，再重启服务。首次启用且没有旧数据时，使用空闲的数据库路径，服务首次启动会创建加密数据库。

```dotenv
DESKTOPCAT_DATABASE_PATH=/绝对路径/output/embodied_memory.encrypted.db
DESKTOPCAT_DATABASE_KEY_FILE=/绝对路径/.config/desktopcat/database.key
```

重启后，在「设置 → 偏好与数据」确认「当前数据库已加密」，并在成长页核对历史记录。当前开发机已启用加密，并逐行核对迁入的 16 个业务表和虚拟表。原文件保留为仅当前用户可访问的回退副本。需要回退时先停止服务，再移除两个数据库设置并启动。切换后写入加密库的记录仍保存在加密库中。

备份加密库时也使用 `copy`，通过 `--source-key-file` 指定源数据库的密钥。通过 `--key-file` 指定备份密钥，可沿用现有密钥，也可提前生成新密钥。恢复时将数据库路径和密钥文件路径改为匹配的备份。请单独保管密钥，丢失密钥后无法恢复加密记录。

设备和中继更新到支持备份恢复的版本后，已配对设备恢复时可保留原设备凭据。若备份中的策略版本落后，设备联网后会重新接收中继上的最新管控设置。即使策略版本相同，设备也会核对中继已记录的未解除接管；如果备份缺少对应接管或只留存更早的记录，设备会恢复暂停。已在本机验证解除的同一次接管保留解除状态。下一轮确认后继续上报备份中的学习统计。本机档案和验证码以备份中保存的数据为准。交还给儿童使用前，请家长在「成长与家长」核对同步状态、限额、暂停状态和档案。离线时设备按恢复的本机数据库运行。

## 学习档案与班级管理

当前桌面网页已移除「学习档案与班级」管理区，并暂时隐藏「启蒙任务」「官方学习资源」「启蒙知识点掌握曲线」和「本机家长管控」设置面板。以下说明保留供后续恢复时参考。互动被暂停时，网页仍会显示验证码恢复入口。

在 macOS 双击 `configure_parent_pin.command`。在 Linux 项目目录用启动服务的 Python 环境运行 `python usb_test_server.py --set-parent-pin`。输入两次自选的 6 至 12 位数字，终端会隐藏输入。验证码以带随机盐的校验摘要存入本机数据库，保存后立即生效。

再次运行同一个入口即可更换验证码，更换前需要输入当前验证码。换码使设备上已有的家长管理和学习档案会话失效。安全接管暂停期间也可以换码，恢复互动仍需家长用新码验证。旧安装若通过 `DESKTOPCAT_PARENT_PIN` 配置了验证码，请把它作为当前验证码输入。完成后可以从原启动环境或 `upload_facial_expression/integrated/server/.env` 移除这项设置。

在「成长与家长」使用验证码进入管理。管理会话有效期为 15 分钟。选定学习档案会结束管理会话，学习会话有效期为 4 小时，可以提前结束。同一浏览器的各标签页使用同一会话。服务重启后需要重新验证，已保存的档案与学习记录会保留。

个人成长周报、月报和本机班级汇总可直接下载 HTML 或 A4 PDF。班级汇总须先完成管理身份验证。选择班级与周期后，可以查看当前在班且未停用档案的题卡与辨色作答，以及首次完成的绘本页数和笔画字数。PDF 嵌入中文字体，多页表格重复显示表头。班级汇总包含学习称呼和学习统计，请按机构内部权限保管。

设备和中继默认使用项目自带的 Noto Sans SC TrueType 字体。部署时保留 `desktopcat/assets/report-font/`，安装 `requirements.txt` 后即可离线生成 PDF。如需特殊字形或机构字体，可在启动环境用 `DESKTOPCAT_REPORT_FONT` 指定已获准嵌入的中文 TrueType 字体。[项目字体来源及许可证](desktopcat/assets/report-font/README.md)

## 对话事实核验

在「互动对话」试问「二十三加七等于几」或「月亮会自己发光吗」。本机可核算 0 至 99 之间两个整数的四则运算，并核对部分地球、月球、太阳系和水的基础知识。科普回复显示来源链接。要明确请求核验，可输入「核验：」再写问题。超出资料范围时会显示「待核实」。实时语音的文字与音频会在播放前审核。实时通话仍需配置语音服务。[NASA 月球问答](https://science.nasa.gov/moon/top-moon-questions/) · [美国地质调查局水科学资料](https://pubs.usgs.gov/gip/219/gip219.pdf#page=2)

## 儿童教学提示模型

在「启蒙任务 → 问答练习」可开始推荐练习，或手动选主题。推荐按当前学习档案计算。第一次独立答对后再换一题验证，达到阈值后安排迁移。首次答错会建议基础巩固，同一知识点连续两题首次答错时先换主题。已有作答记录来自设备本机，刷新后可继续当前题或查看最新建议。

启蒙任务答错后，模型可根据题目场景和已归一化的选项，从两条审核过的提示中选择下一步。产品只使用返回的有效选项。模型服务不可用时采用题卡提示。模型只接收题卡内容和选项，学习身份、音频和记忆保存在设备本机。

下面的命令可在 Apple Silicon 上复建本地模型。训练语料由项目的自编题卡生成，独立测试使用新的题目措辞和物品。模型权重和训练日志保存在 `output/child-hints/`。[基础模型和许可](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct) · [MLX LoRA 说明](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md)

本机 160 步训练后的部署模型在 16 条保留样例中选对 15 条，基础模型选对 14 条。另两组各 32 条合成样例均选对 31 条。这些结果衡量模型按合成评分规则选提示的表现，儿童实际学习成效仍待评估。

```sh
hint_dir=output/child-hints
mkdir -p "$hint_dir"
.venv-classroom/bin/python -m venv "$hint_dir/env"
"$hint_dir/env/bin/pip" install 'mlx-lm[train]==0.31.3'
HF_HUB_DISABLE_IMPLICIT_TOKEN=1 "$hint_dir/env/bin/hf" download \
  mlx-community/Qwen2.5-0.5B-Instruct-4bit --revision a5339a4131f135d0fdc6a5c8b5bbed2753bbe0f3 \
  --local-dir "$hint_dir/base"
.venv-classroom/bin/python -m scripts.child_hint_data build "$hint_dir/data-release"
"$hint_dir/env/bin/python" -m scripts.train_child_hint_selector "$hint_dir/base" \
  "$hint_dir/data-release" "$hint_dir/hint-selector"
"$hint_dir/env/bin/python" -m scripts.child_hint_data evaluate "$hint_dir/data-release/release.jsonl" "$hint_dir/base" \
  --decision-only --adapter "$hint_dir/hint-selector"
"$hint_dir/env/bin/mlx_lm.fuse" --model "$hint_dir/base" --adapter-path "$hint_dir/hint-selector" \
  --dequantize --save-path "$hint_dir/served-selector"
"$hint_dir/env/bin/mlx_lm.server" --model "$hint_dir/served-selector" --host 127.0.0.1 --port 17845 \
  --allowed-origins http://127.0.0.1:8081
```

在桌面猫的启动环境或 `.env` 设置 `DESKTOPCAT_CHILD_HINTS_URL=http://127.0.0.1:17845/v1`，重启设备服务。此设置只影响启蒙任务纠错提示，普通对话沿用原有模型配置。

## Mac 模拟器连接 USB 机器人

1. 将机器人用 USB 数据线接到 Mac，运行 `start_usb_test.command`，保持设备服务运行。
2. 用微信开发者工具打开 `miniprogram/`。在「详情 → 本地设置」为这个开发项目勾选「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」，重新编译。
3. 在模拟器点「本机 USB 调试 → 打开硬件调试台」。在「USB 实机串口连接」点「刷新」，选择机器人的串口，点「连接」。如果电脑浏览器已经连接机器人，先在浏览器里点「断开」。

模拟器加载 `http://127.0.0.1:8081` 上的本机网页，两边共用同一个设备服务。

## 远程家长端与微信小程序

将同步服务部署在家长可访问的 HTTPS 站点。服务使用单独的 SQLCipher 数据库和密钥。可用同一个 Python 环境安装依赖、创建密钥并给一台设备签发配对凭据。

```sh
relay_dir="$HOME/.config/desktopcat-relay"
.venv-classroom/bin/python -m pip install -r requirements.txt -r requirements-storage.txt
.venv-classroom/bin/python -m desktopcat.database new-key "$relay_dir/database.key"
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  provision --label "家庭桌面伙伴" --credentials "$relay_dir/family-device"
```

`provision` 将设备凭据、家长连接密钥和教师只读密钥分别写入新建的私有目录。每台设备单独执行一次。新签发的 `device.json` 需要新版设备软件。仅将完整文件交给对应设备，家长和教师分别使用各自的连接密钥。运行服务时指定站点证书、证书私钥和监听地址。

```sh
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  serve --cert /证书存放路径/fullchain.pem --cert-key /证书存放路径/privkey.pem \
  --listen 0.0.0.0 --port 8443
```

使用公网设备时，将公开的 HTTPS 端口路由到服务的 TLS 端口。同步服务直接验证 TLS 连接。保持数据库密钥、TLS 私钥和三种凭据的访问权限独立。

在设备的 `upload_facial_expression/integrated/server/.env` 中填写站点和设备凭据的绝对路径，然后重启设备服务。

```dotenv
DESKTOPCAT_REMOTE_URL=https://你的同步服务域名
DESKTOPCAT_REMOTE_CREDENTIALS=/设备本机的私有目录/device.json
```

中继以站点根路径提供网页版。家长可看状态、改每日限额或封禁词，教师可查看脱敏的周报和月报。设备约每 10 秒同步一次。网页和小程序在前台定期更新设备在线状态、已用时长和家长设置确认状态。家庭账号可查看所选设备的确认状态。正在编辑的设置和报告筛选会保留。离线继续执行最后生效的设置。设备端「成长与家长」管理区显示同步状态与档案代号的本地对应关系。

多位家长同时编辑一台设备时，网页和小程序会保留本人的草稿并显示最新设置。「保留我的编辑」只保留本人改过的字段，其余字段带入另一位家长的新设置，核对后再点「保存并下发」。「采用最新设置」会放弃本人的草稿。

网页版加载报告后可导出 PDF，小程序可打开 PDF。切换报告周期、日期、班级或儿童后，页面会清除原报告，读取当前筛选的报告后可再次导出。PDF 由中继使用 ReportLab 和项目自带的中文字体生成。

报告会标明所选周期收到几台设备的统计以及数据覆盖到哪一天。部分设备或日期缺少同步时，页面和 PDF 只汇总已收到的记录。所选周期没有可用同步数据时会显示提示。超过同步窗口的历史记录可在原设备上按周或按月查询。

系统识别到需成人介入的内容时会暂停互动。同一句话含家长封禁词或个人信息时仍会触发安全接管。网页和微信端的「安全接管」在前台约每 10 秒刷新。家长可查看并确认已查看最近一次接管，家庭账号可同时查看已关联的设备。设备教师凭据只显示关联设备当前是否暂停。确认查看后，暂停仍由设备本机家长验证码解除。发生暂停后即使在下次同步前已恢复，家长仍能看到最近一次提醒。首次使用时请在设备本机完成家长验证码设置，以便现场成人核实状况后恢复互动。离线时端上继续执行暂停，远端展示最近同步状态。提醒需要打开家长端查看。

同步发送设备当日起最多 93 天的每日作答统计、匿名档案及班级代号、使用时长和远程管控设置。新版设备与中继还支持按天同步绘本首次完成页数和笔画首次完成字数。网页、小程序和 PDF 报告按已有授权与所选周期显示，家庭合并报告按关联设备累计。关联设备尚未提供此项统计时，已收到的报告会标明覆盖不全。安全接管只发送一个随机事件编号、触发及恢复时间和设备暂停状态。真实档案称呼、生物特征、原始音视频、对话文本和家长验证码留在设备本机。停用档案会在下次成功同步时移除其远程统计。

微信端使用 `miniprogram/` 作为原生小程序项目。正式调试时，将测试占位 AppID 换成已注册的项目 AppID，并在小程序管理后台为 API 请求和 PDF 下载配置同步服务的 HTTPS 域名。登录时填写该站点和分发给家长或教师的连接密钥。[小程序网络与证书配置](https://www.tencentcloud.com/zh/document/product/1219/61745)

### 轮换连接凭据

使用同一个服务命令前缀，子命令改为 `rotate --device-id 设备编号 --role guardian --out 新密钥文件`。角色可用 `guardian`、`teacher` 或 `device`。轮换设备凭据前先更新设备和中继软件，然后在中继主机运行：

```sh
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  rotate --device-id 设备编号 --role device --out "$relay_dir/device-rotated.json"
```

旧版签发的设备第一次轮换时，额外指定 `--previous-device-credentials /私有目录/原设备文件.json`，用于继承原儿童和班级代号。成功签发后，旧凭据立即失效。把新文件放到设备的私有目录，更新 `DESKTOPCAT_REMOTE_CREDENTIALS` 并重启设备。原有家庭档案关联、联合班级授权和报告继续使用原代号。若旧版设备的原文件已经遗失，可以按下节撤销旧配对、重新签发并建立授权。

### 退役、丢失和重新配对

先更新并重启中继。设备退役、遗失或转交时，在中继主机上使用签发时的设备编号撤销远程授权。

```sh
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  revoke-device --device-id 设备编号
```

撤销同时使设备、家长和教师的三种凭据失效，清除尚待设备接收的远程设置，并将设备移出家庭和联合班级。家庭端在前台检查安全状态时会刷新失效的设备选择，联合班级报告在下次读取时更新。已同步的旧快照封存在中继的加密数据库。设备本机的学习记录和已生效家长策略继续可用。

撤销后的编号不可再签发凭据。需要重新配对时，用 `provision` 签发新编号和凭据，在设备端更新 `device.json` 路径并重启，再按需添加新的家庭关联或联合班级授权。

如需恢复中继数据库，先在私有网络核对备份以来发生的设备撤销、凭据轮换和家庭及班级授权变更，再对外提供服务。若设备提示策略版本不匹配，优先恢复更新的中继备份。仅有旧备份时，请核对设备上的家长设置，按退役和配对流程为受影响的设备签发新编号及凭据，并重建所需授权。

### 跨设备联合班级

机构管理员可以把多台设备上的指定班级合并为一份周报或月报。每台设备在「成长与家长」管理区显示班级代号，设备编号为配对命令输出的 32 位编号。使用已有加密中继，重复 `--scope` 填写获准合并的设备和班级，最多 16 个范围。

```sh
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  provision-cohort --label "第一教学组" \
  --scope 设备一编号:设备一班级代号 --scope 设备二编号:设备二班级代号 \
  --out "$relay_dir/class-teacher.token"
```

教师在远程网页或小程序使用此连接密钥，查看联合班级的统计、匿名档案和设备同步覆盖情况。不同设备的档案分别计数，同一儿童的跨设备档案尚未合并。管理员可用 `update-cohort --cohort-id 班级编号` 加上完整的新 `--scope` 列表更新范围，或用 `rotate-cohort --cohort-id 班级编号 --out 新密钥文件` 使旧密钥立即失效。班级编号来自 `provision-cohort` 的输出。

### 统一家庭账号

使用同一台 HTTPS 中继为家庭签发一份连接密钥。现有中继数据库在启动时添加家庭账号表，已配对的设备和教师凭据可照常使用。

```sh
.venv-classroom/bin/python -m desktopcat.remote_server \
  --db "$relay_dir/relay.db" --key-file "$relay_dir/database.key" \
  provision-household --label "家庭伙伴" --out "$relay_dir/household.token"
```

1. 在远程网页或小程序用家庭密钥登录。在「家庭设备与儿童档案」逐台提交设备自己的 `guardian.token`。一个设备可加入一个家庭。
2. 为每个孩子创建家庭档案，称呼可以用代号。在每台设备的「成长与家长」管理区选择相应的本机学习档案，记下显示的远程档案代号。
3. 回到远程端，选择儿童和已同步的设备，将代号关联到该儿童。可以为同一位儿童关联多台设备，也可以在同一设备上为不同儿童关联各自的档案。报告按儿童合并作答统计。选定设备后可单独修改它的每日限额与封禁词。

家庭称呼和关联关系保存在中继的加密数据库。本机学习身份、本机掌握模型、任务状态、人脸、声纹与原始对话存放在各设备。需要更换称呼、移出设备或移除家庭档案时使用网页版。解除关联或移除家庭档案会改变合并报告，本机记录继续保留。设备使用新编号重新配对时，家长需要重新关联。持有主机权限的管理员可用 `rotate-household --household-id 家庭编号 --out 新密钥文件` 轮换家庭密钥，家庭编号来自签发命令的输出。

## 端侧表情观察

在项目根目录安装并校验 YuNet 和 MobileFaceNet 权重，然后重启本地服务。

```sh
.venv-classroom/bin/python scripts/prepare_expression.py
```

在「视觉感知」选择「表情观察」并开启摄像头。笔记本或连接机器人摄像头的本机服务在 CPU 上处理画面，只显示当前外观分类。多人入镜、关键点缺失、画面过暗或分类不确定时，界面会提示调整拍摄条件。此模式的表情推理无需录入身份，推理帧和结果只用于当前观察。

使用有授权的标注样本在目标设备评测时，将图片按 `angry`、`disgust`、`fearful`、`happy`、`neutral`、`sad`、`surprised` 子目录归类，再运行下面的命令。总表与 `per_label` 分别给出样本数、覆盖率、全部样本正确率和已分类样本正确率。拒识样本计入 `accuracy_all` 的分母。`missing_labels` 列出没有样本的类别；这些类别的比率显示为 `null`。报告同时给出各类混淆、拒识原因和端到端延迟。申报书的 91% 指标仍需有授权的 3–8 岁样本和目标设备实测。

```sh
.venv-classroom/bin/python scripts/evaluate_expression.py /本机授权评测集
```

表情模型来源及许可见 [OpenCV Zoo 表情识别模型卡](https://huggingface.co/opencv/facial_expression_recognition/blob/main/README.md)。

## 绘本跟读与 AR 笔画

在「启蒙任务 → 绘本跟读」打开《小猫和蓝风筝》。可手动翻页，或用浏览器打印绘本后，将一页底部的标记放进摄像头，页面会自动跳转。点击「朗读本页」或「听跟读句」可听示范。绘本和六类题卡附有普通话音频，部署时保留 `desktopcat/assets/learning-audio/` 即可断网播放。绘本在电脑上也可使用浏览器本机中文音色。播放沿用当前选择的电脑或机器人音频输出。[音频来源与生成方法](desktopcat/assets/learning-audio/README.md)

跟读使用设备上的 Vosk 中文模型。若显示「离线语音未就绪」，在项目根目录使用启动服务的 Python 环境执行以下命令。

```sh
.venv-classroom/bin/python -m pip install -r requirements-classroom.txt
.venv-classroom/bin/python scripts/prepare_speech.py
```

在「启蒙任务 → 笔画练习」可以用鼠标或触屏沿箭头依次描写「一、二、三、十、人、木」。点击「打印 AR 练习卡」，在摄像头中同时露出卡片标记与完整田字格，可让笔顺示范对齐纸面。摄像头取景支持电脑摄像头或已连接的机器人摄像头。[通用规范汉字笔顺规范](https://hudong.moe.gov.cn/jyb_xwfb/moe_2082/siju/yywzxxgls/ztzl_yywzgfbz/202103/t20210318_520473.html)

「打印绘本」和「打印 AR 练习卡」各自在新标签页打开，保留当前学习进度。待「打印」按钮可用后，选择 A4 或 Letter 纸，按实际尺寸（100%）打印，并关闭浏览器的页眉和页脚。预览和打印均使用包内中文字体。

已完成的跟读页和汉字按当前学习档案保存。重新打开后会从该档案第一项未完成的练习继续。描写通过后可点「练习下一个汉字」直接继续。「成长与家长」可以查看首次完成的内容和时间，个人 HTML 或 PDF 周报、月报按所选周期列出对应记录。

## 国家智慧教育平台接入

「成长与家长 → 官方学习资源」可打开国家智慧教育公共服务平台或中小学平台。目录查询需要由合作机构按接入流程申请。审批后，用获准的服务端 IP、应用 ID、应用密钥、接入区域编码、HTTPS 网关和区域查询权限联调。[接入技术说明](https://system.smartedu.cn/npss/standards/83) · [接口规范下载](https://system.smartedu.cn/npss/help/131)

在设备启动环境或 `upload_facial_expression/integrated/server/.env` 填写以下设置后重启。密钥文件放在仓库之外，在 macOS 或 Linux 上仅允许当前服务用户读取，例如权限 `0600`。

| 设置 | 填写内容 |
| --- | --- |
| `DESKTOPCAT_SMARTEDU_URL` | 接入方提供的 HTTPS 网关根地址 |
| `DESKTOPCAT_SMARTEDU_APP_ID` | 获准的应用 ID |
| `DESKTOPCAT_SMARTEDU_KEY_FILE` | 只含应用密钥的本机文件路径 |
| `DESKTOPCAT_SMARTEDU_SYS_CODE` | 获准的接入编码，国家级为 `0`，其他为六位行政编码 |
| `DESKTOPCAT_SMARTEDU_CA_FILE` | 可选，机构专用 CA 证书文件。留空时使用系统信任库 |

验证设备管理身份后，进入「智慧教育区域目录」。输入 `0` 可查最高级区域，再选择结果中的「查询下级」，或直接输入六位区域编码。服务只发送机构鉴权信息、区域编码和分页参数。公开 v1.3 文档的区域查询已通过本地 HTTPS 联调。正式网关、IP 白名单和接口权限仍待获准后验收。

## 桌面定位与地图

打开「硬件调试 → 桌面定位与地图」。按实际大小打印棋盘，用尺确认棋盘每格 20 毫米。选择笔记本媒体或连接机器人，开启定位相机。棋盘完整入镜时，从多个倾角、距离和画面位置采集至少 8 张，计算标定。换相机、改变取景分辨率或调整镜头后需重新标定。

选择「平面地标」时，按实际大小打印地标并确认黑边外侧 60 毫米。把 30 号和其他地标平贴在同一平面并固定。开始时先让 30 号入镜，再让新地标与已建图地标同时出现在画面中。地图显示相机平面坐标、轨迹和到目标地标的直线距离。遮挡后可通过任一已建图地标恢复定位。保存的 JSON 只含标定参数和地标坐标，可以在相同相机、地标布局和分辨率下导入。[OpenCV ArUco](https://docs.opencv.org/4.13.0/d9/d6a/group__aruco.html)

选择「无标记视觉」时，对准有纹理的静止场景，缓慢横移相机，同时保持两次取景部分重叠。初始化后可在 XZ 和 XY 视图查看轨迹与稀疏三维点。遮挡时隐藏当前位姿并断开轨迹，回到已建图视野可尝试重定位。单目模式以首个相机坐标系为基准，初始移动距离定义为一个相对单位。原始图像只用于当次计算，定位用的特征描述符只保存在本机会话内存中。[OpenCV 相机标定和三维重建](https://legacy-docs.opencv.org/4.x/d9/d0c/group__calib3d.html)

需要按米查看时，在完成初始建图后点击「暂停定位」。保持相机开启，把黑边外侧为 60 毫米的 30 号地标固定在场景中。先点「用 30 号地标校准米制」，再横移相机并保持场景部分重叠，确认同一地标完整入镜后点「采集第二个位置」。校准成功后可继续定位，导出的轨迹与稀疏点 JSON 中 `unit` 为 `m`。坐标原点和方向仍沿用首个相机。尺度保存在当前视觉地图会话中。

已用已知几何的生成画面及浏览器虚拟相机验证标定、两种建图方式、遮挡恢复和导出。另对 TUM Freiburg 1 相机序列每隔 6 帧取一帧，只输入 RGB 与公开相机内参。误差只统计成功定位且有动作捕捉真值的帧。位姿估计完成后，用真值对齐比例、旋转和平移再计算轨迹误差。两段序列用于调试与复测。[TUM 数据与下载](https://webshare.cvg.cit.tum.de/g/rgbd/dataset/) · [TUM 标定与测量方法](https://cvg.cit.tum.de/_media/spezial/bib/sturm12iros.pdf)

| 序列 | 原始 RGB 定位覆盖 / 轨迹 RMSE | JPEG 质量 82 定位覆盖 / 轨迹 RMSE |
| --- | --- | --- |
| `freiburg1_xyz` | 129/133 帧 / 4.9 厘米 | 130/133 帧 / 4.6 厘米 |
| `freiburg1_desk` | 77/103 帧 / 17.0 厘米 | 77/103 帧 / 13.2 厘米 |

将两段官方归档解压后，可在项目根目录执行下列命令。去掉 `--jpeg-quality 82` 可复测原始 RGB。米制校准已用含 60 毫米地标的生成场景和浏览器虚拟相机验证。样机实距、移动底盘和实机避障仍需单独验收。

```sh
python -m scripts.evaluate_visual_map --jpeg-quality 82 \
  /数据路径/rgbd_dataset_freiburg1_xyz /数据路径/rgbd_dataset_freiburg1_desk
```

### 深度障碍地图与路线预演

在「桌面定位与地图」完成或导入相机标定，展开「深度障碍地图与路线预演」。上传同一时刻的彩色 JPEG 和已与它逐像素配准的 16 位灰度 PNG。两张图的分辨率应与标定一致。彩色图内需完整看到平贴且固定在地面的 30 号地标。根据深度相机的格式填写每米对应的数值，例如毫米深度填 `1000`，TUM 原始深度填 `5000`。[TUM 深度文件格式](https://cvg.cit.tum.de/data/datasets/rgbd-dataset/file_formats)

地图覆盖地标周围 2.4 × 2.4 米，每格 5 厘米。可以从其他位置上传同一静止场景的图像补充观测。场景或地标位置变化后，先清空障碍地图。依次选择起点和终点，输入预演净距后点击「预演路线」。规划只经过已观测地面，把障碍和未知区都视为不可通行。地图保存在当前会话内，关闭后可用相同图像重建。路线预演在网页中显示，样机传感器和底盘执行仍待实地验证。

## 可见光与近红外配准

打开「硬件调试 → 可见光与近红外配准」。各选一张来自对应相机的同场景图像。支持 JPEG、PNG 和单帧 TIFF，每张最多 6 MB。视角和取景范围接近时可自动对齐。成功后可查看可见光、对齐后的近红外和橙色边缘叠加，并保存叠加图。结构不足或对应过少时会提示重拍，旧结果随即隐藏。

安装本机场景模型后，配准通过且两个波段预测一致、评分达到阈值时，页面会显示乡村、田野、森林、室内、山地、历史建筑、街道、城市景观或水域。模型只能在这九类中判断，遇到低评分或预测分歧时会提示无法确定。没有安装模型时，配准与叠加仍可使用。

EPFL 预览归档的 477 对图像按同类相邻文件分组，划分为 277 对训练、108 对验证和 92 对保留测试。固定 ResNet-18 特征，使用可见光和近红外的配对标签训练分类层。保留测试中，近红外单波段正确数从仅用可见光训练时的 63/92 增至 71/92。双波段融合在两种训练方法下均为 75/92。经过实际配准和拒识流程后，91 对通过配准，75 对显示标签，其中 66 对正确。额外 9 组跨类别错配均被配准拒绝。[EPFL RGB-NIR Scene Dataset](https://www.epfl.ch/labs/ivrl/research/downloads/rgb-nir-scene-dataset/) · [ONNX Model Zoo ResNet-18](https://huggingface.co/onnxmodelzoo/resnet18-v2-7)

另一组配准测试对 9 个场景施加已知的旋转、平移和缩放。8 对通过，按四角与中心计算的变换误差中位数为 2.83 像素。两组结果均来自公开图像，机身传感器实况和新场景仍需验收。

在项目根目录激活本地服务使用的 Python 环境，下载公开归档和固定版本的模型，再执行训练。脚本在两级评测达标后将模型安装到 `.models/spectral-scene`。逐样本结果见同目录的 `assessment.json`。若已打开本地服务，重启后加载新模型。

```sh
scene_inputs=$(mktemp -d)
curl -fL 'https://www.epfl.ch/labs/ivrl/wp-content/uploads/2018/08/nirscene0.zip' -o "$scene_inputs/nirscene0.zip"
curl -fL 'https://huggingface.co/onnxmodelzoo/resnet18-v2-7/resolve/0b071fb1cd97fc8f111036e48844b63dc480d5a2/resnet18-v2-7.onnx' -o "$scene_inputs/resnet18.onnx"
python -m scripts.train_spectral_scene "$scene_inputs/nirscene0.zip" "$scene_inputs/resnet18.onnx"
```

## 已泄露密钥

此前硬编码的密钥已出现在 Git 历史中。删除当前文件中的值不等于撤销密钥，也不会删除旧提交、其他克隆或 fork 中的副本。请到阿里云 DashScope 控制台撤销/轮换已公开的密钥，再手动填写新密钥。

本次源码修复不强制重写历史。历史清理涉及提交 SHA 改写、分支/标签强推和协作者重新同步，需单独安排；即使清理历史也必须撤销旧密钥。
