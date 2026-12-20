# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage Windows notices and downloadable source materials from the build environment."""
import hashlib
import http.client
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "build-assets" / "sources"
STAGE = ROOT / "build-assets" / "legal"
DIST = ROOT / "dist"
# Version, upstream LAME SHA-256 (lameenc CMakeLists.txt), wrapper tag archive SHA-256.
LAME = {
    "1.8.4": ("3.100", "ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e",
              "70c7a23830c98139f2b8e2ebdd56990b3e8e50bb8eaf22daa7b8861b1f6bffcb"),
    "1.9.0": ("4.0", "3df5124d5ad3a98312ffd7ba6a9b36230e4f8a3e66d3ce0f425e336c32d216eb",
              "1d96b6d818d00d5d479ecfc01c8939f3fde1ee002a133577d6f42354181044f7"),
}


def packages():
    pending = ["setuptools"]
    # PyInstaller's optional imports may include these in a local developer build.
    for optional in ("Pillow", "PyYAML"):
        try:
            metadata.version(optional)
        except metadata.PackageNotFoundError:
            continue
        pending.append(optional)
    for file in ("requirements.txt", "requirements-dev.txt"):
        pending.extend(Requirement(line).name for line in (ROOT / file).read_text().splitlines()
                       if line.strip() and not line.startswith(("#", "-")))
    found = {}
    while pending:
        name = canonicalize_name(pending.pop())
        if name in found:
            continue
        dist = found[name] = metadata.distribution(name)
        for dep in map(Requirement, dist.requires or ()):
            if dep.marker is None or dep.marker.evaluate():
                pending.append(dep.name)
    return dict(sorted(found.items()))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(url, digest):
    path = CACHE / url.rsplit("/", 1)[1]
    if "codeload.github.com" in url:
        path = CACHE / f"lameenc-{path.name[1:]}.tar.gz"
    if path.exists() and sha(path) == digest:
        return path
    tmp = path.with_suffix(".part")
    tmp.write_bytes(b"")
    for attempt in range(4):
        try:
            size = tmp.stat().st_size if tmp.exists() else 0
            request = urllib.request.Request(url, headers={"Range": f"bytes={size}-"})
            with urllib.request.urlopen(request, timeout=45) as result:
                with tmp.open("ab" if result.status == 206 else "wb") as out:
                    shutil.copyfileobj(result, out)
            if sha(tmp) == digest:
                tmp.replace(path)
                return path
        except (OSError, http.client.IncompleteRead):
            if attempt == 3:
                raise
    raise ValueError(f"Source checksum mismatch: {url}")


def source_files(versions):
    for name in ("edge-tts", "pygame", "certifi"):
        url = f"https://pypi.org/pypi/{name}/{versions[name]}/json"
        with urllib.request.urlopen(url, timeout=30) as response:
            item = next(x for x in json.load(response)["urls"] if x["packagetype"] == "sdist")
        yield name, download(item["url"], item["digests"]["sha256"]), item["url"]
    wrapper = versions["lameenc"]
    if wrapper not in LAME:
        raise ValueError(f"Review lameenc {wrapper} and its LAME source before releasing")
    version, lib_hash, wrapper_hash = LAME[wrapper]
    url = f"https://codeload.github.com/chrisstaite/lameenc/tar.gz/refs/tags/v{wrapper}"
    yield "lameenc", download(url, wrapper_hash), url
    url = f"https://downloads.sourceforge.net/project/lame/lame/{version}/lame-{version}.tar.gz"
    yield "lame", download(url, lib_hash), url


