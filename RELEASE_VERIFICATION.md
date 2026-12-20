# Release Verification / 发布校验

发布前检查公开提交说明、更新日志、GitHub Release 和官网：只写与本软件直接相关的变化，不提本地项目或与其他软件、平台的“对齐”；仅在确实支持知名软件或平台且对用户有用时说明具体适配。

## 开发开始前

每次开始开发和打包前，先运行以下命令，确认项目固定的 `edge-tts`
版本仍是 PyPI 最新正式版，且本机环境与固定版本一致：

```powershell
py -3 -m scripts.check_edge_tts
.\.venv\Scripts\python.exe -m scripts.check_edge_tts --installed
```

若 PyPI 已发布新版，先更新 `requirements.txt`、安装依赖并运行全套
微软在线合成冒烟检查，再继续开发。检查覆盖短篇中英文、多段长文和连续
合成，记录首次音频等待、自动重试及 HTTP 429 情况：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m scripts.smoke_edge_tts
```

只有在线合成检查通过后才能继续版本流程。每次依赖升级都必须重建经典版
和 WebView2 安装包，并在各自正式构建后同步官网版本、下载文件及 SHA256。

每个正式 Release 都会生成 `SHA256SUMS.txt`。它用于确认下载到的文件
没有被替换或损坏，也方便用户区分官方构建和第三方重新打包。

## 下载后校验

Windows PowerShell：

```powershell
Get-FileHash .\EdgeTTSGui-Setup.exe -Algorithm SHA256
Get-FileHash .\EdgeTTSGui-Portable.exe -Algorithm SHA256
Get-FileHash .\Third-Party-Licenses.zip -Algorithm SHA256
Get-FileHash .\Source-Materials.zip -Algorithm SHA256
```

把结果与 Release 中的 `SHA256SUMS.txt` 对照。大小写不敏感，但哈希值
必须完全一致。

## 第三方许可与源码

对采用新发布流程的版本，确认安装版和便携版的“许可证与源码”入口能打开
`legal` 目录，并能查阅 `NOTICE`、`THIRD_PARTY_NOTICES.md`、`LICENSE`、
`licenses/`、`SOURCES.txt`、`VERSIONS.txt` 和 `BUILDING.md`。便携版退出时
会清理临时目录，需要保留副本时请下载 `Third-Party-Licenses.zip`。

核对原生 DLL、字体、模型和构建日志；升级依赖时复核内嵌库版本、许可和补丁。
从 `Source-Materials.zip` 解压后按 [BUILDING.md](BUILDING.md) 验证可替换库并
重新打包。官网及镜像发布二进制时，在下载处同时给出同版两个 ZIP 的链接。
旧版本应单独按历史构建记录匹配，不要把新版附件标成旧版源码。

## GitHub 构建来源证明

GitHub Actions 发布会为构建产物生成 build provenance attestation。
这表示文件由本仓库的 GitHub Actions 工作流构建，并记录对应的提交和
工作流信息。它不等同于 Windows Authenticode 代码签名，但比单独发布
一个 EXE 更容易核验来源。

查看仓库的 attestations：
https://github.com/JJosephph/ms-edge-tts-gui/attestations

## 为什么还需要代码签名

Authenticode 代码签名需要单独购买 Windows 代码签名证书，并在 GitHub
Secrets 中配置证书和密码。没有证书时，本项目先提供哈希和 GitHub 构建
来源证明；以后取得证书后，可以在发布流程中增加签名步骤。
