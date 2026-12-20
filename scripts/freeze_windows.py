# SPDX-License-Identifier: GPL-3.0-or-later
"""Freeze the current environment as-is, including the prepared notices."""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def freeze(portable):
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "licenses/edge-tts.LICENSE.txt",
                 "licenses/pygame/LGPL.txt", "licenses/lame/COPYING", "BUILDING.md", "VERSIONS.txt"):
        if not (ROOT / "build-assets/legal" / name).is_file():
            raise FileNotFoundError(f"Missing {name}: prepare notices or extract Source-Materials.zip")
    args = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--onefile" if portable else "--onedir",
        "--name", "EdgeTTSGui-Portable" if portable else "EdgeTTSGui",
        "--icon", "assets/app.ico", "--version-file", "version_info.txt",
        "--add-data", "assets/app.ico;assets", "--add-data", "build-assets/legal;legal",
        "--collect-all", "tkinterdnd2", "--collect-all", "sherpa_onnx",
    ]
    if not portable:
        args += ["--add-data", "vendor/models/kokoro-v1.1-zh;models/kokoro-v1.1-zh"]
    for module in ("docx", "pypdf", "miniaudio", "lameenc", "cffi", "_cffi_backend"):
        args += ["--hidden-import", module]
    subprocess.run([*args, "app.py"], cwd=ROOT, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("directory", "portable"))
    freeze(parser.parse_args().mode == "portable")
