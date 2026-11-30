# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare the project's exact edge-tts pin with the current PyPI release."""

import argparse
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import re
import sys
from urllib.request import urlopen


REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"
PYPI_URL = "https://pypi.org/pypi/edge-tts/json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", help="also check the active environment")
    args = parser.parse_args()

    try:
        match = re.search(r"(?m)^edge-tts==([0-9]+(?:\.[0-9]+)+)\s*$", REQUIREMENTS.read_text(encoding="utf-8"))
        if match is None:
            raise ValueError("requirements.txt must pin edge-tts with ==")
        pinned = match[1]
        with urlopen(PYPI_URL, timeout=15) as response:
            release = json.load(response)
        latest = release["info"]["version"]
        if not any(not asset["yanked"] for asset in release["urls"]):
            raise ValueError(f"PyPI has no active distribution for {latest}")
        print(f"edge-tts pinned: {pinned}; PyPI: {latest}", flush=True)
        if pinned != latest:
            raise ValueError("edge-tts differs from PyPI. Review the release, update the pin and test synthesis.")
        if args.installed:
            installed = version("edge-tts")
            if installed != pinned:
                raise ValueError(f"installed edge-tts {installed} does not match the pin {pinned}")
    except (OSError, ValueError, KeyError, PackageNotFoundError) as exc:
        print(f"edge-tts check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
