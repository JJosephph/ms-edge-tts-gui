# -*- coding: utf-8 -*-
# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
"""Edge TTS 语音合成助手 —— 现代化桌面 GUI 客户端。

功能：
- 粘贴文章一键生成音频：生成一次，之后可随时试听或保存下载（无需重复合成）
- 网络检测：离线 / 代理异常会提示
- 卡住检测：长时间无音频数据时提示是否重试
- 开源标识 / 仓库地址 / 开发者信息
"""

import hashlib
import json
import os
import queue
import re
import shutil
import sys
import zipfile
import tempfile
import time
import threading
import webbrowser
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Optional

import customtkinter as ctk
import pygame
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

from batch_text_config import (
    build_tts_header,
    build_voice_alias_index,
    line_audio_stem,
    parse_tts_header,
    resolve_voice_alias,
    sanitize_filename_stem,
)
from tts_engine import (
    MAX_PAUSE_MS,
    MAX_RETRIES,
    MIN_PAUSE_MS,
    ProbeResult,
    StallController,
    TTSConfig,
    TTSEngine,
    detect_proxy,
    insert_sentence_pause_directives,
    list_tts_voices,
    probe_network,
    parse_pause_directives,
    restore_timeline_text,
    timeline_text_ranges,
    timeline_to_srt,
    validate_pause_ms,
)
from text_utils import clean_text, default_filename, normalize_for_tts
from update_checker import ReleaseInfo, UpdateCheckResult, check_for_updates
from local_tts import (
    LOCAL_VOICES,
    MODEL_SIZE,
    PROVIDER_EDGE,
    PROVIDER_KOKORO,
    LocalTTSEngine,
    download_model,
    is_local_voice,
    local_voice,
    local_voices,
    model_directory,
    model_installed,
    provider_for_voice,
    resolved_model_directory,
)
from voice_catalog import (
    MULTILINGUAL_VOICES,
    is_chinese_locale,
    is_multilingual_voice,
    merge_voice_catalog,
)
from voice_groups import (
    GENDER_ALL,
    GENDER_FEMALE,
    GENDER_MALE,
    GENDER_OTHER,
    VoiceGroupingEngine,
)
from voice_favorites import (
    clamp_panel_width,
    filter_favorites,
    normalize_favorites,
    toggle_favorite,
)
from voice_picker import VoicePicker
from page_import import (
    Page,
    import_file,
    import_lines,
    read_document_text,
    split_text_into_lines,
)

APP_NAME = "Edge TTS 语音合成助手"
APP_VERSION = "1.7.7"
DEVELOPER = "WangYufan"
DEVELOPER_QQ = "1471056247"
REPOSITORY_URL = "https://github.com/JJosephph/ms-edge-tts-gui"
REPOSITORY_DISPLAY = "github.com/JJosephph/ms-edge-tts-gui"
SUPPORT_URL = "https://edgettsgui.ainav.site/support.html"
UI_FONT_FAMILY = "Microsoft YaHei UI"
SYMBOL_FONT_FAMILY = "Segoe UI Symbol"
LOG_MAX_LINES = 300
MULTILINGUAL_NAMES_ZH = dict(MULTILINGUAL_VOICES)
VOICE_PREVIEW_TEXT_ZH = "你好，这是一段语音试听。欢迎使用 Edge TTS 语音合成助手。"
VOICE_PREVIEW_TEXT_EN = "Hi, this is a voice preview. Welcome to Edge TTS Voice Studio."


def resource_path(relative: str) -> Path:
    """Resolve a bundled asset in both source and PyInstaller builds."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent
    return root / relative


def normalize_saved_pause(value: object, default: int = 0) -> int:
    """Migrate old settings to the supported exact-pause range."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return 0
    return max(MIN_PAUSE_MS, min(MAX_PAUSE_MS, parsed))


def saved_int(settings: dict, key: str, default: int) -> int:
    """Read an int setting, tolerating missing or corrupted values."""
    try:
        return int(settings.get(key, default))
    except (TypeError, ValueError):
        return default
UI_FONT_FALLBACKS = ("Microsoft YaHei", "SimHei", "Arial")
SETTINGS_DIR = Path(os.environ.get("APPDATA", Path.home())) / "EdgeTTSGui"
SETTINGS_FILE = SETTINGS_DIR / "settings.json"
PREVIEW_FILENAME = "edge_tts_preview.mp3"
BATCH_ITEM_DELAY = 1.5        # 批量配音每项之间的间隔，避免连续请求被服务端限流
BATCH_RETRY_COOLDOWN = 8.0    # 一轮失败后整体重试前的冷却时间
BATCH_RATE_LIMIT_COOLDOWN = 20.0  # 命中 429 限流后重试失败项前的更长冷却时间


def classic_timeline(timeline: dict | None, raw_text: str) -> dict | None:
    if not timeline or not timeline.get("sentences"):
        return timeline
    display_text, _ = parse_pause_directives(clean_text(raw_text))
    return restore_timeline_text(timeline, display_text)


def line_batch_directory(cache: str, pages, cfg: TTSConfig) -> Path:
    identity = json.dumps(
        [APP_VERSION, [page.text for page in pages], asdict(cfg)],
        ensure_ascii=False, sort_keys=True,
    )
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return Path(cache) / "EdgeTTSGui-lines" / key


def load_line_checkpoint(audio: Path) -> dict | None:
    try:
        if audio.stat().st_size > 0:
            record = json.loads(audio.with_suffix(".checkpoint.json").read_text(encoding="utf-8"))
            if isinstance(record, dict) and "timeline" in record:
                return record
    except (OSError, ValueError):
        pass
    return None


def write_line_checkpoint(audio: Path, timeline: dict | None) -> None:
    checkpoint = audio.with_suffix(".checkpoint.json")
    temporary = checkpoint.with_suffix(".tmp")
    temporary.write_text(json.dumps({"timeline": timeline}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(checkpoint)

THEMES = {
    "dark": {
        "app_bg": "#09111F", "surface": "#111D31", "surface_alt": "#0D1728",
        "card": "#14223A", "card_raised": "#182944", "border": "#263B5C",
        "text": "#F2F6FF", "muted": "#91A4C3", "primary": "#5A8CFF",
        "primary_hover": "#4777E6", "accent": "#73D7FF", "success": "#61D69C",
        "warning": "#F6C66C", "danger": "#F47D92", "danger_hover": "#D9556D",
        "star": "#4A3B16",
        "star_hover": "#5D4B1D", "field": "#0A1322", "log": "#09121F",
        "disabled_text": "#53657F",
    },
    "light": {
        "app_bg": "#EEF3FA", "surface": "#FFFFFF", "surface_alt": "#E6EEF9",
        "card": "#FFFFFF", "card_raised": "#F7FAFF", "border": "#CAD8EB",
        "text": "#17233A", "muted": "#61718D", "primary": "#356FEB",
        "primary_hover": "#285BCA", "accent": "#0B89C8", "success": "#168B57",
        "warning": "#A66A00", "danger": "#C33D56", "danger_hover": "#A82F47",
        "star": "#FFF3D6",
        "star_hover": "#F8E1A7", "field": "#F8FBFF", "log": "#F7FAFE",
        "disabled_text": "#93A3BA",
    },
}

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
DEFAULT_RATE = 0
DEFAULT_VOLUME = 0
DEFAULT_PITCH = 0


ctk.ThemeManager.theme["CTkFont"]["family"] = UI_FONT_FAMILY
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class TTSTask:
    """一个生成任务（试听或导出）。"""

    def __init__(self, text, output_path, cfg, mode):
        self.text = text
        self.output_path = output_path
        self.cfg = cfg
        self.mode = mode  # "preview" | "export"


class LocalTaskEngine:
    """Thin adapter so local synthesis shares the existing task queue."""

    def __init__(
        self,
        model_dir,
        cancel_event=None,
        on_log=None,
        on_progress=None,
    ):
        self.model_dir = model_dir
        self.cancel_event = cancel_event or threading.Event()
        self.on_log = on_log
        self.on_progress = on_progress
        self.timeline = None

    def generate(self, text, output_path, cfg):
        if self.on_log:
            self.on_log("[本地音色] 使用离线模型合成，不依赖微软服务。")
        local = LocalTTSEngine(
            self.model_dir,
            cancel_event=self.cancel_event,
        )

        def progress(done, total):
            if self.on_progress:
                self.on_progress(
                    min(100.0, done / max(1, total) * 100.0), 0
                )

        try:
            local.synthesize_to_mp3(
                text,
                cfg.voice,
                output_path,
                rate=cfg.rate,
                volume=cfg.volume,
                pause_ms=cfg.sentence_pause_ms,
                progress=progress,
            )
        except InterruptedError:
            return {"status": "canceled"}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "error": str(exc)}
        self.timeline = None
        return {"status": "done", "path": str(output_path)}


@dataclass
class FileBatchItem:
    """One source document in normal mode's optional file-batch workspace."""

    index: int
    source_path: str
    display_name: str
    raw_text: str
    text: str
    selected: bool = False
    header_line: str = ""
    header_options: dict = field(default_factory=dict)
    cfg: TTSConfig = field(default_factory=TTSConfig)
    timeline_enabled: bool = False
    srt_enabled: bool = False
    srt_fill_line_pause: bool = False
    status: str = "pending"
    progress: float = 0.0
    output_path: str = ""
    timeline: dict | None = None
    error: str = ""
    result_name: str = ""


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        # Prefer a Chinese UI font that is actually installed so glyph metrics
        # stay consistent instead of falling back per-widget and shifting labels.
        installed_fonts = set(tkfont.families(self))
        self._font_family = next(
            (family for family in (UI_FONT_FAMILY, *UI_FONT_FALLBACKS) if family in installed_fonts),
            UI_FONT_FAMILY,
        )
        ctk.ThemeManager.theme["CTkFont"]["family"] = self._font_family

        self.title(f"{APP_NAME} v{APP_VERSION}")
        self._apply_window_icon()
        # Fit the window to the display so it never opens larger than the
        # available screen (small laptops, 1366x768 panels, high-DPI displays).
        scale = ctk.ScalingTracker.get_window_scaling(self) or 1.0
        avail_w = int((self.winfo_screenwidth() - 60) / scale)
        avail_h = int((self.winfo_screenheight() - 110) / scale)
        win_w = max(980, min(1180, avail_w))
        win_h = max(600, min(860, avail_h))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(min(1000, win_w), min(620, win_h))

        self._ui_q: "queue.Queue" = queue.Queue()
        self._stall_controller: StallController | None = None
        self._update_check_running = False
        self._update_dialog_open = False
        self._rate_limit_dialog_open = False
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._task_paused = False
        self._busy = False
        self._settings = self._load_settings()
        self._theme = self._settings.get("theme", "dark")
        if self._theme not in THEMES:
            self._theme = "dark"
        ctk.set_appearance_mode(self._theme)
        self._preview_dir = self._settings.get("preview_dir") or tempfile.gettempdir()
        self._preview_path = self._preview_file_for(self._preview_dir)
        self._cleanup_preview_file()

        self._voice_map: dict = {}
        self._groups_engine: Optional[VoiceGroupingEngine] = None
        self._voices_load_error: str | None = None
        saved_language = str(self._settings.get("ui_language") or "zh")
        self._language = saved_language if saved_language in ("zh", "en") else "zh"
        self._selected_lang = str(self._settings.get("voice_lang") or "en")
        self._selected_gender = str(self._settings.get("voice_gender") or "Male")
        self._lang_map: dict = {}
        self._gender_map: dict = {}
        self._selected_voice_code = str(self._settings.get("voice") or DEFAULT_VOICE)
        saved_provider = str(self._settings.get("voice_provider") or "")
        if (
            saved_provider == PROVIDER_KOKORO
            and is_local_voice(self._selected_voice_code)
        ):
            self._voice_provider = PROVIDER_KOKORO
        else:
            self._voice_provider = PROVIDER_EDGE
        # The bundled copy is read-only; keep the user-data path separately
        # so a repair download can still target a writable directory.
        self._local_model_repair_dir = model_directory()
        self._local_model_dir = resolved_model_directory(
            self._local_model_repair_dir
        )
        self._local_model_ready = model_installed(self._local_model_dir)
        self._local_download_state = "idle"
        self._local_download_cancel = threading.Event()
        self._local_download_progress = 0
        self._voice_query = ""
        self._voice_filter_after = None
        self._favorites = list(
            normalize_favorites(self._settings.get("voice_favorites", []))
        )
        self._favorites_only = False
        self._favorites_toggle = None
        self._voice_preview_busy = False
        self._voice_preview_playing = False
        self._voice_preview_state = "idle"
        self._voice_preview_code = ""
        self._voice_preview_path = str(SETTINGS_DIR / "voice_preview.mp3")
        self._voice_preview_cancel = threading.Event()
        self._voice_preview_token = 0
        self._voice_preview_poll_after = None
        self._voice_filtered_count = 0
        self._rate_value = saved_int(self._settings, "rate", DEFAULT_RATE)
        self._volume_value = saved_int(self._settings, "volume", DEFAULT_VOLUME)
        self._pitch_value = saved_int(self._settings, "pitch", DEFAULT_PITCH)
        self._generated_path: str | None = None
        self._generated_text: str | None = None
        self._timeline_enabled = bool(self._settings.get("timeline_json", False))
        self._srt_enabled = bool(self._settings.get("srt_subtitles", False))
        self._srt_fill_line_pause = bool(
            self._settings.get("srt_fill_line_pause", False)
        )
        self._sentence_pause_ms = normalize_saved_pause(
            self._settings.get("sentence_pause_ms", 0)
        )
        self._sentence_pause_enabled = bool(self._settings.get("sentence_pause_enabled", self._sentence_pause_ms > 0))
        self._line_pause_enabled = bool(self._settings.get("line_pause_enabled", False))
        self._line_pause_ms = normalize_saved_pause(
            self._settings.get("line_pause_ms", 300), default=300
        )
        saved_marks = self._settings.get("sentence_pause_marks")
        self._sentence_pause_marks = set(saved_marks) if isinstance(saved_marks, list) else set("。.!！?？")
        self._generated_timeline: dict | None = None
        self._timeline_var = None
        self._srt_var = None
        self._srt_fill_var = None
        self._pause_var = None
        self._highlight_running = False
        self._highlight_after = None
        self._highlight_ranges: list = []
        self._workflow_mode = "normal"
        self._mode_selector = None
        self._mode_value_to_key: dict = {}
        self._helper_label = None
        self._btn_prepare_lines = None
        self._normal_text = ""
        self._line_draft = ""
        self._batch_mode: str | None = None
        self._pages: list = []
        self._page_index = 0
        self._generated_pages: dict = {}
        self._result_preview_callbacks: dict = {}
        self._result_preview_refresh = None
        self._result_preview_close = None
        self._batch_dir: str | None = None
        self._line_batch_running = False
        self._page_preview_dir: str | None = None
        self._file_batch_active = False
        self._file_items: list[FileBatchItem] = []
        self._selected_file_index = -1
        self._loading_file_item = False
        self._file_batch_dir: str | None = None
        self._voice_alias_index: dict[str, str] = {
            "ana": "en-US-AnaNeural",
            "jeppe": "da-DK-JeppeNeural",
            "abeo": "en-NG-AbeoNeural",
            "andrew": DEFAULT_VOICE,
        }
        self._dnd_ready = False
        self._dnd_available = False
        self._workspace = None
        self._composer = None
        self._deck_shell = None
        self._splitter = None
        self._splitter_handle = None
        self._splitter_start_x = None
        self._splitter_start_width = None
        self._deck_width = 375
        self._applied_deck_width = None
        self._batch_frame = None
        self._batch_tree = None
        self._batch_summary = None
        self._batch_empty = None
        self._batch_context_menu = None
        self._btn_batch_upload = None
        self._btn_batch_help = None
        self._btn_batch_add = None
        self._btn_batch_remove = None
        self._btn_batch_edit = None
        self._btn_batch_exit = None
        self._note_var = None
        self._note_entry = None
        self._page_bar = None
        self._page_label = None
        self._btn_prev_page = None
        self._btn_next_page = None
        self._btn_import = None
        self._btn_download_example = None
        self._btn_sentence_pause = None
        self._btn_dub_pages = None
        self._btn_result_preview = None
        self._mode_settings_title = None
        self._mode_settings_hint = None
        self._mode_settings_body = None
        self._mode_settings_expand = None
        self._mode_settings_expanded = bool(
            self._settings.get("advanced_settings_expanded", False)
        )
        self._pause_label = None
        self._pause_entry = None
        self._pause_duration_row = None
        self._pause_duration_label = None
        self._pause_unit_label = None
        self._sentence_pause_row = None
        self._sentence_pause_hint = None
        self._punctuation_label = None
        self._punctuation_frame = None
        self._line_pause_section = None
        self._line_pause_entry = None
        self._sentence_pause_check = None
        self._line_pause_check = None
        self._punctuation_checks = {}
        self._timeline_check = None
        self._srt_check = None
        self._srt_fill_check = None
        self._srt_fill_hint = None
        self._play_button_active = False
        self._play_poll_after = None
        self._poll_after = None
        self._stall_indicator = None
        self._stall_popover = None
        self._stall_popover_label = None
        self._stall_popover_hide_after = None

        self._build_ui()
        self._bind_events()
        self._bind_splitter_resize()
        # Local voices are available without a successful Edge catalogue
        # request. Populate the picker immediately so a slow/offline network
        # cannot leave Language/Gender blank.
        self._refresh_voice_selectors()

        # 启动后后台加载语音列表 + 网络探测
        self.after(400, self._start_background_jobs)

    def _bind_splitter_resize(self):
        workspace = getattr(self, "_workspace", None)
        if workspace is not None:
            workspace.bind("<Configure>", self._on_workspace_resize, add="+")

    def _on_workspace_resize(self, event):
        """Keep the saved deck width legal after the window is resized."""
        deck = getattr(self, "_deck_shell", None)
        if deck is None:
            return
        width = clamp_panel_width(
            self._deck_width, max(event.width, 1000), 320, 560
        )
        self._set_deck_width(width, persist=False)

    def _set_deck_width(self, width, persist=True):
        workspace = getattr(self, "_workspace", None)
        if workspace is None:
            return
        total = max(workspace.winfo_width(), 1000)
        width = int(clamp_panel_width(width, total, 320, 560))
        self._deck_width = width
        if getattr(self, "_applied_deck_width", None) != width:
            self._applied_deck_width = width
            workspace.grid_columnconfigure(2, weight=0, minsize=width)
        if persist:
            self._settings["panel_width"] = width

    def _on_splitter_enter(self, _event=None):
        handle = getattr(self, "_splitter_handle", None)
        if handle is not None:
            handle.configure(fg_color=self._c("accent"))

    def _on_splitter_leave(self, _event=None):
        handle = getattr(self, "_splitter_handle", None)
        if handle is not None:
            handle.configure(fg_color=self._c("border"))

    def _on_splitter_press(self, event):
        self._splitter_start_x = event.x_root
        self._splitter_start_width = self._deck_width

    def _on_splitter_drag(self, event):
        start_x = getattr(self, "_splitter_start_x", None)
        start_width = getattr(self, "_splitter_start_width", None)
        if start_x is None or start_width is None:
            return
        # Moving left widens the composer and narrows the voice deck.
        self._set_deck_width(start_width - (event.x_root - start_x), persist=False)

    def _on_splitter_release(self, _event=None):
        self._splitter_start_x = None
        self._splitter_start_width = None
        self._settings["panel_width"] = int(self._deck_width)
        self._save_settings()

    def _apply_window_icon(self):
        """Give the window and Windows taskbar our own icon, not Python's."""
        icon = resource_path(os.path.join("assets", "app.ico"))
        if not icon.is_file():
            return
        try:
            self.iconbitmap(default=str(icon))
        except (tk.TclError, OSError):
            try:
                self.iconbitmap(str(icon))
            except (tk.TclError, OSError):
                pass
        # A process-level AppUserModelID makes Windows group the running app
        # under its own taskbar button instead of the host interpreter.
        if sys.platform != "win32":
            return
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "WangYufan.EdgeTTSGui"
            )
        except Exception:  # noqa: BLE001 - cosmetic only
            pass

    # ============================================================ UI 构建

    TRANSLATIONS = {
        "app": {"zh": "Edge TTS 语音合成助手", "en": "Edge TTS Voice Studio"},
        "open": {"zh": "开源 · GPL-3.0-or-later", "en": "Open Source · GPL-3.0-or-later"},
        "open_badge": {"zh": "免费 · 开源", "en": "Free · Open Source"},
        "github_repo": {"zh": "GitHub 仓库", "en": "GitHub"},
        "github_star": {"zh": "GitHub 点赞", "en": "Star on GitHub"},
        "support_author": {"zh": "赞赏支持", "en": "Support"},
        "settings_short": {"zh": "设置", "en": "Settings"},
        "check_updates": {"zh": "检查更新", "en": "Updates"},
        "update_available_title": {"zh": "发现新版本", "en": "Update Available"},
        "update_current_title": {"zh": "检查更新", "en": "Check for Updates"},
        "update_check_failed_title": {"zh": "检查更新失败", "en": "Update Check Failed"},
        "update_new_version": {"zh": "新版本：v{version}", "en": "New version: v{version}"},
        "update_current_version": {"zh": "当前版本：v{version}", "en": "Current version: v{version}"},
        "update_notes": {"zh": "更新内容", "en": "What's new"},
        "update_open_page": {"zh": "打开发布页", "en": "Open release page"},
        "update_download": {"zh": "直接下载安装包", "en": "Download installer"},
        "update_later": {"zh": "稍后", "en": "Later"},
        "update_up_to_date": {"zh": "当前已是最新版本 v{version}。", "en": "You are running the latest version, v{version}."},
        "update_empty_notes": {"zh": "此版本未提供更新说明，请打开发布页查看。", "en": "No release notes were provided. Open the release page for details."},
        "rate_limit_title": {"zh": "微软语音服务繁忙", "en": "Microsoft Speech Service Is Busy"},
        "rate_limit_ack": {"zh": "知道了", "en": "Got it"},
        "repo": {"zh": "GitHub 仓库 ↗", "en": "GitHub Repo ↗"},
        "star": {"zh": "⭐ 去 GitHub 点 Star", "en": "⭐ Star on GitHub"},
        "developer": {"zh": "开发者", "en": "Developer"},
        "language": {"zh": "EN", "en": "中文"},
        "settings": {"zh": "设置", "en": "Settings"},
        "theme_dark": {"zh": "夜间", "en": "Dark"},
        "theme_light": {"zh": "白天", "en": "Light"},
        "tagline": {"zh": "让文字成为清晰、自然的声音", "en": "Turn text into clear, natural voice"},
        "voice_deck": {"zh": "VOICE DECK", "en": "VOICE DECK"},
        "composer": {"zh": "COMPOSER", "en": "COMPOSER"},
        "checking": {"zh": "●  检测中…", "en": "●  Checking network…"},
        "check_network": {"zh": "检测网络", "en": "Check network"},
        "network_ok": {"zh": "●  网络正常（{latency:.0f} ms）", "en": "●  Network OK ({latency:.0f} ms)"},
        "network_bad": {"zh": "●  网络异常", "en": "●  Network unavailable"},
        "article": {"zh": "文章内容", "en": "Article"},
        "count": {"zh": "字数：{count}", "en": "Characters: {count}"},
        "mode_normal": {"zh": "普通模式", "en": "Normal"},
        "mode_page": {"zh": "逐页模式", "en": "By Page"},
        "mode_line": {"zh": "逐行模式", "en": "By Line"},
        "helper_normal": {"zh": "输入或粘贴文字，右侧直接生成一个音频。", "en": "Type or paste text, then generate one audio file from the controls on the right."},
        "helper_normal_batch": {"zh": "已进入普通模式的批量文件列表：点击一行后，右侧设置只作用于该文件；可批量生成，也可在完成后右键单独下载 ZIP。", "en": "File-batch list is active in Normal mode: select a row to configure that file only, generate all files, then right-click a completed row to download its ZIP."},
        "helper_page": {"zh": "逐页模式请在 TXT 中用单独一行的 [分页] 标记分隔页面；标记不会被朗读，每页生成一个音频。", "en": "In page mode, put [分页] on its own line in the TXT file to separate pages; the marker is not spoken and each page becomes one audio file."},
        "helper_line": {"zh": "粘贴文本后点击“按行准备”，或直接导入文件；每个非空行生成一个音频，空行自动忽略。", "en": "Paste text and click Prepare Lines, or import a file; each non-empty line becomes one audio file."},
        "voice": {"zh": "语音", "en": "Voice"},
        "lang": {"zh": "语言", "en": "Language"},
        "gender": {"zh": "性别", "en": "Gender"},
        "gender_all": {"zh": "全部", "en": "All"},
        "gender_female": {"zh": "女声", "en": "Female"},
        "gender_male": {"zh": "男声", "en": "Male"},
        "gender_other": {"zh": "其他", "en": "Other"},
        "timeline": {"zh": "时间轴 JSON + 试听高亮", "en": "Timeline JSON + highlight"},
        "timeline_help_title": {"zh": "时间轴 JSON 与试听高亮", "en": "Timeline JSON & Playback Highlight"},
        "timeline_help_desc": {"zh": "开启后：① 保存/下载音频时，自动打包成 ZIP（内含 MP3 与同名 .timeline.json，记录每句起止秒数）；② 试听播放时，正在朗读的句子会在文章中实时高亮。时间轴与音频在同一次合成中生成，直接使用微软 TTS 返回的句级边界，无需再次合成。", "en": "When enabled: 1) saving/downloading bundles the MP3 and a .timeline.json (each sentence's start/end seconds) into one ZIP; 2) during playback, the sentence being read is highlighted live. Audio and timeline are produced in the same synthesis using Microsoft TTS sentence-boundary metadata - no re-rendering needed."},
        "timeline_help_json_title": {"zh": "示例 .timeline.json", "en": "Example .timeline.json"},
        "timeline_help_highlight_title": {"zh": "高亮演示（试听时实时跟随）", "en": "Highlight demo (follows live during playback)"},
        "timeline_help_demo_btn": {"zh": "▶ 演示高亮", "en": "▶ Demo highlight"},
        "timeline_help_demo_text": {"zh": "第一句：大家好，欢迎使用本工具。第二句：这一句正在被高亮显示。第三句：播放到哪一句，哪一句就会亮起来。", "en": "First sentence: welcome to this tool. Second sentence: this sentence is now highlighted. Third sentence: the sentence being spoken lights up."},
        "timeline_help_note": {"zh": "提示：高亮在点击「试听」后开始，随播放进度逐句跳转；保存时音频与时间轴 JSON 会打包成 ZIP 存到你选择的目录。", "en": "Tip: highlighting starts when you click Play and follows the progress; the audio and timeline JSON are saved together as a ZIP."},
        "timeline_on": {"zh": "已开启：保存时打包 ZIP（音频 + 时间轴 JSON），试听时高亮当前句子", "en": "On: saves a ZIP bundle (audio + timeline JSON); highlights the sentence being read"},
        "timeline_off": {"zh": "已关闭：不再输出时间轴 JSON 与试听高亮", "en": "Off: no timeline JSON or playback highlight"},
        "sentence_pause": {"zh": "默认句间停顿", "en": "Default sentence pause"},
        "sentence_pause_enable": {"zh": "启用句间停顿", "en": "Enable sentence pauses"},
        "line_pause": {"zh": "行末停顿", "en": "Line-end pause"},
        "line_pause_enable": {"zh": "启用行末停顿", "en": "Enable line-end pause"},
        "pause_punctuation": {"zh": "按标点应用（可多选）", "en": "Apply after punctuation (multi-select)"},
        "pause_duration": {"zh": "每次停顿", "en": "Pause length"},
        "punctuation_comma": {"zh": "逗号", "en": "Comma"},
        "punctuation_period": {"zh": "句号", "en": "Period"},
        "punctuation_exclamation": {"zh": "感叹号", "en": "Exclamation"},
        "punctuation_question": {"zh": "问号", "en": "Question"},
        "punctuation_semicolon": {"zh": "分号", "en": "Semicolon"},
        "pause_unit": {"zh": "毫秒", "en": "ms"},
        "pause_range_hint": {"zh": f"精确范围：0 或 {MIN_PAUSE_MS}–{MAX_PAUSE_MS} ms，按 24 kHz 采样点写入；低于 {MIN_PAUSE_MS} ms 不提供。MP3 文件总时长仍会按帧取整。", "en": f"Exact range: 0 or {MIN_PAUSE_MS}-{MAX_PAUSE_MS} ms, written at 24 kHz sample precision; values below {MIN_PAUSE_MS} ms are not offered. Total MP3 duration is still frame-aligned."},
        "pause_directive_help": {"zh": f"支持 [pause:500ms]、[pause:1.5s]、[pause:weak/medium/strong]；有效非零停顿为 {MIN_PAUSE_MS}–{MAX_PAUSE_MS} ms，指令不会被朗读。", "en": f"Supports [pause:500ms], [pause:1.5s], and [pause:weak/medium/strong]; non-zero pauses must be {MIN_PAUSE_MS}-{MAX_PAUSE_MS} ms and are not spoken."},
        "sentence_pause_action": {"zh": "批量插入句末停顿", "en": "Insert end pauses"},
        "mode_settings_normal": {"zh": "普通模式 · 音频设置", "en": "Normal · Audio settings"},
        "mode_settings_page": {"zh": "逐页模式 · 音频设置", "en": "By Page · Audio settings"},
        "mode_settings_line": {"zh": "逐行模式 · 音频设置", "en": "By Line · Audio settings"},
        "mode_settings_hint_normal": {"zh": "整段文本生成一个音频文件。", "en": "The full text becomes one audio file."},
        "mode_settings_batch": {"zh": "批量文件 · 所选文件设置", "en": "File Batch · Selected file"},
        "mode_settings_hint_batch": {"zh": "这里的音色、停顿、字幕与时间轴设置只修改当前选中的文件。文本首行标记会在导入时覆盖这些默认值。", "en": "Voice, pause, subtitle, and timeline settings apply only to the selected file. A first-line text rule overrides these defaults on import."},
        "mode_settings_hint_page": {"zh": "每页独立生成音频，适合章节或镜头批量导出。", "en": "Each page becomes a separate audio file for batch export."},
        "mode_settings_hint_line": {"zh": "直接生成全文时会精确改写行间停顿；按行准备后可逐行导出独立音频。", "en": "Generating the full text applies exact line gaps; Prepare Lines exports each line as an independent audio file."},
        "pause_label_normal": {"zh": "句间停顿", "en": "Sentence pause"},
        "pause_label_page": {"zh": "每页默认句间停顿", "en": "Default pause per page"},
        "pause_label_line": {"zh": "每行默认句间停顿", "en": "Default pause per line"},
        "pause_dialog_title": {"zh": "批量插入句末停顿", "en": "Insert end-of-sentence pauses"},
        "pause_dialog_hint": {"zh": f"在每个句末自动加入 pause 指令（最后一句不添加），有效值为 {MIN_PAUSE_MS}–{MAX_PAUSE_MS} ms。已有指令会跳过。", "en": f"Add a pause marker after each sentence (the final sentence is skipped); valid values are {MIN_PAUSE_MS}-{MAX_PAUSE_MS} ms. Existing markers are preserved."},
        "pause_custom": {"zh": "自定义毫秒", "en": "Custom ms"},
        "pause_apply": {"zh": "插入", "en": "Insert"},
        "pause_inserted": {"zh": "已插入 {count} 个句末停顿指令。", "en": "Inserted {count} end-of-sentence pause marker(s)."},
        "pause_invalid": {"zh": f"请输入 0，或 {MIN_PAUSE_MS} 到 {MAX_PAUSE_MS} 之间的整数毫秒。", "en": f"Enter 0 or an integer from {MIN_PAUSE_MS} to {MAX_PAUSE_MS} milliseconds."},
        "srt_subtitles": {"zh": "生成 SRT 字幕", "en": "Generate SRT subtitles"},
        "srt_fill_line_pause": {"zh": "填充行末停顿（字幕无空隙）", "en": "Fill line-end pause (gapless subtitles)"},
        "srt_fill_line_pause_hint": {
            "zh": "只影响 SRT 文本：上一行字幕延续到下一行开始，音频与时间轴 JSON 保持真实停顿。",
            "en": "Only the SRT text changes: each cue runs until the next one starts while the audio and timeline JSON keep the real pauses.",
        },

        "search": {"zh": "搜索语音，如：晓晓 / Andrew…", "en": "Search voices, e.g. Xiaoxiao / Andrew…"},
        "voice_search": {"zh": "搜索名称或代码", "en": "Name or code"},
        "voice_count": {"zh": "命中 {count} 个", "en": "{count} matches"},
        "voice_total": {"zh": "{count} 个音色", "en": "{count} voices"},
        "voice_no_match": {"zh": "没有匹配的音色", "en": "No matching voices"},
        "voice_favorites": {"zh": "收藏", "en": "Saved"},
        "voice_favorites_filter": {"zh": "只看收藏", "en": "Saved only"},
        "voice_layout_hint": {"zh": "拖动分隔条可调宽", "en": "Drag the divider to resize"},
        "voice_no_favorites": {"zh": "还没有收藏音色", "en": "No saved voices yet"},
        "voice_favorites_count": {"zh": "已收藏 {count} 个", "en": "{count} saved"},
        "expand": {"zh": "展开", "en": "Show"},
        "collapse": {"zh": "收起", "en": "Hide"},
        "voice_preview": {"zh": "试听此音色", "en": "Preview Voice"},
        "voice_preview_generating": {"zh": "正在生成试听…", "en": "Preparing preview…"},
        "voice_preview_playing": {"zh": "■ 停止试听", "en": "■ Stop Preview"},
        "voice_preview_failed": {"zh": "试听生成失败", "en": "Preview failed"},
        "voice_multilingual": {"zh": "多语言", "en": "Multilingual"},
        "lang_count": {"zh": " · {count} 个", "en": " · {count}"},
        "voice_provider": {"zh": "语音来源", "en": "Voice source"},
        "provider_edge": {"zh": "微软在线", "en": "Microsoft online"},
        "provider_local": {"zh": "本地增强", "en": "Local enhanced"},
        "provider_edge_desc": {"zh": "微软 Edge 在线", "en": "Microsoft Edge"},
        "provider_local_desc": {"zh": "Kokoro 离线", "en": "Kokoro offline"},
        "result_short": {"zh": "结果", "en": "Result"},
        "voice_all": {"zh": "全部语音", "en": "All voices"},
        "voice_search_clear": {"zh": "清空搜索", "en": "Clear search"},
        "provider_local_tip": {"zh": "离线可用 · 8 个精选音色", "en": "Offline · 8 selected voices"},
        "local_not_installed": {"zh": "本地语音包缺失，可下载修复（约 140 MB）", "en": "Local voice pack is missing. Download it to repair (about 140 MB)"},
        "local_download": {"zh": "下载修复语音包", "en": "Repair voice pack"},
        "local_downloading": {"zh": "正在下载 {percent}%", "en": "Downloading {percent}%"},
        "local_download_hint": {"zh": "安装包已内置 Kokoro v1.1-zh · Apache-2.0", "en": "Kokoro v1.1-zh · Apache-2.0 is bundled with the installer"},
        "local_ready": {"zh": "本地增强已就绪 · 8 个精选中文音色", "en": "Local voices ready · 8 selected Chinese voices"},
        "local_ready_short": {"zh": "离线语音包已就绪", "en": "Offline voice pack ready"},
        "local_subtitle_off": {"zh": "本地音色不提供精准时间轴 / SRT", "en": "Precise timeline / SRT is unavailable for local voices"},
        "local_pitch_off": {"zh": "音调仅在线音色可调", "en": "Pitch is available for online voices only"},
        "local_generating": {"zh": "本地模型生成中，请稍候…", "en": "Local model is generating, please wait…"},
        "local_download_failed": {"zh": "语音包下载失败", "en": "Voice pack download failed"},
        "local_cancel_download": {"zh": "取消下载", "en": "Cancel download"},
        "voices_load_error": {"zh": "语音列表加载失败，请检查网络后重试", "en": "Could not load the voice list - check network and retry"},
        "reload_voices": {"zh": "重新加载语音", "en": "Reload voices"},
        "voices_reloading": {"zh": "正在重新加载语音列表…", "en": "Reloading voice list…"},
        "voices_loaded": {"zh": "已加载语音（{count} 个，{langs} 种语言）", "en": "Voices loaded ({count} voices, {langs} languages)"},
        "original": {"zh": "原工作流默认：Andrew Multilingual · 语速 +0% · 音量 +0% · 音调 +0Hz", "en": "Original workflow: Andrew Multilingual · rate +0% · volume +0% · pitch +0Hz"},
        "restore": {"zh": "恢复初始设置", "en": "Restore defaults"},
        "reset_compact": {"zh": "恢复", "en": "Reset"},
        "rate": {"zh": "语速", "en": "Rate"},
        "volume": {"zh": "音量", "en": "Volume"},
        "pitch": {"zh": "音调", "en": "Pitch"},
        "ready": {"zh": "就绪", "en": "Ready"},
        "stall_message": {
            "zh": "好像半天都没动，要不要重试呀？也可以继续等待，不操作会一直等。",
            "en": "It has been quiet for a while. Want to retry, or keep waiting? We will keep waiting if you do nothing.",
        },
        "stall_continue": {"zh": "继续等待", "en": "Keep waiting"},
        "stall_retry": {"zh": "重试", "en": "Retry"},
        "generate": {"zh": "生成音频", "en": "Generate Audio"},
        "play": {"zh": "▶ 试听", "en": "▶ Play"},
        "play_stop": {"zh": "■ 停止播放", "en": "■ Stop"},
        "save": {"zh": "保存下载", "en": "Save Audio"},
        "generated_ok": {"zh": "已生成 ✔ 可试听 / 保存", "en": "Generated ✔ Play or save"},
        "result_preview": {"zh": "查看结果", "en": "Review result"},
        "result_title": {"zh": "生成结果 · 试听与字幕", "en": "Generated result · Preview & subtitles"},
        "result_audio": {"zh": "音频预览", "en": "Audio preview"},
        "result_text": {"zh": "配音文本（可修改）", "en": "Narration text (editable)"},
        "result_subtitles": {"zh": "SRT 字幕", "en": "SRT subtitles"},
        "result_view_current": {"zh": "当前音频", "en": "Current audio"},
        "result_view_all": {"zh": "全部字幕", "en": "All subtitles"},
        "result_prev": {"zh": "上一条", "en": "Previous"},
        "result_next": {"zh": "下一条", "en": "Next"},
        "result_item_page": {"zh": "第 {current}/{total} 页", "en": "Page {current}/{total}"},
        "result_item_line": {"zh": "第 {current}/{total} 行", "en": "Line {current}/{total}"},
        "result_item_file": {"zh": "第 {current}/{total} 个文件", "en": "File {current}/{total}"},
        "result_all_heading": {"zh": "音频 {number:03d}", "en": "Audio {number:03d}"},
        "result_no_subtitles": {"zh": "当前结果没有可用的句级时间轴。生成时开启时间轴后即可查看字幕。", "en": "This result has no sentence timeline. Enable timeline generation to view subtitles."},
        "result_apply": {"zh": "应用修改并重新生成", "en": "Apply edits and regenerate"},
        "result_close": {"zh": "关闭", "en": "Close"},
        "result_table_number": {"zh": "编号", "en": "No."},
        "result_table_text": {"zh": "字幕文本", "en": "Subtitle text"},
        "result_table_timeline": {"zh": "时间轴", "en": "Timeline"},
        "result_table_actions": {"zh": "操作", "en": "Actions"},
        "result_play": {"zh": "试听", "en": "Play"},
        "result_stop": {"zh": "停止", "en": "Stop"},
        "result_regenerate": {"zh": "重新生成", "en": "Regenerate"},
        "result_regenerate_all": {"zh": "全部重新生成", "en": "Regenerate all"},
        "result_export_zip": {"zh": "导出最终 ZIP", "en": "Export final ZIP"},
        "result_saved": {"zh": "修改已应用", "en": "Changes applied"},
        "canceled": {"zh": "已取消", "en": "Canceled"},
        "failed": {"zh": "失败 ✖", "en": "Failed ✖"},
        "stopped": {"zh": "已停止", "en": "Stopped"},
        "no_audio": {"zh": "请先点击“生成音频”生成一段音频。", "en": "Please click “Generate Audio” first."},
        "stop": {"zh": "停止", "en": "Stop"},
        "pause_task": {"zh": "暂停", "en": "Pause"},
        "resume_task": {"zh": "继续", "en": "Resume"},
        "pause_pending": {"zh": "当前行完成后暂停", "en": "Pausing after this line"},
        "task_paused": {"zh": "逐行配音已暂停", "en": "Line dubbing paused"},
        "log": {"zh": "活动日志", "en": "Activity log"},
        "footer": {"zh": "免费开源 · GPL-3.0-or-later · edge-tts (LGPLv3)", "en": "Open source · GPL-3.0-or-later · edge-tts (LGPLv3)"},
        "licenses": {"zh": "许可证与源码", "en": "Licenses & source"},
        "repository": {"zh": "仓库：", "en": "Repo: "},
        "empty": {"zh": "请输入文章内容。", "en": "Please enter some article text."},
        "import_file": {"zh": "导入文件", "en": "Import File"},
        "batch_upload": {"zh": "批量上传", "en": "Batch Upload"},
        "batch_add_files": {"zh": "添加文件", "en": "Add Files"},
        "batch_help": {"zh": "规则配置", "en": "Rule Guide"},
        "batch_exit": {"zh": "退出批量", "en": "Exit Batch"},
        "batch_import_title": {"zh": "批量添加文本文件", "en": "Add text files in batch"},
        "batch_import_hint": {"zh": "可拖入多个文件，或点击下方按钮选择多个文件。支持 txt / md / docx / pdf。", "en": "Drop multiple files here, or choose multiple files below. Supports txt / md / docx / pdf."},
        "batch_drop_ready": {"zh": "拖入文件到这里", "en": "Drop files here"},
        "batch_drop_unavailable": {"zh": "当前环境未启用拖拽，请使用“选择多个文件”。", "en": "Drag and drop is unavailable here; use “Choose files” instead."},
        "batch_choose_files": {"zh": "选择多个文件", "en": "Choose Files"},
        "batch_no_files": {"zh": "请先批量上传至少一个文本文件。", "en": "Please batch-upload at least one text file first."},
        "batch_imported": {"zh": "已加入 {count} 个文件。", "en": "Added {count} file(s)."},
        "batch_import_skipped": {"zh": "已跳过 {count} 个无法导入的文件。", "en": "Skipped {count} file(s) that could not be imported."},
        "batch_import_unsupported": {"zh": "不支持的文件格式：{name}", "en": "Unsupported file type: {name}"},
        "batch_summary": {"zh": "共 {total} 个文件，完成 {done} 个，失败 {failed} 个", "en": "{total} files · {done} done · {failed} failed"},
        "batch_generate": {"zh": "批量生成", "en": "Generate Batch"},
        "batch_save_all": {"zh": "打包下载全部完成项", "en": "Download Completed ZIP"},
        "batch_save_selected": {"zh": "下载所选 ZIP", "en": "Download Selected ZIP"},
        "batch_retry_selected": {"zh": "重试所选未完成项", "en": "Retry Selected Incomplete"},
        "batch_edit_text": {"zh": "查看 / 编辑文本", "en": "View / Edit Text"},
        "batch_remove": {"zh": "移除所选", "en": "Remove Selected"},
        "batch_only_complete": {"zh": "只有进度 100% 的文件才能单独下载。", "en": "Only files at 100% can be downloaded individually."},
        "batch_none_complete": {"zh": "还没有已完成 100% 的文件。", "en": "No completed files are available yet."},
        "batch_all_complete": {"zh": "所有文件都已完成，没有需要重试的文件。", "en": "All files are complete; there is nothing to retry."},
        "batch_retry_none": {"zh": "所选文件都已完成，没有需要重试的文件。", "en": "The selected files are already complete; there is nothing to retry."},
        "batch_skipped_complete": {"zh": "已跳过 {count} 个已完成文件。", "en": "Skipped {count} completed file(s)."},
        "batch_partial_confirm": {"zh": "仍有 {count} 个文件未完成，压缩包只会包含已完成项。继续吗？", "en": "{count} file(s) are not complete. The ZIP will include completed items only. Continue?"},
        "batch_zip_title": {"zh": "保存批量文件配音压缩包", "en": "Save file-batch dubbing ZIP"},
        "batch_zip_filetype": {"zh": "ZIP 压缩包（音频 + 字幕 + 时间轴）", "en": "ZIP bundle (audio + subtitles + timeline)"},
        "batch_single_zip_title": {"zh": "保存单个文件配音压缩包", "en": "Save single-file dubbing ZIP"},
        "batch_text_editor_title": {"zh": "编辑文本与规则标记", "en": "Edit text and rule header"},
        "batch_save": {"zh": "保存", "en": "Save"},
        "batch_cancel": {"zh": "取消", "en": "Cancel"},
        "batch_rule_title": {"zh": "文本规则配置与音色字典", "en": "Text Rules & Voice Dictionary"},
        "batch_rule_desc": {"zh": "在文本文件第一行加入规则标记，导入批量列表时会自动应用，并在合成前过滤掉这一行。", "en": "Put a rule header on the first line. It is applied on import and removed before synthesis."},
        "batch_rule_syntax_title": {"zh": "规则格式", "en": "Rule syntax"},
        "batch_rule_example_title": {"zh": "示例", "en": "Examples"},
        "batch_rule_sim_title": {"zh": "模拟右侧设置并复制规则", "en": "Simulate settings and copy the rule"},
        "batch_rule_preview": {"zh": "规则编码", "en": "Rule code"},
        "batch_rule_copy": {"zh": "复制规则", "en": "Copy rule"},
        "batch_rule_copied": {"zh": "规则已复制到剪贴板。", "en": "Rule copied to the clipboard."},
        "batch_rule_voice_title": {"zh": "音色字典", "en": "Voice dictionary"},
        "batch_rule_voice_pick": {"zh": "先选语言、性别，再选音色", "en": "Choose language, gender, then voice"},
        "batch_rule_all_languages": {"zh": "全部语言", "en": "All languages"},
        "batch_rule_search": {"zh": "搜索别名、中文名或语音代码…", "en": "Search alias, name, or voice code…"},
        "batch_rule_dict_alias": {"zh": "别名", "en": "Alias"},
        "batch_rule_dict_name": {"zh": "中文名/名称", "en": "Chinese / Name"},
        "batch_rule_dict_code": {"zh": "语音代码", "en": "Voice code"},
        "batch_rule_dict_locale": {"zh": "语言", "en": "Language"},
        "batch_rule_dict_gender": {"zh": "性别", "en": "Gender"},
        "batch_rule_dict_count": {"zh": "显示 {count} 个音色", "en": "{count} voices"},
        "batch_rule_no_match": {"zh": "没有符合当前语言、性别和搜索条件的音色。", "en": "No voices match the current language, gender, and search filters."},
        "batch_rule_close": {"zh": "关闭", "en": "Close"},
        "batch_rule_invalid": {"zh": "当前设置无法生成规则：{error}", "en": "Cannot build a rule from the current settings: {error}"},
        "batch_rule_no_voice": {"zh": "语音列表尚未加载，仍可使用 Ana / Jeppe / Abeo / Andrew 或完整语音代码。", "en": "The voice list is not loaded yet. You can still use Ana / Jeppe / Abeo / Andrew or a full voice code."},
        "batch_status_pending": {"zh": "等待", "en": "Pending"},
        "batch_status_generating": {"zh": "生成中 {progress:.0f}%", "en": "Generating {progress:.0f}%"},
        "batch_status_done": {"zh": "完成 100%", "en": "Done 100%"},
        "batch_status_failed": {"zh": "失败", "en": "Failed"},
        "batch_status_canceled": {"zh": "已取消", "en": "Canceled"},
        "batch_table_number": {"zh": "序号", "en": "No."},
        "batch_table_name": {"zh": "文件名", "en": "File"},
        "batch_table_voice": {"zh": "音色", "en": "Voice"},
        "batch_table_chars": {"zh": "字数", "en": "Chars"},
        "batch_table_status": {"zh": "进度", "en": "Progress"},
        "batch_switch_exit_confirm": {"zh": "切换到其他模式会退出批量文件列表，未导出的临时结果也会清理。继续吗？", "en": "Switching modes exits the file-batch list and clears temporary results. Continue?"},
        "batch_exit_confirm": {"zh": "退出批量文件列表？未导出的临时结果会被清理。", "en": "Exit the file-batch list? Temporary results will be cleared."},
        "batch_rule_compact_example": {"zh": "紧凑写法：{Abeo|200ms{,.~}|srt}", "en": "Compact: {Abeo|200ms{,.~}|srt}"},
        "batch_rule_full_example": {"zh": "完整写法：{tts:Ana|pause=200ms|marks=,.!?|srt=1|json=1|rate=+10%|volume=+0%|pitch=+0Hz}", "en": "Full: {tts:Ana|pause=200ms|marks=,.!?|srt=1|json=1|rate=+10%|volume=+0%|pitch=+0Hz}"},
        "batch_rule_no_pause_example": {"zh": "不启用句间停顿：{tts:Ana|srt=1|json=0|rate=+0%|volume=+0%|pitch=+0Hz}", "en": "Sentence pause off: {tts:Ana|srt=1|json=0|rate=+0%|volume=+0%|pitch=+0Hz}"},
        "batch_rule_fields": {"zh": "voice/v=音色；pause=句间停顿；marks=标点；srt=字幕；json=时间轴；rate=语速；volume=音量；pitch=音调。", "en": "voice/v=voice; pause=sentence pause; marks=punctuation; srt=subtitles; json=timeline; rate=speed; volume=volume; pitch=pitch."},
        "batch_rule_fields_no_pause": {"zh": "voice/v=音色；srt=字幕；json=时间轴；rate=语速；volume=音量；pitch=音调。", "en": "voice/v=voice; srt=subtitles; json=timeline; rate=speed; volume=volume; pitch=pitch."},
        "download_example": {"zh": "示例文件", "en": "Example"},
        "page_example_name": {"zh": "逐页配音示例.txt", "en": "page-narration-example.txt"},
        "line_example_name": {"zh": "逐行配音示例.txt", "en": "line-narration-example.txt"},
        "example_saved": {"zh": "示例文件已保存：\n{path}", "en": "Example file saved:\n{path}"},
        "page_dub": {"zh": "逐页配音", "en": "Dub All Pages"},
        "line_dub": {"zh": "逐行配音", "en": "Dub All Lines"},
        "prepare_lines": {"zh": "按行准备", "en": "Prepare Lines"},
        "reprepare_lines": {"zh": "重新按行", "en": "Rebuild Lines"},
        "edit_lines": {"zh": "编辑全部行", "en": "Edit All Lines"},
        "page_label": {"zh": "第 {current}/{total} 页", "en": "Page {current}/{total}"},
        "line_label": {"zh": "第 {current}/{total} 行", "en": "Line {current}/{total}"},
        "page_note": {"zh": "备注", "en": "Note"},
        "page_note_hint": {"zh": "备注不朗读，随 pages.json 一并导出", "en": "Note is not spoken; exported with pages.json"},
        "prev_page": {"zh": "‹ 上一页", "en": "‹ Prev"},
        "next_page": {"zh": "下一页 ›", "en": "Next ›"},
        "prev_line": {"zh": "‹ 上一行", "en": "‹ Prev"},
        "next_line": {"zh": "下一行 ›", "en": "Next ›"},
        "generate_page": {"zh": "生成当前页", "en": "Generate This Page"},
        "generate_line": {"zh": "生成当前行", "en": "Generate This Line"},
        "no_pages": {"zh": "请先点击“导入文件”导入文档进行分页。", "en": "Please import a file first to create pages."},
        "no_lines": {"zh": "请先粘贴文本并点击“按行准备”，或导入一个文件。", "en": "Paste text and click Prepare Lines, or import a file first."},
        "pages_zip_title": {"zh": "保存分页配音压缩包（音频 + pages.json + 备注）", "en": "Save page dubbing bundle (audio + pages.json + notes)"},
        "pages_zip_filetype": {"zh": "ZIP 压缩包（每页 MP3 + pages.json）", "en": "ZIP bundle (per-page MP3 + pages.json)"},
        "lines_zip_title": {"zh": "保存逐行配音压缩包（每行音频 + lines.json）", "en": "Save line dubbing bundle (per-line audio + lines.json)"},
        "lines_zip_filetype": {"zh": "ZIP 压缩包（每行 MP3 + lines.json）", "en": "ZIP bundle (per-line MP3 + lines.json)"},
    }

    def _t(self, key, **kwargs):
        value = self.TRANSLATIONS[key][self._language]
        return value.format(**kwargs) if kwargs else value

    LANGUAGE_NAMES_ZH = {
        "af": "南非语", "am": "阿姆哈拉语", "ar": "阿拉伯语", "as": "阿萨姆语",
        "az": "阿塞拜疆语", "bg": "保加利亚语", "bn": "孟加拉语", "bs": "波斯尼亚语",
        "ca": "加泰罗尼亚语", "cs": "捷克语", "cy": "威尔士语", "da": "丹麦语",
        "de": "德语", "el": "希腊语", "en": "英语", "es": "西班牙语", "et": "爱沙尼亚语",
        "fa": "波斯语", "fi": "芬兰语", "fil": "菲律宾语", "fr": "法语", "ga": "爱尔兰语",
        "gl": "加利西亚语", "gu": "古吉拉特语", "he": "希伯来语", "hi": "印地语",
        "hr": "克罗地亚语", "hu": "匈牙利语", "id": "印度尼西亚语", "is": "冰岛语",
        "it": "意大利语", "ja": "日语", "jv": "爪哇语", "ka": "格鲁吉亚语", "kk": "哈萨克语",
        "km": "高棉语", "kn": "卡纳达语", "ko": "韩语", "lo": "老挝语", "lt": "立陶宛语",
        "lv": "拉脱维亚语", "mk": "马其顿语", "ml": "马拉雅拉姆语", "mn": "蒙古语",
        "mr": "马拉地语", "ms": "马来语", "mt": "马耳他语", "my": "缅甸语", "nb": "挪威语",
        "ne": "尼泊尔语", "nl": "荷兰语", "or": "奥里亚语", "pa": "旁遮普语", "pl": "波兰语",
        "ps": "普什图语", "pt": "葡萄牙语", "ro": "罗马尼亚语", "ru": "俄语", "si": "僧伽罗语",
        "sk": "斯洛伐克语", "sl": "斯洛文尼亚语", "so": "索马里语", "sq": "阿尔巴尼亚语",
        "sr": "塞尔维亚语", "su": "巽他语", "sv": "瑞典语", "sw": "斯瓦希里语", "ta": "泰米尔语",
        "te": "泰卢固语", "th": "泰语", "tr": "土耳其语", "uk": "乌克兰语", "ur": "乌尔都语",
        "uz": "乌兹别克语", "vi": "越南语", "wuu": "吴语", "yue": "粤语", "zh": "中文", "zu": "祖鲁语",
    }
    REGION_NAMES_ZH = {
        "AE": "阿联酋", "AR": "阿根廷", "AT": "奥地利", "AU": "澳大利亚", "BA": "波黑",
        "BD": "孟加拉国", "BE": "比利时", "BG": "保加利亚", "BH": "巴林", "BO": "玻利维亚",
        "BR": "巴西", "CA": "加拿大", "CH": "瑞士", "CL": "智利", "CN": "中国大陆",
        "CO": "哥伦比亚", "CR": "哥斯达黎加", "CZ": "捷克", "DE": "德国", "DK": "丹麦",
        "DO": "多米尼加", "DZ": "阿尔及利亚", "EC": "厄瓜多尔", "EG": "埃及", "ES": "西班牙",
        "ET": "埃塞俄比亚", "FI": "芬兰", "FR": "法国", "GB": "英国", "GE": "格鲁吉亚",
        "GR": "希腊", "GT": "危地马拉", "HK": "中国香港", "HN": "洪都拉斯", "HR": "克罗地亚",
        "HU": "匈牙利", "ID": "印度尼西亚", "IE": "爱尔兰", "IL": "以色列", "IN": "印度",
        "IQ": "伊拉克", "IR": "伊朗", "IS": "冰岛", "IT": "意大利", "JM": "牙买加",
        "JO": "约旦", "JP": "日本", "KE": "肯尼亚", "KH": "柬埔寨", "KR": "韩国",
        "KW": "科威特", "KZ": "哈萨克斯坦", "LA": "老挝", "LK": "斯里兰卡", "LT": "立陶宛",
        "LV": "拉脱维亚", "LY": "利比亚", "MA": "摩洛哥", "MG": "马达加斯加", "MK": "北马其顿",
        "ML": "马里", "MM": "缅甸", "MN": "蒙古", "MO": "中国澳门", "MT": "马耳他",
        "MX": "墨西哥", "MY": "马来西亚", "NG": "尼日利亚", "NI": "尼加拉瓜", "NL": "荷兰",
        "NO": "挪威", "NP": "尼泊尔", "NZ": "新西兰", "OM": "阿曼", "PA": "巴拿马",
        "PE": "秘鲁", "PH": "菲律宾", "PK": "巴基斯坦", "PL": "波兰", "PR": "波多黎各",
        "PS": "巴勒斯坦", "PT": "葡萄牙", "PY": "巴拉圭", "QA": "卡塔尔", "RO": "罗马尼亚",
        "RS": "塞尔维亚", "RU": "俄罗斯", "SA": "沙特阿拉伯", "SE": "瑞典", "SG": "新加坡",
        "SI": "斯洛文尼亚", "SK": "斯洛伐克", "SN": "塞内加尔", "SO": "索马里", "SV": "萨尔瓦多",
        "SY": "叙利亚", "TH": "泰国", "TN": "突尼斯", "TR": "土耳其", "TW": "中国台湾",
        "TZ": "坦桑尼亚", "UA": "乌克兰", "US": "美国", "UY": "乌拉圭", "UZ": "乌兹别克斯坦",
        "VE": "委内瑞拉", "VN": "越南", "ZA": "南非",
    }
    VOICE_NAMES_ZH = {
        "Xiaoxiao": "晓晓", "Xiaoyi": "晓伊", "Yunxi": "云希", "Yunjian": "云健",
        "Yunyang": "云扬", "Yunxia": "云夏", "Yunfeng": "云枫", "Yunze": "云泽",
        "Yunhao": "云皓", "Yunshuo": "云硕", "Xiaochen": "晓辰", "Xiaohan": "晓涵",
        "Xiaomeng": "晓梦", "Xiaomo": "晓墨", "Xiaoqiu": "晓秋", "Xiaorou": "晓柔",
        "Xiaorui": "晓睿", "Xiaoshuang": "晓双", "Xiaoxuan": "晓萱", "Xiaoyan": "晓颜",
        "Xiaoyou": "晓悠", "Xiaozhen": "晓甄", "Xiaochen": "晓辰", "AndrewMultilingual": "安德鲁（多语言）",
        "Ana": "安娜", "Jeppe": "耶珀", "Abeo": "阿贝奥",
    }

    def _app_name(self):
        return self._t("app")

    def _localized_locale(self, locale: str) -> str:
        if locale == "local":
            return "中文（本地）" if self._language == "zh" else "Chinese (local)"
        if self._language != "zh":
            return locale
        parts = (locale or "").split("-", 1)
        language = self.LANGUAGE_NAMES_ZH.get(parts[0].lower(), parts[0] if parts else locale)
        if len(parts) == 2:
            region = self.REGION_NAMES_ZH.get(parts[1].upper(), parts[1])
            return f"{language}（{region}）"
        return language

    def _localized_voice_name(self, code: str) -> str:
        voice = local_voice(code)
        if voice is not None:
            return voice.name_zh if self._language == "zh" else voice.name_en
        if code in MULTILINGUAL_NAMES_ZH:
            return MULTILINGUAL_NAMES_ZH[code]
        stem = code.rsplit("-", 1)[-1].removesuffix("Neural")
        return self.VOICE_NAMES_ZH.get(stem, stem)

    def _voice_dictionary_name(self, code: str) -> str:
        """Return a Chinese name when known, otherwise a readable voice name."""
        stem = code.rsplit("-", 1)[-1].removesuffix("Neural")
        if stem in self.VOICE_NAMES_ZH:
            return self.VOICE_NAMES_ZH[stem]
        info = self._voice_map.get(code) or {}
        friendly = str(info.get("FriendlyName") or "").strip()
        if friendly:
            name = re.sub(r"^Microsoft\s+", "", friendly, flags=re.IGNORECASE)
            name = re.sub(r"\s+Online.*$", "", name, flags=re.IGNORECASE)
            name = name.split(" - ", 1)[0].strip()
            if name:
                return name
        return stem

    def _localized_gender(self, gender: str) -> str:
        if self._language != "zh":
            return gender
        return {"Female": "女声", "Male": "男声"}.get(gender, gender)

    def _load_settings(self) -> dict:
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}

    def _save_settings(self):
        try:
            SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(json.dumps(self._settings, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.log(f"[设置] 保存失败：{exc}")

    @staticmethod
    def _preview_file_for(directory: str) -> str:
        return os.path.join(os.path.abspath(os.path.expanduser(directory)), PREVIEW_FILENAME)

    def _cleanup_preview_file(self):
        try:
            if os.path.exists(self._preview_path):
                os.unlink(self._preview_path)
        except OSError:
            pass

    def _show_settings(self):
        if self._busy:
            messagebox.showinfo(self._app_name(), "Please stop the current task first." if self._language == "en" else "请先停止当前任务。")
            return
        is_english = self._language == "en"
        dialog = ctk.CTkToplevel(self)
        dialog.title("Settings" if is_english else "设置")
        dialog.geometry("610x300")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(dialog, text="Generated audio cache" if is_english else "生成音频缓存", font=self._font(size=18, weight="bold")).grid(row=0, column=0, sticky="w", padx=22, pady=(22, 4))
        hint = (
            "Single previews are temporary. Generated line batches are kept in EdgeTTSGui-lines in this folder so unfinished batches can resume."
            if is_english
            else "单条试听为临时文件。逐行批次保存在此目录的 EdgeTTSGui-lines 子目录，以便下次继续未完成的批次。"
        )
        ctk.CTkLabel(dialog, text=hint, wraplength=560, justify="left", text_color="#a9b1d6").grid(row=1, column=0, sticky="w", padx=22, pady=(0, 12))

        path_var = tk.StringVar(value=self._preview_dir)
        row = ctk.CTkFrame(dialog, fg_color="transparent")
        row.grid(row=2, column=0, sticky="ew", padx=22)
        row.grid_columnconfigure(0, weight=1)
        entry = ctk.CTkEntry(row, textvariable=path_var, height=34)
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        def choose_directory():
            chosen = filedialog.askdirectory(title="Select generated audio cache folder" if is_english else "选择生成音频缓存目录", initialdir=path_var.get() or os.path.expanduser("~"))
            if chosen:
                path_var.set(chosen)

        ctk.CTkButton(row, text="Browse…" if is_english else "浏览…", width=88, height=34, command=choose_directory).grid(row=0, column=1)

        def save_directory():
            directory = path_var.get().strip()
            if not directory:
                messagebox.showwarning(self._app_name(), "Choose a folder first." if is_english else "请先选择一个目录。")
                return
            directory = os.path.abspath(os.path.expanduser(directory))
            try:
                os.makedirs(directory, exist_ok=True)
            except OSError as exc:
                messagebox.showerror(self._app_name(), str(exc))
                return
            old_path = self._preview_path
            if directory != os.path.abspath(self._preview_dir):
                self._stop_playback()
                self._close_result_preview()
                self._cleanup_batch()
                self._generated_pages.clear()
            self._preview_dir = directory
            self._preview_path = self._preview_file_for(directory)
            self._settings["preview_dir"] = directory
            self._save_settings()
            try:
                if old_path != self._preview_path and os.path.exists(old_path):
                    os.unlink(old_path)
            except OSError:
                pass
            self._invalidate_generated()
            self.log(("Generated audio cache folder set: " if is_english else "生成音频缓存目录已设置：") + directory)
            dialog.destroy()

        def clear_preview():
            self._stop_playback()
            self._cleanup_preview_file()
            self._invalidate_generated()
            self.log("Generated audio cache cleared." if is_english else "生成音频缓存已清理。")
            messagebox.showinfo(self._app_name(), "Generated audio cache cleared." if is_english else "生成音频缓存已清理。")

        def open_folder():
            # 目录可能已被清理掉，打开前先补建，避免报错。
            try:
                os.makedirs(self._preview_dir, exist_ok=True)
                os.startfile(self._preview_dir)
            except OSError as exc:
                messagebox.showerror(self._app_name(), str(exc))

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="e", padx=22, pady=(20, 8))
        ctk.CTkButton(buttons, text="Open folder" if is_english else "打开目录", width=104, fg_color="#3a4358", hover_color="#4a546c", command=open_folder).pack(side="left", padx=4)
        ctk.CTkButton(buttons, text="Clear generated audio cache" if is_english else "清理生成缓存", width=150, fg_color="#3a4358", hover_color="#4a546c", command=clear_preview).pack(side="left", padx=4)
        ctk.CTkButton(buttons, text="Save" if is_english else "保存", width=86, command=save_directory).pack(side="left", padx=4)

    def _font(self, size=13, weight="normal"):
        return ctk.CTkFont(family=self._font_family, size=size, weight=weight)

    def _c(self, key: str) -> str:
        return THEMES[self._theme][key]

    def _rebuild_ui(self):
        self._cancel_stall_popover_hide()
        self._stop_voice_preview()
        self._stop_playback()
        for attr in ("_poll_after", "_play_poll_after", "_highlight_after"):
            timer = getattr(self, attr, None)
            if timer is not None:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        text = self._textbox.get("1.0", "end-1c")
        if self._workflow_mode == "normal":
            if not self._file_batch_active:
                self._normal_text = text
        elif self._workflow_mode == "line" and not self._pages:
            self._line_draft = text
        voice = self._selected_voice()
        rate = self._rate_var.get()
        volume = self._volume_var.get()
        pitch = self._pitch_var.get()
        for child in self.winfo_children():
            child.destroy()
        self.title(f"{self._app_name()} v{APP_VERSION}")
        self.configure(fg_color=self._c("app_bg"))
        self._apply_window_icon()
        self._rate_value = rate
        self._volume_value = volume
        self._pitch_value = pitch
        self._selected_voice_code = voice
        self._build_ui()
        self._bind_events()
        self._bind_splitter_resize()
        if text:
            self._textbox.insert("1.0", text)
        self._refresh_voice_selectors()
        self._on_text_changed()
        if self._pages:
            self._page_index = max(0, min(self._page_index, len(self._pages) - 1))
            page = self._pages[self._page_index]
            self._textbox.delete("1.0", "end")
            if page.text:
                self._textbox.insert("1.0", page.text)
            if self._note_var is not None:
                self._note_var.set(page.note)
            self._update_page_bar()
            self._on_text_changed()
            self._sync_generated_status()
        else:
            self._update_page_bar()
        if self._file_batch_active:
            self._refresh_file_batch_tree()
            self._load_file_item_into_controls(self._selected_file_index)
        self._update_mode_ui()
        self._schedule_poll_ui()

    def _switch_theme(self):
        if self._busy:
            messagebox.showinfo(self._app_name(), "Please stop the current task first." if self._language == "en" else "请先停止当前任务。")
            return
        if self._voice_preview_state in ("generating", "playing"):
            messagebox.showinfo(
                self._app_name(),
                "Please stop the voice preview first."
                if self._language == "en"
                else "请先停止音色试听。",
            )
            return
        self._theme = "light" if self._theme == "dark" else "dark"
        self._settings["theme"] = self._theme
        self._save_settings()
        ctk.set_appearance_mode(self._theme)
        self._rebuild_ui()

    def _switch_language(self):
        if self._busy:
            messagebox.showinfo(self._app_name(), "Please stop the current task first." if self._language == "en" else "请先停止当前任务。")
            return
        if self._voice_preview_state in ("generating", "playing"):
            messagebox.showinfo(
                self._app_name(),
                "Please stop the voice preview first."
                if self._language == "en"
                else "请先停止音色试听。",
            )
            return
        self._language = "en" if self._language == "zh" else "zh"
        self._settings["ui_language"] = self._language
        self._save_settings()
        self._rebuild_ui()

    def _build_ui(self):
        self.configure(fg_color=self._c("app_bg"))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        self._build_header()
        self._build_network_bar()
        self._build_workspace()
        self._build_log()
        self._build_footer()
        self._build_stall_popover()

    def _build_stall_popover(self):
        self._stall_popover = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("warning"),
        )
        self._stall_popover_label = ctk.CTkLabel(
            self._stall_popover,
            text=self._t("stall_message"),
            wraplength=310,
            justify="left",
            text_color=self._c("text"),
            font=self._font(size=12),
        )
        self._stall_popover_label.pack(padx=14, pady=(12, 8), anchor="w")
        row = ctk.CTkFrame(self._stall_popover, fg_color="transparent")
        row.pack(padx=12, pady=(0, 12), anchor="e")
        ctk.CTkButton(
            row,
            text=self._t("stall_continue"),
            width=88,
            height=28,
            font=self._font(size=12, weight="bold"),
            fg_color=self._c("surface_alt"),
            hover_color=self._c("border"),
            text_color=self._c("text"),
            command=self._on_stall_continue,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            row,
            text=self._t("stall_retry"),
            width=72,
            height=28,
            font=self._font(size=12, weight="bold"),
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            command=self._on_stall_retry,
        ).pack(side="left")
        self._stall_popover.bind("<Enter>", lambda _event: self._cancel_stall_popover_hide())
        self._stall_popover.bind("<Leave>", lambda _event: self._schedule_stall_popover_hide())
        for widget in (self._stall_popover_label, row, *row.winfo_children()):
            widget.bind("<Enter>", lambda _event: self._cancel_stall_popover_hide())
            widget.bind("<Leave>", lambda _event: self._schedule_stall_popover_hide())
        self._stall_popover.place_forget()

    def _build_header(self):
        header = ctk.CTkFrame(self, corner_radius=18, fg_color=self._c("surface"), border_width=1, border_color=self._c("border"))
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        header.grid_columnconfigure(1, weight=1)

        brand = ctk.CTkFrame(header, width=56, height=56, corner_radius=16, fg_color=self._c("primary"))
        brand.grid(row=0, column=0, rowspan=2, padx=(14, 10), pady=12)
        brand.grid_propagate(False)
        ctk.CTkLabel(brand, text="♪", text_color="#FFFFFF", font=self._font(size=30, weight="bold")).place(relx=0.5, rely=0.5, anchor="center")
        ctk.CTkLabel(header, text=self._app_name(), text_color=self._c("text"), font=self._font(size=23, weight="bold")).grid(row=0, column=1, sticky="sw", pady=(13, 0))
        ctk.CTkLabel(header, text=self._t("tagline"), text_color=self._c("muted"), font=self._font(size=12)).grid(row=1, column=1, sticky="nw", pady=(0, 13))

        controls = ctk.CTkFrame(header, fg_color="transparent")
        controls.grid(row=0, column=2, rowspan=2, sticky="e", padx=14, pady=12)
        ctk.CTkLabel(controls, text=self._t("open_badge"), width=98, height=30, corner_radius=15, fg_color=self._c("star"), text_color=self._c("warning"), font=self._font(size=12, weight="bold")).pack(side="left", padx=(0, 6))
        ctk.CTkButton(controls, text=self._t("github_repo"), width=92, height=30, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=lambda: webbrowser.open(REPOSITORY_URL)).pack(side="left", padx=2)
        ctk.CTkButton(controls, text=self._t("github_star"), width=104, height=30, font=self._font(size=12, weight="bold"), fg_color=self._c("star"), hover_color=self._c("star_hover"), border_width=1, border_color=self._c("warning"), text_color=self._c("warning"), command=lambda: webbrowser.open(REPOSITORY_URL)).pack(side="left", padx=2)
        ctk.CTkButton(controls, text=self._t("support_author"), width=88, height=30, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("warning"), text_color=self._c("warning"), command=lambda: webbrowser.open(SUPPORT_URL)).pack(side="left", padx=2)
        ctk.CTkButton(controls, text=self._t("settings_short"), width=52, height=30, font=self._font(size=12), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), text_color=self._c("text"), command=self._show_settings).pack(side="left", padx=(6, 2))
        ctk.CTkButton(controls, text=self._t("check_updates"), width=78, height=30, font=self._font(size=12), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), text_color=self._c("text"), command=self._on_check_updates).pack(side="left", padx=2)
        theme_text = self._t("theme_dark") if self._theme == "dark" else self._t("theme_light")
        ctk.CTkButton(controls, text=theme_text, width=52, height=30, font=self._font(size=12), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), text_color=self._c("text"), command=self._switch_theme).pack(side="left", padx=2)
        ctk.CTkButton(controls, text=self._t("language"), width=40, height=30, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), text_color=self._c("text"), command=self._switch_language).pack(side="left", padx=(2, 0))
    def _badge(self, master, text, color):
        return ctk.CTkLabel(master, text=text, text_color=color, font=self._font(size=12, weight="bold"))

    def _build_network_bar(self):
        bar = ctk.CTkFrame(self, corner_radius=14, fg_color=self._c("surface_alt"))
        bar.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))
        bar.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(bar, text="●", text_color=self._c("warning"), font=self._font(size=18)).grid(row=0, column=0, padx=(16, 6), pady=7)
        self._net_dot = ctk.CTkLabel(bar, text=self._t("checking"), text_color=self._c("text"), font=self._font(size=13, weight="bold"))
        self._net_dot.grid(row=0, column=1, sticky="w", pady=7)
        ctk.CTkButton(bar, text=self._t("check_network"), width=116, height=30, fg_color=self._c("card_raised"), hover_color=self._c("border"), text_color=self._c("accent"), command=self._on_check_network).grid(row=0, column=2, padx=10, pady=7)

    def _build_workspace(self):
        workspace = ctk.CTkFrame(self, fg_color="transparent")
        workspace.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 10))
        workspace.grid_columnconfigure(0, weight=1)
        saved_deck_width = clamp_panel_width(
            self._settings.get("panel_width", 375),
            max(self.winfo_width(), 1000),
            320,
            560,
        )
        workspace.grid_columnconfigure(1, weight=0, minsize=9)
        workspace.grid_columnconfigure(2, weight=0, minsize=int(saved_deck_width))
        workspace.grid_rowconfigure(0, weight=1)
        self._workspace = workspace
        self._deck_width = int(saved_deck_width)

        composer = ctk.CTkFrame(workspace, corner_radius=20, fg_color=self._c("surface"), border_width=1, border_color=self._c("border"))
        composer.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self._composer = composer
        composer.grid_columnconfigure(0, weight=1)
        composer.grid_rowconfigure(3, weight=1)
        mode_row = ctk.CTkFrame(composer, fg_color="transparent")
        mode_row.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 2))
        mode_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(mode_row, text=self._t("composer"), text_color=self._c("accent"), font=self._font(size=11, weight="bold")).grid(row=0, column=0, sticky="w", padx=(0, 12))
        mode_values = [self._t("mode_normal"), self._t("mode_page"), self._t("mode_line")]
        self._mode_value_to_key = dict(zip(mode_values, ("normal", "page", "line")))
        self._mode_selector = ctk.CTkSegmentedButton(
            mode_row,
            values=mode_values,
            command=self._on_mode_changed,
            height=28,
            font=self._font(size=12, weight="bold"),
            fg_color=self._c("surface_alt"),
            selected_color=self._c("primary"),
            selected_hover_color=self._c("primary_hover"),
            unselected_color=self._c("surface_alt"),
            unselected_hover_color=self._c("card_raised"),
            text_color=self._c("text"),
        )
        self._mode_selector.grid(row=0, column=1, sticky="e")
        self._mode_selector.set(self._t(f"mode_{self._workflow_mode}"))
        title_row = ctk.CTkFrame(composer, fg_color="transparent")
        title_row.grid(row=1, column=0, sticky="ew", padx=18, pady=(2, 6))
        ctk.CTkLabel(title_row, text=self._t("article"), text_color=self._c("text"), font=self._font(size=18, weight="bold")).pack(side="left")
        title_actions = ctk.CTkFrame(title_row, fg_color="transparent")
        title_actions.pack(side="right")
        self._btn_import = ctk.CTkButton(title_actions, text=self._t("import_file"), width=88, height=26, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=self._on_import_file)
        self._btn_batch_upload = ctk.CTkButton(title_actions, text=self._t("batch_upload"), width=88, height=26, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=self._on_batch_upload)
        self._btn_batch_help = ctk.CTkButton(title_actions, text=self._t("batch_help"), width=88, height=26, font=self._font(size=12), fg_color="transparent", hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("muted"), command=self._show_batch_rule_help)
        self._btn_download_example = ctk.CTkButton(title_actions, text=self._t("download_example"), width=72, height=26, font=self._font(size=12), fg_color="transparent", hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("muted"), command=self._on_download_example)
        self._btn_prepare_lines = ctk.CTkButton(title_actions, text=self._t("prepare_lines"), width=88, height=26, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=self._on_prepare_lines)
        self._char_count = ctk.CTkLabel(title_actions, text=self._t("count", count=0), text_color=self._c("muted"), font=self._font(size=12))
        self._char_count.pack(side="left", padx=(0, 4))

        # 分页工具栏（导入文件后显示）
        self._page_bar = ctk.CTkFrame(composer, fg_color="transparent")
        self._page_bar.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 6))
        self._page_bar.grid_columnconfigure(4, weight=1)
        self._btn_prev_page = ctk.CTkButton(self._page_bar, text=self._t("prev_page"), width=84, height=28, font=self._font(size=12), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), command=self._on_prev_page, state="disabled")
        self._btn_prev_page.grid(row=0, column=0, padx=(0, 6))
        self._page_label = ctk.CTkLabel(self._page_bar, text=self._t("page_label", current=1, total=1), text_color=self._c("accent"), font=self._font(size=13, weight="bold"))
        self._page_label.grid(row=0, column=1, padx=(0, 6))
        self._btn_next_page = ctk.CTkButton(self._page_bar, text=self._t("next_page"), width=84, height=28, font=self._font(size=12), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), command=self._on_next_page, state="disabled")
        self._btn_next_page.grid(row=0, column=2, padx=(0, 12))
        ctk.CTkLabel(self._page_bar, text=self._t("page_note"), text_color=self._c("muted"), font=self._font(size=12)).grid(row=0, column=3, sticky="w")
        note_cell = ctk.CTkFrame(self._page_bar, fg_color="transparent")
        note_cell.grid(row=0, column=4, sticky="ew")
        note_cell.grid_columnconfigure(0, weight=1)
        self._note_var = tk.StringVar(value="")
        self._note_entry = ctk.CTkEntry(note_cell, textvariable=self._note_var, height=28, fg_color=self._c("field"), border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=12))
        self._note_entry.grid(row=0, column=0, sticky="ew")
        self._note_entry.bind("<KeyRelease>", self._on_note_edited)
        self._page_bar.grid_remove()

        self._textbox = ctk.CTkTextbox(composer, wrap="word", corner_radius=14, fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=14))
        self._textbox.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 8))
        self._helper_label = ctk.CTkLabel(composer, text=self._t(f"helper_{self._workflow_mode}"), text_color=self._c("muted"), anchor="w", justify="left", wraplength=520, font=self._font(size=12))
        self._helper_label.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 14))

        # Normal mode can temporarily replace the single text box with a
        # file-level batch list. This is not a separate workflow tab: all
        # right-side controls still edit the currently selected item.
        self._batch_frame = ctk.CTkFrame(composer, fg_color="transparent")
        self._batch_frame.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 8))
        self._batch_frame.grid_columnconfigure(0, weight=1)
        self._batch_frame.grid_rowconfigure(1, weight=1)
        batch_bar = ctk.CTkFrame(self._batch_frame, fg_color="transparent")
        batch_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        batch_bar.grid_columnconfigure(2, weight=1)
        self._btn_batch_add = ctk.CTkButton(
            batch_bar,
            text=self._t("batch_add_files"),
            width=88,
            height=28,
            font=self._font(size=12, weight="bold"),
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            command=self._on_batch_upload,
        )
        self._btn_batch_add.grid(row=0, column=0, padx=(0, 6))
        self._btn_batch_remove = ctk.CTkButton(
            batch_bar,
            text=self._t("batch_remove"),
            width=88,
            height=28,
            font=self._font(size=12),
            fg_color="transparent",
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("muted"),
            command=self._on_batch_remove_selected,
        )
        self._btn_batch_remove.grid(row=0, column=1, padx=(0, 8))
        self._batch_summary = ctk.CTkLabel(batch_bar, text="", text_color=self._c("muted"), anchor="w", font=self._font(size=11))
        self._batch_summary.grid(row=0, column=2, sticky="w")
        self._btn_batch_edit = ctk.CTkButton(
            batch_bar,
            text=self._t("batch_edit_text"),
            width=110,
            height=28,
            font=self._font(size=12),
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            command=self._on_batch_edit_selected,
        )
        self._btn_batch_edit.grid(row=0, column=3, padx=(8, 6))
        self._btn_batch_exit = ctk.CTkButton(
            batch_bar,
            text=self._t("batch_exit"),
            width=88,
            height=28,
            font=self._font(size=12),
            fg_color="transparent",
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("muted"),
            command=self._on_exit_file_batch,
        )
        self._btn_batch_exit.grid(row=0, column=4)

        tree_shell = ctk.CTkFrame(
            self._batch_frame,
            fg_color=self._c("field"),
            corner_radius=10,
            border_width=1,
            border_color=self._c("border"),
        )
        tree_shell.grid(row=1, column=0, sticky="nsew")
        tree_shell.grid_columnconfigure(0, weight=1)
        tree_shell.grid_rowconfigure(0, weight=1)
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Batch.Treeview",
            background=self._c("field"),
            fieldbackground=self._c("field"),
            foreground=self._c("text"),
            bordercolor=self._c("border"),
            rowheight=30,
            font=(self._font_family, 11),
        )
        style.map(
            "Batch.Treeview",
            background=[("selected", self._c("primary"))],
            foreground=[("selected", "#FFFFFF")],
        )
        style.configure(
            "Batch.Treeview.Heading",
            background=self._c("surface_alt"),
            foreground=self._c("muted"),
            bordercolor=self._c("border"),
            font=(self._font_family, 11, "bold"),
        )
        self._batch_tree = ttk.Treeview(
            tree_shell,
            columns=("select", "number", "name", "voice", "chars", "status"),
            show="headings",
            style="Batch.Treeview",
            selectmode="extended",
        )
        headings = (
            ("select", "☐", 44, "center"),
            ("number", self._t("batch_table_number"), 54, "center"),
            ("name", self._t("batch_table_name"), 230, "w"),
            ("voice", self._t("batch_table_voice"), 190, "w"),
            ("chars", self._t("batch_table_chars"), 70, "center"),
            ("status", self._t("batch_table_status"), 130, "center"),
        )
        for key, label, width, anchor in headings:
            self._batch_tree.heading(key, text=label)
            self._batch_tree.column(key, width=width, minwidth=48, anchor=anchor, stretch=key in ("name", "voice"))
        self._batch_tree.heading("select", command=self._toggle_all_file_batch_selection)
        self._batch_tree.column("select", minwidth=40, stretch=False)
        scrollbar = ttk.Scrollbar(tree_shell, orient="vertical", command=self._batch_tree.yview)
        self._batch_tree.configure(yscrollcommand=scrollbar.set)
        self._batch_tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8, padx=(0, 6))
        self._batch_tree.bind("<<TreeviewSelect>>", self._on_batch_tree_selected)
        self._batch_tree.bind("<Control-a>", self._select_all_file_batch_rows)
        self._batch_tree.bind("<Control-A>", self._select_all_file_batch_rows)
        self._batch_tree.bind("<Button-1>", self._on_batch_tree_click, add="+")
        self._batch_tree.bind("<Button-3>", self._on_batch_tree_context)
        self._batch_tree.bind("<Double-1>", lambda _event: self._on_batch_edit_selected())
        self._batch_context_menu = tk.Menu(self, tearoff=0)
        self._batch_context_menu.add_command(label=self._t("batch_save_selected"), command=self._on_batch_download_selected)
        self._batch_context_menu.add_command(label=self._t("batch_retry_selected"), command=self._on_batch_retry_selected)
        self._batch_context_menu.add_command(label=self._t("batch_edit_text"), command=self._on_batch_edit_selected)
        self._batch_context_menu.add_separator()
        self._batch_context_menu.add_command(label=self._t("batch_remove"), command=self._on_batch_remove_selected)
        self._batch_frame.grid_remove()

        # CTkScrollableFrame is backed by a native Canvas on Windows. Keeping its
        # scrolling surface square prevents Canvas redraw trails around rounded borders.
        deck_shell = ctk.CTkFrame(
            workspace,
            width=375,
            corner_radius=16,
            fg_color=self._c("card"),
            border_width=1,
            border_color=self._c("border"),
        )
        deck_shell.grid(row=0, column=2, sticky="nsew")
        self._deck_shell = deck_shell

        # A 9px draggable gutter mirrors the split-view interaction users
        # already know from editors: the content pane and the voice pane keep
        # their own widths while the divider moves, and the choice persists.
        splitter = ctk.CTkFrame(
            workspace,
            width=9,
            corner_radius=0,
            fg_color="transparent",
        )
        splitter.grid(row=0, column=1, sticky="ns", padx=(0, 0))
        splitter.grid_propagate(False)
        splitter_handle = ctk.CTkFrame(
            splitter, width=2, height=44, corner_radius=2, fg_color=self._c("border")
        )
        splitter_handle.place(relx=0.5, rely=0.5, anchor="center")
        self._splitter = splitter
        self._splitter_handle = splitter_handle
        for widget in (splitter, splitter_handle):
            widget.configure(cursor="sb_h_double_arrow")
            widget.bind("<Enter>", self._on_splitter_enter)
            widget.bind("<Leave>", self._on_splitter_leave)
            widget.bind("<ButtonPress-1>", self._on_splitter_press)
            widget.bind("<B1-Motion>", self._on_splitter_drag)
            widget.bind("<ButtonRelease-1>", self._on_splitter_release)
        splitter.bind("<Double-Button-1>", lambda _event: self._set_deck_width(375))
        deck_shell.grid_columnconfigure(0, weight=1)
        deck_shell.grid_rowconfigure(0, weight=1)
        deck_shell.grid_rowconfigure(1, weight=0)
        # The action area lives in a fixed footer so the primary "生成" button
        # stays reachable even when the settings panel has to scroll on shorter
        # windows or high-DPI displays.
        deck_shell.grid_rowconfigure(1, weight=0)
        deck = ctk.CTkScrollableFrame(
            deck_shell,
            width=373,
            height=520,
            corner_radius=0,
            fg_color=self._c("card"),
            border_width=0,
            scrollbar_fg_color=self._c("card"),
            scrollbar_button_color=self._c("border"),
            scrollbar_button_hover_color=self._c("card_raised"),
        )
        deck.grid(row=0, column=0, sticky="nsew", padx=1, pady=(1, 0))
        deck.grid_columnconfigure(0, weight=1)
        deck._parent_frame.grid_propagate(False)
        deck_footer = ctk.CTkFrame(
            deck_shell, fg_color=self._c("card"), corner_radius=0, border_width=0
        )
        deck_footer.grid(row=1, column=0, sticky="ew", padx=1, pady=(0, 1))
        deck_footer.grid_columnconfigure(0, weight=1)
        ctk.CTkFrame(deck_footer, height=1, fg_color=self._c("border")).grid(
            row=0, column=0, sticky="ew"
        )

        self._rate_var = tk.IntVar(value=getattr(self, "_rate_value", DEFAULT_RATE))
        self._volume_var = tk.IntVar(value=getattr(self, "_volume_value", DEFAULT_VOLUME))
        self._pitch_var = tk.IntVar(value=getattr(self, "_pitch_value", DEFAULT_PITCH))

        voice_header = ctk.CTkFrame(deck, fg_color="transparent")
        voice_header.grid(row=0, column=0, sticky="ew", padx=18, pady=(9, 3))
        voice_header.grid_columnconfigure(0, weight=1)
        voice_header.grid_columnconfigure(1, weight=0)
        ctk.CTkLabel(
            voice_header,
            text=self._t("voice"),
            text_color=self._c("text"),
            font=self._font(size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        # Source is a deliberate dropdown.  It separates Microsoft's online
        # catalogue from the optional offline pack without making the two
        # appear to be one mixed vendor list.
        provider_row = ctk.CTkFrame(deck, fg_color="transparent")
        provider_row.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 6))
        provider_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            provider_row,
            text=self._t("voice_provider"),
            text_color=self._c("muted"),
            font=self._font(size=12, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self._provider_var = tk.StringVar(value=self._provider_label())
        self._provider_switch = ctk.CTkComboBox(
            provider_row,
            values=[
                self._provider_option(PROVIDER_EDGE),
                self._provider_option(PROVIDER_KOKORO),
            ],
            variable=self._provider_var,
            height=32,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            button_color=self._c("primary"),
            button_hover_color=self._c("primary_hover"),
            text_color=self._c("text"),
            dropdown_fg_color=self._c("surface"),
            dropdown_hover_color=self._c("card_raised"),
            font=self._font(size=12),
            dropdown_font=self._font(size=12),
            command=self._on_provider_changed,
        )
        self._provider_switch.grid(row=0, column=1, sticky="ew")

        local_panel = ctk.CTkFrame(deck, fg_color="transparent")
        local_panel.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 2))
        local_panel.grid_columnconfigure(0, weight=1)
        self._local_status_label = ctk.CTkLabel(
            local_panel,
            text=self._local_status_text(),
            text_color=self._c("muted"),
            anchor="w",
            justify="left",
            wraplength=330,
            font=self._font(size=10),
        )
        self._local_status_label.grid(row=0, column=0, sticky="ew")
        self._btn_local_download = ctk.CTkButton(
            local_panel,
            text=self._t("local_download"),
            width=96,
            height=30,
            font=self._font(size=11, weight="bold"),
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            command=self._toggle_local_model_download,
        )
        self._btn_local_download.grid(row=0, column=1, padx=(6, 0), sticky="ne")
        self._local_panel = local_panel

        selectors = ctk.CTkFrame(deck, fg_color="transparent")
        selectors.grid(row=3, column=0, sticky="ew", padx=18, pady=(2, 2))
        selectors.grid_columnconfigure(0, weight=1, uniform="voice_filter")
        selectors.grid_columnconfigure(1, weight=1, uniform="voice_filter")
        lang_cell = ctk.CTkFrame(selectors, fg_color="transparent")
        lang_cell.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        ctk.CTkLabel(lang_cell, text=self._t("lang"), text_color=self._c("muted"), font=self._font(size=11, weight="bold")).pack(anchor="w")
        self._lang_var = tk.StringVar(value="")
        self._lang_combo = ctk.CTkComboBox(
            lang_cell, values=[], variable=self._lang_var, height=32,
            fg_color=self._c("field"), border_color=self._c("border"),
            button_color=self._c("primary"), button_hover_color=self._c("primary_hover"),
            text_color=self._c("text"), dropdown_fg_color=self._c("surface"),
            dropdown_hover_color=self._c("card_raised"),
            font=self._font(size=12), dropdown_font=self._font(size=12),
            command=self._on_language_changed,
        )
        self._lang_combo.pack(fill="x")

        gender_cell = ctk.CTkFrame(selectors, fg_color="transparent")
        gender_cell.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        ctk.CTkLabel(gender_cell, text=self._t("gender"), text_color=self._c("muted"), font=self._font(size=11, weight="bold")).pack(anchor="w")
        self._gender_var = tk.StringVar(value="")
        self._gender_combo = ctk.CTkComboBox(
            gender_cell, values=[], variable=self._gender_var, height=32,
            fg_color=self._c("field"), border_color=self._c("border"),
            button_color=self._c("primary"), button_hover_color=self._c("primary_hover"),
            text_color=self._c("text"), dropdown_fg_color=self._c("surface"),
            dropdown_hover_color=self._c("card_raised"),
            font=self._font(size=12), dropdown_font=self._font(size=12),
            command=self._on_gender_changed,
        )
        self._gender_combo.pack(fill="x")

        # 音色 最终列表
        ctk.CTkLabel(deck, text=self._t("voice"), text_color=self._c("muted"), font=self._font(size=11, weight="bold")).grid(row=4, column=0, sticky="w", padx=18, pady=(5, 2))
        self._voice_var = tk.StringVar(value=self._display_name(self._selected_voice_code))
        self._voice_combo = VoicePicker(
            deck,
            values=[self._voice_var.get()],
            command=self._on_voice_changed,
            is_favorite=self._is_display_favorite,
            on_toggle_favorite=self._toggle_favorite_for_display,
            font=self._font(size=12),
            text_color=self._c("text"),
            muted_color=self._c("muted"),
            field_color=self._c("field"),
            border_color=self._c("border"),
            popup_color=self._c("surface"),
            hover_color=self._c("card_raised"),
            accent_color=self._c("primary"),
            star_color=self._c("warning"),
        )
        self._voice_combo.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 5))

        voice_filter = ctk.CTkFrame(deck, fg_color="transparent")
        voice_filter.grid(row=6, column=0, sticky="ew", padx=18, pady=(0, 5))
        voice_filter.grid_columnconfigure(0, weight=1)
        self._voice_search_entry = ctk.CTkEntry(
            voice_filter,
            placeholder_text=self._t("voice_search"),
            height=32,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
            placeholder_text_color=self._c("muted"),
            font=self._font(size=12),
        )
        if self._voice_query:
            self._voice_search_entry.insert(0, self._voice_query)
        self._voice_search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self._voice_search_entry._entry.bind(
            "<KeyRelease>", self._schedule_voice_filter
        )
        self._voice_search_entry._entry.bind("<Escape>", self._clear_voice_query)
        self._btn_voice_preview = ctk.CTkButton(
            voice_filter,
            text=self._t("voice_preview"),
            width=110,
            height=32,
            font=self._font(size=11, weight="bold"),
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            command=self._toggle_voice_preview,
        )
        self._btn_voice_preview.grid(row=0, column=1)

        self._favorites_toggle = ctk.CTkCheckBox(
            voice_header,
            text=self._favorite_filter_text(),
            variable=tk.BooleanVar(value=self._favorites_only),
            command=self._toggle_favorites_view,
            font=self._font(size=11),
            text_color=self._c("muted"),
            border_color=self._c("border"),
            hover_color=self._c("card_raised"),
            fg_color=self._c("primary"),
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
        )
        self._favorites_toggle.grid(row=0, column=1, sticky="e")

        voice_details = ctk.CTkFrame(deck, fg_color="transparent")
        voice_details.grid(row=7, column=0, sticky="ew", padx=18, pady=(0, 3))
        voice_details.grid_columnconfigure(0, weight=1)
        voice_details.grid_columnconfigure(1, weight=0)
        voice_details.grid_columnconfigure(2, weight=0)
        self._voice_info = ctk.CTkLabel(
            voice_details,
            text="",
            text_color=self._c("muted"),
            anchor="w",
            justify="left",
            wraplength=330,
            font=self._font(size=11),
        )
        self._voice_info.grid(row=0, column=0, columnspan=3, sticky="ew")
        actions = ctk.CTkFrame(voice_details, fg_color="transparent")
        actions.grid(row=1, column=0, columnspan=3, pady=(2, 0), sticky="e")
        self._btn_reload_voices = ctk.CTkButton(
            actions,
            text=self._t("reload_voices"),
            width=106,
            height=28,
            font=self._font(size=10),
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            state="disabled",
            command=self._retry_load_voices,
        )
        self._btn_restore_defaults = ctk.CTkButton(actions, text=self._t("restore"), width=96, height=28, font=self._font(size=10), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=self._restore_default_settings)
        self._btn_restore_defaults.pack(side="left")

        # 当前模式的音频设置统一放在右侧，避免顶部内容操作互相挤压。
        mode_settings = ctk.CTkFrame(deck, corner_radius=12, fg_color=self._c("surface_alt"), border_width=1, border_color=self._c("border"))
        mode_settings.grid(row=8, column=0, sticky="ew", padx=18, pady=(4, 6))
        mode_settings.grid_columnconfigure(0, weight=1)
        header = ctk.CTkFrame(mode_settings, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(7, 4))
        header.grid_columnconfigure(0, weight=1)
        self._mode_settings_title = ctk.CTkLabel(header, text="", text_color=self._c("text"), anchor="w", font=self._font(size=12, weight="bold"))
        self._mode_settings_title.grid(row=0, column=0, sticky="w")
        self._mode_settings_expand = ctk.CTkButton(
            header,
            text=self._t("expand"),
            width=58,
            height=24,
            font=self._font(size=10, weight="bold"),
            fg_color=self._c("field"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            command=self._toggle_mode_settings,
        )
        self._mode_settings_expand.grid(row=0, column=1, sticky="e")
        self._mode_settings_title.bind(
            "<Button-1>", lambda _event: self._toggle_mode_settings()
        )
        self._mode_settings_title.configure(cursor="hand2")

        body = ctk.CTkFrame(mode_settings, fg_color="transparent")
        body.grid(row=1, column=0, sticky="ew")
        body.grid_columnconfigure(0, weight=1)
        self._mode_settings_body = body
        parameters = ctk.CTkFrame(
            body,
            corner_radius=0,
            fg_color=self._c("card"),
        )
        for column in range(3):
            parameters.grid_columnconfigure(column, weight=1, uniform="voice_control")
        parameters.grid(row=0, column=0, sticky="ew", padx=4, pady=(0, 6))
        self._rate_var = tk.IntVar(value=getattr(self, "_rate_value", DEFAULT_RATE))
        self._volume_var = tk.IntVar(value=getattr(self, "_volume_value", DEFAULT_VOLUME))
        self._pitch_var = tk.IntVar(value=getattr(self, "_pitch_value", DEFAULT_PITCH))
        self._add_slider_card(
            parameters, 0, self._t("rate"), self._rate_var, -50, 100, self._fmt_rate
        )
        self._add_slider_card(
            parameters, 1, self._t("volume"), self._volume_var, -50, 100, self._fmt_volume
        )
        self._pitch_slider = self._add_slider_card(
            parameters, 2, self._t("pitch"), self._pitch_var, -20, 20, self._fmt_pitch
        )
        self._mode_settings_hint = ctk.CTkLabel(body, text="", text_color=self._c("muted"), anchor="w", justify="left", wraplength=290, font=self._font(size=10))
        self._mode_settings_hint.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 5))

        pause_row = ctk.CTkFrame(body, fg_color="transparent")
        pause_row.grid(row=2, column=0, sticky="ew", padx=4)
        pause_row.grid_columnconfigure(0, weight=1)
        self._sentence_pause_row = pause_row
        self._sentence_pause_check = ctk.CTkCheckBox(
            pause_row,
            text=self._t("sentence_pause_enable"),
            variable=tk.BooleanVar(value=self._sentence_pause_enabled),
            command=self._toggle_sentence_pause,
            font=self._font(size=12, weight="bold"),
            text_color=self._c("text"),
            border_color=self._c("border"),
            hover_color=self._c("card_raised"),
            fg_color=self._c("primary"),
            checkbox_width=20, checkbox_height=20, border_width=2,
        )
        self._sentence_pause_check.grid(row=0, column=0, sticky="w")
        self._pause_var = tk.StringVar(value=str(self._sentence_pause_ms))
        self._pause_duration_row = ctk.CTkFrame(pause_row, fg_color="transparent")
        self._pause_duration_row.grid(row=1, column=0, sticky="w", pady=(5, 0))
        self._pause_duration_label = ctk.CTkLabel(self._pause_duration_row, text=self._t("pause_duration"), text_color=self._c("muted"), font=self._font(size=11))
        self._pause_duration_label.pack(side="left", padx=(0, 8))
        self._pause_entry = ctk.CTkEntry(self._pause_duration_row, textvariable=self._pause_var, width=82, height=30, justify="right", fg_color=self._c("field"), border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=12))
        self._pause_entry.pack(side="left")
        self._pause_entry.bind("<FocusOut>", self._on_pause_changed)
        self._pause_entry.bind("<Return>", self._on_pause_changed)
        self._pause_unit_label = ctk.CTkLabel(self._pause_duration_row, text=self._t("pause_unit"), text_color=self._c("muted"), font=self._font(size=11))
        self._pause_unit_label.pack(side="left", padx=(6, 0))
        self._sentence_pause_hint = ctk.CTkLabel(
            pause_row,
            text=self._t("pause_range_hint"),
            text_color=self._c("muted"),
            anchor="w",
            justify="left",
            wraplength=360,
            font=self._font(size=10),
        )
        self._sentence_pause_hint.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self._punctuation_label = ctk.CTkLabel(pause_row, text=self._t("pause_punctuation"), text_color=self._c("muted"), anchor="w", font=self._font(size=11, weight="bold"))
        self._punctuation_label.grid(row=3, column=0, sticky="w", pady=(9, 3))
        self._punctuation_frame = ctk.CTkFrame(pause_row, fg_color=self._c("field"), corner_radius=8, border_width=1, border_color=self._c("border"))
        self._punctuation_frame.grid(row=4, column=0, sticky="ew")
        for column in range(2):
            self._punctuation_frame.grid_columnconfigure(column, weight=1, uniform="punctuation")
        punctuation_defs = (
            ("comma", ",", {"，", ","}),
            ("period", "。", {"。", "."}),
            ("exclamation", "!", {"！", "!"}),
            ("question", "?", {"？", "?"}),
            ("semicolon", ";", {"；", ";"}),
        )
        for index, (key, mark, marks) in enumerate(punctuation_defs):
            var = tk.BooleanVar(value=bool(marks & self._sentence_pause_marks))
            label = f"{self._t('punctuation_' + key)}  {mark}"
            check = ctk.CTkCheckBox(
                self._punctuation_frame, text=label, variable=var,
                command=self._on_punctuation_changed, font=self._font(size=12),
                text_color=self._c("text"), border_color=self._c("border"),
                text_color_disabled=self._c("disabled_text"),
                hover_color=self._c("card_raised"), fg_color=self._c("primary"),
                checkbox_width=20, checkbox_height=20, border_width=2,
            )
            row, column = divmod(index, 2)
            check.grid(row=row, column=column, sticky="w", padx=(12, 8), pady=(8 if row == 0 else 4, 8 if row == 2 else 4))
            self._punctuation_checks[key] = (var, marks, check)
        self._set_sentence_pause_controls_enabled(self._sentence_pause_enabled)

        self._line_pause_section = ctk.CTkFrame(body, fg_color=self._c("field"), corner_radius=8, border_width=1, border_color=self._c("border"))
        self._line_pause_section.grid(row=3, column=0, sticky="ew", padx=4, pady=(9, 4))
        self._line_pause_section.grid_columnconfigure(0, weight=1)
        self._line_pause_check = ctk.CTkCheckBox(self._line_pause_section, text=self._t("line_pause_enable"), variable=tk.BooleanVar(value=self._line_pause_enabled), command=self._toggle_line_pause, font=self._font(size=11, weight="bold"), text_color=self._c("text"), border_color=self._c("border"), hover_color=self._c("card_raised"), fg_color=self._c("primary"), checkbox_width=20, checkbox_height=20, border_width=2)
        self._line_pause_check.grid(row=0, column=0, sticky="w", padx=10, pady=(7, 0))
        self._line_pause_var = tk.StringVar(value=str(self._line_pause_ms))
        line_duration_row = ctk.CTkFrame(self._line_pause_section, fg_color="transparent")
        line_duration_row.grid(row=1, column=0, sticky="w", padx=10, pady=(4, 7))
        ctk.CTkLabel(line_duration_row, text=self._t("pause_duration"), text_color=self._c("muted"), font=self._font(size=11)).pack(side="left", padx=(0, 8))
        self._line_pause_entry = ctk.CTkEntry(line_duration_row, textvariable=self._line_pause_var, width=82, height=30, justify="right", fg_color=self._c("surface"), border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=12))
        self._line_pause_entry.pack(side="left")
        self._line_pause_entry.bind("<FocusOut>", self._on_line_pause_changed)
        self._line_pause_entry.bind("<Return>", self._on_line_pause_changed)
        ctk.CTkLabel(line_duration_row, text=self._t("pause_unit"), text_color=self._c("muted"), font=self._font(size=11)).pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            self._line_pause_section,
            text=self._t("pause_range_hint"),
            text_color=self._c("muted"),
            anchor="w",
            justify="left",
            wraplength=360,
            font=self._font(size=10),
        ).grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 7))
        self._set_line_pause_controls_enabled(self._line_pause_enabled)

        timeline_row = ctk.CTkFrame(body, fg_color="transparent")
        timeline_row.grid(row=4, column=0, sticky="ew", padx=4)
        self._timeline_var = tk.BooleanVar(value=self._timeline_enabled)
        self._timeline_check = ctk.CTkCheckBox(timeline_row, text=self._t("timeline"), variable=self._timeline_var, command=self._toggle_timeline, font=self._font(size=12), text_color=self._c("text"), border_color=self._c("border"), hover_color=self._c("card_raised"), fg_color=self._c("primary"), checkbox_width=20, checkbox_height=20, border_width=2)
        self._timeline_check.pack(side="left")
        ctk.CTkButton(timeline_row, text=" ? ", width=30, height=24, font=self._font(size=12, weight="bold"), fg_color="transparent", hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"), command=self._show_timeline_help).pack(side="left", padx=(6, 0))

        self._srt_var = tk.BooleanVar(value=self._srt_enabled)
        self._srt_check = ctk.CTkCheckBox(body, text=self._t("srt_subtitles"), variable=self._srt_var, command=self._toggle_srt, font=self._font(size=12), text_color=self._c("text"), border_color=self._c("border"), hover_color=self._c("card_raised"), fg_color=self._c("primary"), checkbox_width=20, checkbox_height=20, border_width=2)
        self._srt_check.grid(row=5, column=0, sticky="w", padx=4, pady=(4, 4))
        self._srt_fill_var = tk.BooleanVar(value=self._srt_fill_line_pause)
        self._srt_fill_check = ctk.CTkCheckBox(body, text=self._t("srt_fill_line_pause"), variable=self._srt_fill_var, command=self._toggle_srt_fill, font=self._font(size=11), text_color=self._c("text"), border_color=self._c("border"), hover_color=self._c("card_raised"), fg_color=self._c("primary"), checkbox_width=18, checkbox_height=18, border_width=2)
        self._srt_fill_check.grid(row=6, column=0, sticky="w", padx=22, pady=(0, 3))
        self._srt_fill_hint = ctk.CTkLabel(
            body,
            text=self._t("srt_fill_line_pause_hint"),
            text_color=self._c("muted"),
            anchor="w",
            justify="left",
            wraplength=280,
            font=self._font(size=10),
        )
        self._srt_fill_hint.grid(row=7, column=0, sticky="ew", padx=(22, 4), pady=(0, 8))
        # Keep the hint wrapped inside the panel instead of letting a fixed
        # wraplength push text past the frame edge on narrow windows.
        mode_settings.bind("<Configure>", self._on_mode_settings_resize, add="+")
        body.grid_remove()
        self._update_srt_fill_visibility()
        self._sync_mode_settings_visibility()

        status_row = ctk.CTkFrame(deck_footer, fg_color="transparent")
        status_row.grid(row=1, column=0, sticky="ew", padx=18, pady=(8, 3))
        status_row.grid_columnconfigure(1, weight=1)
        self._stall_indicator = ctk.CTkButton(
            status_row,
            text="!",
            width=22,
            height=22,
            corner_radius=11,
            font=self._font(size=13, weight="bold"),
            fg_color=self._c("warning"),
            hover_color=self._c("card_raised"),
            text_color="#17233A",
            command=self._toggle_stall_popover,
        )
        self._stall_indicator.grid(row=0, column=0, padx=(0, 6))
        self._stall_indicator.grid_remove()
        self._stall_indicator.bind("<Enter>", lambda _event: self._show_stall_popover())
        self._stall_indicator.bind("<Leave>", lambda _event: self._schedule_stall_popover_hide())
        self._status_label = ctk.CTkLabel(status_row, text=self._t("ready"), text_color=self._c("success"), font=self._font(size=12, weight="bold"))
        self._status_label.grid(row=0, column=1, sticky="w")
        self._btn_pause = ctk.CTkButton(status_row, text=self._t("pause_task"), command=self._on_task_pause_toggle, width=60, height=22, font=self._font(size=11), fg_color="transparent", hover_color=self._c("card_raised"), text_color=self._c("accent"), state="disabled")
        self._btn_pause.grid(row=0, column=2, sticky="e", padx=(0, 4))
        self._btn_stop = ctk.CTkButton(status_row, text=self._t("stop"), command=self._on_stop, width=60, height=22, font=self._font(size=11), fg_color="transparent", hover_color=self._c("card_raised"), text_color=self._c("danger"), state="disabled")
        self._btn_stop.grid(row=0, column=3, sticky="e")
        self._progress = ctk.CTkProgressBar(deck_footer, height=8, mode="determinate", progress_color=self._c("primary"), fg_color=self._c("border"))
        self._progress.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 5))
        self._progress.set(0)

        actions = ctk.CTkFrame(deck_footer, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 9))
        actions.grid_columnconfigure(0, weight=1)
        actions.grid_columnconfigure(1, weight=1)
        self._btn_generate = ctk.CTkButton(actions, text=self._t("generate"), command=self._on_generate, height=36, font=self._font(size=14, weight="bold"), fg_color=self._c("primary"), hover_color=self._c("primary_hover"), text_color="#FFFFFF")
        self._btn_generate.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self._btn_dub_pages = ctk.CTkButton(actions, text=self._t("page_dub"), command=self._on_dub_pages, height=32, font=self._font(size=12, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"))
        self._btn_dub_pages.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        # Secondary actions share one row.  The four-line footer made the voice
        # section almost invisible at the minimum supported window height.
        self._btn_play = ctk.CTkButton(actions, text=self._t("play"), command=self._on_play, width=72, height=30, font=self._font(size=11, weight="bold"), fg_color=self._c("surface_alt"), hover_color=self._c("border"), text_color=self._c("text"))
        self._btn_play.grid(row=2, column=0, sticky="ew", padx=(0, 3))
        self._btn_save = ctk.CTkButton(actions, text=self._t("save"), command=self._on_save, width=80, height=30, font=self._font(size=11, weight="bold"), fg_color=self._c("star"), hover_color=self._c("star_hover"), border_width=1, border_color=self._c("warning"), text_color=self._c("warning"))
        self._btn_save.grid(row=2, column=1, sticky="ew", padx=(0, 3))
        self._btn_result_preview = ctk.CTkButton(actions, text=self._t("result_short"), command=self._open_result_preview, width=52, height=30, font=self._font(size=11, weight="bold"), fg_color="transparent", hover_color=self._c("card_raised"), border_width=1, border_color=self._c("border"), text_color=self._c("accent"))
        self._btn_result_preview.grid(row=2, column=2, sticky="ew")
        actions.grid_columnconfigure(2, weight=0)
        self._configure_highlight_tag()
        self._update_provider_ui()
        self._sync_voice_preview_button()
        self._sync_generated_status()
        self._update_generated_buttons()
        self._update_voice_info()
        self._update_page_bar()
        self._update_mode_ui()

    def _add_slider_card(self, master, column, label, variable, minimum, maximum, formatter):
        card = ctk.CTkFrame(master, fg_color="transparent")
        card.grid(row=0, column=column, sticky="ew", padx=6, pady=(3, 2))
        card.grid_columnconfigure(0, weight=1)
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text=label, text_color=self._c("muted"), anchor="w", font=self._font(size=10, weight="bold")).grid(row=0, column=0, sticky="w")
        value_label = ctk.CTkLabel(header, text=formatter(variable.get()), text_color=self._c("accent"), anchor="e", font=self._font(size=10, weight="bold"))
        value_label.grid(row=0, column=1, sticky="e")
        def _on_slider_change(value):
            value_label.configure(text=formatter(value))
            self._on_file_item_control_changed()

        slider = ctk.CTkSlider(card, height=12, from_=minimum, to=maximum, variable=variable, button_color=self._c("primary"), button_hover_color=self._c("primary_hover"), progress_color=self._c("primary"), fg_color=self._c("border"), command=_on_slider_change)
        slider.grid(row=1, column=0, sticky="ew")
        return slider

    def _fmt_rate(self, value):
        return f"{'+' if value >= 0 else ''}{int(value)}%"

    def _fmt_volume(self, value):
        return f"{'+' if value >= 0 else ''}{int(value)}%"

    def _fmt_pitch(self, value):
        return f"{'+' if value >= 0 else ''}{int(value)}Hz"

    def _build_log(self):
        log_frame = ctk.CTkFrame(self, corner_radius=18, fg_color=self._c("surface"), border_width=1, border_color=self._c("border"))
        log_frame.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 8))
        log_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(log_frame, text=self._t("log"), text_color=self._c("text"), font=self._font(size=13, weight="bold")).grid(row=0, column=0, sticky="w", padx=16, pady=(9, 2))
        # Keep enough inner height that the newest two lines are never
        # clipped by the rounded canvas when the view is scrolled to the end.
        self._log = ctk.CTkTextbox(log_frame, height=92, corner_radius=10, fg_color=self._c("log"), text_color=self._c("text"), border_width=0, font=self._font(size=12), spacing1=2, spacing3=2)
        self._log.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))
        self._log.configure(state="disabled")

    def _build_footer(self):
        footer = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 10))
        footer.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(footer, text=self._t("footer"), text_color=self._c("muted"), font=self._font(size=11)).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            footer, text=self._t("licenses"), width=96, height=24,
            font=self._font(size=11), command=self._open_licenses,
        ).grid(row=0, column=1, sticky="w", padx=8)
        qq_suffix = f"（QQ {DEVELOPER_QQ}）" if self._language == "zh" else f" (QQ {DEVELOPER_QQ})"
        ctk.CTkLabel(footer, text=f"{self._t('developer')} · {DEVELOPER}{qq_suffix}  |  {REPOSITORY_DISPLAY}", text_color=self._c("muted"), font=self._font(size=11)).grid(row=0, column=2, sticky="e")

    def _open_licenses(self):
        directory = resource_path("legal") if getattr(sys, "frozen", False) else resource_path(".")
        try:
            os.startfile(str(directory))
        except (AttributeError, OSError):
            webbrowser.open(directory.as_uri())

    # ============================================================ 事件绑定

    def _bind_events(self):
        self._textbox.bind("<KeyRelease>", self._on_text_edited)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ============================================================ 后台任务

    def _start_background_jobs(self):
        threading.Thread(target=self._load_voices, daemon=True).start()
        threading.Thread(target=self._probe_worker, daemon=True).start()
        if not self._update_check_running:
            self._update_check_running = True
            threading.Thread(
                target=self._update_check_worker,
                args=(False,),
                daemon=True,
            ).start()
        self._schedule_poll_ui()

    def _load_voices(self):
        proxy = detect_proxy()
        last_err = ""
        for attempt in range(1, 4):
            try:
                voices = list_tts_voices(proxy=proxy)
                self._ui_q.put(("voices", voices, ""))
                return
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)[:300]
                if attempt < 3:
                    time.sleep(3)
        self._ui_q.put(("voices", [], last_err))

    def _probe_worker(self):
        result = probe_network()
        self._ui_q.put(("network", result))

    def _update_check_worker(self, manual=False):
        result = check_for_updates(APP_VERSION)
        self._ui_q.put(("update_result", result, manual))

    def _on_check_updates(self):
        if self._update_check_running:
            return
        self._update_check_running = True
        self.log("开始检查更新…" if self._language == "zh" else "Checking for updates…")
        threading.Thread(
            target=self._update_check_worker,
            args=(True,),
            daemon=True,
        ).start()

    # ============================================================ UI 轮询

    def _schedule_poll_ui(self, delay=None):
        if self._poll_after is not None:
            return
        if delay is None:
            busy = self._busy or self._voice_preview_state in (
                "generating",
                "playing",
            )
            delay = 100 if busy else 400
        self._poll_after = self.after(delay, self._poll_ui)

    def _poll_ui(self):
        self._poll_after = None
        try:
            while True:
                item = self._ui_q.get_nowait()
                self._handle_ui_message(item)
        except queue.Empty:
            pass

        self._schedule_poll_ui()

    def _handle_ui_message(self, item):
        kind = item[0]
        if kind == "network":
            result: ProbeResult = item[1]
            self._apply_network_result(result)
        elif kind == "voices":
            voices, err = item[1], item[2]
            self._apply_voices(voices, err)
        elif kind == "voice_preview_done":
            self._handle_voice_preview_done(item[1], item[2], item[3])
        elif kind == "local_download_progress":
            self._on_local_download_progress(item[1], item[2])
        elif kind == "local_download_done":
            self._on_local_download_done(item[1], item[2])
        elif kind == "update_result":
            self._apply_update_result(item[1], item[2])
        elif kind == "log":
            self.log(item[1])
        elif kind == "progress":
            percent, written = item[1], item[2]
            current_page, total_pages = None, None
            if len(item) > 4:
                current_page, total_pages = item[3], item[4]
            if current_page is not None:
                is_line = self._batch_mode == "line"
                if self._line_batch_running and 0 < current_page <= len(self._pages) and self._page_index != current_page - 1:
                    self._load_page_into_ui(current_page - 1, during_generation=True)
                label = (
                    f"Dubbing {'line' if is_line else 'page'} {current_page}/{total_pages}… {percent:.0f}% · {written / 1024:.0f} KB"
                    if self._language == "en"
                    else f"{'逐行' if is_line else '逐页'}配音 第 {current_page}/{total_pages} {'行' if is_line else '页'}… {percent:.0f}% · 已接收 {written / 1024:.0f} KB"
                )
            else:
                label = (
                    f"Synthesizing… {percent}% · {written / 1024:.0f} KB"
                    if self._language == "en"
                    else f"正在合成… {percent}% · 已接收 {written / 1024:.0f} KB"
                )
            self._progress.configure(mode="determinate")
            self._progress.set(percent / 100)
            if self._line_batch_running and self._task_paused:
                label = self._t("pause_pending")
            self._status_label.configure(text=label)
        elif kind == "batch_paused":
            if self._line_batch_running and self._task_paused:
                self._status_label.configure(text=self._t("task_paused"))
        elif kind == "file_progress":
            index, item_percent, overall, written = item[1], item[2], item[3], item[4]
            self._update_file_item_status(index, "generating", item_percent)
            self._progress.configure(mode="determinate")
            self._progress.set(max(0.0, min(100.0, overall)) / 100)
            self._status_label.configure(
                text=(
                    f"Batch file {index + 1}/{len(self._file_items)}… "
                    f"{item_percent:.0f}% · {written / 1024:.0f} KB"
                    if self._language == "en"
                    else f"批量文件 第 {index + 1}/{len(self._file_items)} 个… "
                    f"{item_percent:.0f}% · 已接收 {written / 1024:.0f} KB"
                )
            )
        elif kind == "batch_item_update":
            self._update_file_item_status(item[1], item[2], item[3], item[4])
        elif kind == "task_done":
            self._on_task_done(item[1], item[2])
        elif kind == "batch_done":
            self._on_batch_done(item[1])
        elif kind == "result_row_done":
            self._on_result_row_done(item[1], item[2])
        elif kind == "stall_clear":
            self._hide_stall_notice()
        elif kind == "stall_show":
            self._show_stall_notice(item[1])

    # ============================================================ 网络

    def _on_check_network(self):
        self._net_dot.configure(text="●  检测中…", text_color="#e0af68")
        self.log("开始检测网络…")
        threading.Thread(target=self._probe_worker, daemon=True).start()

    def _apply_network_result(self, result: ProbeResult):
        if result.reachable:
            self._net_dot.configure(
                text=self._t("network_ok", latency=result.latency_ms), text_color="#9ece6a"
            )
            proxy = result.proxy or detect_proxy()
            note = f"（代理：{proxy}）" if proxy else ""
            self.log(f"网络检测通过{note}")
        else:
            self._net_dot.configure(text=self._t("network_bad"), text_color="#f7768e")
            if result.proxy:
                self.log(
                    f"[网络] 不可达，检测到代理 {result.proxy}，"
                    "可能是网络不通或代理设置不正确。"
                )
            else:
                self.log(
                    f"[网络] 不可达（{result.error}）。生成可能很慢或失败，建议检查网络后重试。"
                )

    # ============================================================ 更新检测

    def _apply_update_result(self, result: UpdateCheckResult, manual: bool):
        self._update_check_running = False
        if result.error:
            if manual:
                messagebox.showwarning(
                    self._app_name(),
                    f"{self._t('update_check_failed_title')}：\n\n{result.error}",
                )
            return
        if result.update_available and result.latest is not None:
            self._show_update_dialog(result.latest)
            return
        if manual:
            messagebox.showinfo(
                self._app_name(),
                self._t("update_up_to_date", version=APP_VERSION),
            )

    def _show_update_dialog(self, release: ReleaseInfo):
        if self._update_dialog_open:
            return
        self._update_dialog_open = True
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("update_available_title"))
        dialog.geometry("650x580")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.after(100, dialog.lift)

        def close_dialog():
            self._update_dialog_open = False
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        ctk.CTkLabel(
            dialog,
            text=self._t("update_available_title"),
            font=self._font(size=20, weight="bold"),
            text_color=self._c("text"),
        ).pack(anchor="w", padx=24, pady=(22, 4))
        ctk.CTkLabel(
            dialog,
            text=self._t("update_new_version", version=release.version),
            font=self._font(size=14, weight="bold"),
            text_color=self._c("accent"),
        ).pack(anchor="w", padx=24)
        ctk.CTkLabel(
            dialog,
            text=self._t("update_current_version", version=APP_VERSION),
            font=self._font(size=12),
            text_color=self._c("muted"),
        ).pack(anchor="w", padx=24, pady=(2, 14))
        ctk.CTkLabel(
            dialog,
            text=self._t("update_notes"),
            font=self._font(size=13, weight="bold"),
            text_color=self._c("text"),
        ).pack(anchor="w", padx=24)
        notes = release.notes or self._t("update_empty_notes")
        notes_box = ctk.CTkTextbox(
            dialog,
            height=330,
            wrap="word",
            corner_radius=10,
            fg_color=self._c("field"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            font=self._font(size=12),
        )
        notes_box.pack(fill="both", expand=True, padx=24, pady=(6, 14))
        notes_box.insert("1.0", notes)
        notes_box.configure(state="disabled")

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(anchor="e", padx=24, pady=(0, 18))
        ctk.CTkButton(
            buttons,
            text=self._t("update_open_page"),
            width=112,
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            command=lambda: webbrowser.open(release.page_url or REPOSITORY_URL),
        ).pack(side="left", padx=(0, 6))
        if release.download_url:
            ctk.CTkButton(
                buttons,
                text=self._t("update_download"),
                width=132,
                fg_color=self._c("primary"),
                hover_color=self._c("primary_hover"),
                text_color="#FFFFFF",
                command=lambda: webbrowser.open(release.download_url),
            ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            buttons,
            text=self._t("update_later"),
            width=72,
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            text_color=self._c("text"),
            command=close_dialog,
        ).pack(side="left")

    # ============================================================ 语音

    def _display_name(self, code: str) -> str:
        local = local_voice(code)
        if local is not None:
            return local.label(self._language)
        info = self._voice_map.get(code)
        if info:
            if self._language == "zh":
                name = self._localized_voice_name(code)
                locale = self._localized_locale(
                    info.get("EdgeLocale") or info.get("Locale", "")
                )
                gender = self._localized_gender(info.get("Gender", ""))
                return f"{name} · {locale} · {gender}（{code}）"
            friendly = info.get("FriendlyName") or code
            return f"{friendly} ({code})"
        return code

    def _on_language_changed(self, value):
        if self._voice_provider == PROVIDER_KOKORO:
            return
        code = self._lang_map.get(value)
        if not code or code == self._selected_lang:
            return
        self._stop_voice_preview()
        self._selected_lang = code
        self._refresh_voice_selectors()
        self._on_file_item_control_changed()

    def _on_gender_changed(self, value):
        key = self._gender_map.get(value)
        if not key or key == self._selected_gender:
            return
        self._stop_voice_preview()
        self._selected_gender = key
        self._refresh_voice_selectors()
        self._on_file_item_control_changed()

    def _on_voice_changed(self, value):
        self._voice_var.set(value)
        if self._voice_preview_state in ("generating", "playing"):
            self._stop_voice_preview()
        for code in (
            list(self._voice_map)
            + [voice.code for voice in LOCAL_VOICES]
        ):
            if self._display_name(code) == value:
                self._selected_voice_code = code
                break
        else:
            return
        if self._voice_provider == PROVIDER_KOKORO:
            selected = local_voice(self._selected_voice_code)
            if selected is not None and selected.gender != self._selected_gender:
                if self._selected_gender != GENDER_ALL:
                    self._selected_gender = selected.gender
                    label = next(
                        (
                            key
                            for key, value in self._gender_map.items()
                            if value == self._selected_gender
                        ),
                        "",
                    )
                    if label:
                        self._gender_var.set(label)
            self._update_voice_info()
            self._sync_favorite_controls()
            self._on_file_item_control_changed()
            self._sync_voice_preview_button()
            return
        if self._groups_engine is not None:
            actual = self._groups_engine.voice_gender(self._selected_voice_code)
            genders = self._groups_engine.genders(self._selected_lang)
            if actual in genders and actual != self._selected_gender:
                self._selected_gender = actual
                label = next((k for k, v in self._gender_map.items() if v == actual), "")
                if label:
                    self._gender_var.set(label)
        self._update_voice_info()
        self._sync_favorite_controls()
        self._on_file_item_control_changed()
        self._sync_voice_preview_button()

    def _schedule_voice_filter(self, _event=None):
        if self._voice_filter_after is not None:
            try:
                self.after_cancel(self._voice_filter_after)
            except tk.TclError:
                pass
        self._voice_filter_after = self.after(160, self._apply_voice_filter)

    def _apply_voice_filter(self):
        self._voice_filter_after = None
        entry = getattr(self, "_voice_search_entry", None)
        if entry is None:
            return
        if getattr(entry, "_placeholder_text_active", False):
            return
        query = entry.get().strip()
        if query == self._voice_query:
            return
        self._stop_voice_preview()
        self._voice_query = query
        self._refresh_voice_selectors()

    def _clear_voice_query(self, _event=None):
        entry = getattr(self, "_voice_search_entry", None)
        if entry is None:
            return "break"
        self._stop_voice_preview()
        if self._voice_query:
            self._voice_query = ""
            self._refresh_voice_selectors()
        entry.delete(0, "end")
        return "break"

    def _voice_matches_query(self, info: dict, query: str) -> bool:
        if not query:
            return True
        code = str(info.get("ShortName") or "")
        locale = str(info.get("EdgeLocale") or info.get("Locale") or "")
        haystack = " ".join(
            (
                code,
                self._display_name(code),
                str(info.get("FriendlyName") or ""),
                str(info.get("Style") or ""),
                *[str(alias) for alias in info.get("Aliases") or ()],
                self._localized_locale(locale),
                locale,
            )
        ).lower()
        return all(token in haystack for token in query.lower().split())

    def _restore_default_settings(self):
        self._stop_voice_preview()
        self._favorites_only = False
        toggle = getattr(self, "_favorites_toggle", None)
        if toggle is not None:
            toggle.deselect()
        self._voice_provider = PROVIDER_EDGE
        self._selected_voice_code = DEFAULT_VOICE
        self._selected_lang = "en"
        self._selected_gender = "Male"
        self._voice_query = ""
        self._set_deck_width(375)
        if getattr(self, "_voice_search_entry", None) is not None:
            self._voice_search_entry.delete(0, "end")
        self._rate_var.set(DEFAULT_RATE)
        self._volume_var.set(DEFAULT_VOLUME)
        self._pitch_var.set(DEFAULT_PITCH)
        self._refresh_voice_selectors(preferred=DEFAULT_VOICE)
        if getattr(self, "_provider_switch", None) is not None:
            self._provider_var.set(self._provider_label(PROVIDER_EDGE))
        self._update_provider_ui()
        self._on_file_item_control_changed()
        self._update_voice_info()
        if not self._file_batch_active:
            self._persist_ui_settings()
        self.log(self._t("original"))

    def _selected_voice(self) -> str:
        value = self._voice_var.get()
        for code in (
            list(self._voice_map)
            + [voice.code for voice in LOCAL_VOICES]
        ):
            if self._display_name(code) == value:
                self._selected_voice_code = code
                return code
        return self._selected_voice_code or DEFAULT_VOICE

    def _update_voice_info(self):
        code = self._selected_voice()
        if self._voice_provider == PROVIDER_KOKORO:
            selected = local_voice(code)
            if selected is not None:
                details = (
                    f"中文 · {'女声' if selected.gender == GENDER_FEMALE else '男声'}"
                    if self._language == "zh"
                    else f"Chinese · {selected.gender}"
                )
                if not self._local_model_ready:
                    details = self._t("local_not_installed")
                else:
                    details += " · " + self._t("local_subtitle_off")
                self._voice_info.configure(text=details, text_color=self._c("muted"))
                return
        info = self._voice_map.get(code)
        if info:
            locale = self._localized_locale(
                info.get("EdgeLocale") or info.get("Locale", "")
            )
            gender = self._localized_gender(info.get("Gender", ""))
            details = f"{locale} · {gender}"
            if code in MULTILINGUAL_NAMES_ZH:
                details = f"{details} · {self._t('voice_multilingual')}"
            if self._voice_filtered_count:
                key = "voice_count" if self._voice_query else "voice_total"
                details = (
                    self._t(key, count=self._voice_filtered_count) + " · " + details
                )
            self._voice_info.configure(text=details, text_color=self._c("muted"))
        else:
            self._voice_info.configure(text="")

    def _gender_label(self, key: str) -> str:
        if key == GENDER_ALL:
            return self._t("gender_all")
        return {
            GENDER_FEMALE: self._t("gender_female"),
            GENDER_MALE: self._t("gender_male"),
            GENDER_OTHER: self._t("gender_other"),
        }.get(key, key)

    def _localized_lang_name(self, code: str) -> str:
        if self._language == "zh":
            return f"{self.LANGUAGE_NAMES_ZH.get(code, code)}（{code}）"
        return code.capitalize() if code.islower() else code

    def _favorite_available_count(self) -> int:
        if self._voice_provider == PROVIDER_KOKORO:
            available = {voice.code for voice in LOCAL_VOICES}
        else:
            available = {
                code
                for code in self._voice_map
                if provider_for_voice(code) == PROVIDER_EDGE
            }
        return len(filter_favorites(self._favorites, available))

    def _favorite_filter_text(self) -> str:
        count = self._favorite_available_count()
        if count:
            return f"{self._t('voice_favorites_filter')} · {count}"
        return self._t("voice_favorites_filter")

    def _sync_favorite_controls(self):
        code = self._selected_voice_code
        picker = getattr(self, "_voice_combo", None)
        if picker is not None and hasattr(picker, "set_favorites"):
            if hasattr(picker, "set_favorite_values"):
                picker.set_favorite_values(
                    {
                        self._display_name(code)
                        for code in self._favorites
                        if local_voice(code) is not None
                        or code in self._voice_map
                    }
                )
            picker.set_favorites()
            picker.set(self._voice_var.get())
        toggle = getattr(self, "_favorites_toggle", None)
        if toggle is not None:
            toggle.configure(
                text=self._favorite_filter_text(),
                text_color=(
                    self._c("warning")
                    if self._favorites_only
                    else self._c("muted")
                ),
            )

    def _voice_code_for_display(self, value: str) -> str:
        for code in (
            list(self._voice_map)
            + [voice.code for voice in LOCAL_VOICES]
        ):
            if self._display_name(code) == value:
                return code
        return ""

    def _is_display_favorite(self, value: str) -> bool:
        code = self._voice_code_for_display(value)
        return bool(code and code in self._favorites)

    def _toggle_favorite_for_display(self, value: str):
        self._toggle_favorite_code(self._voice_code_for_display(value))

    def _toggle_favorite_code(self, code: str):
        if not code:
            return
        self._favorites = toggle_favorite(self._favorites, code)
        self._settings["voice_favorites"] = list(self._favorites)
        self._save_settings()
        # Removing a voice while “Saved only” is active must narrow the list
        # immediately.  The export voice stays selected if it is still shown;
        # otherwise the picker advances to the first remaining saved voice.
        if self._favorites_only:
            self._refresh_voice_selectors(preferred=code)
        else:
            self._sync_favorite_controls()

    def _toggle_favorites_view(self):
        toggle = getattr(self, "_favorites_toggle", None)
        if toggle is not None:
            self._favorites_only = bool(toggle.get())
        else:
            self._favorites_only = not self._favorites_only
        # Saved voices are an additional filter, not a separate screen.  The
        # language and gender pickers stay usable so the list narrows the same
        # way it does for the full catalogue.
        self._refresh_voice_selectors(preferred=self._selected_voice())
        self._update_provider_ui()
        self._sync_favorite_controls()

    def _retry_load_voices(self):
        if self._btn_reload_voices:
            self._btn_reload_voices.configure(state="disabled")
        self._voices_load_error = None
        self._voice_info.configure(text=self._t("voices_reloading"), text_color=self._c("muted"))
        self.log("[语音] 正在重新加载语音列表…")
        threading.Thread(target=self._load_voices, daemon=True).start()

    def _refresh_voice_selectors(self, preferred: Optional[str] = None):
        """重建 语言 → 性别 → 音色 三级下拉（本地分组，无远端请求）。"""
        if self._favorites_only:
            self._refresh_saved_voice_selectors(preferred)
            return
        if self._voice_provider == PROVIDER_KOKORO:
            self._refresh_local_selectors(preferred)
            return
        engine = self._groups_engine
        if engine is None:
            self._refresh_voice_fallback()
            return
        langs = engine.languages()
        if not langs:
            self._refresh_voice_fallback()
            return

        def _lang_key(code: str):
            order = {"zh": 0, "en": 1}
            return (order.get(code, 2), self._localized_lang_name(code).lower())

        ordered = sorted(langs, key=_lang_key)
        self._lang_map = {self._localized_lang_name(c): c for c in ordered}
        if self._selected_lang not in langs:
            self._selected_lang = "en" if "en" in langs else langs[0]
        self._lang_combo.configure(values=list(self._lang_map.keys()))
        lang_label = next(k for k, v in self._lang_map.items() if v == self._selected_lang)
        self._lang_var.set(lang_label)

        genders = engine.genders(self._selected_lang)
        gender_opts = [GENDER_ALL] + genders
        self._gender_map = {self._gender_label(g): g for g in gender_opts}
        if self._selected_gender not in gender_opts:
            self._selected_gender = GENDER_ALL
        self._gender_combo.configure(values=list(self._gender_map.keys()))
        gender_label = next(k for k, v in self._gender_map.items() if v == self._selected_gender)
        self._gender_var.set(gender_label)

        voices = engine.voices(
            self._selected_lang,
            None if self._selected_gender == GENDER_ALL else self._selected_gender,
        )
        voices = [v for v in voices if self._voice_matches_query(v, self._voice_query)]
        self._voice_filtered_count = len(voices)
        codes = [v.get("ShortName") for v in voices]
        target = preferred or self._selected_voice_code
        if target not in codes and self._voice_query:
            # A search narrows the dropdown; keep the current voice selected
            # instead of silently switching it just because it was filtered out.
            current = next(
                (
                    v.get("ShortName")
                    for v in engine.voices(
                        self._selected_lang,
                        None if self._selected_gender == GENDER_ALL else self._selected_gender,
                    )
                    if v.get("ShortName") == target
                ),
                None,
            )
            if current:
                names = [self._display_name(c) for c in codes]
                current_name = self._display_name(current)
                self._voice_combo.configure(
                    values=names or [current_name]
                )
                self._voice_combo.set(current_name)
                self._voice_var.set(current_name)
                self._selected_voice_code = target
                self._update_voice_info()
                self._sync_voice_preview_button()
                self._sync_favorite_controls()
                return
        if target not in codes:
            if self._selected_lang == "en" and DEFAULT_VOICE in codes:
                target = DEFAULT_VOICE
            else:
                target = codes[0] if codes else self._selected_voice_code
        self._selected_voice_code = target
        names = [self._display_name(c) for c in codes]
        target_name = (
            self._display_name(target)
            if names
            else self._display_name(self._selected_voice_code)
        )
        self._voice_combo.configure(
            values=names or [target_name]
        )
        self._voice_combo.set(target_name)
        self._voice_var.set(target_name)
        self._update_voice_info()
        self._sync_voice_preview_button()
        self._sync_favorite_controls()
        if self._voice_query and not voices:
            self._voice_info.configure(
                text=self._t("voice_no_match"), text_color=self._c("warning")
            )

    def _saved_voice_codes(self, language: str = "", gender: str = "") -> list[str]:
        """Saved codes from the active provider, optionally narrowed."""
        if self._voice_provider == PROVIDER_KOKORO:
            available = {voice.code for voice in LOCAL_VOICES}
        else:
            available = {
                code
                for code in self._voice_map
                if provider_for_voice(code) == PROVIDER_EDGE
            }
        codes = filter_favorites(self._favorites, available)
        result = []
        for code in codes:
            local = local_voice(code)
            if local is not None:
                item_language = "zh"
                item_gender = local.gender
            else:
                info = self._voice_map.get(code) or {}
                item_language = str(
                    info.get("EdgeLocale") or info.get("Locale") or ""
                ).split("-", 1)[0].lower()
                item_gender = str(info.get("Gender") or GENDER_OTHER)
            if language and item_language != language:
                continue
            if gender and gender != GENDER_ALL and item_gender != gender:
                continue
            info = self._voice_map.get(code) or {}
            if not self._voice_matches_query(info, self._voice_query) and not (
                local is not None
                and all(
                    token
                    in " ".join(
                        (
                            local.code,
                            local.name_zh,
                            local.name_en,
                            local.style_zh,
                            local.style_en,
                        )
                    ).lower()
                    for token in self._voice_query.lower().split()
                )
            ):
                continue
            result.append(code)
        return result

    def _refresh_saved_voice_selectors(self, preferred: Optional[str] = None):
        """Apply the saved-only filter without forking the picker UI."""
        if self._voice_provider == PROVIDER_KOKORO:
            return self._refresh_local_selectors(preferred)
        engine = self._groups_engine
        if engine is None:
            return self._refresh_voice_fallback()
        languages = {
            str(
                (self._voice_map.get(code) or {}).get("EdgeLocale")
                or (self._voice_map.get(code) or {}).get("Locale")
                or ""
            ).split("-", 1)[0].lower()
            for code in filter_favorites(
                self._favorites,
                {
                    c
                    for c in self._voice_map
                    if provider_for_voice(c) == PROVIDER_EDGE
                },
            )
        }
        if not languages:
            self._refresh_empty_saved_selectors()
            return
        if self._selected_lang not in languages:
            self._selected_lang = sorted(languages)[0]
        ordered = sorted(
            languages, key=lambda c: ({"zh": 0, "en": 1}.get(c, 2), c)
        )
        self._lang_map = {self._localized_lang_name(c): c for c in ordered}
        self._lang_combo.configure(values=list(self._lang_map), state="normal")
        self._lang_var.set(
            next(k for k, v in self._lang_map.items() if v == self._selected_lang)
        )
        genders = {
            str((self._voice_map.get(code) or {}).get("Gender") or GENDER_OTHER)
            for code in filter_favorites(
                self._favorites,
                {
                    c
                    for c in self._voice_map
                    if provider_for_voice(c) == PROVIDER_EDGE
                },
            )
            if str(
                (self._voice_map.get(code) or {}).get("EdgeLocale")
                or (self._voice_map.get(code) or {}).get("Locale")
                or ""
            ).split("-", 1)[0].lower()
            == self._selected_lang
        }
        gender_opts = [GENDER_ALL] + sorted(genders)
        self._gender_map = {self._gender_label(g): g for g in gender_opts}
        if self._selected_gender not in gender_opts:
            self._selected_gender = GENDER_ALL
        self._gender_combo.configure(values=list(self._gender_map), state="normal")
        self._gender_var.set(
            next(k for k, v in self._gender_map.items() if v == self._selected_gender)
        )
        codes = self._saved_voice_codes(self._selected_lang, self._selected_gender)
        self._voice_filtered_count = len(codes)
        target = preferred or self._selected_voice_code
        if target not in codes:
            target = codes[0] if codes else ""
        names = [self._display_name(code) for code in codes]
        target_name = (
            self._display_name(target)
            if target
            else self._display_name(self._selected_voice_code)
        )
        self._voice_combo.configure(
            values=names or [target_name]
        )
        self._voice_combo.set(target_name)
        if target:
            self._selected_voice_code = target
        self._voice_var.set(target_name)
        self._update_voice_info()
        self._sync_voice_preview_button()
        self._sync_favorite_controls()
        if not names:
            self._voice_info.configure(
                text=(
                    self._t("voice_no_match")
                    if self._voice_query
                    else self._t("voice_no_favorites")
                ),
                text_color=self._c("warning"),
            )

    def _refresh_empty_saved_selectors(self):
        self._lang_map = {}
        self._lang_combo.configure(values=[], state="normal")
        self._lang_var.set("")
        self._gender_map = {self._gender_label(GENDER_ALL): GENDER_ALL}
        self._gender_combo.configure(values=list(self._gender_map), state="normal")
        self._gender_var.set(self._gender_label(GENDER_ALL))
        self._voice_filtered_count = 0
        current_name = self._display_name(self._selected_voice_code)
        self._voice_combo.configure(
            values=[current_name]
        )
        self._voice_combo.set(current_name)
        self._voice_var.set(current_name)
        self._voice_info.configure(
            text=(
                self._t("voice_no_match")
                if self._voice_query
                else self._t("voice_no_favorites")
            ),
            text_color=self._c("warning"),
        )
        self._sync_voice_preview_button()
        self._sync_favorite_controls()

    def _local_status_text(self) -> str:
        if self._local_model_ready:
            return self._t("local_ready")
        if self._local_download_state == "downloading":
            return self._t("local_downloading", percent=self._local_download_progress)
        return self._t("local_not_installed") + "\n" + self._t("local_download_hint")

    def _refresh_local_selectors(self, preferred: Optional[str] = None):
        if not model_installed(self._local_model_dir):
            # Keep the trigger active so the source can still be changed, but
            # never offer a voice the engine cannot load.
            self._voice_combo.configure(
                values=[self._display_name(LOCAL_VOICES[0].code)],
                state="normal",
            )
            self._voice_combo.set(
                self._display_name(LOCAL_VOICES[0].code)
            )
            self._voice_var.set(
                self._display_name(LOCAL_VOICES[0].code)
            )
            self._voice_info.configure(
                text=self._t("local_not_installed"),
                text_color=self._c("warning"),
            )
            self._sync_voice_preview_button()
            self._sync_favorite_controls()
            self._update_provider_ui()
            return
        self._lang_map = {
            ("中文（zh）" if self._language == "zh" else "Chinese (zh)"): "zh"
        }
        self._lang_combo.configure(values=list(self._lang_map))
        self._lang_var.set(next(iter(self._lang_map)))
        self._lang_combo.configure(state="disabled")

        gender_opts = [GENDER_ALL, GENDER_FEMALE, GENDER_MALE]
        self._gender_map = {self._gender_label(key): key for key in gender_opts}
        if self._selected_gender not in gender_opts:
            self._selected_gender = GENDER_ALL
        self._gender_combo.configure(
            values=list(self._gender_map), state="normal"
        )
        self._gender_var.set(
            next(
                label
                for label, value in self._gender_map.items()
                if value == self._selected_gender
            )
        )
        voices = list(
            local_voices(
                ""
                if self._selected_gender == GENDER_ALL
                else self._selected_gender
            )
        )
        if self._favorites_only:
            saved = filter_favorites(
                self._favorites, {voice.code for voice in LOCAL_VOICES}
            )
            voices = [voice for voice in voices if voice.code in saved]
        query = self._voice_query.lower()
        if query:
            voices = [
                item
                for item in voices
                if all(
                    token
                    in " ".join(
                        (
                            item.code,
                            item.name_zh,
                            item.name_en,
                            item.style_zh,
                            item.style_en,
                        )
                    ).lower()
                    for token in query.split()
                )
            ]
        self._voice_filtered_count = len(voices)
        target = preferred or self._selected_voice_code
        codes = [item.code for item in voices]
        if target not in codes:
            if self._favorites_only:
                # Never switch the export voice to an unsaved voice just
                # because the current saved filter has no result.
                target = codes[0] if codes else self._selected_voice_code
            else:
                target = next(
                    (
                        item.code
                        for item in LOCAL_VOICES
                        if item.code == self._selected_voice_code
                    ),
                    codes[0] if codes else LOCAL_VOICES[0].code,
                )
        self._selected_voice_code = target
        names = [self._display_name(item.code) for item in voices]
        current_name = self._display_name(target)
        self._voice_combo.configure(
            values=names or [current_name],
            state="normal",
        )
        self._voice_combo.set(current_name)
        self._voice_var.set(current_name)
        self._update_voice_info()
        if self._favorites_only and not voices:
            self._voice_info.configure(
                text=(
                    self._t("voice_no_match")
                    if self._voice_query
                    else self._t("voice_no_favorites")
                ),
                text_color=self._c("warning"),
            )
        self._sync_voice_preview_button()
        self._sync_favorite_controls()
        self._update_provider_ui()

    def _sync_provider_name(self, provider: str):
        if getattr(self, "_provider_var", None) is not None:
            self._provider_var.set(self._provider_label(provider))

    def _provider_option(self, provider: str) -> str:
        if provider == PROVIDER_KOKORO:
            label_key, detail_key = "provider_local", "provider_local_desc"
        else:
            label_key, detail_key = "provider_edge", "provider_edge_desc"
        label = self._t(label_key)
        detail = self._t(detail_key)
        return f"{label} · {detail}"

    def _provider_label(self, provider: Optional[str] = None) -> str:
        return self._provider_option(provider or self._voice_provider)

    def _on_provider_changed(self, value):
        if self._busy:
            self._sync_provider_name(self._voice_provider)
            return
        if value == self._provider_option(PROVIDER_KOKORO):
            provider = PROVIDER_KOKORO
        else:
            provider = PROVIDER_EDGE
        if provider == self._voice_provider:
            if provider == PROVIDER_KOKORO:
                # A model can be installed or moved while the source is
                # already selected. Refresh instead of leaving a stale
                # one-item/unavailable picker behind.
                self._local_model_ready = model_installed(
                    self._local_model_dir
                )
                self._refresh_voice_selectors(
                    preferred=self._selected_voice_code
                )
            self._update_provider_ui()
            self._update_voice_info()
            self._sync_voice_preview_button()
            self._sync_favorite_controls()
            return
        self._stop_voice_preview()
        self._stop_playback()
        if provider == PROVIDER_KOKORO and not model_installed(
            self._local_model_dir
        ):
            # Opening the source is also the discovery path for the optional
            # download; do not leave a stale disabled picker behind.
            self._local_model_ready = False
        elif provider == PROVIDER_KOKORO:
            self._local_model_ready = True
        self._voice_provider = provider
        self._voice_query = ""
        if getattr(self, "_voice_search_entry", None) is not None:
            self._voice_search_entry.delete(0, "end")
        if provider == PROVIDER_KOKORO:
            self._selected_voice_code = LOCAL_VOICES[0].code
            self._selected_lang = "zh"
            self._selected_gender = LOCAL_VOICES[0].gender
            self._pitch_var.set(DEFAULT_PITCH)
        else:
            self._selected_voice_code = DEFAULT_VOICE
            self._selected_lang = "en"
            self._selected_gender = GENDER_MALE
        self._refresh_voice_selectors()
        if not self._file_batch_active:
            self._invalidate_generated()
        self._update_provider_ui()
        self._sync_favorite_controls()
        self._on_file_item_control_changed()
        if not self._file_batch_active:
            self._persist_ui_settings()

    def _update_provider_ui(self):
        local = self._voice_provider == PROVIDER_KOKORO
        panel = getattr(self, "_local_panel", None)
        if panel is not None:
            # An empty CTkFrame keeps its configured 200px height, so the
            # installed-state panel must disappear entirely instead of hiding
            # only its children; otherwise it pushes the voice controls below
            # the visible scroll area.
            if local and not self._local_model_ready:
                panel.grid()
            else:
                panel.grid_remove()
        switch = getattr(self, "_provider_switch", None)
        if switch is not None:
            switch.configure(state="disabled" if self._busy else "normal")
        button = getattr(self, "_btn_local_download", None)
        if button is not None:
            if self._local_download_state == "downloading":
                button.configure(
                    text=self._t("local_cancel_download"),
                    state="normal",
                    fg_color=self._c("danger"),
                    hover_color=self._c("danger_hover"),
                )
            elif self._local_model_ready:
                button.grid_remove()
            else:
                button.configure(
                    text=self._t("local_download"),
                    state="normal" if not self._busy else "disabled",
                    fg_color=self._c("primary"),
                    hover_color=self._c("primary_hover"),
                )
                button.grid()
        label = getattr(self, "_local_status_label", None)
        if label is not None:
            label.configure(text=self._local_status_text())
        combo = getattr(self, "_voice_combo", None)
        if combo is not None and local:
            combo.configure(
                state="normal"
            )
        elif combo is not None:
            combo.configure(state="normal")
        pitch = getattr(self, "_pitch_slider", None)
        if pitch is not None:
            pitch.configure(state="disabled" if local else "normal")
        lang_combo = getattr(self, "_lang_combo", None)
        gender_combo = getattr(self, "_gender_combo", None)
        if local:
            if lang_combo is not None:
                lang_combo.configure(state="disabled")
            if gender_combo is not None:
                gender_combo.configure(state="normal")
        else:
            if lang_combo is not None:
                lang_combo.configure(state="normal")
            if gender_combo is not None:
                gender_combo.configure(state="normal")
        self._set_sentence_pause_controls_enabled(
            self._sentence_pause_enabled
        )
        self._set_line_pause_controls_enabled(self._line_pause_enabled)
        self._update_timeline_availability()

    def _update_timeline_availability(self):
        local = self._voice_provider == PROVIDER_KOKORO
        for check in (
            getattr(self, "_timeline_check", None),
            getattr(self, "_srt_check", None),
        ):
            if check is not None:
                check.configure(state="disabled" if local else "normal")
        if local:
            self._clear_highlight()

    def _toggle_local_model_download(self):
        if self._local_download_state == "downloading":
            self._local_download_cancel.set()
            return
        if self._local_model_ready:
            return
        size_mb = round(MODEL_SIZE / 1024 / 1024)
        message = (
            f"本地中文语音包约 {size_mb} MB，来源为开源模型 Kokoro v1.1-zh"
            "（Apache-2.0）。\n\n安装包通常已内置该语音包；当前文件缺失时，"
            "下载仅用于修复。现在下载吗？"
            if self._language == "zh"
            else f"The local Chinese voice pack is about {size_mb} MB, "
            "provided by the open-source Kokoro v1.1-zh model (Apache-2.0).\n\n"
            "The installer normally includes it; download only to repair a "
            "missing copy. Continue?"
        )
        if not messagebox.askyesno(self._app_name(), message):
            return
        self._local_download_state = "downloading"
        self._local_download_progress = 0
        self._local_download_cancel = threading.Event()
        self._local_status_label.configure(text=self._local_status_text())
        self._update_provider_ui()
        self._schedule_poll_ui(100)
        threading.Thread(
            target=self._local_model_download_worker,
            args=(self._local_download_cancel,),
            daemon=True,
        ).start()

    def _local_model_download_worker(self, cancel):
        try:
            base = download_model(
                self._local_model_repair_dir,
                cancel=cancel,
                progress=lambda done, total: self._ui_q.put(
                    ("local_download_progress", done, total)
                ),
            )
            self._ui_q.put(("local_download_done", str(base), ""))
        except InterruptedError:
            self._ui_q.put(("local_download_done", "", "canceled"))
        except Exception as exc:  # noqa: BLE001
            self._ui_q.put(("local_download_done", "", str(exc)))

    def _on_local_download_progress(self, done, total):
        if self._local_download_state != "downloading":
            return
        self._local_download_progress = (
            max(0, min(100, round(done / total * 100))) if total else 0
        )
        self._local_status_label.configure(text=self._local_status_text())

    def _on_local_download_done(self, path, error):
        self._local_download_state = "idle"
        self._local_model_dir = resolved_model_directory(
            self._local_model_repair_dir
        )
        self._local_model_ready = bool(path) and model_installed(self._local_model_dir)
        if self._local_model_ready and self._local_download_cancel.is_set():
            # A cancel can race the final rename; the model is valid now, so
            # do not report a misleading canceled state.
            error = ""
        if self._local_model_ready:
            self.log("[本地音色] 语音包已安装，8 个精选中文音色可用。")
            if self._voice_provider == PROVIDER_KOKORO:
                self._refresh_voice_selectors(
                    preferred=self._selected_voice_code
                )
        elif error == "canceled":
            self.log("[本地音色] 已取消语音包下载。")
        else:
            self.log(f"[本地音色] 语音包下载失败：{error[:240]}")
            messagebox.showerror(
                self._app_name(),
                self._t("local_download_failed") + "：\n\n" + error[:500],
            )
        self._update_provider_ui()
        self._update_voice_info()
        self._sync_voice_preview_button()

    def _refresh_voice_fallback(self):
        """语音列表尚未加载/加载失败时：语言、性别、音色至少保留默认项，避免下拉为空。"""
        lang_name = self._localized_lang_name(self._selected_lang)
        self._lang_map = {lang_name: self._selected_lang}
        self._lang_combo.configure(values=[lang_name])
        self._lang_var.set(lang_name)
        gender_name = self._gender_label(self._selected_gender)
        self._gender_map = {gender_name: self._selected_gender}
        self._gender_combo.configure(values=[gender_name])
        self._gender_var.set(gender_name)
        codes = [self._selected_voice_code] if self._selected_voice_code else []
        names = [self._display_name(c) for c in codes]
        self._voice_combo.configure(values=names)
        self._voice_combo.set_state("normal")
        if names:
            self._voice_var.set(names[0])
        if self._voices_load_error:
            self._voice_info.configure(text=self._t("voices_load_error"), text_color="#f7768e")
        else:
            self._update_voice_info()
        self._sync_voice_preview_button()
    def _apply_voices(self, voices, err):
        self._voices_load_error = err
        if err:
            self.log(f"[语音] 加载语音列表失败：{err}")
            self._refresh_voice_fallback()
            if self._btn_reload_voices:
                self._btn_reload_voices.configure(state="normal")
                self._btn_reload_voices.pack(
                    side="left", padx=(0, 5), before=self._btn_restore_defaults
                )
            return
        normalized = merge_voice_catalog(voices)
        self._voice_map = {v["ShortName"]: v for v in normalized}
        self._groups_engine = VoiceGroupingEngine(normalized)
        self._voice_alias_index.update(
            build_voice_alias_index(
                normalized,
                preferred_codes=(DEFAULT_VOICE, "en-US-AnaNeural", "da-DK-JeppeNeural", "en-NG-AbeoNeural"),
            )
        )
        count = len(normalized)
        langs = len(self._groups_engine.languages())
        zh_count = self._groups_engine.count("zh")
        self.log(f"[语音] 已加载 {count} 个可用语音（{langs} 种语言，其中中文 {zh_count} 个）")
        if self._btn_reload_voices:
            self._btn_reload_voices.configure(state="disabled")
            self._btn_reload_voices.pack_forget()
        self._refresh_voice_selectors(
            preferred=DEFAULT_VOICE
            if self._selected_voice_code == DEFAULT_VOICE
            else None
        )
        self._update_provider_ui()
        if self._file_batch_active:
            self._load_file_item_into_controls(self._selected_file_index)

    def _sync_voice_preview_button(self):
        button = getattr(self, "_btn_voice_preview", None)
        if button is None:
            return
        try:
            if self._voice_preview_state == "generating":
                button.configure(
                    text=self._t("voice_preview_generating"),
                    state="disabled",
                    fg_color=self._c("surface_alt"),
                    hover_color=self._c("surface_alt"),
                    text_color=self._c("muted"),
                )
            elif self._voice_preview_state == "playing":
                button.configure(
                    text=self._t("voice_preview_playing"),
                    state="normal",
                    fg_color=self._c("danger"),
                    hover_color=self._c("danger_hover"),
                    text_color="#FFFFFF",
                )
            else:
                button.configure(
                    text=self._t("voice_preview"),
                    state=(
                        "normal"
                        if self._voice_provider == PROVIDER_KOKORO
                        or self._voice_map
                        else "disabled"
                    ),
                    fg_color=self._c("surface_alt"),
                    hover_color=self._c("card_raised"),
                    text_color=self._c("accent"),
                )
        except Exception:  # noqa: BLE001 - widget may be rebuilding
            pass

    def _toggle_voice_preview(self):
        if self._voice_preview_state in ("generating", "playing"):
            self._stop_voice_preview()
            return
        code = self._selected_voice()
        if not code:
            return
        if self._voice_provider == PROVIDER_KOKORO:
            if not self._local_model_ready:
                self._voice_info.configure(
                    text=self._t("local_not_installed"),
                    text_color=self._c("warning"),
                )
                return
            self._start_local_voice_preview(code)
            return
        if not self._voice_map:
            self._voice_info.configure(
                text=self._t("voices_load_error"), text_color=self._c("warning")
            )
            return
        self._stop_playback()
        self._voice_preview_code = code
        self._voice_preview_state = "generating"
        self._voice_preview_busy = True
        self._voice_preview_cancel = threading.Event()
        self._voice_preview_token += 1
        token = self._voice_preview_token
        self._sync_voice_preview_button()
        self.log(f"[试听] 正在生成音色试听：{self._display_name(code)}")
        self._schedule_poll_ui(100)
        threading.Thread(
            target=self._voice_preview_worker,
            args=(token, code),
            daemon=True,
        ).start()

    def _start_local_voice_preview(self, code: str):
        self._stop_playback()
        self._voice_preview_code = code
        self._voice_preview_state = "generating"
        self._voice_preview_busy = True
        self._voice_preview_cancel = threading.Event()
        self._voice_preview_token += 1
        token = self._voice_preview_token
        self._sync_voice_preview_button()
        self.log(f"[试听] 正在本地生成音色试听：{self._display_name(code)}")
        self._schedule_poll_ui(100)
        threading.Thread(
            target=self._local_voice_preview_worker,
            args=(token, code),
            daemon=True,
        ).start()

    def _local_voice_preview_worker(self, token: int, code: str):
        try:
            engine = LocalTTSEngine(
                self._local_model_dir,
                cancel_event=self._voice_preview_cancel,
            )
            engine.synthesize_to_mp3(
                "你好，这是本地增强音色的试听。欢迎使用 Edge TTS 语音合成助手。",
                code,
                self._voice_preview_path,
                rate="+0%",
                volume="+0%",
            )
            result = {"status": "done"}
        except InterruptedError:
            result = {"status": "canceled"}
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "error": str(exc)}
        self._ui_q.put(("voice_preview_done", token, code, result))

    def _voice_preview_worker(self, token: int, code: str):
        cfg = TTSConfig(voice=code, rate="+0%", volume="+0%", pitch="+0Hz")
        info = dict(self._voice_map.get(code) or {})
        locale = info.get("EdgeLocale") or info.get("Locale") or ""
        text = (
            VOICE_PREVIEW_TEXT_ZH
            if is_chinese_locale(locale) or is_multilingual_voice(code)
            else VOICE_PREVIEW_TEXT_EN
        )
        try:
            engine = TTSEngine(cancel_event=self._voice_preview_cancel)
            result = engine.generate(text, self._voice_preview_path, cfg)
            if result.get("status") == "done":
                timeline = engine.timeline
                if timeline:
                    sentences = timeline.get("sentences") or []
                    if sentences:
                        result["preview_seconds"] = sentences[-1].get("end", 0)
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "error": str(exc)}
        self._ui_q.put(("voice_preview_done", token, code, result))

    def _handle_voice_preview_done(self, token, code, result):
        if token != self._voice_preview_token:
            return
        if result.get("status") == "canceled":
            self._voice_preview_state = "idle"
            self._voice_preview_busy = False
            self._sync_voice_preview_button()
            self._update_voice_info()
            return
        if result.get("status") != "done" or not os.path.exists(self._voice_preview_path):
            self._voice_preview_state = "idle"
            self._voice_preview_busy = False
            self._sync_voice_preview_button()
            error = str(result.get("error") or "")
            self.log(f"[试听] 试听生成失败：{error[:200]}")
            self._voice_info.configure(
                text=self._t("voice_preview_failed"),
                text_color=self._c("danger"),
            )
            return
        self._play_audio(self._voice_preview_path)
        if not (pygame.mixer.get_init() and pygame.mixer.music.get_busy()):
            self._voice_preview_state = "idle"
            self._voice_preview_busy = False
            self._sync_voice_preview_button()
            return
        self._voice_preview_state = "playing"
        self._voice_preview_busy = True
        self._sync_voice_preview_button()
        self._voice_info.configure(
            text=self._t("voice_preview_playing"), text_color=self._c("accent")
        )
        self._schedule_poll_ui(100)
        self._schedule_voice_preview_poll()

    def _schedule_voice_preview_poll(self):
        if self._voice_preview_poll_after is not None:
            return
        self._voice_preview_poll_after = self.after(
            200, self._poll_voice_preview_state
        )

    def _poll_voice_preview_state(self):
        self._voice_preview_poll_after = None
        if self._voice_preview_state != "playing":
            return
        try:
            busy = bool(pygame.mixer.get_init() and pygame.mixer.music.get_busy())
        except Exception:  # noqa: BLE001
            busy = False
        if busy:
            self._schedule_voice_preview_poll()
        else:
            self._voice_preview_state = "idle"
            self._voice_preview_busy = False
            self._sync_voice_preview_button()
            self._update_voice_info()

    def _stop_voice_preview(self):
        self._voice_preview_token += 1
        self._voice_preview_cancel.set()
        if self._voice_preview_poll_after is not None:
            try:
                self.after_cancel(self._voice_preview_poll_after)
            except tk.TclError:
                pass
            self._voice_preview_poll_after = None
        if self._voice_preview_state in ("generating", "playing"):
            try:
                if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
                    pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
            except Exception:  # noqa: BLE001
                pass
        self._voice_preview_state = "idle"
        self._voice_preview_busy = False
        self._sync_voice_preview_button()
        self._update_voice_info()

    # ============================================================ 文本

    def _replace_textbox(self, text: str):
        self._textbox.delete("1.0", "end")
        if text:
            self._textbox.insert("1.0", text)
        self._on_text_changed()

    def _on_mode_changed(self, value):
        if self._busy:
            self._mode_selector.set(self._t(f"mode_{self._workflow_mode}"))
            return
        new_mode = self._mode_value_to_key.get(value, "normal")
        if new_mode == self._workflow_mode:
            return
        if self._file_batch_active and new_mode != "normal":
            if not messagebox.askyesno(APP_NAME, self._t("batch_switch_exit_confirm")):
                self._mode_selector.set(self._t(f"mode_{self._workflow_mode}"))
                return
            self._exit_file_batch(clear=True, confirm=False)
        current = self._textbox.get("1.0", "end-1c")
        if self._workflow_mode == "normal":
            self._normal_text = current
        elif self._workflow_mode == "line":
            self._sync_page_from_ui()
            self._line_draft = "\n".join(page.text for page in self._pages) if self._pages else current
        self._close_result_preview()
        self._cleanup_batch()
        self._pages = []
        self._page_index = 0
        self._generated_pages = {}
        self._batch_mode = None
        self._workflow_mode = new_mode
        if new_mode == "normal":
            self._replace_textbox(self._normal_text)
        elif new_mode == "line":
            if not self._line_draft and self._normal_text:
                # Carry the normal-mode draft into the line workspace on the
                # first switch so changing modes never looks like lost text.
                self._line_draft = self._normal_text
            self._replace_textbox(self._line_draft)
        else:
            self._replace_textbox("")
        self._invalidate_generated()
        self._update_mode_ui()

    def _update_mode_ui(self):
        if self._btn_import is None:
            return
        self._btn_import.pack_forget()
        if self._btn_batch_upload is not None:
            self._btn_batch_upload.pack_forget()
        if self._btn_batch_help is not None:
            self._btn_batch_help.pack_forget()
        self._btn_download_example.pack_forget()
        self._btn_prepare_lines.pack_forget()
        self._btn_dub_pages.grid_remove()
        if self._workflow_mode == "normal":
            if self._btn_batch_upload is not None:
                self._btn_batch_upload.configure(
                    text=self._t("batch_add_files" if self._file_batch_active else "batch_upload")
                )
                self._btn_batch_upload.pack(side="left", padx=(4, 0))
            if self._btn_batch_help is not None:
                self._btn_batch_help.pack(side="left", padx=(4, 0))
        if self._workflow_mode in ("page", "line"):
            self._btn_download_example.pack(side="left", padx=(4, 0))
            self._btn_import.pack(side="left", padx=(4, 0))
        if self._workflow_mode == "line":
            label = "edit_lines" if self._pages else "prepare_lines"
            self._btn_prepare_lines.configure(text=self._t(label))
            self._btn_prepare_lines.pack(side="left", padx=(4, 0))
        if self._workflow_mode in ("page", "line"):
            self._btn_dub_pages.configure(
                text=self._t("line_dub" if self._workflow_mode == "line" else "page_dub")
            )
            if self._pages:
                self._btn_dub_pages.grid()
        if self._file_batch_active and self._workflow_mode == "normal":
            self._textbox.grid_remove()
            self._batch_frame.grid()
            self._helper_label.configure(text=self._t("helper_normal_batch"))
        else:
            self._batch_frame.grid_remove()
            self._textbox.grid()
            self._helper_label.configure(text=self._t(f"helper_{self._workflow_mode}"))
        self._btn_generate.configure(
            text=self._t(
                "batch_generate" if self._file_batch_active
                else "generate_line" if self._workflow_mode == "line" and self._pages
                else "generate_page" if self._workflow_mode == "page" and self._pages
                else "generate"
            )
        )
        self._btn_save.configure(text=self._t("batch_save_all" if self._file_batch_active else "save"))
        self._update_page_bar()
        self._update_mode_settings_ui()
        self._refresh_file_batch_summary()
        self._on_text_changed()

    def _update_mode_settings_ui(self):
        if self._mode_settings_title is None:
            return
        mode = self._workflow_mode
        if self._file_batch_active and mode == "normal":
            self._mode_settings_title.configure(text=self._t("mode_settings_batch"))
            self._mode_settings_hint.configure(text=self._t("mode_settings_hint_batch"))
        else:
            self._mode_settings_title.configure(text=self._t(f"mode_settings_{mode}"))
            self._mode_settings_hint.configure(text=self._t(f"mode_settings_hint_{mode}"))
        if self._line_pause_section is not None:
            if mode == "line":
                if self._sentence_pause_row is not None:
                    self._sentence_pause_row.grid_configure(row=4)
                self._line_pause_section.grid(row=3)
            else:
                if self._sentence_pause_row is not None:
                    self._sentence_pause_row.grid_configure(row=2)
                self._line_pause_section.grid_remove()
        if self._sentence_pause_hint is not None:
            # In line mode the line-pause section above already states the
            # supported range, so keep the panel free of a duplicate hint.
            if mode == "line":
                self._sentence_pause_hint.grid_remove()
            else:
                self._sentence_pause_hint.grid()
        self._sentence_pause_check.configure(text=self._t("sentence_pause_enable"))
        self._line_pause_check.configure(text=self._t("line_pause_enable"))
        self._timeline_check.configure(text=self._t("timeline"))
        self._srt_check.configure(text=self._t("srt_subtitles"))
        self._srt_fill_check.configure(text=self._t("srt_fill_line_pause"))
        self._srt_fill_hint.configure(text=self._t("srt_fill_line_pause_hint"))
        self._update_srt_fill_visibility()
        self._sync_mode_settings_visibility()

    def _toggle_mode_settings(self):
        self._mode_settings_expanded = not self._mode_settings_expanded
        self._settings["advanced_settings_expanded"] = self._mode_settings_expanded
        self._save_settings()
        self._sync_mode_settings_visibility()

    def _sync_mode_settings_visibility(self):
        body = getattr(self, "_mode_settings_body", None)
        button = getattr(self, "_mode_settings_expand", None)
        if body is None or button is None:
            return
        if self._mode_settings_expanded:
            body.grid()
            button.configure(text=self._t("collapse"))
        else:
            body.grid_remove()
            button.configure(text=self._t("expand"))

    def _on_prepare_lines(self):
        if self._busy or self._workflow_mode != "line":
            return
        if self._pages:
            self._close_result_preview()
            self._cleanup_batch()
            self._sync_page_from_ui()
            self._line_draft = "\n".join(page.text for page in self._pages)
            self._pages = []
            self._page_index = 0
            self._generated_pages = {}
            self._batch_mode = None
            self._replace_textbox(self._line_draft)
            self._invalidate_generated()
            self._update_mode_ui()
            return
        pages = split_text_into_lines(self._textbox.get("1.0", "end-1c"))
        if not pages:
            messagebox.showwarning(APP_NAME, self._t("no_lines"))
            return
        self._line_draft = "\n".join(page.text for page in pages)
        self._pages = pages
        self._page_index = 0
        self._generated_pages = {}
        self._batch_mode = "line"
        self._load_page_into_ui(0)
        self.log(f"[逐行] 已准备 {len(pages)} 行。")
        self._update_mode_ui()

    def _on_text_changed(self, _event=None):
        if self._file_batch_active:
            item = self._selected_file_item()
            count = len(item.text) if item else 0
            self._char_count.configure(text=self._t("count", count=count))
            return
        text = self._textbox.get("1.0", "end-1c")
        self._char_count.configure(text=self._t("count", count=len(text)))

    def _on_text_edited(self, _event=None):
        self._on_text_changed()
        if self._pages:
            self._sync_page_from_ui()
            page = self._pages[self._page_index]
            entry = self._generated_pages.get(self._page_index + 1)
            if entry and normalize_for_tts(clean_text(entry["text"])) != self._get_cleaned_text():
                del self._generated_pages[self._page_index + 1]
        if self._generated_text is not None:
            current = self._get_cleaned_text()
            if current != self._generated_text:
                self._invalidate_generated()

    def _get_cleaned_text(self):
        raw = self._textbox.get("1.0", "end-1c")
        return normalize_for_tts(clean_text(raw))

    # ============================================================ 生成任务

    def _make_controller(self) -> StallController:
        self._ui_q.put(("stall_clear", None))
        self._stall_controller = StallController(
            lambda message: self._ui_q.put(("stall_show", message)),
            lambda: self._ui_q.put(("stall_clear", None)),
        )
        return self._stall_controller

    def _build_cfg(self) -> TTSConfig:
        if self._file_batch_active:
            self._capture_file_item_from_ui()
            item = self._selected_file_item()
            if item is not None:
                return replace(item.cfg)
        return TTSConfig(
            voice=self._selected_voice(),
            rate=f"{'+' if self._rate_var.get() >= 0 else ''}{self._rate_var.get()}%",
            volume=f"{'+' if self._volume_var.get() >= 0 else ''}{self._volume_var.get()}%",
            pitch=f"{'+' if self._pitch_var.get() >= 0 else ''}{self._pitch_var.get()}Hz",
            sentence_pause_ms=self._sentence_pause_ms if self._sentence_pause_enabled else 0,
            sentence_pause_marks=tuple(sorted(self._sentence_pause_marks)),
            line_pause_enabled=self._line_pause_enabled and self._workflow_mode == "line",
            line_pause_ms=self._line_pause_ms if self._line_pause_enabled and self._workflow_mode == "line" else 0,
            provider=self._voice_provider,
        )

    def _uses_local_voice(self) -> bool:
        return self._voice_provider == PROVIDER_KOKORO

    def _local_warning(self) -> str:
        return (
            "本地增强音色不提供精准时间轴与 SRT 字幕，生成前已自动关闭。"
            if self._language == "zh"
            else "Precise timeline and SRT are unavailable for local voices and were turned off."
        )

    def _prepare_local_generation(self):
        if not self._local_model_ready:
            messagebox.showinfo(
                self._app_name(),
                (
                    "本地中文语音包缺失，请重新安装完整版本或点击“下载修复语音包”。"
                    if self._language == "zh"
                    else "The local Chinese voice pack is missing. Reinstall "
                    "the full version or use Repair voice pack."
                ),
            )
            return False
        if self._timeline_enabled or self._srt_enabled:
            self._timeline_enabled = False
            self._srt_enabled = False
            if self._timeline_var is not None:
                self._timeline_var.set(False)
            if self._srt_var is not None:
                self._srt_var.set(False)
            self.log("[本地音色] " + self._local_warning())
        return True

    def _make_task_engine(
        self,
        cfg: TTSConfig,
        *,
        on_log=None,
        on_progress=None,
        label: str = "",
    ):
        """Create the provider-specific engine used by every task path."""
        prefix = f"[{label}] " if label else ""

        def log(message):
            if on_log is not None:
                on_log(prefix + message if label else message)

        if cfg.provider == PROVIDER_KOKORO:
            return LocalTaskEngine(
                self._local_model_dir,
                cancel_event=self._cancel_event,
                on_log=log,
                on_progress=on_progress,
            )
        return TTSEngine(
            on_log=log,
            on_progress=on_progress,
            controller=self._make_controller(),
            cancel_event=self._cancel_event,
        )

    def _start_task(self, text, output_path, mode):
        if self._busy:
            messagebox.showinfo(APP_NAME, "已有任务进行中，请先停止当前任务。")
            return
        if not text.strip():
            messagebox.showwarning(APP_NAME, "请输入文章内容。")
            return
        self._busy = True
        self._cancel_event = threading.Event()
        self._set_busy_ui(True)

        cfg = self._build_cfg()
        task = TTSTask(text, output_path, cfg, mode)

        engine = self._make_task_engine(
            cfg,
            on_log=lambda message: self._ui_q.put(("log", message)),
            on_progress=lambda percent, written: self._ui_q.put(
                ("progress", percent, written)
            ),
        )

        if cfg.provider == PROVIDER_KOKORO:
            preparing = self._t("local_generating")
        else:
            preparing = "Preparing…" if self._language == "en" else "正在准备…"
        self._status_label.configure(text=preparing, text_color="#e0af68")
        self._progress.configure(mode="determinate")
        self._progress.set(0)

        threading.Thread(
            target=self._worker_task, args=(engine, task), daemon=True
        ).start()

    def _worker_task(self, engine, task: TTSTask):
        try:
            result = engine.generate(task.text, task.output_path, task.cfg)
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "error": str(exc)}
        result["text"] = task.text
        result["timeline"] = getattr(engine, "timeline", None)
        self._ui_q.put(("task_done", task.mode, result))

    def _on_task_done(self, mode, result):
        self._hide_stall_notice()
        self._busy = False
        self._set_busy_ui(False)
        self._generated_timeline = None

        status = result.get("status")
        if status == "done":
            current_text = self._get_cleaned_text()
            generated_text = result.get("text") or current_text
            if current_text != generated_text:
                self._progress.set(0)
                self._status_label.configure(text=self._t("ready"), text_color=self._c("success"))
                self.log("[生成] 生成期间文本已修改，请重新生成。")
                return
            path = result["path"]
            self._generated_path = path
            self._generated_text = generated_text
            self._generated_timeline = classic_timeline(
                result.get("timeline"), self._textbox.get("1.0", "end-1c")
            )
            if self._pages:
                page = self._pages[self._page_index]
                self._generated_pages[self._page_index + 1] = {
                    "index": page.index,
                    "page": self._page_index + 1,
                    "title": page.title,
                    "text": generated_text,
                    "note": page.note,
                    "audio": path,
                    "timeline": self._generated_timeline,
                }
            size_kb = os.path.getsize(path) / 1024 if os.path.exists(path) else 0
            self._progress.set(1.0)
            self._status_label.configure(text=self._t("generated_ok"), text_color="#9ece6a")
            self.log(f"[生成] 音频已生成：{path}（{size_kb:.0f} KB），可试听或保存下载。")
            self._update_generated_buttons()
        elif status == "canceled":
            self._progress.set(0)
            self._status_label.configure(text=self._t("canceled"), text_color="#e0af68")
            self.log("[任务] 已取消。")
        else:
            self._progress.set(0)
            self._status_label.configure(text=self._t("failed"), text_color="#f7768e")
            self.log(f"[任务] 失败：{result.get('error', '未知错误')}")
            self._show_generation_failure(result)

    def _show_generation_failure(self, result: dict) -> None:
        message = result.get("error", "未知错误")
        if result.get("http_status") == 429:
            self._show_rate_limit_notice(message)
            return
        messagebox.showerror(APP_NAME, f"生成失败：\n\n{message}")

    def _show_rate_limit_notice(self, message: str) -> None:
        """Show a calm final notice after automatic 429 retries are exhausted."""
        if self._rate_limit_dialog_open:
            return
        self._rate_limit_dialog_open = True
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("rate_limit_title"))
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()

        width, height = 520, 280

        def close_dialog():
            self._rate_limit_dialog_open = False
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        content = ctk.CTkFrame(dialog, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=24, pady=22)

        icon = ctk.CTkLabel(
            content,
            text="!",
            width=48,
            height=48,
            corner_radius=24,
            fg_color=self._c("warning"),
            text_color="#17233A",
            font=self._font(size=26, weight="bold"),
        )
        icon.pack(side="left", anchor="n", padx=(0, 18))

        body = ctk.CTkFrame(content, fg_color="transparent")
        body.pack(side="left", fill="both", expand=True)
        ctk.CTkLabel(
            body,
            text=self._t("rate_limit_title"),
            font=self._font(size=18, weight="bold"),
            text_color=self._c("text"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            body,
            text=message,
            wraplength=380,
            justify="left",
            font=self._font(size=13),
            text_color=self._c("muted"),
        ).pack(anchor="w", pady=(10, 18))
        ctk.CTkButton(
            body,
            text=self._t("rate_limit_ack"),
            width=96,
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            command=close_dialog,
        ).pack(anchor="e")

        dialog.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - width) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - height) // 2)
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        dialog.after(100, dialog.lift)

    # ============================================================ 按钮动作

    def _on_generate(self):
        if self._file_batch_active:
            self._on_generate_file_batch()
            return
        if self._uses_local_voice() and not self._prepare_local_generation():
            return
        self._on_pause_changed()
        cleaned = self._get_cleaned_text()
        if not cleaned:
            messagebox.showwarning(APP_NAME, "请输入文章内容。")
            return
        self._stop_playback()
        if self._pages:
            self._sync_page_from_ui()
            unit = "行" if self._workflow_mode == "line" else "页"
            self.log(f"[生成] 开始合成第 {self._page_index + 1} {unit}音频（{len(cleaned)} 字）")
            try:
                output = self._output_path_for_current()
            except OSError as exc:
                self._show_generation_failure({"error": str(exc)})
                return
            self._start_task(cleaned, output, "generate")
        else:
            self.log(f"[生成] 开始合成全文音频（{len(cleaned)} 字）")
            self._start_task(cleaned, self._preview_path, "generate")

    # ============================================================ 分页导入 / 逐页配音

    def _example_text(self):
        if self._workflow_mode == "line":
            if self._language == "en":
                return (
                    "Today we are testing line-by-line voice generation.\n"
                    "Each non-empty line becomes a separate audio file.\n"
                    "This line contains a comma, so you can test sentence pauses.\n"
                    "This line contains an exclamation mark!\n"
                    "This line contains a question mark?\n"
                    "This line contains a semicolon; select multiple punctuation types.\n"
                    "One line can contain several sentences, too. It will still remain one audio item.\n"
                    "Enable line-end pause to add silence after every generated line.\n\n"
                    "Blank lines are ignored during batch generation.\n"
                    "Use subtitles and the result viewer to review each generated item.\n"
                    "The final line confirms that the complete batch was generated.\n"
                )
            return (
                "今天我们来测试逐行配音功能。\n"
                "每一行非空文本都会单独生成一个音频文件。\n"
                "这一行包含逗号，方便测试句间停顿。\n"
                "这一行包含感叹号！\n"
                "这一行包含问号？\n"
                "这一行包含分号；可以测试多种标点的复选效果。\n"
                "一行也可以包含多个句子。它仍然只对应一个音频。\n"
                "开启行末停顿后，每个音频末尾都会增加静音。\n\n"
                "空行会在批量生成时自动跳过。\n"
                "开启字幕后，可以在结果窗口查看每条字幕的时间轴。\n"
                "最后一行用于确认整批音频都已完整生成。\n"
            )
        if self._language == "en":
            return (
                "This is page one. It contains several short sentences for pause and subtitle testing.\n"
                "The page marker below is used only for splitting and is never spoken.\n\n"
                "[PAGE]\n"
                "This is page two. It includes a comma, an exclamation mark, and a question mark!\n"
                "You can select any combination of punctuation types in the settings.\n\n"
                "[PAGE]\n"
                "This is page three. Generate the audio, open the result viewer, and edit the text.\n"
                "After editing, regenerate this page and compare the updated subtitle timing.\n\n"
                "[PAGE]\n"
                "This is page four. Page-by-page generation creates one independent audio file per page.\n"
                "You can review the batch and save the completed files when generation finishes.\n"
            )
        return (
            "这是第一页。这里有多句短旁白，适合测试句间停顿和字幕时间轴。\n"
            "下面的分页标记只用于拆分，不会被朗读。\n\n"
            "[分页]\n"
            "这是第二页。这里包含逗号，也包含感叹号！还包含问号？\n"
            "你可以在右侧复选需要处理的标点类型。\n\n"
            "[分页]\n"
            "这是第三页。生成后可以打开结果窗口试听、查看字幕并修改文本。\n"
            "修改完成后重新生成，可以检查新的字幕时间轴。\n\n"
            "[分页]\n"
            "这是第四页。逐页配音会为每一页生成一个独立音频。\n"
            "全部生成完成后，可以逐项检查并保存批量结果。\n"
        )

    def _on_download_example(self):
        if self._busy or self._workflow_mode == "normal":
            return
        name_key = "line_example_name" if self._workflow_mode == "line" else "page_example_name"
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        path = filedialog.asksaveasfilename(
            title=self._t("download_example"),
            defaultextension=".txt",
            filetypes=[("Text file" if self._language == "en" else "TXT 文本文件", "*.txt")],
            initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
            initialfile=self._t(name_key),
        )
        if not path:
            return
        if not path.lower().endswith(".txt"):
            path += ".txt"
        try:
            with open(path, "w", encoding="utf-8-sig", newline="\n") as handle:
                handle.write(self._example_text())
        except OSError as exc:
            messagebox.showerror(APP_NAME, ("Save failed:\n\n" if self._language == "en" else "保存失败：\n\n") + str(exc))
            return
        self.log(("[Example] Saved: " if self._language == "en" else "[示例] 已保存：") + path)
        messagebox.showinfo(APP_NAME, self._t("example_saved", path=path))

    def _on_import_file(self):
        if self._busy:
            return
        if self._workflow_mode == "normal":
            return
        is_english = self._language == "en"
        item_name = "lines" if self._workflow_mode == "line" else "pages"
        path = filedialog.askopenfilename(
            title=(
                "Import document for line-by-line narration" if is_english and item_name == "lines"
                else "Import document for page-by-page narration" if is_english
                else "导入文档，逐行旁白配音" if item_name == "lines"
                else "导入文档，逐页旁白配音"
            ),
            filetypes=[
                ("Documents (txt / md / docx / pdf)" if is_english else "文档（txt / md / docx / pdf）", "*.txt *.md *.markdown *.docx *.pdf"),
                ("All files" if is_english else "所有文件", "*.*"),
            ],
        )
        if not path:
            return
        try:
            pages = import_lines(path) if self._workflow_mode == "line" else import_file(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, ("Import failed:\n\n" if is_english else "导入失败：\n\n") + str(exc))
            self.log(f"[导入] 导入失败：{exc}")
            return
        self._sync_page_from_ui()
        self._close_result_preview()
        self._cleanup_batch()
        self._pages = pages
        self._page_index = 0
        self._generated_pages = {}
        self._batch_mode = self._workflow_mode
        if self._workflow_mode == "line":
            self._line_draft = "\n".join(page.text for page in pages)
        self._load_page_into_ui(0)
        unit = "行" if self._workflow_mode == "line" else "页"
        self.log(f"[导入] 已导入 {len(pages)} {unit}：{os.path.basename(path)}")
        self._update_mode_ui()

    # ============================================================ 普通模式 · 批量文件

    def _selected_file_item(self) -> FileBatchItem | None:
        if 0 <= self._selected_file_index < len(self._file_items):
            return self._file_items[self._selected_file_index]
        return None

    def _batch_selected_indices(self) -> list[int]:
        if self._batch_tree is None:
            return []
        indices = []
        for iid in self._batch_tree.selection():
            try:
                index = int(iid)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(self._file_items):
                indices.append(index)
        return sorted(set(indices))

    def _batch_checked_indices(self) -> list[int]:
        return [item.index for item in self._file_items if item.selected]

    def _batch_action_indices(self) -> list[int]:
        return sorted(set(self._batch_selected_indices()) | set(self._batch_checked_indices()))

    def _update_batch_select_all_heading(self):
        if self._batch_tree is None:
            return
        all_selected = bool(self._file_items) and all(item.selected for item in self._file_items)
        self._batch_tree.heading("select", text="☑" if all_selected else "☐")

    def _toggle_all_file_batch_selection(self):
        if self._busy or not self._file_items:
            return
        target = not all(item.selected for item in self._file_items)
        for item in self._file_items:
            item.selected = target
            self._update_file_batch_row(item)
        self._update_batch_select_all_heading()

    def _on_batch_tree_click(self, event):
        if self._batch_tree is None or self._busy:
            return None
        if self._batch_tree.identify_region(event.x, event.y) != "cell":
            return None
        if self._batch_tree.identify_column(event.x) != "#1":
            return None
        row = self._batch_tree.identify_row(event.y)
        if not row:
            return None
        try:
            index = int(row)
        except (TypeError, ValueError):
            return None
        if not (0 <= index < len(self._file_items)):
            return None
        item = self._file_items[index]
        item.selected = not item.selected
        self._update_file_batch_row(item)
        self._update_batch_select_all_heading()
        return "break"

    def _select_all_file_batch_rows(self, _event=None):
        if self._batch_tree is None or self._busy:
            return "break"
        rows = self._batch_tree.get_children()
        if not rows:
            return "break"
        self._capture_file_item_from_ui()
        self._batch_tree.selection_set(rows)
        focus = self._batch_tree.focus()
        iid = focus if focus in rows else rows[0]
        try:
            self._selected_file_index = int(iid)
        except (TypeError, ValueError):
            self._selected_file_index = 0
        self._batch_tree.focus(iid)
        self._batch_tree.see(iid)
        self._load_file_item_into_controls(self._selected_file_index)
        self._update_generated_buttons()
        return "break"

    def _on_batch_upload(self):
        if self._busy:
            return
        self._open_batch_import_dialog()

    def _open_batch_import_dialog(self):
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("batch_import_title"))
        dialog.geometry("700x330")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.after(100, dialog.lift)

        ctk.CTkLabel(
            dialog,
            text=self._t("batch_import_title"),
            text_color=self._c("text"),
            font=self._font(size=19, weight="bold"),
        ).pack(anchor="w", padx=24, pady=(22, 4))
        ctk.CTkLabel(
            dialog,
            text=self._t("batch_import_hint"),
            text_color=self._c("muted"),
            wraplength=640,
            justify="left",
        ).pack(anchor="w", padx=24, pady=(0, 14))

        drop_zone = ctk.CTkFrame(
            dialog,
            height=150,
            corner_radius=14,
            fg_color=self._c("field"),
            border_width=2,
            border_color=self._c("border"),
        )
        drop_zone.pack(fill="x", padx=24)
        drop_zone.pack_propagate(False)
        drop_text = ctk.CTkLabel(
            drop_zone,
            text=self._t("batch_drop_ready"),
            text_color=self._c("accent"),
            font=self._font(size=16, weight="bold"),
        )
        drop_text.place(relx=0.5, rely=0.5, anchor="center")

        def add_paths(paths):
            paths = [path for path in paths if path]
            if paths:
                self._add_batch_files(paths)
                dialog.destroy()

        def choose_files():
            paths = filedialog.askopenfilenames(
                parent=dialog,
                title=self._t("batch_import_title"),
                filetypes=[
                    (
                        "Documents (txt / md / docx / pdf)"
                        if self._language == "en"
                        else "文档（txt / md / docx / pdf）",
                        "*.txt *.md *.markdown *.docx *.pdf",
                    ),
                    ("All files" if self._language == "en" else "所有文件", "*.*"),
                ],
            )
            add_paths(list(paths or ()))

        def on_drop(event):
            try:
                paths = list(self.tk.splitlist(event.data))
            except Exception:
                paths = [str(event.data)]
            add_paths(paths)
            try:
                from tkinterdnd2 import COPY

                return COPY
            except Exception:  # noqa: BLE001
                return "copy"

        if not self._enable_drop_target(drop_zone, on_drop):
            drop_text.configure(text=self._t("batch_drop_unavailable"), text_color=self._c("muted"))

        ctk.CTkButton(
            dialog,
            text=self._t("batch_choose_files"),
            width=150,
            height=36,
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            font=self._font(size=13, weight="bold"),
            command=choose_files,
        ).pack(pady=20)

    def _enable_drop_target(self, widget, callback) -> bool:
        if self._dnd_available:
            try:
                from tkinterdnd2 import DND_FILES

                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", callback)
                return True
            except Exception:  # noqa: BLE001
                return False
        try:
            from tkinterdnd2 import TkinterDnD

            TkinterDnD._require(self)
            self._dnd_ready = True
            self._dnd_available = True
            return self._enable_drop_target(widget, callback)
        except Exception:  # noqa: BLE001
            self._dnd_available = False
            return False

    def _default_file_batch_cfg(self) -> TTSConfig:
        # File-batch belongs to Normal mode, where there is no line concept.
        # Line-end pause is a Line-mode setting and must never leak into it.
        return TTSConfig(
            voice=self._selected_voice(),
            rate=f"{'+' if self._rate_var.get() >= 0 else ''}{self._rate_var.get()}%",
            volume=f"{'+' if self._volume_var.get() >= 0 else ''}{self._volume_var.get()}%",
            pitch=f"{'+' if self._pitch_var.get() >= 0 else ''}{self._pitch_var.get()}Hz",
            sentence_pause_ms=self._sentence_pause_ms if self._sentence_pause_enabled else 0,
            sentence_pause_marks=tuple(sorted(self._sentence_pause_marks)),
            line_pause_enabled=False,
            line_pause_ms=0,
            provider=self._voice_provider,
        )

    def _add_batch_files(self, paths):
        imported = 0
        skipped = 0
        for path in paths:
            if not path or not os.path.isfile(path):
                skipped += 1
                continue
            ext = os.path.splitext(path)[1].lower()
            if ext not in (".txt", ".md", ".markdown", ".docx", ".pdf"):
                skipped += 1
                self.log(self._t("batch_import_unsupported", name=os.path.basename(path)))
                continue
            if any(os.path.normcase(item.source_path) == os.path.normcase(path) for item in self._file_items):
                continue
            try:
                raw_text = read_document_text(path)
                parsed = parse_tts_header(raw_text)
            except Exception as exc:  # noqa: BLE001
                skipped += 1
                self.log(f"[批量] 导入失败：{os.path.basename(path)}：{exc}")
                continue
            cfg = self._default_file_batch_cfg()
            timeline_enabled = bool(self._timeline_enabled)
            srt_enabled = bool(self._srt_enabled)
            srt_fill_line_pause = False
            if parsed.options:
                cfg, timeline_enabled, srt_enabled, srt_fill_line_pause = self._apply_batch_header_options(
                    parsed.options,
                    cfg,
                    timeline_enabled,
                    srt_enabled,
                    srt_fill_line_pause,
                )
            for warning in parsed.warnings:
                self.log(f"[批量] {os.path.basename(path)}：{warning}")
            item = FileBatchItem(
                index=len(self._file_items),
                source_path=os.path.abspath(path),
                display_name=os.path.basename(path),
                raw_text=raw_text,
                text=normalize_for_tts(clean_text(parsed.text)),
                header_line=parsed.raw_header,
                header_options=dict(parsed.options),
                cfg=cfg,
                timeline_enabled=timeline_enabled,
                srt_enabled=srt_enabled,
                srt_fill_line_pause=srt_fill_line_pause,
                result_name=sanitize_filename_stem(Path(path).stem),
            )
            self._file_items.append(item)
            imported += 1

        if not imported:
            if skipped:
                messagebox.showwarning(APP_NAME, self._t("batch_import_skipped", count=skipped))
            return
        if not self._file_batch_active:
            self._normal_text = self._textbox.get("1.0", "end-1c")
            self._file_batch_active = True
            self._selected_file_index = 0
        elif self._selected_file_index < 0:
            self._selected_file_index = 0
        self._refresh_file_batch_tree()
        self._load_file_item_into_controls(self._selected_file_index)
        self._update_mode_ui()
        self.log(self._t("batch_imported", count=imported))
        if skipped:
            self.log(self._t("batch_import_skipped", count=skipped))

    def _apply_batch_header_options(
        self,
        options: dict,
        cfg: TTSConfig,
        timeline_enabled: bool,
        srt_enabled: bool,
        srt_fill_line_pause: bool,
    ):
        cfg = replace(cfg)
        if cfg.provider == PROVIDER_KOKORO:
            timeline_enabled = False
            srt_enabled = False
            srt_fill_line_pause = False
        if options.get("voice"):
            resolved, warning = resolve_voice_alias(
                options["voice"],
                self._voice_alias_index,
                set(self._voice_map) | {voice.code for voice in LOCAL_VOICES},
            )
            cfg.voice = resolved
            cfg.provider = provider_for_voice(resolved)
            if warning:
                self.log(f"[批量] {warning}")
        if "sentence_pause_ms" in options:
            cfg.sentence_pause_ms = int(options["sentence_pause_ms"] or 0)
        if "sentence_pause_marks" in options:
            cfg.sentence_pause_marks = tuple(sorted(set(options["sentence_pause_marks"] or "")))
        if "rate" in options:
            cfg.rate = options["rate"]
        if "volume" in options:
            cfg.volume = options["volume"]
        if "pitch" in options:
            cfg.pitch = options["pitch"]
        if "timeline_enabled" in options:
            timeline_enabled = bool(options["timeline_enabled"])
        if "srt_enabled" in options:
            srt_enabled = bool(options["srt_enabled"])
        if cfg.provider == PROVIDER_KOKORO:
            timeline_enabled = False
            srt_enabled = False
            srt_fill_line_pause = False
        return cfg, timeline_enabled, srt_enabled, srt_fill_line_pause

    def _load_file_item_into_controls(self, index: int):
        item = self._file_items[index] if 0 <= index < len(self._file_items) else None
        if item is None:
            return
        self._loading_file_item = True
        try:
            code = item.cfg.voice
            if code in self._voice_map or is_local_voice(code):
                provider = provider_for_voice(code)
                if provider != self._voice_provider:
                    self._voice_provider = provider
                    self._sync_provider_name(provider)
                if provider == PROVIDER_KOKORO:
                    self._selected_voice_code = code
                    self._selected_lang = "zh"
                    selected = local_voice(code)
                    self._selected_gender = (
                        selected.gender if selected is not None else GENDER_ALL
                    )
                    self._refresh_voice_selectors(preferred=code)
                else:
                    info = self._voice_map.get(code) or {}
                    locale = str(info.get("Locale") or "")
                    language = locale.split("-", 1)[0].lower()
                    gender = str(info.get("Gender") or "")
                    if language:
                        self._selected_lang = language
                    if gender:
                        self._selected_gender = gender
                    self._refresh_voice_selectors(preferred=code)
            else:
                self._selected_voice_code = code
                self._voice_var.set(code)
            self._rate_var.set(self._rate_from_cfg(item.cfg.rate))
            self._volume_var.set(self._rate_from_cfg(item.cfg.volume))
            self._pitch_var.set(self._pitch_from_cfg(item.cfg.pitch))
            self._pause_var.set(str(item.cfg.sentence_pause_ms))
            if item.cfg.sentence_pause_ms > 0:
                self._sentence_pause_check.select()
            else:
                self._sentence_pause_check.deselect()
            self._sentence_pause_enabled = item.cfg.sentence_pause_ms > 0
            self._sentence_pause_marks = set(item.cfg.sentence_pause_marks or ())
            for key, (var, values, _check) in self._punctuation_checks.items():
                var.set(bool(set(values) & self._sentence_pause_marks))
            self._line_pause_var.set("0")
            self._line_pause_check.deselect()
            self._line_pause_enabled = False
            self._timeline_var.set(item.timeline_enabled)
            self._srt_var.set(item.srt_enabled)
            self._srt_fill_var.set(False)
            self._set_sentence_pause_controls_enabled(self._sentence_pause_enabled)
            self._set_line_pause_controls_enabled(self._line_pause_enabled)
            self._update_srt_fill_visibility()
            self._update_provider_ui()
        finally:
            self._loading_file_item = False
        self._on_text_changed()
        self._refresh_file_batch_summary()

    def _rate_from_cfg(self, value: str) -> int:
        match = re.search(r"([+-]?\d+)", str(value or "0"))
        return int(match.group(1)) if match else 0

    def _pitch_from_cfg(self, value: str) -> int:
        match = re.search(r"([+-]?\d+)", str(value or "0"))
        return int(match.group(1)) if match else 0

    def _capture_file_item_from_ui(self):
        if not self._file_batch_active or self._loading_file_item:
            return
        item = self._selected_file_item()
        if item is None:
            return
        previous = (
            item.cfg.voice,
            item.cfg.rate,
            item.cfg.volume,
            item.cfg.pitch,
            item.cfg.sentence_pause_ms,
            tuple(item.cfg.sentence_pause_marks),
            item.cfg.line_pause_enabled,
            item.cfg.line_pause_ms,
            item.timeline_enabled,
            item.srt_enabled,
            item.srt_fill_line_pause,
        )
        voice_value = self._voice_var.get()
        selected_voice = self._selected_voice_code or DEFAULT_VOICE
        for code in (
            list(self._voice_map)
            + [voice.code for voice in LOCAL_VOICES]
        ):
            if self._display_name(code) == voice_value:
                selected_voice = code
                break
        item.cfg.voice = selected_voice
        item.cfg.provider = provider_for_voice(selected_voice)
        if item.cfg.provider == PROVIDER_KOKORO:
            item.timeline_enabled = False
            item.srt_enabled = False
            item.srt_fill_line_pause = False
        item.cfg.rate = f"{'+' if self._rate_var.get() >= 0 else ''}{self._rate_var.get()}%"
        item.cfg.volume = f"{'+' if self._volume_var.get() >= 0 else ''}{self._volume_var.get()}%"
        item.cfg.pitch = f"{'+' if self._pitch_var.get() >= 0 else ''}{self._pitch_var.get()}Hz"
        item.cfg.sentence_pause_ms = self._sentence_pause_ms if self._sentence_pause_enabled else 0
        item.cfg.sentence_pause_marks = tuple(sorted(self._sentence_pause_marks))
        item.cfg.line_pause_enabled = False
        item.cfg.line_pause_ms = 0
        item.timeline_enabled = bool(self._timeline_var.get())
        item.srt_enabled = bool(self._srt_var.get())
        item.srt_fill_line_pause = False
        if item.cfg.provider == PROVIDER_KOKORO:
            item.timeline_enabled = False
            item.srt_enabled = False
        current = (
            item.cfg.voice,
            item.cfg.rate,
            item.cfg.volume,
            item.cfg.pitch,
            item.cfg.sentence_pause_ms,
            tuple(item.cfg.sentence_pause_marks),
            item.cfg.line_pause_enabled,
            item.cfg.line_pause_ms,
            item.timeline_enabled,
            item.srt_enabled,
            item.srt_fill_line_pause,
        )
        if current != previous:
            self._mark_file_item_dirty(item)
            self._update_file_batch_row(item)
            self._refresh_file_batch_summary()

    def _on_file_item_control_changed(self):
        if self._file_batch_active:
            self._capture_file_item_from_ui()
        else:
            self._invalidate_generated()

    def _mark_file_item_dirty(self, item: FileBatchItem):
        item.status = "pending"
        item.progress = 0.0
        item.output_path = ""
        item.timeline = None
        item.error = ""

    def _refresh_file_batch_tree(self):
        tree = self._batch_tree
        if tree is None:
            return
        for row in tree.get_children():
            tree.delete(row)
        for item in self._file_items:
            voice = self._display_name(item.cfg.voice) if item.cfg.voice in self._voice_map else item.cfg.voice
            tree.insert(
                "",
                "end",
                iid=str(item.index),
                values=(
                    "☑" if item.selected else "☐",
                    item.index + 1,
                    item.display_name,
                    voice,
                    len(item.text),
                    self._file_item_status_text(item),
                ),
            )
        if 0 <= self._selected_file_index < len(self._file_items):
            iid = str(self._selected_file_index)
            if tree.exists(iid):
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)
        self._update_batch_select_all_heading()
        self._refresh_file_batch_summary()

    def _update_file_batch_row(self, item: FileBatchItem):
        tree = self._batch_tree
        if tree is None or not tree.exists(str(item.index)):
            return
        voice = self._display_name(item.cfg.voice) if item.cfg.voice in self._voice_map else item.cfg.voice
        tree.item(
            str(item.index),
            values=(
                "☑" if item.selected else "☐",
                item.index + 1,
                item.display_name,
                voice,
                len(item.text),
                self._file_item_status_text(item),
            ),
        )

    def _sync_file_batch_results(self):
        """Keep the result navigator aligned after rows are removed or reindexed."""
        self._generated_pages = {
            item.index + 1: {
                "page": item.index + 1,
                "title": item.display_name,
                "text": item.text,
                "audio": item.output_path,
                "timeline": item.timeline,
                "file_index": item.index,
            }
            for item in self._file_items
            if item.status == "done" and item.output_path
        }

    def _refresh_file_batch_summary(self):
        if self._batch_summary is None:
            return
        total = len(self._file_items)
        done = sum(1 for item in self._file_items if item.status == "done")
        failed = sum(1 for item in self._file_items if item.status == "failed")
        self._batch_summary.configure(text=self._t("batch_summary", total=total, done=done, failed=failed))

    def _file_item_status_text(self, item: FileBatchItem) -> str:
        if item.status == "done":
            return self._t("batch_status_done")
        if item.status == "generating":
            return self._t("batch_status_generating", progress=item.progress)
        if item.status == "failed":
            return self._t("batch_status_failed")
        if item.status == "canceled":
            return self._t("batch_status_canceled")
        return self._t("batch_status_pending")

    def _update_file_item_status(self, index, status, progress=0.0, error=""):
        if not (0 <= index < len(self._file_items)):
            return
        item = self._file_items[index]
        item.status = status
        item.progress = float(progress or 0.0)
        if error:
            item.error = str(error)
        if self._batch_tree is not None and self._batch_tree.exists(str(index)):
            self._batch_tree.set(str(index), "status", self._file_item_status_text(item))
        if index == self._selected_file_index:
            self._sync_generated_status()
        self._refresh_file_batch_summary()

    def _on_batch_tree_selected(self, _event=None):
        if self._batch_tree is None or self._busy:
            return
        selected = self._batch_tree.selection()
        if not selected:
            return
        focus = self._batch_tree.focus()
        iid = focus if focus in selected else selected[0]
        try:
            index = int(iid)
        except (TypeError, ValueError):
            return
        if index == self._selected_file_index:
            return
        self._capture_file_item_from_ui()
        self._selected_file_index = index
        self._load_file_item_into_controls(index)
        self._update_generated_buttons()

    def _on_batch_tree_context(self, event):
        if self._batch_tree is None or self._busy:
            return
        row = self._batch_tree.identify_row(event.y)
        if not row:
            return
        self._capture_file_item_from_ui()
        if row not in self._batch_tree.selection():
            self._batch_tree.selection_set(row)
        self._batch_tree.focus(row)
        try:
            self._selected_file_index = int(row)
        except (TypeError, ValueError):
            return
        self._load_file_item_into_controls(self._selected_file_index)
        item = self._selected_file_item()
        can_download = bool(item and item.status == "done" and item.output_path and os.path.exists(item.output_path))
        action_indices = self._batch_action_indices() or [self._selected_file_index]
        can_retry = any(
            0 <= index < len(self._file_items)
            and self._file_items[index].status != "done"
            for index in action_indices
        )
        if self._batch_context_menu is not None:
            try:
                self._batch_context_menu.entryconfigure(0, state="normal" if can_download else "disabled")
                self._batch_context_menu.entryconfigure(1, state="normal" if can_retry else "disabled")
                self._batch_context_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self._batch_context_menu.grab_release()

    def _on_batch_edit_selected(self):
        if self._busy:
            return
        item = self._selected_file_item()
        if item is None:
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("batch_text_editor_title"))
        dialog.geometry("820x620")
        dialog.minsize(680, 480)
        dialog.transient(self)
        dialog.grab_set()
        dialog.grid_columnconfigure(0, weight=1)
        dialog.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            dialog,
            text=f"{item.display_name} · {self._t('batch_text_editor_title')}",
            text_color=self._c("text"),
            font=self._font(size=17, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(18, 8))
        editor = ctk.CTkTextbox(
            dialog,
            wrap="word",
            fg_color=self._c("field"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            font=self._font(size=13),
        )
        editor.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        editor.insert("1.0", item.raw_text)
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.grid(row=2, column=0, sticky="e", padx=20, pady=(0, 16))

        def save():
            raw_text = editor.get("1.0", "end-1c")
            parsed = parse_tts_header(raw_text)
            cfg, timeline_enabled, srt_enabled, srt_fill_line_pause = self._apply_batch_header_options(
                parsed.options,
                replace(item.cfg),
                item.timeline_enabled,
                item.srt_enabled,
                item.srt_fill_line_pause,
            )
            item.raw_text = raw_text
            item.text = normalize_for_tts(clean_text(parsed.text))
            item.header_line = parsed.raw_header
            item.header_options = dict(parsed.options)
            item.cfg = cfg
            item.timeline_enabled = timeline_enabled
            item.srt_enabled = srt_enabled
            item.srt_fill_line_pause = srt_fill_line_pause
            for warning in parsed.warnings:
                self.log(f"[批量] {item.display_name}：{warning}")
            self._mark_file_item_dirty(item)
            self._refresh_file_batch_tree()
            self._load_file_item_into_controls(item.index)
            dialog.destroy()

        ctk.CTkButton(buttons, text=self._t("batch_cancel"), width=88, command=dialog.destroy).pack(side="left", padx=(0, 8))
        ctk.CTkButton(buttons, text=self._t("batch_save"), width=88, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), text_color="#FFFFFF", command=save).pack(side="left")

    def _on_batch_remove_selected(self):
        if self._busy:
            return
        selected = self._batch_action_indices()
        if not selected and self._selected_file_item() is not None:
            selected = [self._selected_file_index]
        if not selected:
            return
        self._capture_file_item_from_ui()
        anchor = self._selected_file_index
        self._stop_playback()
        for index in reversed(selected):
            item = self._file_items.pop(index)
            try:
                if item.output_path and os.path.exists(item.output_path):
                    os.unlink(item.output_path)
            except OSError:
                pass
        for index, entry in enumerate(self._file_items):
            entry.index = index
        if self._file_items:
            self._selected_file_index = min(max(anchor, 0), len(self._file_items) - 1)
            self._sync_file_batch_results()
            self._refresh_file_batch_tree()
            self._load_file_item_into_controls(self._selected_file_index)
        else:
            self._file_batch_active = False
            self._selected_file_index = -1
            self._generated_pages = {}
            self._batch_mode = None
            self._cleanup_file_batch()
            self._update_mode_ui()
        self._update_generated_buttons()

    def _on_exit_file_batch(self):
        self._exit_file_batch(clear=True, confirm=True)

    def _exit_file_batch(self, clear=True, confirm=True):
        if self._busy:
            return
        if confirm and not messagebox.askyesno(APP_NAME, self._t("batch_exit_confirm")):
            return
        self._stop_playback()
        self._file_batch_active = False
        self._selected_file_index = -1
        if clear:
            self._file_items = []
            self._cleanup_file_batch()
        if self._batch_tree is not None:
            for row in self._batch_tree.get_children():
                self._batch_tree.delete(row)
        self._replace_textbox(self._normal_text)
        self._update_mode_ui()
        self._update_generated_buttons()

    def _cleanup_file_batch(self):
        if self._file_batch_dir and os.path.isdir(self._file_batch_dir):
            shutil.rmtree(self._file_batch_dir, ignore_errors=True)
        self._file_batch_dir = None

    def _load_page_into_ui(self, index, *, during_generation=False):
        if not self._pages:
            self._page_index = 0
            return
        index = max(0, min(index, len(self._pages) - 1))
        self._page_index = index
        page = self._pages[index]
        if during_generation:
            self._textbox.configure(state="normal")
        self._textbox.delete("1.0", "end")
        if page.text:
            self._textbox.insert("1.0", page.text)
        if during_generation:
            self._textbox.configure(state="disabled")
        if self._note_var is not None:
            self._note_var.set(page.note)
        self._update_page_bar()
        self._on_text_changed()
        if not during_generation:
            self._invalidate_generated()

    def _on_prev_page(self):
        if self._pages and self._page_index > 0:
            self._sync_page_from_ui()
            self._load_page_into_ui(self._page_index - 1)

    def _on_next_page(self):
        if self._pages and self._page_index < len(self._pages) - 1:
            self._sync_page_from_ui()
            self._load_page_into_ui(self._page_index + 1)

    def _on_note_edited(self, _event=None):
        self._sync_page_from_ui()

    def _sync_page_from_ui(self):
        if not self._pages or self._page_index >= len(self._pages):
            return
        page = self._pages[self._page_index]
        try:
            page.text = self._textbox.get("1.0", "end-1c")
        except Exception:  # noqa: BLE001
            pass
        if self._note_var is not None:
            page.note = self._note_var.get()

    def _update_page_bar(self):
        has_pages = bool(self._pages)
        if self._page_bar is None:
            return
        if not has_pages:
            self._page_bar.grid_remove()
            if self._btn_dub_pages is not None:
                self._btn_dub_pages.configure(state="disabled")
                self._btn_dub_pages.grid_remove()
            return
        self._page_bar.grid()
        total = len(self._pages)
        is_line = self._workflow_mode == "line"
        self._page_label.configure(text=self._t("line_label" if is_line else "page_label", current=self._page_index + 1, total=total))
        self._btn_prev_page.configure(text=self._t("prev_line" if is_line else "prev_page"))
        self._btn_next_page.configure(text=self._t("next_line" if is_line else "next_page"))
        idle = not self._busy
        self._btn_prev_page.configure(state="normal" if idle and self._page_index > 0 else "disabled")
        self._btn_next_page.configure(state="normal" if idle and self._page_index < total - 1 else "disabled")
        if self._btn_dub_pages is not None:
            self._btn_dub_pages.configure(state="normal" if idle else "disabled")
            self._btn_dub_pages.grid()
        self._note_entry.configure(state="normal" if idle else "disabled")

    def _output_path_for_current(self):
        if not self._pages:
            return self._preview_path
        pos = self._page_index + 1
        name = (
            line_audio_stem(pos, self._get_cleaned_text(), max(3, len(str(len(self._pages)))))
            if self._workflow_mode == "line" else f"edge_tts_page_{pos:03d}"
        )
        return self._page_preview_output(name)

    def _page_preview_output(self, name):
        if not self._page_preview_dir or not os.path.isdir(self._page_preview_dir):
            os.makedirs(self._preview_dir, exist_ok=True)
            self._page_preview_dir = tempfile.mkdtemp(prefix="edgetts_preview_", dir=self._preview_dir)
        return os.path.join(self._page_preview_dir, name + ".mp3")

    def _current_page_generated(self):
        if not self._pages or self._page_index >= len(self._pages):
            return None
        entry = self._generated_pages.get(self._page_index + 1)
        if entry and os.path.exists(entry.get("audio", "")):
            return entry
        return None

    def _cleanup_batch(self):
        if self._batch_dir and self._batch_mode != "line":
            shutil.rmtree(self._batch_dir, ignore_errors=True)
        self._batch_dir = None
        if self._page_preview_dir:
            shutil.rmtree(self._page_preview_dir, ignore_errors=True)
            self._page_preview_dir = None

    def _on_dub_pages(self, *, regenerate=False):
        if self._busy:
            return
        if not self._pages:
            messagebox.showinfo(APP_NAME, self._t("no_lines" if self._workflow_mode == "line" else "no_pages"))
            return
        self._on_pause_changed()
        self._sync_page_from_ui()
        self._stop_playback()
        self._invalidate_generated()
        batch_mode = self._workflow_mode
        is_line = batch_mode == "line"
        unit = "lines" if is_line else "pages"
        batch_pages = [
            Page(page.index, page.text, page.note, page.title) for page in self._pages
        ]
        cfg = self._build_cfg()
        if cfg.provider == PROVIDER_KOKORO and not self._prepare_local_generation():
            return
        if is_line and cfg.provider == PROVIDER_EDGE and len(batch_pages) >= 500:
            minutes = round((len(batch_pages) - 1) * BATCH_ITEM_DELAY / 60)
            english = self._language == "en"
            warning = (
                f"{len(batch_pages)} lines. If none are cached, request spacing alone takes about {minutes} minutes. Start or resume?"
                if english else
                f"共 {len(batch_pages)} 行。若没有缓存，仅请求间隔就约 {minutes} 分钟。开始或继续吗？"
            )
            if not messagebox.askyesno(APP_NAME, warning):
                return
        try:
            if is_line:
                directory = line_batch_directory(self._preview_dir, batch_pages, cfg)
                directory.mkdir(parents=True, exist_ok=True)
                batch_dir = str(directory)
            else:
                os.makedirs(self._preview_dir, exist_ok=True)
                batch_dir = tempfile.mkdtemp(prefix="edgetts_pages_", dir=self._preview_dir)
        except OSError as exc:
            self._show_generation_failure({"error": str(exc)})
            return
        self._cleanup_batch()
        self._batch_mode = batch_mode
        self._batch_dir = batch_dir
        self._line_batch_running = is_line
        self._pause_event.set()
        self._task_paused = False
        self._busy = True
        self._cancel_event = threading.Event()
        self._set_busy_ui(True)
        self._progress.configure(mode="determinate")
        self._progress.set(0)
        if cfg.provider == PROVIDER_KOKORO:
            status = self._t("local_generating")
        else:
            status = f"Dubbing {unit}…" if self._language == "en" else "正在逐行配音…" if self._batch_mode == "line" else "正在逐页配音…"
        self._status_label.configure(text=status, text_color="#e0af68")
        label = "逐行" if self._batch_mode == "line" else "分页"
        cn_unit = "行" if self._batch_mode == "line" else "页"
        self.log(f"[{label}] 开始{label}配音（共 {len(self._pages)} {cn_unit}）")
        if is_line:
            self.log(batch_dir)
        threading.Thread(
            target=self._worker_batch_pages,
            args=(batch_pages, batch_dir, batch_mode, cfg, regenerate),
            daemon=True,
        ).start()

    def _worker_batch_pages(self, pages, batch_dir, batch_mode, cfg, regenerate=False):
        total = len(pages)
        is_line = batch_mode == "line"
        log_tag = "逐行" if is_line else "分页"
        unit = "行" if is_line else "页"
        stem = "line" if is_line else "page"
        results = []
        canceled = False
        width = max(3, len(str(total)))

        def pace(seconds: float) -> bool:
            return not self._cancel_event.wait(seconds)

        def ready_for_item() -> bool:
            if not self._pause_event.is_set():
                self._ui_q.put(("batch_paused", None))
                while not self._pause_event.wait(0.2):
                    if self._cancel_event.is_set():
                        return False
            return not self._cancel_event.is_set()

        failed: list[tuple[int, Page]] = []
        rate_limited = False

        def generate_item(pos, page) -> tuple[bool, bool]:
            """Return whether the row succeeded and whether synthesis was attempted."""
            nonlocal canceled, rate_limited
            if not ready_for_item():
                canceled = True
                return False, False
            text = normalize_for_tts(clean_text(page.text))
            if not text.strip():
                self._ui_q.put(("log", f"[{log_tag}] 第 {pos}/{total} {unit}无可用文字，已跳过。"))
                return True, False
            name = line_audio_stem(pos, text, width) if is_line else f"{stem}_{pos:03d}"
            audio = Path(batch_dir) / (name + ".mp3")
            cached = load_line_checkpoint(audio) if is_line and not regenerate else None
            if cached is not None:
                timeline = cached["timeline"]
            else:
                try:
                    engine = self._make_task_engine(
                        cfg,
                        on_log=lambda message: self._ui_q.put(("log", message)),
                        on_progress=lambda percent, written: self._ui_q.put(
                            ("progress", (pos - 1 + percent / 100.0) / total * 100, written, pos, total)
                        ),
                    )
                    result = engine.generate(text, str(audio), cfg)
                    timeline = classic_timeline(getattr(engine, "timeline", None), page.text)
                    if result.get("status") == "done" and is_line:
                        write_line_checkpoint(audio, timeline)
                except Exception as exc:  # noqa: BLE001
                    result = {"status": "error", "error": str(exc)}
                if result.get("status") != "done":
                    if self._cancel_event.is_set():
                        canceled = True
                        return False, True
                    rate_limited |= result.get("http_status") == 429
                    self._ui_q.put((
                        "log",
                        f"[{log_tag}] 第 {pos}/{total} {unit}生成失败：{result.get('error', '未知错误')}",
                    ))
                    return False, True
                self._ui_q.put(("log", f"[{log_tag}] 第 {pos}/{total} {unit}完成。"))
            results.append({
                "index": page.index,
                "page": pos,
                "title": page.title,
                "text": text,
                "note": page.note,
                "audio": str(audio),
                "timeline": timeline,
            })
            return True, cached is None

        for pos, page in enumerate(pages, start=1):
            succeeded, attempted = generate_item(pos, page)
            if canceled:
                break
            if not succeeded:
                failed.append((pos, page))
            if attempted and cfg.provider == PROVIDER_EDGE and pos < total and not pace(BATCH_ITEM_DELAY):
                canceled = True
                break
        if failed and not canceled:
            cooldown = BATCH_RATE_LIMIT_COOLDOWN if rate_limited else BATCH_RETRY_COOLDOWN
            self._ui_q.put((
                "log",
                f"[{log_tag}] 等待 {cooldown:g} 秒后重试失败项"
                f"（共 {len(failed)} {unit}）…",
            ))
            if cfg.provider == PROVIDER_EDGE and not pace(cooldown):
                canceled = True
            for index, (pos, page) in enumerate(failed):
                if canceled:
                    break
                _, attempted = generate_item(pos, page)
                if attempted and cfg.provider == PROVIDER_EDGE and index + 1 < len(failed) and not pace(BATCH_ITEM_DELAY):
                    canceled = True
        self._ui_q.put(("batch_done", {"results": results, "canceled": canceled or self._cancel_event.is_set(), "mode": batch_mode}))

    def _on_batch_done(self, payload):
        self._hide_stall_notice()
        if payload.get("mode") == "file":
            self._on_file_batch_done(payload)
            return
        self._line_batch_running = False
        self._task_paused = False
        self._pause_event.set()
        self._textbox.configure(state="normal")
        self._busy = False
        self._set_busy_ui(False)
        results = payload.get("results") or []
        canceled = bool(payload.get("canceled"))
        self._batch_mode = payload.get("mode") or self._batch_mode or "page"
        is_line = self._batch_mode == "line"
        tag = "逐行" if is_line else "分页"
        unit = "行" if is_line else "页"
        # Use the batch position as the in-memory key. Source indexes can be
        # duplicated by some importers; using them here would overwrite earlier
        # lines/pages and leave only the last item in the ZIP export.
        self._generated_pages = {entry["page"]: entry for entry in results}
        self._sync_generated_status()
        if canceled:
            self._progress.set(len(results) / max(1, len(self._pages)))
            self._status_label.configure(text=self._t("stopped"), text_color="#e0af68")
            self.log(f"[{tag}] 已停止（完成 {len(results)} {unit}）。")
        elif not results:
            self._progress.set(0)
            self._status_label.configure(text=self._t("failed"), text_color="#f7768e")
            self.log(f"[{tag}] 未生成任何{unit}音频。")
        else:
            self._progress.set(len(results) / max(1, len(self._pages)))
            if len(results) < len(self._pages):
                label = f"Completed {len(results)}/{len(self._pages)}" if self._language == "en" else f"已生成 {len(results)}/{len(self._pages)}"
                self._status_label.configure(text=label, text_color=self._c("warning"))
            self.log(f"[{tag}] {tag}配音完成：{len(results)} {unit}，可试听或保存下载。")
        self._update_generated_buttons()
        self._update_page_bar()
        if self._result_preview_refresh:
            self._result_preview_refresh()

    def _on_generate_file_batch(self):
        if self._busy:
            return
        if not self._file_items:
            messagebox.showinfo(APP_NAME, self._t("batch_no_files"))
            return
        targets = [item for item in self._file_items if item.status != "done"]
        if not targets:
            messagebox.showinfo(APP_NAME, self._t("batch_all_complete"))
            return
        self._start_file_batch(targets)

    def _on_batch_retry_selected(self):
        if self._busy or not self._file_items:
            return
        selected = self._batch_action_indices()
        if not selected and self._selected_file_item() is not None:
            selected = [self._selected_file_index]
        targets = [
            self._file_items[index]
            for index in selected
            if 0 <= index < len(self._file_items)
            and self._file_items[index].status != "done"
        ]
        if not targets:
            messagebox.showinfo(APP_NAME, self._t("batch_retry_none"))
            return
        self._start_file_batch(targets)

    def _start_file_batch(self, targets: list[FileBatchItem]):
        if self._busy or not targets:
            return
        if any(item.cfg.provider == PROVIDER_KOKORO for item in targets):
            if not self._prepare_local_generation():
                return
        self._on_pause_changed()
        self._capture_file_item_from_ui()
        self._stop_playback()
        if not self._file_batch_dir or not os.path.isdir(self._file_batch_dir):
            self._file_batch_dir = tempfile.mkdtemp(prefix="edgetts_file_batch_")

        # Keep completed files and their ZIP-ready metadata intact. Only the
        # selected incomplete rows are reset and submitted to the worker.
        target_ids = {id(item) for item in targets}
        used_names: dict[str, int] = {}
        for item in self._file_items:
            if id(item) in target_ids:
                continue
            base = sanitize_filename_stem(item.result_name or Path(item.source_path).stem)
            used_names[base.lower()] = max(used_names.get(base.lower(), 0), 1)

        jobs = []
        for item in targets:
            base = sanitize_filename_stem(item.result_name or Path(item.source_path).stem)
            count = used_names.get(base.lower(), 0)
            used_names[base.lower()] = count + 1
            if count:
                base = f"{base}_{count + 1}"
            item.result_name = base
            item.status = "pending"
            item.progress = 0.0
            item.timeline = None
            item.error = ""
            item.output_path = os.path.join(self._file_batch_dir, base + ".mp3")
            jobs.append(
                (
                    item.index,
                    item.text,
                    replace(item.cfg),
                    item.timeline_enabled,
                    item.srt_enabled,
                    item.srt_fill_line_pause,
                    item.output_path,
                    item.display_name,
                    item.result_name,
                )
            )
        self._refresh_file_batch_tree()
        self._busy = True
        self._cancel_event = threading.Event()
        self._set_busy_ui(True)
        self._progress.configure(mode="determinate")
        self._progress.set(0)
        self._status_label.configure(
            text="Starting file batch…" if self._language == "en" else "正在准备批量文件…",
            text_color="#e0af68",
        )
        skipped = len(self._file_items) - len(jobs)
        if skipped:
            self.log(self._t("batch_skipped_complete", count=skipped))
        self.log(f"[批量] 开始生成 {len(jobs)} 个文件。")
        threading.Thread(
            target=self._worker_file_batch,
            args=(jobs,),
            daemon=True,
        ).start()

    def _worker_file_batch(self, jobs):
        total = len(jobs)
        results = []
        failed = []
        canceled = False
        rate_limited = False

        def pace(seconds: float) -> bool:
            deadline = time.perf_counter() + max(0.0, seconds)
            while True:
                if self._cancel_event.is_set():
                    return False
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return True
                time.sleep(min(0.25, remaining))

        def generate_item(pos, job):
            nonlocal canceled, rate_limited
            if self._cancel_event.is_set():
                canceled = True
                return False
            index, text, cfg, timeline_enabled, srt_enabled, srt_fill, output, display_name, result_name = job
            self._ui_q.put(("batch_item_update", index, "generating", 0.0, ""))
            if not str(text or "").strip():
                message = "文件中没有可朗读的文字"
                self._ui_q.put(("batch_item_update", index, "failed", 0.0, message))
                self._ui_q.put(("log", f"[批量] {display_name} 无可用文字，已跳过。"))
                results.append({
                    "index": index,
                    "status": "failed",
                    "error": message,
                    "display_name": display_name,
                })
                return True
            engine = self._make_task_engine(
                cfg,
                on_log=lambda message: self._ui_q.put(("log", message)),
                on_progress=lambda percent, written, pos=pos: self._ui_q.put(
                    (
                        "file_progress",
                        index,
                        percent,
                        (pos - 1 + percent / 100.0) / total * 100,
                        written,
                    )
                ),
                label=display_name,
            )
            try:
                result = engine.generate(text, output, cfg)
            except Exception as exc:  # noqa: BLE001
                result = {"status": "error", "error": str(exc)}
            if self._cancel_event.is_set():
                canceled = True
                return False
            if result.get("status") != "done":
                if result.get("http_status") == 429:
                    rate_limited = True
                message = result.get("error", "未知错误")
                self._ui_q.put(("batch_item_update", index, "failed", 0.0, message))
                self._ui_q.put(("log", f"[批量] {display_name} 生成失败：{message}"))
                results.append({
                    "index": index,
                    "status": "failed",
                    "error": message,
                    "display_name": display_name,
                })
                return False
            size_kb = os.path.getsize(output) / 1024 if os.path.exists(output) else 0
            self._ui_q.put(("batch_item_update", index, "done", 100.0, ""))
            self._ui_q.put(("log", f"[批量] {display_name} 完成（{size_kb:.0f} KB）。"))
            results.append({
                "index": index,
                "status": "done",
                "audio": output,
                "timeline": getattr(engine, "timeline", None),
                "text": text,
                "timeline_enabled": timeline_enabled,
                "srt_enabled": srt_enabled,
                "srt_fill_line_pause": srt_fill,
                "display_name": display_name,
                "result_name": result_name,
            })
            return True

        for pos, job in enumerate(jobs, start=1):
            if not generate_item(pos, job):
                if canceled:
                    break
                failed.append((pos, job))
            if not pace(BATCH_ITEM_DELAY):
                canceled = True
                break
        if failed and not canceled:
            cooldown = BATCH_RATE_LIMIT_COOLDOWN if rate_limited else BATCH_RETRY_COOLDOWN
            self._ui_q.put(("log", f"[批量] 等待 {cooldown:g} 秒后重试失败文件（共 {len(failed)} 个）…"))
            if pace(cooldown):
                for pos, job in failed:
                    if not generate_item(pos, job) and canceled:
                        break
                    if not pace(BATCH_ITEM_DELAY):
                        canceled = True
                        break
        self._ui_q.put(("batch_done", {
            "mode": "file",
            "results": results,
            "canceled": canceled,
            "total": total,
        }))

    def _on_file_batch_done(self, payload):
        self._busy = False
        self._set_busy_ui(False)
        results = payload.get("results") or []
        by_index = {int(result.get("index")): result for result in results}
        for item in self._file_items:
            result = by_index.get(item.index)
            if not result:
                if item.status == "generating":
                    item.status = "pending"
                    item.progress = 0.0
                continue
            item.status = result.get("status") or "failed"
            if item.status == "done":
                item.progress = 100.0
                item.output_path = result.get("audio") or item.output_path
                item.timeline = classic_timeline(
                    result.get("timeline"), result.get("source_text") or parse_tts_header(item.raw_text).text
                )
                item.text = result.get("text") or item.text
                item.error = ""
            else:
                item.progress = 0.0
                item.error = result.get("error", "")
        completed = [item for item in self._file_items if item.status == "done"]
        self._sync_file_batch_results()
        self._batch_mode = "file"
        self._refresh_file_batch_tree()
        if payload.get("canceled"):
            self._progress.set(1.0 if completed else 0)
            self._status_label.configure(text=self._t("stopped"), text_color="#e0af68")
            self.log(f"[批量] 已停止（完成 {len(completed)}/{len(self._file_items)} 个文件）。")
        elif completed:
            self._progress.set(1.0)
            self._status_label.configure(text=self._t("generated_ok"), text_color="#9ece6a")
            self.log(f"[批量] 完成 {len(completed)}/{len(self._file_items)} 个文件，可打包下载或右键单独下载。")
        else:
            self._progress.set(0)
            self._status_label.configure(text=self._t("failed"), text_color="#f7768e")
            self.log("[批量] 未生成任何文件。")
        self._update_generated_buttons()
        self._sync_generated_status()

    def _save_file_batch_bundle(self):
        completed = [item for item in self._file_items if item.status == "done" and item.output_path and os.path.exists(item.output_path)]
        if not completed:
            messagebox.showinfo(APP_NAME, self._t("batch_none_complete"))
            return
        pending = len(self._file_items) - len(completed)
        if pending and not messagebox.askyesno(
            APP_NAME,
            self._t("batch_partial_confirm", count=pending),
        ):
            return
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        path = filedialog.asksaveasfilename(
            title=self._t("batch_zip_title"),
            defaultextension=".zip",
            filetypes=[(self._t("batch_zip_filetype"), "*.zip")],
            initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
            initialfile=default_filename().replace(".mp3", "_files.zip"),
        )
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            self._write_file_batch_zip(path, completed, include_batch_manifest=True)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存失败：{exc}")
            return
        self.log(f"[保存] 批量文件压缩包已保存：{path}")
        self._maybe_open_folder(path)

    def _on_batch_download_selected(self):
        item = self._selected_file_item()
        if item is None:
            return
        if item.status != "done" or not item.output_path or not os.path.exists(item.output_path):
            messagebox.showinfo(APP_NAME, self._t("batch_only_complete"))
            return
        self._save_file_batch_item(item)

    def _save_file_batch_item(self, item: FileBatchItem):
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        path = filedialog.asksaveasfilename(
            title=self._t("batch_single_zip_title"),
            defaultextension=".zip",
            filetypes=[(self._t("batch_zip_filetype"), "*.zip")],
            initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
            initialfile=f"{item.result_name or Path(item.source_path).stem}.zip",
        )
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            self._write_file_batch_zip(path, [item], include_batch_manifest=False)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存失败：{exc}")
            return
        self.log(f"[保存] 单文件配音压缩包已保存：{path}")
        self._maybe_open_folder(path)

    def _write_file_batch_zip(self, path: str, items: list[FileBatchItem], include_batch_manifest: bool):
        manifest = {
            "version": 1,
            "kind": "file_batch",
            "engine": "edge-tts",
            "items": [],
        }
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in items:
                base = item.result_name or sanitize_filename_stem(Path(item.source_path).stem)
                audio_name = base + ".mp3"
                archive.write(item.output_path, arcname=audio_name)
                item_payload = {
                    "source_file": item.display_name,
                    "audio": audio_name,
                    "voice": item.cfg.voice,
                    "rate": item.cfg.rate,
                    "volume": item.cfg.volume,
                    "pitch": item.cfg.pitch,
                    "sentence_pause_ms": item.cfg.sentence_pause_ms,
                    "sentence_pause_marks": list(item.cfg.sentence_pause_marks),
                    "timeline_enabled": item.timeline_enabled,
                    "srt_enabled": item.srt_enabled,
                    "text": item.text,
                }
                if item.timeline_enabled and item.timeline:
                    timeline_name = base + ".timeline.json"
                    archive.writestr(
                        timeline_name,
                        json.dumps(item.timeline, ensure_ascii=False, indent=2),
                    )
                    item_payload["timeline"] = timeline_name
                if item.srt_enabled and item.timeline:
                    srt = timeline_to_srt(
                        item.timeline,
                        fill_gaps=item.srt_fill_line_pause,
                    )
                    if srt:
                        srt_name = base + ".srt"
                        archive.writestr(srt_name, srt)
                        item_payload["subtitle"] = srt_name
                manifest["items"].append(item_payload)
            if include_batch_manifest:
                archive.writestr("batch.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            else:
                archive.writestr("metadata.json", json.dumps(manifest["items"][0], ensure_ascii=False, indent=2))

    def _save_pages_bundle(self):
        entries = sorted(self._generated_pages.values(), key=lambda e: e.get("page", e.get("index", 0)))
        is_line = self._batch_mode == "line"
        stem = "line" if is_line else "page"
        collection = "lines" if is_line else "pages"
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        path = filedialog.asksaveasfilename(
            title=self._t("lines_zip_title" if is_line else "pages_zip_title"),
            defaultextension=".zip",
            filetypes=[(self._t("lines_zip_filetype" if is_line else "pages_zip_filetype"), "*.zip")],
            initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
            initialfile=default_filename().replace(".mp3", f"_{collection}.zip"),
        )
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            cfg = self._build_cfg()
            payload = {
                "version": 1,
                "kind": collection,
                "engine": "edge-tts",
                "voice": cfg.voice,
                "rate": cfg.rate,
                "volume": cfg.volume,
                "pitch": cfg.pitch,
                "count": len(entries),
                collection: [],
            }
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for entry in entries:
                    width = max(3, len(str(len(self._pages))))
                    base_name = (
                        line_audio_stem(entry["page"], entry.get("text", ""), width)
                        if is_line else f"{stem}_{entry['page']:03d}"
                    )
                    arcname = base_name + ".mp3"
                    audio = entry.get("audio")
                    has_audio = bool(audio and os.path.exists(audio))
                    if has_audio:
                        archive.write(audio, arcname=arcname)
                    item = {
                        "index": entry.get("index"),
                        stem: entry.get("page"),
                        "title": entry.get("title", ""),
                        "text": entry.get("text", ""),
                        "note": entry.get("note", ""),
                        "audio": arcname if has_audio else None,
                        "timeline": entry.get("timeline"),
                    }
                    if self._timeline_enabled and has_audio and item["timeline"]:
                        archive.writestr(
                            base_name + ".timeline.json",
                            json.dumps(item["timeline"], ensure_ascii=False, indent=2),
                        )
                    if self._srt_enabled:
                        srt = timeline_to_srt(
                            entry.get("timeline"),
                            fill_gaps=self._srt_fill_line_pause,
                        )
                        if srt:
                            item["subtitle"] = base_name + ".srt"
                            archive.writestr(item["subtitle"], srt)
                    payload[collection].append(item)
                archive.writestr(f"{collection}.json", json.dumps(payload, ensure_ascii=False, indent=2))
            self.log(f"[保存] {'逐行' if is_line else '分页'}配音压缩包已保存：{path}")
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存失败：{exc}")
            return
        self._maybe_open_folder(path)

    def _on_play(self):
        if self._file_batch_active:
            item = self._selected_file_item()
            if item is None or item.status != "done" or not item.output_path or not os.path.exists(item.output_path):
                messagebox.showinfo(APP_NAME, self._t("no_audio"))
                return
            if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
                self._stop_playback()
                self.log("[试听] 已停止播放。")
                return
            self.log("[试听] 开始播放已生成的音频…")
            self._play_audio(item.output_path)
            self._set_play_button_state(True)
            self._schedule_playback_poll()
            if item.timeline_enabled and item.timeline:
                self._generated_timeline = item.timeline
                self._highlight_ranges = []
                self._highlight_running = True
                self._schedule_highlight_tick()
            return
        page_entry = self._current_page_generated()
        target = page_entry["audio"] if page_entry else self._generated_path
        if not target or not os.path.exists(target):
            messagebox.showinfo(APP_NAME, self._t("no_audio"))
            return
        if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
            self._stop_playback()
            self.log("[试听] 已停止播放。")
            return
        self.log("[试听] 开始播放已生成的音频…")
        self._play_audio(target)
        self._set_play_button_state(True)
        self._schedule_playback_poll()
        if self._timeline_enabled:
            timeline = page_entry.get("timeline") if page_entry else self._generated_timeline
            if timeline:
                self._generated_timeline = timeline
                self._highlight_ranges = self._build_highlight_ranges()
                self._highlight_running = True
                self._schedule_highlight_tick()

    def _open_result_preview_legacy(self):
        """Open a batch-aware review window for generated audio and subtitles."""
        if self._generated_pages:
            entries = sorted(self._generated_pages.values(), key=lambda entry: entry.get("page", entry.get("index", 0)))
        elif self._generated_path and os.path.exists(self._generated_path):
            entries = [{
                "page": 1,
                "title": "",
                "text": self._generated_text or self._textbox.get("1.0", "end-1c"),
                "audio": self._generated_path,
                "timeline": self._generated_timeline,
            }]
        else:
            messagebox.showinfo(APP_NAME, self._t("no_audio"))
            return

        current_page = self._page_index + 1
        current_index = next((index for index, entry in enumerate(entries) if entry.get("page") == current_page), 0)
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("result_title"))
        dialog.geometry("1020x700")
        dialog.minsize(840, 570)
        dialog.transient(self)
        dialog.grid_columnconfigure(0, weight=1)
        dialog.grid_columnconfigure(1, weight=1)
        dialog.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(dialog, text=self._t("result_title"), text_color=self._c("text"), font=self._font(size=18, weight="bold")).grid(row=0, column=0, columnspan=2, sticky="w", padx=22, pady=(18, 4))
        audio_bar = ctk.CTkFrame(dialog, corner_radius=10, fg_color=self._c("surface_alt"), border_width=1, border_color=self._c("border"))
        audio_bar.grid(row=1, column=0, columnspan=2, sticky="ew", padx=22, pady=(4, 10))
        audio_bar.grid_columnconfigure(3, weight=1)
        current_label = ctk.CTkLabel(audio_bar, text="", text_color=self._c("accent"), font=self._font(size=12, weight="bold"))
        current_label.grid(row=0, column=1, padx=(5, 10), pady=7)
        filename_label = ctk.CTkLabel(audio_bar, text="", text_color=self._c("muted"), anchor="w", font=self._font(size=11))
        filename_label.grid(row=0, column=3, sticky="w", padx=(0, 8), pady=7)
        current_mode_label = self._t("result_view_current")
        all_mode_label = self._t("result_view_all")
        subtitle_mode = tk.StringVar(value=current_mode_label)
        subtitle_switch = ctk.CTkSegmentedButton(
            audio_bar,
            values=[self._t("result_view_current"), self._t("result_view_all")],
            variable=subtitle_mode,
            height=28,
            font=self._font(size=11, weight="bold"),
            fg_color=self._c("field"),
            selected_color=self._c("primary"),
            selected_hover_color=self._c("primary_hover"),
            unselected_color=self._c("field"),
            unselected_hover_color=self._c("card_raised"),
            text_color=self._c("text"),
        )
        subtitle_switch.grid(row=0, column=4, padx=5, pady=7)

        text_frame = ctk.CTkFrame(dialog, corner_radius=10, fg_color=self._c("surface_alt"), border_width=1, border_color=self._c("border"))
        text_frame.grid(row=2, column=0, sticky="nsew", padx=(22, 7), pady=(0, 12))
        text_frame.grid_rowconfigure(1, weight=1)
        text_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(text_frame, text=self._t("result_text"), text_color=self._c("text"), font=self._font(size=13, weight="bold")).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))
        text_editor = ctk.CTkTextbox(text_frame, wrap="word", fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=13))
        text_editor.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        subtitle_frame = ctk.CTkFrame(dialog, corner_radius=10, fg_color=self._c("surface_alt"), border_width=1, border_color=self._c("border"))
        subtitle_frame.grid(row=2, column=1, sticky="nsew", padx=(7, 22), pady=(0, 12))
        subtitle_frame.grid_rowconfigure(1, weight=1)
        subtitle_frame.grid_columnconfigure(0, weight=1)
        subtitle_heading = ctk.CTkLabel(subtitle_frame, text=self._t("result_subtitles"), text_color=self._c("text"), font=self._font(size=13, weight="bold"))
        subtitle_heading.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))
        subtitle_view = ctk.CTkTextbox(subtitle_frame, wrap="none", fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=12))
        subtitle_view.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        action_bar = ctk.CTkFrame(dialog, fg_color="transparent")
        action_bar.grid(row=3, column=0, columnspan=2, sticky="ew", padx=22, pady=(0, 16))
        action_bar.grid_columnconfigure(1, weight=1)
        previous_button = ctk.CTkButton(action_bar, text=self._t("result_prev"), width=92, height=34, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("accent"), text_color=self._c("accent"), text_color_disabled=self._c("muted"))
        previous_button.grid(row=0, column=0, sticky="w")
        next_button = ctk.CTkButton(action_bar, text=self._t("result_next"), width=92, height=34, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("accent"), text_color=self._c("accent"), text_color_disabled=self._c("muted"))
        next_button.grid(row=0, column=2, sticky="w", padx=(8, 0))
        ctk.CTkButton(action_bar, text=self._t("result_close"), width=90, height=34, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("muted"), text_color=self._c("text"), command=dialog.destroy).grid(row=0, column=3, padx=(16, 5))

        def entry_subtitles(entry):
            timeline = entry.get("timeline")
            if not timeline:
                return self._t("result_no_subtitles")
            return timeline_to_srt(timeline, fill_gaps=self._srt_fill_line_pause)

        def all_subtitles():
            blocks = []
            for number, entry in enumerate(entries, start=1):
                heading = self._t("result_all_heading", number=number)
                title = (entry.get("title") or "").strip()
                blocks.append(f"{heading}{' · ' + title if title else ''}\n{entry_subtitles(entry)}")
            return "\n\n".join(blocks)

        def refresh_subtitles():
            subtitle_view.configure(state="normal")
            subtitle_view.delete("1.0", "end")
            if subtitle_mode.get() == all_mode_label:
                subtitle_heading.configure(text=self._t("result_view_all"))
                subtitle_view.insert("1.0", all_subtitles())
            else:
                subtitle_heading.configure(text=self._t("result_subtitles"))
                subtitle_view.insert("1.0", entry_subtitles(entries[current_index]))
            subtitle_view.configure(state="disabled")

        def refresh_entry():
            entry = entries[current_index]
            total = len(entries)
            item_key = "result_item_line" if self._batch_mode == "line" else "result_item_page"
            current_label.configure(text=self._t(item_key, current=current_index + 1, total=total))
            filename_label.configure(text=os.path.basename(entry.get("audio") or ""))
            text_editor.delete("1.0", "end")
            text_editor.insert("1.0", entry.get("text", ""))
            previous_button.configure(state="normal" if current_index > 0 else "disabled")
            next_button.configure(state="normal" if current_index < total - 1 else "disabled")
            refresh_subtitles()

        def change_entry(step):
            nonlocal current_index
            next_index = max(0, min(len(entries) - 1, current_index + step))
            if next_index != current_index:
                current_index = next_index
                refresh_entry()

        def preview_current():
            audio = entries[current_index].get("audio")
            if audio and os.path.exists(audio):
                self._stop_playback()
                self._play_audio(audio)

        def apply_edits():
            edited = text_editor.get("1.0", "end-1c").strip()
            if not edited:
                messagebox.showwarning(APP_NAME, self._t("empty"), parent=dialog)
                return
            entry = entries[current_index]
            if self._pages:
                target_index = max(0, min(len(self._pages) - 1, int(entry.get("page", 1)) - 1))
                self._sync_page_from_ui()
                self._pages[target_index].text = edited
                self._page_index = target_index
                self._load_page_into_ui(target_index)
            else:
                self._replace_textbox(edited)
            dialog.destroy()
            self._on_generate()

        previous_button.configure(command=lambda: change_entry(-1))
        next_button.configure(command=lambda: change_entry(1))
        subtitle_switch.configure(command=lambda _value: refresh_subtitles())
        ctk.CTkButton(audio_bar, text=self._t("play"), width=76, height=28, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), command=preview_current).grid(row=0, column=5, padx=5, pady=7)
        ctk.CTkButton(audio_bar, text=self._t("save"), width=88, height=28, fg_color=self._c("star"), hover_color=self._c("star_hover"), text_color=self._c("warning"), command=self._on_save).grid(row=0, column=6, padx=(0, 10), pady=7)
        ctk.CTkButton(action_bar, text=self._t("result_apply"), width=170, height=32, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), command=apply_edits).grid(row=0, column=4, sticky="e")
        refresh_entry()

    def _open_result_preview(self):
        self._close_result_preview()
        if self._file_batch_active:
            entries = [
                {
                    "page": item.index + 1,
                    "title": item.display_name,
                    "text": item.text,
                    "audio": item.output_path,
                    "timeline": item.timeline,
                    "file_index": item.index,
                }
                for item in self._file_items
                if item.status == "done" and item.output_path and os.path.exists(item.output_path)
            ]
            if not entries:
                messagebox.showinfo(APP_NAME, self._t("batch_none_complete"))
                return
            self._batch_mode = "file"
        elif self._generated_pages:
            entries = sorted(self._generated_pages.values(), key=lambda e: e.get("page", 0))
        elif self._generated_path and os.path.exists(self._generated_path):
            entries = [{"page": 1, "text": self._generated_text or self._textbox.get("1.0", "end-1c"), "audio": self._generated_path, "timeline": self._generated_timeline}]
        else:
            messagebox.showinfo(APP_NAME, self._t("no_audio"))
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("result_title"))
        dialog.geometry("1260x760")
        dialog.minsize(960, 580)
        dialog.transient(self)
        dialog.grid_columnconfigure(0, weight=1)
        dialog.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(dialog, text=self._t("result_title"), text_color=self._c("text"), font=self._font(size=18, weight="bold")).grid(row=0, column=0, sticky="w", padx=20, pady=(16, 5))
        is_line_review = self._workflow_mode == "line" and bool(self._pages) and not self._file_batch_active
        selected = next(
            (idx for idx, entry in enumerate(entries) if entry["page"] == self._page_index + 1),
            0,
        )
        toolbar = ctk.CTkFrame(dialog, fg_color=self._c("surface_alt"), corner_radius=10, border_width=1, border_color=self._c("border"))
        toolbar.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 10))
        toolbar.grid_columnconfigure(2, weight=1)
        current_label = self._t("result_view_current")
        all_label = self._t("result_view_all")
        mode = tk.StringVar(value=current_label)
        switch = ctk.CTkSegmentedButton(toolbar, values=[current_label, all_label], variable=mode, height=30, font=self._font(size=11, weight="bold"), fg_color=self._c("field"), selected_color=self._c("primary"), selected_hover_color=self._c("primary_hover"), unselected_color=self._c("field"), unselected_hover_color=self._c("card_raised"), text_color=self._c("text"))
        switch.grid(row=0, column=0, padx=10, pady=8)
        summary = ctk.CTkLabel(toolbar, text="", text_color=self._c("muted"), anchor="w")
        summary.grid(row=0, column=2, sticky="w", padx=10)
        ctk.CTkButton(toolbar, text=self._t("result_regenerate_all"), width=126, height=30, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), command=self._on_generate_file_batch if self._file_batch_active else lambda: self._on_dub_pages(regenerate=True)).grid(row=0, column=3, padx=5, pady=8)
        ctk.CTkButton(toolbar, text=self._t("result_export_zip"), width=118, height=30, fg_color=self._c("star"), hover_color=self._c("star_hover"), text_color=self._c("warning"), command=self._save_file_batch_bundle if self._file_batch_active else self._save_pages_bundle).grid(row=0, column=4, padx=(0, 10), pady=8)
        table = ctk.CTkScrollableFrame(dialog, fg_color=self._c("surface"), corner_radius=10, border_width=1, border_color=self._c("border"))
        table.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        table.grid_columnconfigure(1, weight=4)
        table.grid_columnconfigure(2, weight=3)
        for col, label in ((0, self._t("result_table_number")), (1, self._t("result_table_text")), (2, self._t("result_table_timeline")), (3, self._t("result_table_actions"))):
            ctk.CTkLabel(table, text=label, anchor="w", text_color=self._c("muted"), font=self._font(size=11, weight="bold")).grid(row=0, column=col, sticky="ew", padx=8, pady=(8, 5))
        row_state = {}
        active = {"page": None, "after": None}
        positions = {entry["page"]: index for index, entry in enumerate(entries)}
        visible_count = 30
        if is_line_review:
            navigation = ctk.CTkFrame(toolbar, fg_color="transparent")
            navigation.grid(row=0, column=1, padx=5, pady=8)
            for step, symbol in ((-1, "<"), (1, ">")):
                ctk.CTkButton(navigation, text=symbol, width=32, height=28, command=lambda delta=step: move(delta)).pack(side="left", padx=2)
            go_to = ctk.CTkEntry(navigation, width=65, height=28)
            go_to.pack(side="left", padx=2)
            go_to.bind("<Return>", lambda _event: jump())

        def follow(entry):
            nonlocal selected
            selected = positions[entry["page"]]
            if is_line_review and not self._busy:
                if self._page_index != entry["page"] - 1:
                    self._sync_page_from_ui()
                    self._load_page_into_ui(entry["page"] - 1)
                go_to.delete(0, "end")
                go_to.insert(0, str(entry["page"]))

        def move(step):
            if not entries:
                return
            stride = visible_count if mode.get() == all_label else 1
            follow(entries[max(0, min(len(entries) - 1, selected + step * stride))])
            refresh()

        def jump():
            try:
                entry = entries[positions[int(go_to.get())]]
            except (KeyError, ValueError, IndexError):
                dialog.bell()
                return
            follow(entry)
            refresh()

        def format_time(seconds):
            """Format playback time as minutes:seconds.milliseconds."""
            milliseconds = max(0, int(round(float(seconds or 0) * 1000)))
            minutes, milliseconds = divmod(milliseconds, 60_000)
            seconds_part, milliseconds = divmod(milliseconds, 1000)
            return f"{minutes}:{seconds_part:02d}.{milliseconds:03d}"
        def entry_duration(entry):
            timeline = entry.get("timeline") or {}
            # Prefer decoder-measured duration so the slider follows the
            # physical MP3, including frame padding introduced by post-process
            # encoding. Logical cue times remain available below for subtitles.
            duration = float(timeline.get("audio_duration", 0) or 0)
            if duration <= 0:
                duration = float(timeline.get("duration", 0) or 0)
            if duration <= 0:
                duration = max([float(item.get("end", 0)) for item in timeline.get("sentences", [])] or [0.0])
                duration += float(timeline.get("duration_padding_ms", 0) or 0) / 1000.0
            if duration <= 0:
                try:
                    if not pygame.mixer.get_init(): pygame.mixer.init()
                    duration = float(pygame.mixer.Sound(entry.get("audio")).get_length())
                except Exception:
                    duration = 1.0
            return max(0.1, duration)
        def timeline_text(entry):
            sentences = (entry.get("timeline") or {}).get("sentences") or []
            lines = [f"{float(item.get('start', 0)):07.3f} - {float(item.get('end', 0)):07.3f}  {item.get('text', '')}" for item in sentences]
            timeline = entry.get("timeline") or {}
            padding = float(timeline.get("duration_padding_ms", 0) or 0) / 1000.0
            if padding > 0:
                end = max([float(item.get("end", 0)) for item in sentences] or [0.0])
                lines.append(f"{end:07.3f} - {end + padding:07.3f}  （行末静音）")
            return "\n".join(lines) or self._t("result_no_subtitles")
        def set_row_button(state, playing):
            """结果表里的试听按钮同样要在播放时显示为「停止」。"""
            button = state.get("button")
            if button is None:
                return
            try:
                if playing:
                    button.configure(
                        text=self._t("result_stop"),
                        fg_color=self._c("danger"),
                        hover_color=self._c("danger_hover"),
                        text_color="#FFFFFF",
                    )
                else:
                    button.configure(
                        text=self._t("result_play"),
                        fg_color=self._c("primary"),
                        hover_color=self._c("primary_hover"),
                        text_color="#FFFFFF",
                    )
            except Exception:  # noqa: BLE001 - 控件销毁时忽略
                pass
        def stop_playback():
            if active["after"]:
                try:
                    dialog.after_cancel(active["after"])
                except Exception:
                    pass
            active.update(page=None, after=None)
            self._stop_playback()
            for state in row_state.values():
                state["progress"].set(0)
                state["elapsed"].configure(text=format_time(0))
                state["frame"].configure(fg_color=self._c("card"))
                set_row_button(state, False)
        def play_row(entry, state):
            audio = entry.get("audio")
            if not audio or not os.path.exists(audio):
                return
            if active["page"] == entry.get("page") and pygame.mixer.get_init() and pygame.mixer.music.get_busy():
                stop_playback()
                return
            stop_playback()
            follow(entry)
            self._play_audio(audio)
            active["page"] = entry.get("page")
            state["frame"].configure(fg_color=self._c("card_raised"))
            set_row_button(state, True)
            start_progress_tick(entry, state)
        def start_progress_tick(entry, state):
            """播放进度轮询；同一时间只保留一个，避免拖动进度时叠加。"""
            if active["after"]:
                try:
                    dialog.after_cancel(active["after"])
                except Exception:
                    pass
                active["after"] = None
            duration = state.get("duration") or entry_duration(entry)
            state["duration"] = duration
            state["total"].configure(text=format_time(duration))
            def tick():
                if active["page"] != entry.get("page"):
                    return
                pos = pygame.mixer.music.get_pos() / 1000.0 if pygame.mixer.get_init() else 0.0
                state["progress"].set(min(duration, max(0.0, pos)))
                state["elapsed"].configure(text=format_time(pos))
                if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
                    active["after"] = dialog.after(80, tick)
                else:
                    state["progress"].set(duration)
                    state["elapsed"].configure(text=format_time(duration))
                    active.update(page=None, after=None)
                    state["frame"].configure(fg_color=self._c("card"))
                    set_row_button(state, False)
            tick()
        def seek_row(entry, state, value):
            duration = state.get("duration") or entry_duration(entry)
            state["duration"] = duration
            target = max(0.0, min(float(value), duration))
            state["elapsed"].configure(text=format_time(target))
            if active["page"] != entry.get("page"):
                stop_playback()
                follow(entry)
                self._play_audio(entry.get("audio"))
                active["page"] = entry.get("page")
                state["frame"].configure(fg_color=self._c("card_raised"))
                set_row_button(state, True)
                start_progress_tick(entry, state)
            try:
                if pygame.mixer.get_init(): pygame.mixer.music.set_pos(target)
            except Exception:
                pass
        def regenerate(entry, state):
            if self._busy:
                return
            text = state["editor"].get("1.0", "end-1c").strip()
            if not text:
                messagebox.showwarning(APP_NAME, self._t("empty"), parent=dialog)
                return
            if self._file_batch_active:
                file_index = int(entry.get("file_index", int(entry.get("page", 1)) - 1))
                if not (0 <= file_index < len(self._file_items)):
                    return
                item = self._file_items[file_index]
                item.text = normalize_for_tts(clean_text(text))
                entry["text"] = item.text
                if self._busy:
                    return
                self._busy = True
                self._cancel_event = threading.Event()
                self._set_busy_ui(True)
                out_dir = self._file_batch_dir or tempfile.mkdtemp(prefix="edgetts_file_review_")
                self._file_batch_dir = out_dir
                output = os.path.join(out_dir, f"{item.result_name or file_index + 1}.mp3")
                cfg = replace(item.cfg)

                def file_worker():
                    try:
                        engine = self._make_task_engine(
                            cfg,
                            on_log=lambda msg: self._ui_q.put(("log", msg)),
                            on_progress=lambda p, w: None,
                        )
                        result = engine.generate(item.text, output, cfg)
                        result["timeline"] = getattr(engine, "timeline", None)
                        result["text"] = item.text
                        result["source_text"] = text
                    except Exception as exc:  # noqa: BLE001
                        result = {"status": "error", "error": str(exc)}
                    self._ui_q.put(("result_row_done", file_index + 1, result))

                threading.Thread(target=file_worker, daemon=True).start()
                return
            if not self._generated_pages:
                self._replace_textbox(text)
                self._on_generate()
                return
            page = int(entry.get("page", 1))
            cleaned = normalize_for_tts(clean_text(text))
            if not cleaned:
                messagebox.showwarning(APP_NAME, self._t("empty"), parent=dialog)
                return
            follow(entry)
            stop_playback()
            try:
                filename = (
                    line_audio_stem(page, cleaned, max(3, len(str(len(self._pages)))))
                    if is_line_review else f"page_{page:03d}"
                )
                output = self._page_preview_output(filename)
            except OSError as exc:
                self._show_generation_failure({"error": str(exc)})
                return
            self._busy = True
            self._cancel_event = threading.Event()
            self._set_busy_ui(True)
            cfg = self._build_cfg()
            def worker():
                try:
                    engine = self._make_task_engine(
                        cfg,
                        on_log=lambda msg: self._ui_q.put(("log", msg)),
                        on_progress=lambda p, w: None,
                    )
                    result = engine.generate(cleaned, output, cfg)
                    result["timeline"] = getattr(engine, "timeline", None)
                    result["text"] = cleaned
                    result["source_text"] = text
                except Exception as exc:
                    result = {"status": "error", "error": str(exc)}
                self._ui_q.put(("result_row_done", page, result))
            threading.Thread(target=worker, daemon=True).start()
        def refresh():
            nonlocal entries, positions, selected
            stop_playback()
            if is_line_review:
                current = entries[selected]["page"] if entries else None
                entries = sorted(self._generated_pages.values(), key=lambda entry: entry["page"])
                positions = {entry["page"]: index for index, entry in enumerate(entries)}
                selected = positions.get(current, 0)
                if entries:
                    go_to.delete(0, "end")
                    go_to.insert(0, str(entries[selected]["page"]))
            for child in table.winfo_children():
                if int(child.grid_info().get("row", 0)) > 0:
                    child.destroy()
            row_state.clear()
            table._parent_canvas.yview_moveto(0)
            if mode.get() == all_label:
                offset = selected // visible_count * visible_count
                visible = entries[offset:offset + visible_count] if is_line_review else entries
            else:
                visible = entries[selected:selected + 1]
            summary.configure(text=f"{len(entries)} {'条目' if self._language != 'en' else 'items'}")
            for row_no, entry in enumerate(visible, 1):
                frame = ctk.CTkFrame(table, fg_color=self._c("card"), corner_radius=8, border_width=1, border_color=self._c("border"))
                frame.grid(row=row_no, column=0, columnspan=4, sticky="ew", padx=6, pady=4)
                frame.grid_columnconfigure(1, weight=4)
                frame.grid_columnconfigure(2, weight=3)
                ctk.CTkLabel(frame, text=f"{int(entry.get('page', row_no)):03d}", width=55, text_color=self._c("accent"), font=self._font(size=13, weight="bold")).grid(row=0, column=0, sticky="nw", padx=8, pady=10)
                editor = ctk.CTkTextbox(frame, height=72, wrap="word", fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=12))
                editor.grid(row=0, column=1, sticky="ew", padx=6, pady=8)
                editor.insert("1.0", entry.get("text", ""))
                if is_line_review:
                    editor.bind("<FocusIn>", lambda _event, e=entry: follow(e))
                ctk.CTkLabel(frame, text=timeline_text(entry), justify="left", anchor="nw", wraplength=360, text_color=self._c("muted"), font=self._font(size=11)).grid(row=0, column=2, sticky="new", padx=8, pady=10)
                actions = ctk.CTkFrame(frame, fg_color="transparent"); actions.grid(row=0, column=3, sticky="nsew", padx=8, pady=8)
                duration = entry_duration(entry)
                timeline_bar = ctk.CTkFrame(actions, fg_color="transparent"); timeline_bar.pack(fill="x", pady=(0, 2)); timeline_bar.grid_columnconfigure(1, weight=1)
                elapsed = ctk.CTkLabel(timeline_bar, text=format_time(0), width=78, anchor="w", text_color=self._c("success"), font=self._font(size=10, weight="bold")); elapsed.grid(row=0, column=0, sticky="w")
                progress = ctk.CTkSlider(timeline_bar, from_=0, to=duration, number_of_steps=max(1, int(round(duration * 1000))), height=16, button_length=12, fg_color=self._c("field"), progress_color=self._c("success"), button_color=self._c("success"), button_hover_color=self._c("accent")); progress.grid(row=0, column=1, sticky="ew", padx=4); progress.set(0)
                total = ctk.CTkLabel(timeline_bar, text=format_time(duration), width=78, anchor="e", text_color=self._c("muted"), font=self._font(size=10)); total.grid(row=0, column=2, sticky="e")
                buttons = ctk.CTkFrame(actions, fg_color="transparent"); buttons.pack(fill="x")
                state = {"frame": frame, "editor": editor, "progress": progress, "elapsed": elapsed, "total": total, "duration": duration, "button": None}; row_state[entry.get("page")] = state
                progress.configure(command=lambda value, e=entry, s=state: seek_row(e, s, value))
                play_button = ctk.CTkButton(buttons, text=self._t("result_play"), width=72, height=28, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), text_color="#FFFFFF", command=lambda e=entry, s=state: play_row(e, s))
                play_button.pack(side="left", padx=(0, 5))
                state["button"] = play_button
                ctk.CTkButton(buttons, text=self._t("result_regenerate"), width=88, height=28, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("accent"), text_color=self._c("accent"), command=lambda e=entry, s=state: regenerate(e, s)).pack(side="left")
                for widget in (frame, editor):
                    widget.bind("<Enter>", lambda _e, f=frame: f.configure(fg_color=self._c("card_raised")))
                    widget.bind("<Leave>", lambda _e, f=frame: f.configure(fg_color=self._c("card")))
        self._result_preview_refresh = refresh
        switch.configure(command=lambda _value: refresh())

        def close_review():
            stop_playback()
            if self._result_preview_refresh is refresh:
                self._result_preview_refresh = None
                self._result_preview_close = None
            dialog.destroy()

        self._result_preview_close = close_review
        dialog.protocol("WM_DELETE_WINDOW", close_review)
        ctk.CTkButton(dialog, text=self._t("result_close"), width=100, height=34, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), border_width=1, border_color=self._c("accent"), text_color=self._c("accent"), command=close_review).grid(row=3, column=0, sticky="e", padx=20, pady=(0, 14))
        refresh()

    def _close_result_preview(self):
        if self._result_preview_close:
            self._result_preview_close()

    def _on_result_row_done(self, page, result):
        self._busy = False
        self._set_busy_ui(False)
        if self._file_batch_active and 0 < int(page) <= len(self._file_items):
            item = self._file_items[int(page) - 1]
            if result.get("status") == "done":
                item.status = "done"
                item.progress = 100.0
                item.output_path = result.get("path") or item.output_path
                item.timeline = classic_timeline(
                    result.get("timeline"), result.get("source_text") or parse_tts_header(item.raw_text).text
                )
                item.text = result.get("text") or item.text
                item.error = ""
                self._refresh_file_batch_tree()
                self.log(f"[结果] 第 {page} 个文件已重新生成。")
                if self._result_preview_refresh:
                    self._result_preview_refresh()
            else:
                item.status = "failed"
                item.error = result.get("error", "")
                self._refresh_file_batch_tree()
                self._show_generation_failure(result)
            return
        entry = self._generated_pages.get(page)
        if result.get("status") == "done" and entry:
            entry["audio"] = result.get("path") or entry.get("audio")
            entry["timeline"] = classic_timeline(
                result.get("timeline"), result.get("source_text") or result.get("text", "")
            )
            entry["text"] = result.get("text") or entry.get("text")
            if self._pages and 0 < page <= len(self._pages) and "source_text" in result:
                self._pages[page - 1].text = result["source_text"]
                if self._page_index == page - 1:
                    self._load_page_into_ui(page - 1)
            self._generated_path = entry.get("audio")
            self._generated_timeline = entry.get("timeline")
            self.log(f"[结果] 第 {page} 条已重新生成。")
            if self._result_preview_refresh:
                self._result_preview_refresh()
        elif result.get("status") != "done":
            self._show_generation_failure(result)

    def _on_save(self):
        if self._file_batch_active:
            self._save_file_batch_bundle()
            return
        if self._generated_pages:
            self._save_pages_bundle()
            return
        if not self._generated_path or not os.path.exists(self._generated_path):
            messagebox.showinfo(APP_NAME, self._t("no_audio"))
            return
        bundle = bool((self._timeline_enabled or self._srt_enabled) and self._generated_timeline)
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        if bundle:
            path = filedialog.asksaveasfilename(
                title=("Save ZIP (audio + metadata)" if self._language == "en" else "保存 ZIP 压缩包（音频 + 字幕/时间轴）"),
                defaultextension=".zip",
                filetypes=[("ZIP Archive (MP3 + timeline JSON)" if self._language == "en" else "ZIP 压缩包（MP3 + 时间轴 JSON）", "*.zip")],
                initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
                initialfile=default_filename().replace(".mp3", ".zip"),
            )
        else:
            path = filedialog.asksaveasfilename(
                title=("Save audio" if self._language == "en" else "保存音频"),
                defaultextension=".mp3",
                filetypes=[("MP3 audio" if self._language == "en" else "MP3 音频", "*.mp3")],
                initialdir=default_dir if os.path.isdir(default_dir) else os.path.expanduser("~"),
                initialfile=default_filename(),
            )
        if not path:
            return
        try:
            if bundle:
                if not path.lower().endswith(".zip"):
                    path += ".zip"
                base_name = os.path.basename(os.path.splitext(path)[0])
                with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.write(self._generated_path, arcname=base_name + ".mp3")
                    if self._timeline_enabled:
                        archive.writestr(
                            base_name + ".timeline.json",
                            json.dumps(self._generated_timeline, ensure_ascii=False, indent=2),
                        )
                    if self._srt_enabled:
                        archive.writestr(
                            base_name + ".srt",
                            timeline_to_srt(
                                self._generated_timeline,
                                fill_gaps=self._srt_fill_line_pause,
                            ),
                        )
                self.log(f"[保存] 音频与字幕/时间轴已打包：{path}")
            else:
                shutil.copy2(self._generated_path, path)
                self.log(f"[保存] 音频已保存：{path}")
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存失败：{exc}")
            return

        self._maybe_open_folder(path)

    def _on_stop(self):
        self.log("[任务] 正在停止…")
        self._cancel_event.set()
        self._pause_event.set()
        self._btn_pause.configure(state="disabled")
        self._stop_playback()
        self._status_label.configure(text=self._t("stopped"), text_color="#e0af68")

    def _on_task_pause_toggle(self):
        if not self._line_batch_running or self._cancel_event.is_set():
            return
        self._task_paused = not self._task_paused
        if self._task_paused:
            self._pause_event.clear()
            self._btn_pause.configure(text=self._t("resume_task"))
            self._status_label.configure(text=self._t("pause_pending"))
        else:
            self._pause_event.set()
            self._btn_pause.configure(text=self._t("pause_task"))
            self._status_label.configure(text=self._t("line_dub"))

    # ============================================================ 播放

    def _set_play_button_state(self, playing: bool):
        """把「试听」按钮切换成明显的播放中 / 停止状态。

        之前试听与停止共用同一个外观，播放时看不出任何变化；
        现在播放中按钮会变成红色「■ 停止播放」，播放结束自动还原。
        """
        self._play_button_active = bool(playing)
        button = getattr(self, "_btn_play", None)
        if button is None:
            return
        try:
            if playing:
                button.configure(
                    text=self._t("play_stop"),
                    fg_color=self._c("danger"),
                    hover_color=self._c("danger_hover"),
                    text_color="#FFFFFF",
                )
            else:
                button.configure(
                    text=self._t("play"),
                    fg_color=self._c("surface_alt"),
                    hover_color=self._c("border"),
                    text_color=self._c("text"),
                )
        except Exception:  # noqa: BLE001 - 控件销毁时忽略
            pass

    def _schedule_playback_poll(self):
        """播放开始后轮询播放器状态，播完自动恢复按钮外观。"""
        if self._play_poll_after is not None:
            return
        self._play_poll_after = self.after(250, self._poll_playback_state)

    def _poll_playback_state(self):
        self._play_poll_after = None
        if not self._play_button_active:
            return
        try:
            busy = bool(pygame.mixer.get_init() and pygame.mixer.music.get_busy())
        except Exception:  # noqa: BLE001
            busy = False
        if busy:
            self._play_poll_after = self.after(250, self._poll_playback_state)
        else:
            self._set_play_button_state(False)

    def _play_audio(self, path):
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.load(path)
            pygame.mixer.music.play()
        except Exception as exc:  # noqa: BLE001
            self.log(f"[试听] 播放失败：{exc}（可改用导出功能获取音频文件）")
            self._set_play_button_state(False)

    def _stop_playback(self):
        try:
            if pygame.mixer.get_init():
                if pygame.mixer.music.get_busy():
                    pygame.mixer.music.stop()
                pygame.mixer.music.unload()
        except Exception:  # noqa: BLE001
            pass
        self._clear_highlight()
        self._set_play_button_state(False)
        if self._play_poll_after is not None:
            try:
                self.after_cancel(self._play_poll_after)
            except Exception:  # noqa: BLE001
                pass
            self._play_poll_after = None

    def _toggle_timeline(self):
        self._timeline_enabled = bool(self._timeline_var.get())
        if not self._file_batch_active:
            self._settings["timeline_json"] = self._timeline_enabled
            self._save_settings()
        if not self._timeline_enabled:
            self._clear_highlight()
        self._on_file_item_control_changed()
        self.log(self._t("timeline_on") if self._timeline_enabled else self._t("timeline_off"))

    def _toggle_srt(self):
        self._srt_enabled = bool(self._srt_var.get())
        if not self._file_batch_active:
            self._settings["srt_subtitles"] = self._srt_enabled
            self._save_settings()
        self._update_srt_fill_visibility()
        self._on_file_item_control_changed()

    def _toggle_srt_fill(self):
        """Fill subtitle gaps on export without touching the generated audio."""
        self._srt_fill_line_pause = bool(self._srt_fill_var.get())
        if not self._file_batch_active:
            self._settings["srt_fill_line_pause"] = self._srt_fill_line_pause
            self._save_settings()
        self._on_file_item_control_changed()
        self.log(
            "[字幕] 已开启行末停顿填充，导出的 SRT 时间轴不再有空隙。"
            if self._srt_fill_line_pause
            else "[字幕] 已关闭行末停顿填充，SRT 保持音频的真实停顿。"
        )
        refresh = getattr(self, "_result_preview_refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001 - preview may already be gone
                pass

    def _update_srt_fill_visibility(self):
        """Only offer the gap filler when a line-end pause can create a gap."""
        visible = bool(self._line_pause_enabled) and self._workflow_mode == "line"
        for widget in (self._srt_fill_check, self._srt_fill_hint):
            if widget is None:
                continue
            if visible:
                widget.grid()
            else:
                widget.grid_remove()

    def _on_mode_settings_resize(self, event):
        """Reflow the subtitle hint so its text stays inside the panel."""
        target = max(160, int(event.width) - 46)
        for label in (
            getattr(self, "_mode_settings_hint", None),
            getattr(self, "_srt_fill_hint", None),
        ):
            if label is None:
                continue
            try:
                current = int(float(label.cget("wraplength")))
                if abs(current - target) > 4:
                    label.configure(wraplength=target)
            except Exception:  # noqa: BLE001 - the panel may already be torn down
                pass

    def _toggle_sentence_pause(self):
        self._sentence_pause_enabled = bool(self._sentence_pause_check.get())
        if not self._file_batch_active:
            self._settings["sentence_pause_enabled"] = self._sentence_pause_enabled
            self._save_settings()
        self._set_sentence_pause_controls_enabled(self._sentence_pause_enabled)
        self._on_file_item_control_changed()

    def _set_sentence_pause_controls_enabled(self, enabled: bool):
        """Keep dependent duration and punctuation controls in sync with the master switch."""
        state = "normal" if enabled else "disabled"
        active_text = self._c("text")
        muted_text = self._c("muted")
        disabled_text = self._c("disabled_text")
        active_bg = self._c("field")
        disabled_bg = self._c("surface_alt")
        if self._pause_entry is not None:
            self._pause_entry.configure(
                state=state,
                fg_color=active_bg if enabled else disabled_bg,
                border_color=self._c("border"),
                text_color=active_text if enabled else muted_text,
            )
        if self._pause_duration_row is not None:
            if enabled:
                self._pause_duration_row.grid()
            else:
                self._pause_duration_row.grid_remove()
        if self._pause_duration_label is not None:
            self._pause_duration_label.configure(text_color=muted_text if enabled else disabled_text)
        if self._pause_unit_label is not None:
            self._pause_unit_label.configure(text_color=muted_text if enabled else disabled_text)
        if self._sentence_pause_hint is not None:
            self._sentence_pause_hint.configure(text_color=muted_text if enabled else disabled_text)
            if enabled:
                self._sentence_pause_hint.grid()
            else:
                self._sentence_pause_hint.grid_remove()
        if self._punctuation_label is not None:
            self._punctuation_label.configure(text_color=muted_text if enabled else disabled_text)
            if enabled:
                self._punctuation_label.grid()
            else:
                self._punctuation_label.grid_remove()
        if self._punctuation_frame is not None:
            self._punctuation_frame.configure(
                fg_color=active_bg if enabled else disabled_bg,
                border_color=self._c("border"),
            )
            if enabled:
                self._punctuation_frame.grid()
            else:
                self._punctuation_frame.grid_remove()
        for item in self._punctuation_checks.values():
            check = item[2] if len(item) > 2 else item[0]
            check.configure(
                state=state,
                text_color=active_text if enabled else muted_text,
                fg_color=self._c("primary") if enabled else disabled_text,
                border_color=self._c("border"),
                hover_color=self._c("card_raised") if enabled else disabled_bg,
            )

    def _toggle_line_pause(self):
        self._line_pause_enabled = bool(self._line_pause_check.get())
        if not self._file_batch_active:
            self._settings["line_pause_enabled"] = self._line_pause_enabled
            self._save_settings()
        self._set_line_pause_controls_enabled(self._line_pause_enabled)
        self._update_srt_fill_visibility()
        self._on_file_item_control_changed()

    def _set_line_pause_controls_enabled(self, enabled: bool):
        """Keep the line-end duration field linked to its master switch."""
        state = "normal" if enabled else "disabled"
        if self._line_pause_entry is not None:
            self._line_pause_entry.configure(state=state)

    def _on_punctuation_changed(self):
        marks = set()
        for item in self._punctuation_checks.values():
            var, values = item[0], item[1]
            if var.get():
                marks.update(values)
        self._sentence_pause_marks = marks
        if not self._file_batch_active:
            self._settings["sentence_pause_marks"] = sorted(marks)
            self._save_settings()
        self._on_file_item_control_changed()

    def _on_pause_changed(self, _event=None):
        try:
            value = validate_pause_ms(self._pause_var.get().strip() or "0")
        except ValueError:
            messagebox.showwarning(APP_NAME, self._t("pause_invalid"))
            value = self._sentence_pause_ms
        self._sentence_pause_ms = value
        self._pause_var.set(str(value))
        if not self._file_batch_active:
            self._settings["sentence_pause_ms"] = value
            self._save_settings()
        self._on_file_item_control_changed()

    def _on_line_pause_changed(self, _event=None):
        try:
            value = validate_pause_ms(self._line_pause_var.get().strip() or "0")
        except ValueError:
            messagebox.showwarning(APP_NAME, self._t("pause_invalid"))
            value = self._line_pause_ms
        self._line_pause_ms = value
        self._line_pause_var.set(str(value))
        if not self._file_batch_active:
            self._settings["line_pause_ms"] = value
            self._save_settings()
        self._on_file_item_control_changed()

    def _on_sentence_pause(self):
        """Open the batch action that adds inline pause markers to the editor."""
        if self._busy:
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("pause_dialog_title"))
        dialog.geometry("520x300")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.after(100, dialog.lift)

        ctk.CTkLabel(
            dialog,
            text=self._t("pause_dialog_title"),
            font=self._font(size=18, weight="bold"),
            text_color=self._c("text"),
        ).pack(anchor="w", padx=24, pady=(22, 6))
        ctk.CTkLabel(
            dialog,
            text=self._t("pause_dialog_hint"),
            wraplength=460,
            justify="left",
            text_color=self._c("muted"),
        ).pack(anchor="w", padx=24, pady=(0, 16))

        presets = ctk.CTkFrame(dialog, fg_color="transparent")
        presets.pack(fill="x", padx=20)

        def apply_value(raw_value):
            try:
                value = validate_pause_ms(str(raw_value).strip())
            except (TypeError, ValueError):
                messagebox.showwarning(APP_NAME, self._t("pause_invalid"), parent=dialog)
                return
            if self._pages:
                self._sync_page_from_ui()
            current = self._textbox.get("1.0", "end-1c")
            updated = insert_sentence_pause_directives(current, value)
            if updated == current:
                dialog.destroy()
                return
            count = len(re.findall(r"\[\s*pause\s*:", updated, re.IGNORECASE)) - len(
                re.findall(r"\[\s*pause\s*:", current, re.IGNORECASE)
            )
            self._replace_textbox(updated)
            if self._pages:
                self._sync_page_from_ui()
            self._invalidate_generated()
            self.log(self._t("pause_inserted", count=max(0, count)))
            dialog.destroy()

        preset_values = (100, 150, 200, 300, 400, 600)
        for column, value in enumerate(preset_values):
            ctk.CTkButton(
                presets,
                text=f"{value} ms",
                width=72,
                height=32,
                fg_color=self._c("surface_alt"),
                hover_color=self._c("card_raised"),
                border_width=1,
                border_color=self._c("border"),
                text_color=self._c("text"),
                command=lambda value=value: apply_value(value),
            ).grid(row=0, column=column, padx=3, pady=3)

        custom = ctk.CTkFrame(dialog, fg_color="transparent")
        custom.pack(fill="x", padx=24, pady=(16, 0))
        ctk.CTkLabel(
            custom,
            text=self._t("pause_custom"),
            text_color=self._c("muted"),
            font=self._font(size=12, weight="bold"),
        ).pack(side="left")
        custom_var = tk.StringVar(value=str(self._sentence_insert_pause_ms))
        entry = ctk.CTkEntry(
            custom,
            textvariable=custom_var,
            width=100,
            height=32,
            justify="right",
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        entry.pack(side="left", padx=(10, 6))
        ctk.CTkButton(
            custom,
            text=self._t("pause_apply"),
            width=76,
            height=32,
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            command=lambda: apply_value(custom_var.get()),
        ).pack(side="left")
        entry.bind("<Return>", lambda _event: apply_value(custom_var.get()))
        entry.focus_set()

    def _configure_highlight_tag(self):
        try:
            self._textbox.tag_config(
                "highlight_sentence",
                background="#2A4A7F" if self._theme == "dark" else "#CFE0FF",
                foreground="#F2F6FF" if self._theme == "dark" else "#17233A",
            )
        except Exception:  # noqa: BLE001
            pass

    def _build_highlight_ranges(self):
        """按每日灵粮的规范化顺序匹配，将时间轴句子映射回原文位置。"""
        source = self._textbox.get("1.0", "end-1c")
        sentences = (self._generated_timeline or {}).get("sentences", [])
        return [
            (index, f"1.0+{start}c", f"1.0+{end}c")
            for index, (start, end) in enumerate(timeline_text_ranges(source, sentences))
        ]

    def _tick_highlight(self):
        self._highlight_after = None
        if not self._highlight_running:
            return
        try:
            if not (pygame.mixer.get_init() and pygame.mixer.music.get_busy()):
                self._clear_highlight()
                return
            pos_ms = pygame.mixer.music.get_pos()
            if pos_ms < 0:
                self._clear_highlight()
                return
            seconds = pos_ms / 1000.0
            idx = -1
            for entry in self._generated_timeline.get("sentences", []):
                if entry.get("start", 0) <= seconds < entry.get("end", 0):
                    idx = entry.get("index", -1)
                    break
            self._textbox.tag_remove("highlight_sentence", "1.0", "end")
            if idx >= 0:
                for index, start, end in self._highlight_ranges:
                    if index == idx:
                        self._textbox.tag_add("highlight_sentence", start, end)
                        self._textbox.see(start)
                        break
        except Exception:  # noqa: BLE001
            pass
        if self._highlight_running and self._highlight_after is None:
            self._highlight_after = self.after(150, self._tick_highlight)

    def _schedule_highlight_tick(self):
        if self._highlight_after is not None:
            try:
                self.after_cancel(self._highlight_after)
            except tk.TclError:
                pass
        self._highlight_after = self.after(150, self._tick_highlight)

    def _clear_highlight(self):
        self._highlight_running = False
        if self._highlight_after is not None:
            try:
                self.after_cancel(self._highlight_after)
            except tk.TclError:
                pass
            self._highlight_after = None
        try:
            self._textbox.tag_remove("highlight_sentence", "1.0", "end")
        except Exception:  # noqa: BLE001
            pass

    def _show_batch_rule_help(self):
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("batch_rule_title"))
        dialog.geometry("1040x760")
        dialog.minsize(860, 620)
        dialog.grid_columnconfigure(0, weight=1)
        dialog.grid_rowconfigure(0, weight=1)
        content = ctk.CTkScrollableFrame(dialog, fg_color=self._c("surface"))
        content.grid(row=0, column=0, sticky="nsew", padx=14, pady=(14, 8))
        content.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            content,
            text=self._t("batch_rule_title"),
            text_color=self._c("text"),
            font=self._font(size=21, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            content,
            text=self._t("batch_rule_desc"),
            text_color=self._c("muted"),
            justify="left",
            wraplength=930,
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))

        ctk.CTkLabel(
            content,
            text=self._t("batch_rule_syntax_title"),
            text_color=self._c("accent"),
            font=self._font(size=14, weight="bold"),
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(4, 4))
        syntax = ctk.CTkTextbox(
            content,
            height=86,
            wrap="word",
            fg_color=self._c("field"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            font=self._font(size=12),
        )
        syntax.grid(row=3, column=0, sticky="ew", padx=12)
        if self._sentence_pause_enabled:
            syntax_content = (
                f"{self._t('batch_rule_full_example')}\n"
                f"{self._t('batch_rule_compact_example')}\n"
                f"{self._t('batch_rule_fields')}"
            )
        else:
            syntax_content = (
                f"{self._t('batch_rule_no_pause_example')}\n"
                f"{self._t('batch_rule_fields_no_pause')}"
            )
        syntax.insert("1.0", syntax_content)
        syntax.configure(state="disabled")

        def bind_trimmed_select_all(widget):
            def select_all(_event=None):
                try:
                    content = widget.get("1.0", "end-1c")
                    start = len(content) - len(content.lstrip())
                    end = len(content.rstrip())
                    widget.tag_remove("sel", "1.0", "end")
                    widget.tag_add("sel", f"1.0+{start}c", f"1.0+{end}c")
                    widget.mark_set("insert", f"1.0+{end}c")
                    widget.see("insert")
                except Exception:  # noqa: BLE001 - the dialog may already be closed
                    pass
                return "break"

            widget.bind("<Control-a>", select_all)
            widget.bind("<Control-A>", select_all)

        bind_trimmed_select_all(syntax)

        simulate = ctk.CTkFrame(
            content,
            fg_color=self._c("surface_alt"),
            corner_radius=10,
            border_width=1,
            border_color=self._c("border"),
        )
        simulate.grid(row=4, column=0, sticky="ew", padx=12, pady=(14, 12))
        simulate.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            simulate,
            text=f"{self._t('batch_rule_sim_title')} · {self._t('batch_rule_voice_pick')}",
            text_color=self._c("text"),
            font=self._font(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))
        sim_grid = ctk.CTkFrame(simulate, fg_color="transparent")
        sim_grid.grid(row=1, column=0, sticky="ew", padx=12)
        for column in range(3):
            sim_grid.grid_columnconfigure(column, weight=1, uniform="rule_sim")

        fallback_voices = [
            {
                "ShortName": DEFAULT_VOICE,
                "Locale": "en-US",
                "Gender": GENDER_MALE,
                "FriendlyName": "Microsoft Andrew Multilingual Online (Natural) - English (United States)",
            },
            {
                "ShortName": "en-US-AnaNeural",
                "Locale": "en-US",
                "Gender": GENDER_FEMALE,
                "FriendlyName": "Microsoft Ana Online (Natural) - English (United States)",
            },
            {
                "ShortName": "da-DK-JeppeNeural",
                "Locale": "da-DK",
                "Gender": GENDER_MALE,
                "FriendlyName": "Microsoft Jeppe Online (Natural) - Danish (Denmark)",
            },
            {
                "ShortName": "en-NG-AbeoNeural",
                "Locale": "en-NG",
                "Gender": GENDER_MALE,
                "FriendlyName": "Microsoft Abeo Online (Natural) - English (Nigeria)",
            },
        ]
        rule_voice_map = self._voice_map or {
            voice["ShortName"]: voice for voice in fallback_voices
        }
        rule_engine = VoiceGroupingEngine(list(rule_voice_map.values()))
        if not rule_engine.languages():
            rule_engine = VoiceGroupingEngine(fallback_voices)
            rule_voice_map = {voice["ShortName"]: voice for voice in fallback_voices}
        rule_langs = rule_engine.languages()

        def rule_display_name(code):
            if code in self._voice_map:
                return self._display_name(code)
            info = rule_voice_map.get(code) or {}
            stem = code.rsplit("-", 1)[-1].removesuffix("Neural")
            locale = str(info.get("Locale") or "")
            gender = self._localized_gender(info.get("Gender") or "")
            if locale:
                return f"{stem} · {self._localized_locale(locale)} · {gender}（{code}）"
            return code

        preferred_code = self._selected_voice_code or DEFAULT_VOICE
        preferred_info = rule_voice_map.get(preferred_code) or {}
        preferred_lang = str(preferred_info.get("Locale") or self._selected_lang or "en").split("-", 1)[0].lower()
        if preferred_lang not in rule_langs:
            preferred_lang = "en" if "en" in rule_langs else rule_langs[0]
        preferred_gender = str(preferred_info.get("Gender") or self._selected_gender or GENDER_ALL)
        if preferred_gender not in (GENDER_FEMALE, GENDER_MALE, GENDER_OTHER):
            preferred_gender = GENDER_ALL

        sim_lang_map = {self._localized_lang_name(code): code for code in rule_langs}
        sim_lang_var = tk.StringVar(
            value=next(label for label, code in sim_lang_map.items() if code == preferred_lang)
        )
        sim_gender_map = {}
        sim_gender_var = tk.StringVar()
        sim_voice_var = tk.StringVar()
        sim_code_by_label = {}
        picker_state = {"lang": preferred_lang, "gender": preferred_gender, "code": preferred_code}
        pause_var = tk.StringVar(value=str(self._sentence_pause_ms if self._sentence_pause_enabled else 0))
        marks_var = tk.StringVar(value="".join(sorted(self._sentence_pause_marks)))
        rate_var = tk.StringVar(value=f"{self._rate_var.get():+d}%")
        volume_var = tk.StringVar(value=f"{self._volume_var.get():+d}%")
        pitch_var = tk.StringVar(value=f"{self._pitch_var.get():+d}Hz")
        srt_var = tk.BooleanVar(value=self._srt_enabled)
        json_var = tk.BooleanVar(value=self._timeline_enabled)

        ctk.CTkLabel(sim_grid, text=self._t("lang"), text_color=self._c("muted")).grid(row=0, column=0, sticky="w", pady=(0, 3))
        sim_lang_combo = ctk.CTkComboBox(
            sim_grid,
            values=list(sim_lang_map),
            variable=sim_lang_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        sim_lang_combo.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sim_grid, text=self._t("gender"), text_color=self._c("muted")).grid(row=0, column=1, sticky="w", pady=(0, 3))
        sim_gender_combo = ctk.CTkComboBox(
            sim_grid,
            values=[],
            variable=sim_gender_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        sim_gender_combo.grid(row=1, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sim_grid, text=self._t("voice"), text_color=self._c("muted")).grid(row=0, column=2, sticky="w", pady=(0, 3))
        voice_combo = ctk.CTkComboBox(
            sim_grid,
            values=[],
            variable=sim_voice_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        voice_combo.grid(row=1, column=2, sticky="ew")
        ctk.CTkLabel(sim_grid, text=self._t("pause_label_normal"), text_color=self._c("muted")).grid(row=2, column=0, sticky="w", pady=(8, 3))
        pause_entry = ctk.CTkEntry(
            sim_grid,
            textvariable=pause_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        pause_entry.grid(row=3, column=0, sticky="ew", padx=(0, 8))
        marks_label = ctk.CTkLabel(sim_grid, text=self._t("pause_punctuation"), text_color=self._c("muted"))
        marks_label.grid(row=2, column=1, sticky="w", pady=(8, 3))
        marks_entry = ctk.CTkEntry(
            sim_grid,
            textvariable=marks_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        marks_entry.grid(row=3, column=1, sticky="ew", padx=(0, 8))

        ctk.CTkLabel(sim_grid, text=self._t("rate"), text_color=self._c("muted")).grid(row=4, column=0, sticky="w", pady=(8, 3))
        ctk.CTkEntry(sim_grid, textvariable=rate_var, height=30, fg_color=self._c("field"), border_color=self._c("border"), text_color=self._c("text")).grid(row=5, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sim_grid, text=self._t("volume"), text_color=self._c("muted")).grid(row=4, column=1, sticky="w", pady=(8, 3))
        ctk.CTkEntry(sim_grid, textvariable=volume_var, height=30, fg_color=self._c("field"), border_color=self._c("border"), text_color=self._c("text")).grid(row=5, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sim_grid, text=self._t("pitch"), text_color=self._c("muted")).grid(row=4, column=2, sticky="w", pady=(8, 3))
        ctk.CTkEntry(sim_grid, textvariable=pitch_var, height=30, fg_color=self._c("field"), border_color=self._c("border"), text_color=self._c("text")).grid(row=5, column=2, sticky="ew")
        ctk.CTkCheckBox(sim_grid, text=self._t("srt_subtitles"), variable=srt_var, text_color=self._c("text"), fg_color=self._c("primary"), border_color=self._c("border")).grid(row=6, column=0, sticky="w", pady=(10, 0))
        ctk.CTkCheckBox(sim_grid, text=self._t("timeline"), variable=json_var, text_color=self._c("text"), fg_color=self._c("primary"), border_color=self._c("border")).grid(row=6, column=1, sticky="w", pady=(10, 0))

        ctk.CTkLabel(
            simulate,
            text=self._t("batch_rule_preview"),
            text_color=self._c("muted"),
            font=self._font(size=12, weight="bold"),
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(12, 3))
        rule_box = ctk.CTkTextbox(
            simulate,
            height=70,
            wrap="word",
            fg_color=self._c("field"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("accent"),
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        rule_box.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))
        bind_trimmed_select_all(rule_box)
        copy_row = ctk.CTkFrame(simulate, fg_color="transparent")
        copy_row.grid(row=4, column=0, sticky="e", padx=12, pady=(0, 10))

        def selected_code():
            return sim_code_by_label.get(sim_voice_var.get()) or picker_state["code"] or DEFAULT_VOICE

        def preferred_alias(code):
            for alias, target in self._voice_alias_index.items():
                if target == code and alias and "-" not in alias and len(alias) >= 3:
                    return alias[:1].upper() + alias[1:]
            return code

        def refresh_rule():
            try:
                pause_ms = validate_pause_ms(pause_var.get().strip() or "0")
                header = build_tts_header(
                    preferred_alias(selected_code()),
                    sentence_pause_ms=pause_ms,
                    sentence_pause_marks=marks_var.get() if pause_ms > 0 else "",
                    srt_enabled=srt_var.get(),
                    timeline_enabled=json_var.get(),
                    rate=rate_var.get(),
                    volume=volume_var.get(),
                    pitch=pitch_var.get(),
                )
            except ValueError as exc:
                header = self._t("batch_rule_invalid", error=str(exc))
                pause_ms = 0
            if pause_ms > 0:
                marks_label.grid()
                marks_entry.grid()
                marks_entry.configure(state="normal")
            else:
                marks_label.grid_remove()
                marks_entry.grid_remove()
                marks_entry.configure(state="disabled")
            rule_box.configure(state="normal")
            rule_box.delete("1.0", "end")
            rule_box.insert("1.0", header)
            rule_box.configure(state="disabled")

        def refresh_rule_voice_options(preferred=None, sync_dictionary=True):
            lang = sim_lang_map.get(sim_lang_var.get(), picker_state["lang"])
            picker_state["lang"] = lang
            genders = rule_engine.genders(lang)
            gender_opts = [GENDER_ALL] + genders
            sim_gender_map.clear()
            sim_gender_map.update({self._gender_label(gender): gender for gender in gender_opts})
            current_gender = sim_gender_map.get(sim_gender_var.get(), picker_state["gender"])
            if current_gender not in gender_opts:
                current_gender = GENDER_ALL
            picker_state["gender"] = current_gender
            sim_gender_combo.configure(values=list(sim_gender_map))
            sim_gender_var.set(next(label for label, gender in sim_gender_map.items() if gender == current_gender))

            voices = rule_engine.voices(
                lang,
                None if current_gender == GENDER_ALL else current_gender,
            )
            codes = [voice.get("ShortName") for voice in voices if voice.get("ShortName")]
            target = preferred or picker_state["code"]
            if target not in codes:
                target = DEFAULT_VOICE if lang == "en" and DEFAULT_VOICE in codes else (codes[0] if codes else "")
            picker_state["code"] = target
            sim_code_by_label.clear()
            sim_code_by_label.update({rule_display_name(code): code for code in codes})
            voice_combo.configure(values=list(sim_code_by_label))
            sim_voice_var.set(rule_display_name(target) if target else "")
            if sync_dictionary:
                sync_dict_filters(lang, current_gender)

        def on_sim_lang_changed(_value=None):
            picker_state["code"] = ""
            refresh_rule_voice_options(sync_dictionary=True)
            refresh_rule()

        def on_sim_gender_changed(_value=None):
            picker_state["code"] = ""
            refresh_rule_voice_options(sync_dictionary=True)
            refresh_rule()

        def on_sim_voice_changed(_value=None):
            code = sim_code_by_label.get(sim_voice_var.get())
            if not code:
                return
            picker_state["code"] = code
            info = rule_voice_map.get(code) or {}
            actual_gender = info.get("Gender") or GENDER_ALL
            if actual_gender in rule_engine.genders(picker_state["lang"]):
                picker_state["gender"] = actual_gender
                label = next((key for key, value in sim_gender_map.items() if value == actual_gender), "")
                if label:
                    sim_gender_var.set(label)
            sync_dict_filters(picker_state["lang"], picker_state["gender"])
            refresh_rule()

        def copy_rule():
            self.clipboard_clear()
            self.clipboard_append(rule_box.get("1.0", "end-1c"))
            self.log(self._t("batch_rule_copied"))

        for widget in (pause_entry, marks_entry):
            widget.bind("<KeyRelease>", lambda _event: refresh_rule())
        for variable in (rate_var, volume_var, pitch_var):
            variable.trace_add("write", lambda *_args: refresh_rule())
        sim_lang_combo.configure(command=on_sim_lang_changed)
        sim_gender_combo.configure(command=on_sim_gender_changed)
        voice_combo.configure(command=on_sim_voice_changed)
        for check in (srt_var, json_var):
            check.trace_add("write", lambda *_args: refresh_rule())
        ctk.CTkButton(
            copy_row,
            text=self._t("batch_rule_copy"),
            width=100,
            height=30,
            fg_color=self._c("primary"),
            hover_color=self._c("primary_hover"),
            text_color="#FFFFFF",
            command=copy_rule,
        ).pack()

        ctk.CTkLabel(
            content,
            text=self._t("batch_rule_voice_title"),
            text_color=self._c("accent"),
            font=self._font(size=14, weight="bold"),
        ).grid(row=5, column=0, sticky="w", padx=12, pady=(2, 5))
        dict_filters = ctk.CTkFrame(content, fg_color="transparent")
        dict_filters.grid(row=6, column=0, sticky="ew", padx=12, pady=(0, 6))
        dict_filters.grid_columnconfigure(2, weight=1)
        dict_lang_map = {
            self._t("batch_rule_all_languages"): "__all_languages__",
            **{self._localized_lang_name(code): code for code in rule_langs},
        }
        dict_gender_map = {
            self._t("gender_all"): GENDER_ALL,
            self._t("gender_female"): GENDER_FEMALE,
            self._t("gender_male"): GENDER_MALE,
            self._t("gender_other"): GENDER_OTHER,
        }
        dict_lang_var = tk.StringVar(
            value=next(label for label, code in dict_lang_map.items() if code == preferred_lang)
        )
        dict_gender_var = tk.StringVar(
            value=next(label for label, gender in dict_gender_map.items() if gender == preferred_gender)
        )
        ctk.CTkLabel(dict_filters, text=self._t("lang"), text_color=self._c("muted")).grid(row=0, column=0, sticky="w", pady=(0, 3))
        dict_lang_combo = ctk.CTkComboBox(
            dict_filters,
            values=list(dict_lang_map),
            variable=dict_lang_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        dict_lang_combo.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(dict_filters, text=self._t("gender"), text_color=self._c("muted")).grid(row=0, column=1, sticky="w", pady=(0, 3))
        dict_gender_combo = ctk.CTkComboBox(
            dict_filters,
            values=list(dict_gender_map),
            variable=dict_gender_var,
            height=30,
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        dict_gender_combo.grid(row=1, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(dict_filters, text=self._t("batch_rule_search"), text_color=self._c("muted")).grid(row=0, column=2, sticky="w", pady=(0, 3))
        search_var = tk.StringVar(value="")
        search_entry = ctk.CTkEntry(
            dict_filters,
            textvariable=search_var,
            height=32,
            placeholder_text=self._t("batch_rule_search"),
            fg_color=self._c("field"),
            border_color=self._c("border"),
            text_color=self._c("text"),
        )
        search_entry.grid(row=1, column=2, sticky="ew")
        dict_count_label = ctk.CTkLabel(
            dict_filters,
            text="",
            text_color=self._c("muted"),
            anchor="w",
            font=self._font(size=11),
        )
        dict_count_label.grid(row=2, column=0, columnspan=3, sticky="w", pady=(5, 0))
        voice_box = ctk.CTkTextbox(
            content,
            height=240,
            wrap="none",
            fg_color=self._c("field"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            font=ctk.CTkFont(family="Consolas", size=11),
        )
        voice_box.grid(row=7, column=0, sticky="ew", padx=12, pady=(0, 10))

        def sync_dict_filters(lang, gender):
            lang_label = next((key for key, value in dict_lang_map.items() if value == lang), "")
            if lang_label:
                dict_lang_var.set(lang_label)
            gender_label = next((key for key, value in dict_gender_map.items() if value == gender), "")
            if gender_label:
                dict_gender_var.set(gender_label)
            refresh_voice_box()

        def refresh_voice_box(_event=None):
            query = search_var.get().strip().lower()
            selected_lang = dict_lang_map.get(dict_lang_var.get(), "__all_languages__")
            selected_gender = dict_gender_map.get(dict_gender_var.get(), GENDER_ALL)
            alias_index = self._voice_alias_index
            if not alias_index:
                alias_index = build_voice_alias_index(
                    rule_voice_map.values(),
                    preferred_codes=(
                        DEFAULT_VOICE,
                        "en-US-AnaNeural",
                        "da-DK-JeppeNeural",
                        "en-NG-AbeoNeural",
                    ),
                )
            rows = []
            for alias, code in alias_index.items():
                if "-" in alias and alias == code.lower():
                    continue
                info = rule_voice_map.get(code) or self._voice_map.get(code) or {}
                locale = str(info.get("Locale") or "")
                lang = locale.split("-", 1)[0].lower()
                gender = info.get("Gender") or GENDER_OTHER
                if selected_lang != "__all_languages__" and lang != selected_lang:
                    continue
                if selected_gender != GENDER_ALL and gender != selected_gender:
                    continue
                name = self._voice_dictionary_name(code)
                localized_locale = self._localized_locale(locale) if locale else ""
                localized_gender = self._localized_gender(gender)
                haystack = " ".join(
                    (alias, name, code, localized_locale, localized_gender, gender, lang)
                ).lower()
                if query and query not in haystack:
                    continue
                rows.append((lang, gender, alias, name, code, localized_locale, localized_gender))
            rows.sort(key=lambda row: (row[0], row[1], row[2].lower()))
            headers = (
                self._t("batch_rule_dict_alias"),
                self._t("batch_rule_dict_name"),
                self._t("batch_rule_dict_code"),
                self._t("batch_rule_dict_locale"),
                self._t("batch_rule_dict_gender"),
            )
            lines = [" | ".join(headers), "-" * 96]
            lines.extend(" | ".join(row[2:]) for row in rows)
            if not rows:
                lines.append(self._t("batch_rule_no_match"))
            dict_count_label.configure(text=self._t("batch_rule_dict_count", count=len(rows)))
            voice_box.configure(state="normal")
            voice_box.delete("1.0", "end")
            voice_box.insert("1.0", "\n".join(lines))
            voice_box.configure(state="disabled")

        search_var.trace_add("write", refresh_voice_box)
        dict_lang_combo.configure(command=lambda _value: refresh_voice_box())
        dict_gender_combo.configure(command=lambda _value: refresh_voice_box())
        refresh_rule_voice_options(preferred=preferred_code, sync_dictionary=True)
        refresh_rule()

        ctk.CTkButton(
            dialog,
            text=self._t("batch_rule_close"),
            width=100,
            height=34,
            fg_color=self._c("surface_alt"),
            hover_color=self._c("card_raised"),
            border_width=1,
            border_color=self._c("border"),
            text_color=self._c("text"),
            command=dialog.destroy,
        ).grid(row=1, column=0, sticky="e", padx=18, pady=(0, 14))

    def _show_timeline_help(self):
        is_english = self._language == "en"
        dialog = ctk.CTkToplevel(self)
        dialog.title(self._t("timeline_help_title"))
        dialog.geometry("680x560")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.grid_columnconfigure(0, weight=1)
        dialog.grid_rowconfigure(3, weight=1)

        ctk.CTkLabel(
            dialog, text=self._t("timeline_help_title"),
            font=self._font(size=18, weight="bold"), text_color=self._c("text"),
        ).grid(row=0, column=0, sticky="w", padx=24, pady=(20, 8))
        ctk.CTkLabel(
            dialog, text=self._t("timeline_help_desc"), wraplength=630, justify="left",
            text_color=self._c("muted"),
        ).grid(row=1, column=0, sticky="w", padx=24, pady=(0, 12))

        # JSON 示例
        ctk.CTkLabel(
            dialog, text=self._t("timeline_help_json_title"),
            font=self._font(size=13, weight="bold"), text_color=self._c("accent"),
        ).grid(row=2, column=0, sticky="w", padx=24)
        example_json = (
            "{\n"
            '  "version": 1,\n'
            '  "kind": "sentence",\n'
            '  "engine": "edge-tts",\n'
            '  "boundary": "SentenceBoundary",\n'
            '  "voice": "en-US-AndrewMultilingualNeural",\n'
            '  "rate": "+0%",\n'
            '  "sentences": [\n'
            '    { "index": 0, "start": 0.000, "end": 2.540, "word_count": 6, "text": "Hello world." },\n'
            '    { "index": 1, "start": 2.540, "end": 5.120, "word_count": 5, "text": "This is a great tool." },\n'
            '    { "index": 2, "start": 5.120, "end": 8.000, "word_count": 6, "text": "Hope you enjoy it." }\n'
            "  ]\n"
            "}"
        )
        json_box = ctk.CTkTextbox(dialog, height=190, corner_radius=12, fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=ctk.CTkFont(family="Consolas", size=13), wrap="none")
        json_box.grid(row=3, column=0, sticky="nsew", padx=24, pady=(6, 12))
        json_box.insert("1.0", example_json)
        json_box.configure(state="disabled")

        # 高亮演示
        ctk.CTkLabel(
            dialog, text=self._t("timeline_help_highlight_title"),
            font=self._font(size=13, weight="bold"), text_color=self._c("accent"),
        ).grid(row=4, column=0, sticky="w", padx=24)
        demo_text = self._t("timeline_help_demo_text")
        demo_box = ctk.CTkTextbox(dialog, height=96, corner_radius=12, fg_color=self._c("field"), border_width=1, border_color=self._c("border"), text_color=self._c("text"), font=self._font(size=13), wrap="word")
        demo_box.grid(row=5, column=0, sticky="ew", padx=24, pady=(6, 4))
        demo_box.insert("1.0", demo_text)
        demo_box.configure(state="disabled")
        demo_bg = "#2A4A7F" if self._theme == "dark" else "#CFE0FF"
        demo_fg = "#F2F6FF" if self._theme == "dark" else "#17233A"
        demo_box.tag_config("demo_hl", background=demo_bg, foreground=demo_fg)

        state = {"idx": -1}

        def step_demo():
            sentences = [s for s in demo_text.replace("\n", " ").split("。") if s.strip()]
            if not sentences:
                return
            state["idx"] = (state["idx"] + 1) % len(sentences)
            demo_box.tag_remove("demo_hl", "1.0", "end")
            cursor = "1.0"
            count = 0
            for sent in sentences:
                found = demo_box.search(sent, cursor, stopindex="end")
                if not found:
                    break
                if count == state["idx"]:
                    demo_box.tag_add("demo_hl", found, f"{found}+{len(sent)}c")
                    break
                cursor = f"{found}+{len(sent)}c"
                count += 1
            dialog.after(900, step_demo)

        def stop_demo():
            demo_box.tag_remove("demo_hl", "1.0", "end")

        row = ctk.CTkFrame(dialog, fg_color="transparent")
        row.grid(row=6, column=0, sticky="w", padx=24, pady=(2, 4))
        ctk.CTkButton(row, text=self._t("timeline_help_demo_btn"), width=130, height=30, fg_color=self._c("primary"), hover_color=self._c("primary_hover"), text_color="#FFFFFF", command=step_demo).pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="Stop" if is_english else "停止", width=80, height=30, fg_color=self._c("surface_alt"), hover_color=self._c("card_raised"), text_color=self._c("text"), command=stop_demo).pack(side="left")
        ctk.CTkLabel(
            dialog, text=self._t("timeline_help_note"), wraplength=630, justify="left",
            text_color=self._c("muted"),
        ).grid(row=7, column=0, sticky="w", padx=24, pady=(8, 18))

    # ============================================================ 对话框

    def _localized_log_message(self, message: str) -> str:
        if self._language != "en":
            return message
        match = re.fullmatch(r"开始第 (\d+) 次生成（语音：(.*)）", message)
        if match:
            return f"Starting synthesis attempt {match.group(1)} (voice: {match.group(2)})"
        exact = {
            "音频数据接收完成。": "Audio data received.",
            "任务已取消。": "Task canceled.",
            "准备重试…": "Preparing retry…",
            "开始检测网络…": "Checking network…",
            "网络检测通过": "Network check passed.",
            "生成音频缓存已清理。": "Generated audio cache cleared.",
            "[任务] 正在停止…": "[Task] Stopping…",
            "[任务] 已取消。": "[Task] Canceled.",
        }
        if message in exact:
            return exact[message]
        proxy_match = re.fullmatch(r"\u7f51\u7edc\u68c0\u6d4b\u901a\u8fc7\uff08\u4ee3\u7406\uff1a(.*)\uff09", message)
        if proxy_match:
            return f"Network check passed (proxy: {proxy_match.group(1)})."

        substitutions = [
            (r"^\[语音\] 已加载 (\d+) 个可用语音$", r"[Voice] Loaded \1 available voices"),
            (r"^\[语音\] 加载语音列表失败：(.*)$", r"[Voice] Could not load voice list: \1"),
            (r"^\[生成\] 开始合成全文音频（(\d+) 字）$", r"[Generate] Synthesizing full audio (\1 characters)"),
            (r"^\[生成\] 开始合成第 (\d+) 页音频（(\d+) 字）$", r"[Generate] Synthesizing page \1 audio (\2 characters)"),
            (r"^\[导入\] 已导入 (\d+) 页：(.+)$", r"[Import] Imported \1 page(s): \2"),
            (r"^\[导入\] 导入失败：(.*)$", r"[Import] Import failed: \1"),
            (r"^\[分页\] 开始逐页配音（共 (\d+) 页）$", r"[Pages] Starting page-by-page dubbing (\1 pages)"),
            (r"^\[分页\] 第 (\d+)/(\d+) 页完成（(.+) KB）。$", r"[Pages] Page \1/\2 done (\3 KB)."),
            (r"^\[分页\] 第 (\d+)/(\d+) 页无可用文字，已跳过。$", r"[Pages] Page \1/\2 has no readable text; skipped."),
            (r"^\[分页\] 第 (\d+)/(\d+) 页生成失败：(.*)$", r"[Pages] Page \1/\2 failed: \3"),
            (r"^\[分页\] 逐页配音完成：(\d+) 页，可试听或保存下载。$", r"[Pages] Dubbing complete: \1 pages. Play or save anytime."),
            (r"^\[分页\] 已停止（完成 (\d+) 页）。$", r"[Pages] Stopped (\1 page(s) done)."),
            (r"^\[分页\] 未生成任何页面音频。$", r"[Pages] No page audio was generated."),
            (r"^\[保存\] 分页配音压缩包已保存：(.*)$", r"[Save] Page bundle saved: \1"),
            (r"^\[生成\] 音频已生成：(.*)$", r"[Generate] Audio ready: \1"),
            (r"^\[生成\] 生成期间文本已修改，请重新生成。$", r"[Generate] Text changed during generation. Please generate again."),
            (r"^\[试听\] 开始播放已生成的音频…$", r"[Play] Playing generated audio…"),
            (r"^\[试听\] 已停止播放。$", r"[Play] Playback stopped."),
            (r"^\[保存\] 音频已保存：(.*)$", r"[Save] Audio saved: \1"),
            (r"^\[保存\] 时间轴 JSON 已保存：(.*)$", r"[Save] Timeline JSON saved: \1"),
            (r"^\[警告\] 时间轴 JSON 保存失败：(.*)$", r"[Warning] Could not save timeline JSON: \1"),
            (r"^\[任务\] 失败：(.*)$", r"[Task] Failed: \1"),
            (r"^\[网络\] 不可达，检测到代理 (.*)，可能是网络不通或代理设置不正确。$", r"[Network] Unreachable; proxy detected: \1. Check the connection or proxy configuration."),
            (r"^\[网络\] 不可达（(.*)）。生成可能很慢或失败，建议检查网络后重试。$", r"[Network] Unreachable (\1). Synthesis may be slow or fail; check your network and retry."),
            (r"^\[警告\] 生成失败：(.*)（可能是网络不通或代理设置不正确）$", r"[Warning] Synthesis failed: \1 (network or proxy may be unavailable or misconfigured)"),
            (r"^\[提示\] 长时间没有收到新的音频数据，已显示重试提示；当前仍会继续等待。$", r"[Info] No new audio data for a while. A retry option is available; synthesis will keep waiting."),
            (r"^\[提示\] 等待期间连接中断，正在自动重试…（(.*)）$", r"[Info] The connection dropped while waiting; auto-retrying… (\1)"),
            (r"^\[提示\] (.*)，继续自动重试…$", r"[Info] \1; continuing automatic retries…"),
            (r"^\[提示\] 长时间没有收到新的音频数据，正在自动重试（(\d+)/(\d+)）…$", r"[Info] No new audio data for a while; auto-retrying (\1/\2)…"),
            (r"^\[提示\] 等待期间连接中断，正在自动重试（(\d+)/(\d+)）…$", r"[Info] The connection dropped while waiting; auto-retrying (\1/\2)…"),
            (r"^\[提示\] (.*)，正在自动重试（(\d+)/(\d+)）…$", r"[Info] \1; auto-retrying (\2/\3)…"),
            (r"^\[提示\] 已启用不再提醒，正在自动重试。$", r"[Info] Reminders suppressed; retrying automatically."),
            (r"^\[分页\] 等待 ([\d.]+) 秒后重试失败项（共 (\d+) 页）…$", r"[Pages] Retrying failed pages in \1 s (\2 page(s))…"),
            (r"^\[逐行\] 等待 ([\d.]+) 秒后重试失败项（共 (\d+) 行）…$", r"[Lines] Retrying failed lines in \1 s (\2 line(s))…"),
            (r"^\[批量\] 开始生成 (\d+) 个文件。$", r"[Batch] Starting \1 file(s)."),
            (r"^\[批量\] (.+) 完成（(.+) KB）。$", r"[Batch] \1 done (\2 KB)."),
            (r"^\[批量\] (.+) 生成失败：(.*)$", r"[Batch] \1 failed: \2"),
            (r"^\[批量\] (.+) 无可用文字，已跳过。$", r"[Batch] \1 has no readable text; skipped."),
            (r"^\[批量\] 等待 ([\d.]+) 秒后重试失败文件（共 (\d+) 个）…$", r"[Batch] Retrying failed files in \1 s (\2 file(s))…"),
            (r"^\[批量\] 已停止（完成 (\d+)/(\d+) 个文件）。$", r"[Batch] Stopped (\1/\2 file(s) done)."),
            (r"^\[批量\] 完成 (\d+)/(\d+) 个文件，可打包下载或右键单独下载。$", r"[Batch] Complete: \1/\2 file(s). Download the ZIP or right-click a completed row."),
            (r"^\[批量\] 未生成任何文件。$", r"[Batch] No files were generated."),
            (r"^\[保存\] 批量文件压缩包已保存：(.*)$", r"[Save] File-batch ZIP saved: \1"),
            (r"^\[保存\] 单文件配音压缩包已保存：(.*)$", r"[Save] Single-file ZIP saved: \1"),
            (r"^\[结果\] 第 (\d+) 个文件已重新生成。$", r"[Result] File \1 regenerated."),
            (r"^等待 ([\d.]+) 秒后重试…$", r"Retrying in \1 seconds…"),
            (r"^已达最大重试次数（(\d+)），任务失败。$", r"Reached the retry limit (\1); giving up."),
            (r"^\[警告\] 生成失败：(.*)（微软语音服务拒绝了连接（403）。(.*)）$", r"[Warning] Synthesis failed: \1 (Microsoft speech service rejected the connection with HTTP 403. \2)"),
            (r"^\[警告\] 生成失败：(.*)（微软语音服务临时限流（429），不是本地网络或代理问题）$", r"[Warning] Synthesis failed: \1 (Microsoft speech service rate-limited the request with HTTP 429; not a local network or proxy problem)"),
            (r"^\[警告\] 生成失败：(.*)（微软语音服务暂时不可用（服务端错误），不是本地网络或代理问题）$", r"[Warning] Synthesis failed: \1 (Microsoft speech service is temporarily unavailable; not a local network or proxy problem)"),
            (r"^\[提示\] 微软语音服务临时限流（429），不是本地网络或代理问题，正在自动重试…$", r"[Info] Microsoft speech service rate-limited the request (HTTP 429); retrying automatically…"),
            (r"^\[提示\] 微软语音服务暂时不可用（服务端错误），不是本地网络或代理问题，正在自动重试…$", r"[Info] Microsoft speech service is temporarily unavailable; retrying automatically…"),
        ]
        for pattern, replacement in substitutions:
            localized = re.sub(pattern, replacement, message)
            if localized != message:
                return localized
        return message

    def _show_stall_notice(self, _message: str) -> None:
        if self._stall_indicator is None:
            return
        self._stall_indicator.grid()
        if self._stall_popover_label is not None:
            self._stall_popover_label.configure(text=self._t("stall_message"))

    def _hide_stall_notice(self) -> None:
        self._cancel_stall_popover_hide()
        if self._stall_popover is not None:
            self._stall_popover.place_forget()
        if self._stall_indicator is not None:
            self._stall_indicator.grid_remove()

    def _show_stall_popover(self) -> None:
        if (
            self._stall_indicator is None
            or self._stall_popover is None
            or not self._stall_indicator.winfo_ismapped()
        ):
            return
        self._cancel_stall_popover_hide()
        self._stall_popover.update_idletasks()
        width = max(260, self._stall_popover.winfo_reqwidth())
        height = max(80, self._stall_popover.winfo_reqheight())
        x = self._stall_indicator.winfo_rootx() - self.winfo_rootx()
        y = (
            self._stall_indicator.winfo_rooty()
            - self.winfo_rooty()
            - height
            - 8
        )
        if y < 8:
            y = (
                self._stall_indicator.winfo_rooty()
                - self.winfo_rooty()
                + self._stall_indicator.winfo_height()
                + 8
            )
        max_x = max(8, self.winfo_width() - width - 8)
        x = min(max(8, x), max_x)
        self._stall_popover.place(x=x, y=y)
        self._stall_popover.lift()

    def _toggle_stall_popover(self) -> None:
        if self._stall_popover is not None and self._stall_popover.winfo_ismapped():
            self._schedule_stall_popover_hide()
        else:
            self._show_stall_popover()

    def _schedule_stall_popover_hide(self) -> None:
        if self._stall_popover_hide_after is not None:
            try:
                self.after_cancel(self._stall_popover_hide_after)
            except tk.TclError:
                pass
        self._stall_popover_hide_after = self.after(
            250, self._hide_stall_popover_only
        )

    def _cancel_stall_popover_hide(self) -> None:
        if self._stall_popover_hide_after is None:
            return
        try:
            self.after_cancel(self._stall_popover_hide_after)
        except tk.TclError:
            pass
        self._stall_popover_hide_after = None

    def _hide_stall_popover_only(self) -> None:
        self._stall_popover_hide_after = None
        if self._stall_popover is not None:
            self._stall_popover.place_forget()

    def _on_stall_continue(self) -> None:
        self._hide_stall_notice()
        if self._stall_controller is not None:
            self._stall_controller.decide("continue")

    def _on_stall_retry(self) -> None:
        self._hide_stall_notice()
        if self._stall_controller is not None:
            self._stall_controller.decide("retry")

    def _maybe_open_folder(self, path):
        is_english = self._language == "en"
        message = (
            f"Audio saved:\n{path}\n\nOpen the containing folder?"
            if is_english
            else f"音频已保存：\n{path}\n\n是否打开所在文件夹？"
        )
        if messagebox.askyesno(APP_NAME, message):
            try:
                os.startfile(os.path.dirname(path))
            except Exception:  # noqa: BLE001
                pass

    # ============================================================ 杂项

    def log(self, message: str):
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {self._localized_log_message(message)}\n"
        self._log.configure(state="normal")
        self._log.insert("end", line)
        # Tk text widgets get slower with every appended line. Keep only the
        # newest entries so long batch runs stay responsive.
        try:
            line_count = int(self._log.index("end-1c").split(".")[0])
            overflow = line_count - LOG_MAX_LINES
            if overflow > 0:
                self._log.delete("1.0", f"{overflow + 1}.0")
        except (tk.TclError, ValueError):
            pass
        self._log.see("end")
        self._log.configure(state="disabled")

    def _sync_generated_status(self):
        if self._file_batch_active:
            item = self._selected_file_item()
            if item and item.status == "done":
                self._status_label.configure(text=self._t("generated_ok"), text_color="#9ece6a")
                self._progress.set(1.0)
            elif item and item.status == "generating":
                self._status_label.configure(
                    text=self._file_item_status_text(item),
                    text_color="#e0af68",
                )
            else:
                self._status_label.configure(text=self._t("ready"), text_color=self._c("success"))
                self._progress.set(0)
            return
        if self._current_page_generated() is not None:
            self._status_label.configure(text=self._t("generated_ok"), text_color="#9ece6a")
            self._progress.set(1.0)
        elif self._generated_path and os.path.exists(self._generated_path):
            self._status_label.configure(text=self._t("generated_ok"), text_color="#9ece6a")
            self._progress.set(1.0)
        else:
            self._status_label.configure(text=self._t("ready"), text_color=self._c("success"))
            self._progress.set(0)

    def _update_generated_buttons(self):
        # 试听/保存始终可见可用：尚未生成时点击会提示“请先生成”，避免按钮被误认为缺失
        state = "disabled" if self._busy else "normal"
        has_batch_result = any(item.status == "done" for item in self._file_items)
        self._btn_play.configure(
            state=state if not self._file_batch_active or (self._selected_file_item() and self._selected_file_item().status == "done") else "disabled"
        )
        self._btn_save.configure(state=state if not self._file_batch_active or has_batch_result else "disabled")
        has_result = bool(
            has_batch_result
            or self._generated_pages
            or (self._generated_path and os.path.exists(self._generated_path))
        )
        if self._btn_result_preview is not None:
            self._btn_result_preview.configure(state=state if has_result else "disabled")

    def _invalidate_generated(self):
        self._generated_path = None
        self._generated_text = None
        self._generated_timeline = None
        self._sync_generated_status()
        self._update_generated_buttons()

    def _set_busy_ui(self, busy: bool):
        if not busy:
            self._hide_stall_notice()
        self._btn_generate.configure(state="disabled" if busy else "normal")
        self._btn_stop.configure(state="normal" if busy else "disabled")
        self._btn_pause.configure(
            state="normal" if busy and self._line_batch_running else "disabled",
            text=self._t("pause_task"),
        )
        if self._line_batch_running:
            self._textbox.configure(state="disabled")
            self._btn_pause.grid()
        else:
            self._btn_pause.grid_remove()
        if self._mode_selector is not None:
            self._mode_selector.configure(state="disabled" if busy else "normal")
        if self._btn_import is not None:
            self._btn_import.configure(state="disabled" if busy else "normal")
        if self._btn_download_example is not None:
            self._btn_download_example.configure(state="disabled" if busy else "normal")
        if self._btn_sentence_pause is not None:
            self._btn_sentence_pause.configure(state="disabled" if busy else "normal")
        if self._btn_dub_pages is not None:
            self._btn_dub_pages.configure(state="disabled" if busy else ("normal" if self._pages else "disabled"))
        if self._btn_prepare_lines is not None:
            self._btn_prepare_lines.configure(state="disabled" if busy else "normal")
        for button in (self._btn_batch_upload, self._btn_batch_help, self._btn_batch_add, self._btn_batch_remove, self._btn_batch_edit, self._btn_batch_exit):
            if button is not None:
                button.configure(state="disabled" if busy else "normal")
        if self._batch_tree is not None:
            self._batch_tree.configure(selectmode="none" if busy else "extended")
        self._update_page_bar()
        self._update_generated_buttons()

    def _on_close(self):
        self._persist_ui_settings()
        self._cancel_event.set()
        self._pause_event.set()
        self._stop_voice_preview()
        self._stop_playback()
        self._cleanup_batch()
        self._cleanup_file_batch()
        try:
            if os.path.exists(self._preview_path):
                os.unlink(self._preview_path)
            if os.path.exists(self._voice_preview_path):
                os.unlink(self._voice_preview_path)
        except OSError:
            pass
        self.destroy()

    def _persist_ui_settings(self):
        """Remember voice, sliders, and UI language between runs."""
        try:
            self._settings["ui_language"] = self._language
            self._settings["voice"] = self._selected_voice()
            self._settings["voice_provider"] = self._voice_provider
            self._settings["voice_lang"] = self._selected_lang
            self._settings["voice_gender"] = self._selected_gender
            self._settings["rate"] = int(self._rate_var.get())
            self._settings["volume"] = int(self._volume_var.get())
            self._settings["pitch"] = int(self._pitch_var.get())
            self._settings["voice_favorites"] = list(self._favorites)
            self._settings["panel_width"] = int(self._deck_width)
        except Exception:
            return
        self._save_settings()


def main():
    try:
        app = App()
        app.mainloop()
    except Exception:
        import traceback
        try:
            log_dir = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "EdgeTTSGui")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "crash.log"), "w", encoding="utf-8") as crash_file:
                crash_file.write(traceback.format_exc())
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
