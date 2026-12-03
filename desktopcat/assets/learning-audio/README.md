# 教学普通话音频

`mandarin.zip` 包含绘本和启蒙题卡的合成普通话示范。音频源自项目内固定的故事、题目、审核提示和反馈文案。每个 WAV 使用 16 kHz、16 位 PCM 单声道，文件名为对应文案 UTF-8 字节的 SHA-256。运行时直接读取 WAV。绘本页面仍可使用浏览器的本机中文音色。

生成使用 Kokoro 82M v1.1 中文模型的 Sherpa-ONNX int8 转换，音色为 `zf_001`，速率为 0.91。上游模型声明 Apache 2.0 许可，旁附其许可文本。[模型与语料说明](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) · [Sherpa-ONNX 模型说明](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html)

更新题卡或绘本时，可在已安装项目依赖的 Python 3.12 环境重新生成。

```sh
python -m pip install sherpa-onnx==1.13.8 scipy==1.16.3
curl -fL 'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_1.tar.bz2' -o kokoro.tar.bz2
printf '%s  %s\n' 259c9c8bc906d6078e4e0570421885dabb68b539c2f970fcbb890a58eeaf3e9c kokoro.tar.bz2 | shasum -a 256 -c -
tar -xjf kokoro.tar.bz2
python -m scripts.render_learning_audio kokoro-int8-multi-lang-v1_1
```
