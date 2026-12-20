# 取得源码与替换库 / Source and relinking

从[经典版 Releases](https://github.com/JJosephph/ms-edge-tts-gui/releases) 选择**与程序相同版本**的标签。提供本流程附件的版本请下载 `Source-Materials.zip`，解压到可写目录。应用源码、构建脚本和编译时的 `build-assets/legal/` 均在其中，`sources/` 含 edge-tts、pygame、lameenc、LAME 和 certifi 源档；`build-assets/legal/SOURCES.txt` 记录 SHA-256 及来源。`Third-Party-Licenses.zip` 可另行下载。旧版仅有 GitHub 自动生成的源码包时，其中没有上述依赖源档。

Get `Source-Materials.zip` from the **matching** [classic release](https://github.com/JJosephph/ms-edge-tts-gui/releases). Extract it and run the commands below in that folder. `build-assets/legal/VERSIONS.txt` lists the Python and package versions. `sources/` contains library sources, including the LAME encoder and wrapper build patches. License texts and notices are in `build-assets/legal/`. GitHub's automatic source snapshot alone omits these dependencies.

## Windows x64：独立重建 / Independent rebuild

使用 `VERSIONS.txt` 第一行所列 Python 3.11 x64（含 Tcl/Tk、pip）。以下为 PowerShell 命令，依赖可从 PyPI 安装。若已有对应 wheel 缓存，可给 pip 加 `--no-index --find-links <目录>`。在源码附件根目录执行：

```powershell
py -3.11 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r build-assets/legal/VERSIONS.txt
Get-ChildItem sources/*.tar.gz | ForEach-Object { tar -xf $_.FullName -C sources }
```

编辑 `sources/edge_tts-*/src/edge_tts/`。然后安装修改版，或者将修改后的 `edge_tts` 目录直接复制到 `app.py` 同级。不要再执行会覆盖修改的依赖安装步骤。

Edit the extracted `edge_tts` sources. Install the modified package as below, or copy the modified `src/edge_tts` directory next to `app.py`. Do not reinstall the original wheel afterwards.

```powershell
$edge = Get-ChildItem sources -Directory -Filter "edge_tts-*" | Select-Object -First 1
& $python -m pip install --no-deps --force-reinstall $edge.FullName
& $python -c "import edge_tts; print(edge_tts.__file__)"
& $python -m scripts.freeze_windows portable
```

结果：`dist/EdgeTTSGui-Portable.exe`。此命令不查询 PyPI 最新版本，不更新库，不做在线合成测试，也无需安装器、微软账户或签名密钥。对库做可观察的兼容修改，运行新程序验证修改生效。重新分发修改版时，标明改动及日期，并更新声明和对应源码，勿沿用原版来源记录冒充修改后的版本。

The freeze command uses the active environment as-is. It skips release checks and does not overwrite your edits. Run `dist/EdgeTTSGui-Portable.exe` to test your change. Update the notices, modification dates and source materials before redistributing a modified build.

**原生库 / Native libraries.** pygame 参见[Windows 编译说明](https://www.pygame.org/wiki/CompileWindows)，需匹配的 MSVC、SDL2 和相关开发库。lameenc 使用 MSVC、CMake 和 Windows SDK；参照解压的 `CMakeLists.txt`、`patch-lame.cmake`、`setup.py` 和 `.github/workflows`。若修改 LAME，先将 CMake `URL` 指到修改后源档的 `file:///` 路径，同步更新 `URL_HASH`，保留适用的补丁或按改动调整；编译后用 `pip install --no-deps --force-reinstall <修改版 wheel 路径>` 替换，再运行冻结命令。certifi 也可从解压目录重新安装。

For pygame use the Windows build instructions above. For lameenc use the supplied wrapper build files with CMake, MSVC and the Windows SDK. To replace LAME, point the CMake URL at your source tarball, update its hash, review the patches, build the wrapper wheel, install it with `--force-reinstall --no-deps`, then freeze again.

**可选安装版 / Optional installer.** 先运行以下命令准备模型（脚本含下载地址和 SHA-256，也可预置到 `build-assets/`），再用 Inno Setup 6 编译。若从 Git 标签构建且没有 `build-assets/legal/`，在替换库之前先安装 `requirements-dev.txt` 并执行 `python -m scripts.prepare_notices` 生成材料。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/prepare_model.ps1
& $python -m scripts.freeze_windows directory
& iscc installer/EdgeTTSGui.iss
```