def collect(folder, dists, sources):
    for filename in ("LICENSE", "NOTICE", "COPYRIGHT.md", "BUILDING.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / filename, folder / filename)
    licenses = folder / "licenses"
    shutil.copytree(ROOT / "licenses", licenses)
    python = Path(sys.base_prefix)
    shutil.copyfile(python / "LICENSE.txt", licenses / "Python.LICENSE.txt")
    shutil.copyfile(python / "tcl/tk8.6/license.terms", licenses / "Tk.LICENSE.txt")
    for name, dist in dists.items():
        for entry in dist.files or ():
            if not entry.parts[0].endswith(".dist-info"):
                continue
            if not entry.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "COPYRIGHT", "GPL-")):
                continue
            dest = licenses.joinpath(name, *entry.parts[1:])
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(entry), dest)
        if name not in {"pygame", "sherpa-onnx-core"} and not (licenses / name).exists():
            raise ValueError(f"Check license files for {name} {dist.version}")
    for name, archive, _ in sources:
        if name not in {"pygame", "lame", "edge-tts"}:
            continue
        with tarfile.open(archive) as tar:
            for member in tar:
                if not member.isfile():
                    continue
                relative = member.name.partition("/")[2]
                if name == "edge-tts" and relative == "LICENSE":
                    if tar.extractfile(member).read().splitlines() != (licenses / "edge-tts.LICENSE.txt").read_bytes().splitlines():
                        raise ValueError("Review and update the tracked edge-tts license")
                if ((name == "pygame" and (relative == "docs/LGPL.txt" or relative.startswith("docs/licenses/")))
                        or (name == "lame" and relative in {"COPYING", "LICENSE"})):
                    dest = licenses / name / Path(relative).name
                    dest.parent.mkdir(exist_ok=True)
                    dest.write_bytes(tar.extractfile(member).read())
    for filename in ("pygame/LGPL.txt", "lame/COPYING", "lame/LICENSE"):
        if not (licenses / filename).is_file():
            raise ValueError(f"Missing {filename}")


def main():
    CACHE.mkdir(exist_ok=True, parents=True)
    DIST.mkdir(exist_ok=True)
    dists = packages()
    versions = {name: dist.version for name, dist in dists.items()}
    sources = list(source_files(versions))
    with tempfile.TemporaryDirectory(dir=CACHE.parent) as tmp:
        folder = Path(tmp)
        collect(folder, dists, sources)
        (folder / "VERSIONS.txt").write_text(
            f"# Python {sys.version.split()[0]}\n" +
            "".join(f"{name}=={v}\n" for name, v in versions.items()), encoding="utf-8")
        (folder / "SOURCES.txt").write_text(
            "".join(f"{sha(path)}  {path.name}  {url}\n" for _, path, url in sources), encoding="utf-8")
        if STAGE.resolve() != ROOT / "build-assets" / "legal":
            raise ValueError("Refusing to overwrite a redirected notice directory")
        if STAGE.exists():
            if not (STAGE / "SOURCES.txt").is_file():
                raise ValueError("Refusing to replace an unknown notice directory")
            shutil.rmtree(STAGE)
        shutil.copytree(folder, STAGE)
    shutil.make_archive(str(DIST / "Third-Party-Licenses"), "zip", STAGE)
    with zipfile.ZipFile(DIST / "Source-Materials.zip", "w", zipfile.ZIP_DEFLATED) as out:
        for _, path, _ in sources:
            out.write(path, "sources/" + path.name, compress_type=zipfile.ZIP_STORED)
        for path in STAGE.rglob("*"):
            if path.is_file():
                out.write(path, "build-assets/legal/" + path.relative_to(STAGE).as_posix())
        for pattern in ("app.py", "batch_text_config.py", "local_tts.py", "network_tts.py", "page_import.py",
                        "text_utils.py", "tts_engine.py", "update_checker.py", "voice_catalog.py", "voice_favorites.py",
                        "voice_groups.py", "voice_picker.py", "requirements.txt", "requirements-dev.txt",
                        "scripts/*.py", "scripts/*.ps1", "installer/*.iss",
                        "installer/Languages/*.isl", "assets/app.ico", "build_release.bat", "version_info.txt",
                        "LICENSE*", "NOTICE", "COPYRIGHT.md", "TRADEMARKS.md", "RELEASE_VERIFICATION.md",
                        "BUILDING.md", "THIRD_PARTY_NOTICES.md", "licenses/*.txt", ".github/workflows/build-release.yml",
                        "tests/*.py"):
            for path in ROOT.glob(pattern):
                out.write(path, path.relative_to(ROOT))
    print(f"Staged {len(versions)} package records and {len(sources)} source archives.")


if __name__ == "__main__":
    main()
