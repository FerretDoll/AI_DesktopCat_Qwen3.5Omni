# 成长报告内置字体

`NotoSansSC-Regular.ttf` 是 Noto Sans CJK 2.004 发布版中简体中文 TrueType 变体的静态 400 字重。项目用 FontTools 4.69.1 固化了字重和字体名称，保留 Unicode 字形，供 ReportLab 在离线环境嵌入。与字体一并分发的 `OFL.txt` 保留版权声明及 SIL Open Font License 1.1 全文。[上游发布版](https://github.com/notofonts/noto-cjk/releases/tag/Sans2.004) · [字体许可证来源](https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/OFL.txt)

原始字体 SHA-256 为 `d68bafcb48a2707749396aa12bbbd833cb70401f3a9a689fd2902c7e0d295964`，此目录静态文件为 `ee0196181d143544016fdae98b4fa83db18536c249068fec361c5a60ef3d9fb7`。

```sh
curl -fL 'https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/Sans/Variable/TTF/Subset/NotoSansSC-VF.ttf' -o NotoSansSC-VF.ttf
printf '%s  %s\n' d68bafcb48a2707749396aa12bbbd833cb70401f3a9a689fd2902c7e0d295964 NotoSansSC-VF.ttf | shasum -a 256 -c -
python - <<'PY'
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

with TTFont('NotoSansSC-VF.ttf', recalcTimestamp=False) as font:
    instantiateVariableFont(font, {'wght': 400}, inplace=True, updateFontNames=True)
    font.save('NotoSansSC-Regular.ttf')
PY
```
