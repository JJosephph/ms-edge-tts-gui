# -*- coding: utf-8 -*-
# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional network provider for popular short-video voices.

The source is deliberately separate from Edge and Kokoro.  It supports a
public Manbo endpoint, Edge-backed aliases, and Fish Audio community models.
The public Fish catalogue does not grant redistribution rights, so the
application stores only a user's API key and model reference IDs.  It never
downloads or bundles third-party voice weights.
"""

from __future__ import annotations

import base64
import ctypes
import asyncio
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


PROVIDER_NETWORK = "network"
FISH_API_URL = "https://api.fish.audio/v1/tts"
MANBO_API_URL = "https://api.milorapart.top/apis/mbAIsc"
FISH_KEY_ENV = "FISH_AUDIO_API_KEY"
NETWORK_SETTINGS_FILE = (
    Path(os.environ.get("APPDATA", Path.home())) / "EdgeTTSGui" / "network.json"
)


@dataclass(frozen=True)
class NetworkVoice:
    code: str
    reference_id: str
    name_zh: str
    name_en: str
    gender: str
    style_zh: str
    style_en: str
    aliases: tuple[str, ...] = ()
    backend: str = "fish"
    backend_voice: str = ""
    approximate: bool = False

    def catalog_entry(self) -> dict:
        return {
            "ShortName": self.code,
            "FriendlyName": self.name_zh,
            "Gender": self.gender,
            "Locale": "zh-CN",
            "EdgeLocale": "zh-CN",
            "VoiceGroups": ["zh"],
            "Provider": PROVIDER_NETWORK,
            "ReferenceId": self.reference_id,
            "Backend": self.backend,
            "BackendVoice": self.backend_voice,
            "Approximate": self.approximate,
            "Style": self.style_zh,
            "Aliases": list(self.aliases),
        }


# Verified through the public Fish Audio model catalogue on 2026-11-17.
# These are community models.  Their public visibility is not a commercial
# licence, and several are character or creator impersonations.
NETWORK_VOICES = (
    NetworkVoice(
        "fish_xiaochen_classic",
        "2a6ffca9f2de48d5a1688d2e407b9b83",
        "晓晨经典",
        "Xiaochen Classic",
        "Female",
        "网络近似 · 小说配音",
        "Community approximation · fiction",
        approximate=True,
    ),
    NetworkVoice(
        "fish_manbo_story",
        "3ff83a3486b14294a065ebe3c9dd9f59",
        "曼波讲故事",
        "Manbo Storyteller",
        "Female",
        "轻柔叙事",
        "Soft narration",
        backend="manbo",
    ),
    NetworkVoice(
        "fish_youth_yunxi",
        "zh-CN-YunxiNeural",
        "少年云希",
        "Youth Yunxi",
        "Male",
        "年轻解说",
        "Youthful narration",
        backend="edge",
        backend_voice="zh-CN-YunxiNeural",
    ),
    NetworkVoice(
        "fish_xiaochen_senior",
        "7f92f8afb8ec43bf81429cc1c9199cb1",
        "晓晨学姐",
        "Xiaochen Senior",
        "Female",
        "网络近似 · 学姐御姐",
        "Community approximation · senior",
        approximate=True,
    ),
    NetworkVoice(
        "fish_tvb_female",
        "94338eba76cb4a5995a6efe98e76dbec",
        "TVB女声",
        "TVB Female",
        "Female",
        "港剧女声",
        "TVB-style female",
    ),
    NetworkVoice(
        "fish_entertainment_bamei",
        "94f0680be06242fa87d55ff939771562",
        "娱乐扒妹",
        "Entertainment Bamei",
        "Female",
        "娱乐解说",
        "Entertainment commentary",
    ),
    NetworkVoice(
        "fish_commentary_xiaoshuai",
        "3746013d295a49279bf5fe612370722c",
        "解说小帅",
        "Commentary Xiaoshuai",
        "Male",
        "影视解说",
        "Movie commentary",
    ),
    NetworkVoice(
        "fish_experienced_commentary",
        "38903ae0a70d41f4b2432067d6fd47ec",
        "阅历感解说",
        "Experienced Commentary",
        "Male",
        "网络近似 · 沉稳历史解说",
        "Community approximation · mature narration",
        approximate=True,
    ),
    NetworkVoice(
        "fish_emperor",
        "5ca2a8c9c14d4b3190f1cb7e58cf723f",
        "皇上",
        "Emperor",
        "Male",
        "古装角色",
        "Historical character",
    ),
    NetworkVoice(
        "fish_real_podcast_female",
        "923cea58c01545a497d4936a36c00214",
        "真人播客女",
        "Real Podcast Female",
        "Female",
        "播客讲解",
        "Podcast narration",
        ("真人博客女",),
    ),
    NetworkVoice(
        "fish_monkey_king",
        "978fdc76881c4b6199faeb1c8b8cc0d7",
        "猴哥",
        "Monkey King",
        "Male",
        "搞怪角色",
        "Playful character",
    ),
)

_VOICES_BY_CODE = {voice.code: voice for voice in NETWORK_VOICES}


def is_network_voice(code: object) -> bool:
    return str(code or "") in _VOICES_BY_CODE


def network_voice(code: object) -> Optional[NetworkVoice]:
    return _VOICES_BY_CODE.get(str(code or ""))


def network_voices(gender: str = "") -> tuple[NetworkVoice, ...]:
    if not gender:
        return NETWORK_VOICES
    return tuple(voice for voice in NETWORK_VOICES if voice.gender == gender)


def network_voice_catalog() -> list[dict]:
    return [voice.catalog_entry() for voice in NETWORK_VOICES]


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _protect_windows(secret: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("安全保存 API Key 目前仅支持 Windows。")
    raw = secret.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw)
    source = _DataBlob(
        len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    target = _DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(source),
        "Fish Audio API key",
        None,
        None,
        None,
        0x1,
        ctypes.byref(target),
    ):
        raise OSError(ctypes.get_last_error(), "无法加密 API Key")
    try:
        encrypted = ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)
    return "dpapi:v1:" + base64.b64encode(encrypted).decode("ascii")


def _unprotect_windows(value: str) -> str:
    if sys.platform != "win32" or not value.startswith("dpapi:v1:"):
        raise ValueError("API Key 保存格式无效")
    encrypted = base64.b64decode(value.removeprefix("dpapi:v1:"))
    buffer = ctypes.create_string_buffer(encrypted)
    source = _DataBlob(
        len(encrypted), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    target = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(target),
    ):
        raise OSError(ctypes.get_last_error(), "无法解密 API Key")
    try:
        return ctypes.string_at(target.pbData, target.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def load_api_key(path: Optional[Path] = None) -> str:
    environment = os.environ.get(FISH_KEY_ENV, "").strip()
    if environment:
        return environment
    target = Path(path) if path is not None else NETWORK_SETTINGS_FILE
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        encrypted = str(payload.get("fish_api_key") or "")
        return _unprotect_windows(encrypted).strip() if encrypted else ""
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
        return ""


def api_key_configured(path: Optional[Path] = None) -> bool:
    return bool(load_api_key(path))


def save_api_key(api_key: str, path: Optional[Path] = None) -> None:
    api_key = str(api_key or "").strip()
    if not api_key:
        clear_api_key(path)
        return
    target = Path(path) if path is not None else NETWORK_SETTINGS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"fish_api_key": _protect_windows(api_key)}
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(temporary, target)


def clear_api_key(path: Optional[Path] = None) -> None:
    target = Path(path) if path is not None else NETWORK_SETTINGS_FILE
    target.unlink(missing_ok=True)


class FishAudioError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def _status_message(status: int, body: str) -> str:
    detail = body.strip()
    if len(detail) > 300:
        detail = detail[:300] + "…"
    if status in (401, 403):
        return "Fish Audio API Key 无效或没有访问权限，请在设置中重新填写。"
    if status == 402:
        return "Fish Audio 账户余额不足，请先充值后重试。"
    if status == 429:
        return "Fish Audio 请求过多，请稍后重试。"
    suffix = f"：{detail}" if detail else ""
    return f"Fish Audio 合成失败（HTTP {status}）{suffix}"


def _download_audio(
    url: str,
    target: Path,
    *,
    cancel_event: Optional[threading.Event],
    on_progress: Optional[Callable[[int, int], None]],
    timeout: float,
) -> None:
    request = urllib.request.Request(
        url, headers={"User-Agent": "EdgeTTSGui/1.7.4"}
    )
    temporary = target.with_suffix(target.suffix + ".partial")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total = int(response.headers.get("Content-Length") or 0)
            written = 0
            with open(temporary, "wb") as handle:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("canceled")
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
                    if on_progress is not None:
                        on_progress(
                            int(written * 100 / total) if total else 0,
                            written,
                        )
        if temporary.stat().st_size <= 0:
            raise FishAudioError("网络热门音色返回了空音频。")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _synthesize_manbo(
    text: str,
    target: Path,
    *,
    cancel_event: Optional[threading.Event],
    on_progress: Optional[Callable[[int, int], None]],
    timeout: float,
) -> Path:
    query = urllib.parse.urlencode({"text": text, "format": "mp3"})
    request = urllib.request.Request(
        f"{MANBO_API_URL}?{query}",
        headers={"User-Agent": "EdgeTTSGui/1.7.4"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        audio_url = str(payload.get("url") or "").strip()
        if not audio_url:
            raise FishAudioError(
                f"曼波公开接口没有返回音频地址：{str(payload)[:200]}"
            )
        _download_audio(
            audio_url,
            target,
            cancel_event=cancel_event,
            on_progress=on_progress,
            timeout=timeout,
        )
        return target
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise FishAudioError(
                "曼波公开接口达到当日额度（通常每出口 IP 50 次），"
                "请明天再试或切换其他来源。",
                exc.code,
            ) from exc
        raise FishAudioError(f"曼波公开接口请求失败（HTTP {exc.code}）。", exc.code) from exc
    except urllib.error.URLError as exc:
        raise FishAudioError(f"无法连接曼波公开接口：{exc.reason}") from exc


def _synthesize_edge(
    text: str,
    model: NetworkVoice,
    target: Path,
    *,
    rate: str,
    volume: str,
    cancel_event: Optional[threading.Event],
    on_progress: Optional[Callable[[int, int], None]],
    timeout: float,
) -> Path:
    import edge_tts
    from tts_engine import configure_edge_tts_endpoint

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("canceled")
    configure_edge_tts_endpoint()

    async def run() -> None:
        communicate = edge_tts.Communicate(
            text,
            model.backend_voice or model.reference_id,
            rate=rate,
            volume=volume,
            pitch="+0Hz",
        )
        await asyncio.wait_for(communicate.save(str(target)), timeout=timeout)

    try:
        asyncio.run(run())
    except TimeoutError as exc:
        raise FishAudioError("微软 Edge 音色生成超时。") from exc
    if cancel_event is not None and cancel_event.is_set():
        target.unlink(missing_ok=True)
        raise InterruptedError("canceled")
    if on_progress is not None:
        on_progress(100, target.stat().st_size if target.exists() else 0)
    return target


def synthesize_to_mp3(
    text: str,
    voice: str,
    output_path: str | Path,
    *,
    api_key: str,
    rate: str = "+0%",
    volume: str = "+0%",
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 180.0,
    _backend_override: str = "",
) -> Path:
    model = network_voice(voice)
    if model is None:
        raise ValueError("未知的网络热门音色")
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("canceled")
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    backend = _backend_override or model.backend
    if backend == "manbo":
        try:
            return _synthesize_manbo(
                text,
                target,
                cancel_event=cancel_event,
                on_progress=on_progress,
                timeout=timeout,
            )
        except FishAudioError as exc:
            if not api_key.strip():
                raise FishAudioError(
                    f"{exc} 当前公开曼波接口不可用；配置 Fish Audio "
                    "API Key 后可自动回退到社区模型。",
                    exc.status,
                ) from exc
            return synthesize_to_mp3(
                text,
                voice,
                target,
                api_key=api_key,
                rate=rate,
                volume=volume,
                cancel_event=cancel_event,
                on_progress=on_progress,
                timeout=timeout,
                _backend_override="fish",
            )
    if backend == "edge":
        return _synthesize_edge(
            text,
            model,
            target,
            rate=rate,
            volume=volume,
            cancel_event=cancel_event,
            on_progress=on_progress,
            timeout=timeout,
        )
    if not api_key.strip():
        raise FishAudioError("请先在设置中填写 Fish Audio API Key。")

    def numeric(value: str, default: float = 0.0) -> float:
        try:
            return float(str(value).strip().replace("%", "").replace("Hz", ""))
        except (TypeError, ValueError):
            return default

    speed = max(0.5, min(2.0, 1.0 + numeric(rate) / 100.0))
    volume_db = max(-20.0, min(20.0, numeric(volume) * 0.2))
    payload = {
        "text": text,
        "reference_id": model.reference_id,
        "format": "mp3",
        "mp3_bitrate": 128,
        "normalize": True,
        "latency": "normal",
        "prosody": {
            "speed": round(speed, 3),
            "volume": round(volume_db, 1),
            "normalize_loudness": True,
        },
    }
    request = urllib.request.Request(
        FISH_API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
            "User-Agent": "EdgeTTSGui/1.7.4",
            "model": "s2.1-pro-free",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload_bytes = response.read()
        target.write_bytes(payload_bytes)
        if not payload_bytes:
            target.unlink(missing_ok=True)
            raise FishAudioError("Fish Audio 返回了空音频。")
        if on_progress is not None:
            on_progress(100, len(payload_bytes))
        return target
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        raise FishAudioError(_status_message(exc.code, body), exc.code) from exc
    except urllib.error.URLError as exc:
        raise FishAudioError(f"无法连接 Fish Audio：{exc.reason}") from exc
