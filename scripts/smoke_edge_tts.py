# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise live Microsoft synthesis through the desktop engine."""

import argparse
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from time import monotonic, sleep

from tts_engine import StallController, TTSConfig, TTSEngine, split_text_for_synthesis


def synthesize(label, text, voice, directory, *, pause_ms=0):
    cancel = Event()
    stalls = []
    logs = []
    first_audio = None
    start = monotonic()

    def progress(_percent, written):
        nonlocal first_audio
        if written and first_audio is None:
            first_audio = monotonic() - start

    engine = TTSEngine(
        on_log=logs.append,
        on_progress=progress,
        controller=StallController(stalls.append),
        cancel_event=cancel,
    )
    output = directory / f"{label}.mp3"
    deadline = Timer(120, cancel.set)
    deadline.start()
    try:
        result = engine.generate(text, output, TTSConfig(voice=voice, sentence_pause_ms=pause_ms))
    finally:
        deadline.cancel()

    duration = (engine.timeline or {}).get("audio_duration", 0)
    if result["status"] != "done" or stalls or not first_audio or not duration:
        raise RuntimeError(f"{label}: {result}; logs={logs}; stalls={stalls}; duration={duration}")
    retries = sum("正在自动重试" in line for line in logs)
    rate_limits = sum("429" in line for line in logs)
    print(
        f"{label}: {output.stat().st_size:,} bytes, {duration:.1f}s audio, "
        f"{first_audio:.2f}s to first audio progress, {retries} retries, "
        f"{rate_limits} HTTP 429 notices, "
        f"{monotonic() - start:.2f}s total",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help="run just the short English probe")
    args = parser.parse_args()
    english = "en-US-AndrewMultilingualNeural"
    chinese = "zh-CN-XiaoxiaoNeural"
    long_text = "The release smoke test checks that each section arrives completely. " * 65
    if len(split_text_for_synthesis(long_text)) < 2:
        raise RuntimeError("Long-text sample does not exercise multiple requests")
    cases = [("english", "Microsoft Edge speech release verification.", english, 0)]
    if not args.quick:
        cases += [
            ("chinese", "\u8fd9\u662f\u4e00\u6b21\u4e2d\u6587\u914d\u97f3\u6d4b\u8bd5\u3002\u7b2c\u4e8c\u53e5\u68c0\u67e5\u505c\u987f\u3002", chinese, 200),
            ("long", long_text, english, 0),
            ("batch-1", "This is the first batch item.", english, 0),
            ("batch-2", "This is the second batch item.", english, 0),
            ("batch-3", "This is the third batch item.", english, 0),
        ]
    print(f"Live Microsoft synthesis with edge-tts {version('edge-tts')}", flush=True)
    with TemporaryDirectory() as path:
        failures = []
        for index, (label, text, voice, pause_ms) in enumerate(cases):
            if index:
                sleep(5)
            try:
                synthesize(label, text, voice, Path(path), pause_ms=pause_ms)
            except Exception as exc:
                failures.append(f"{label}: {exc}")
                print(f"FAILED {label}: {exc}", flush=True)
        if failures:
            raise RuntimeError(f"{len(failures)} synthesis checks failed")


if __name__ == "__main__":
    main()
