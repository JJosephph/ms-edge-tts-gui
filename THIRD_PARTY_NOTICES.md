# 第三方软件与源码 / Third-party software and source

EdgeTTSGUI 经典版的自有代码按 [GPL-3.0-or-later](LICENSE) 发布，无担保，允许按许可修改、再分发。第三方作品保留各自许可与版权。以下说明不增加任何限制。

**本程序及其在线语音功能使用 [edge-tts](https://github.com/rany2/edge-tts)（rany 和贡献者）。该库及其使用受 GNU LGPL 第 3 版约束，只有 `edge_tts/srt.py` 适用 MIT。** 字幕模块 Copyright (c) 2014–2023 Christopher Down、Copyright (c) 2025– rany。见 [LGPLv3 与 MIT 原文](licenses/edge-tts.LICENSE.txt) 和 [GPLv3 原文](LICENSE)。GUI 在检测到旧语音服务地址时会在运行期间设置连接地址，未因此改写上游发行源文件。

This application uses edge-tts (LGPL-3.0-only, except its MIT subtitle module), pygame (LGPL 2.1), lameenc (LGPL 3 or later) and LAME (GNU Library GPL, see COPYING and source headers). Modification and reverse engineering for debugging library modifications are permitted. See [BUILDING.md](BUILDING.md) for the source and how to rebuild with a modified library. This software is distributed without warranty.

| 组件 / Component | 归属及适用说明 / Attribution and terms |
|---|---|
| [pygame](https://github.com/pygame/pygame) | Pete Shinners (Copyright 2000–2001) and pygame contributors. LGPL 2.1；音视频组件另见 pygame/docs/licenses。FreeSans Bold：Copyright 2002 Free Software Foundation，字体标注 GNU GPL。 |
| [lameenc](https://github.com/chrisstaite/lameenc) / [LAME](https://lame.sourceforge.io/) | Chris Staite；LAME MP3 encoder：Mark Taylor、Takehiro Tominaga、Robert Hegemann、Gabriel Bouvigne、Alexander Leidinger 等。Windows 构建包含 LAME，保留其 LICENSE、COPYING 及包装层构建补丁。 |
| [certifi](https://github.com/certifi/python-certifi) | Mozilla CA bundle，适用 [MPL 2.0](https://www.mozilla.org/MPL/2.0/)。对应源码随版本源码附件提供。 |
| [安装器简体中文翻译](https://github.com/kira-96/Inno-Setup-Chinese-Simplified-Translation) | `installer/Languages/ChineseSimplified.isl`，Copyright (c) 2019 - 2020 kirakira，[MIT](licenses/ChineseSimplified.isl.LICENSE.txt)。 |
| Python、Tcl/Tk、TkDND、PyInstaller | 见随包许可和 TkDND 脚本内声明。使用标准 CPython 运行时及部分标准库，未修改解释器源码。PyInstaller 引导程序适用其 Bootloader Exception；运行钩子适用 Apache-2.0。 |
| CustomTkinter、Roboto | Roboto Regular / Medium：Copyright 2011 Google Inc.，Apache-2.0。字体不因所在包的许可而改变授权。 |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、[ONNX Runtime](https://github.com/microsoft/onnxruntime) | sherpa-onnx Apache-2.0；ONNX Runtime 1.28.2，[Microsoft MIT](licenses/ONNXRuntime.LICENSE.txt) 和[第三方声明](licenses/ONNXRuntime.ThirdPartyNotices.txt)。 |
| [Kokoro v1.1-zh](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) | hexgrad 及贡献者，Apache-2.0。来自 [k2-fsa 的 int8 转换包](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models)，保留模型、声音、规则、词典和 LICENSE，去掉未使用的 espeak-ng-data、dict、英式词典和 README。安装版内置，便携版可选下载。 |

Windows 包内的 `VERSIONS.txt` 记录构建环境版本，`licenses/` 保存各发行包的许可和适用通知。目录可能包含构建工具及未启用的可选组件的声明。许可不授予对第三方在线服务的额外权利。

For Windows builds, open **Licenses** in the footer. The folder contains the license texts, notices, `VERSIONS.txt` and source instructions. Some notices also cover build tools or optional components.
