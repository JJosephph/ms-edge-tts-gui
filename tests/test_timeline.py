# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import App, classic_timeline
from tts_engine import TTSEngine, TTSConfig, build_sentence_timeline, timeline_text_ranges


class TimelineTests(unittest.TestCase):
    def test_reading_order_and_original_spelling(self):
        source = '“LORD.”\n“LORD.”\nNext—\nparagraph.'
        rows = [{"index": i, "start": i, "end": i + 1, "text": text}
                for i, text in enumerate(['"Lord. "', '“Lord. ”', 'Next- paragraph.'])]
        timeline = {"sentences": rows}
        state = SimpleNamespace(_textbox=Mock(), _generated_timeline=timeline)
        state._textbox.get.return_value = source
        self.assertEqual(App._build_highlight_ranges(state), [
            (0, "1.0+0c", "1.0+7c"), (1, "1.0+8c", "1.0+15c"),
            (2, "1.0+16c", "1.0+32c"),
        ])
        fixed = classic_timeline(timeline, source)
        self.assertEqual([s["text"] for s in fixed["sentences"]],
                         ['“LORD.”', '“LORD.”', 'Next— paragraph.'])
        self.assertEqual(rows[0]["text"], '"Lord. "')
        self.assertFalse(timeline_text_ranges(source, [dict(rows[0], start=float("nan"))]))
        self.assertFalse(timeline_text_ranges(source, [dict(rows[0], text="Wrong.")]))

    def test_export_uses_spoken_text_digest_and_measured_duration(self):
        async def stream(*args):
            yield {"type": "audio", "data": b"mp3"}
            yield {"type": "SentenceBoundary", "text": '“Lord. ”',
                   "offset": 500000, "duration": 12000000}

        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "preview.mp3"
            engine = TTSEngine()
            with patch.object(engine, "_iter_synthesis_chunks", stream), \
                    patch("tts_engine.audio_duration_seconds", return_value=1.32):
                result = asyncio.run(engine._stream_once("“Lord.”", audio, TTSConfig()))
            self.assertEqual(result, "done")
            state = SimpleNamespace(
                _file_batch_active=False, _generated_pages={}, _generated_path=str(audio),
                _generated_timeline=classic_timeline(engine.timeline, "“LORD.”"),
                _timeline_enabled=True, _srt_enabled=False, _language="en",
                log=Mock(), _maybe_open_folder=Mock(),
            )
            target = Path(directory) / "sermon.zip"
            with patch("app.filedialog.asksaveasfilename", return_value=str(target)):
                App._on_save(state)
            with zipfile.ZipFile(target) as bundle:
                self.assertEqual(set(bundle.namelist()), {"sermon.mp3", "sermon.timeline.json"})
                data = json.loads(bundle.read("sermon.timeline.json"))
            self.assertEqual(data["timing_basis"], "mp3-frames-v2")
            self.assertEqual(data["audio_duration"], 1.32)
            self.assertEqual(data["source_sha256"], hashlib.sha256("“Lord.”".encode()).hexdigest())
            self.assertEqual(data["sentences"], [
                dict(index=0, text="“LORD.”", start=0.05, end=1.25, word_count=1)
            ])

    def test_builds_timeline_directly_from_sentence_boundaries(self):
        payload = build_sentence_timeline(
            [
                {
                    "text": "First sentence.",
                    "offset": 500000,
                    "duration": 12500000,
                },
                {
                    "text": "Second sentence!",
                    "offset": 13000000,
                    "duration": 20000000,
                },
            ],
            "en-US-AndrewMultilingualNeural",
            "+0%",
        )

        self.assertEqual(payload["boundary"], "SentenceBoundary")
        self.assertEqual(payload["sentences"][0]["start"], 0.05)
        self.assertEqual(payload["sentences"][0]["end"], 1.3)
        self.assertEqual(payload["sentences"][1]["start"], 1.3)
        self.assertEqual(payload["sentences"][1]["end"], 3.3)
        self.assertEqual(payload["sentences"][1]["text"], "Second sentence!")

    def test_rejects_invalid_sentence_boundary(self):
        with self.assertRaises(RuntimeError):
            build_sentence_timeline(
                [{"text": "Missing duration.", "offset": 500000}],
                "en-US-AndrewMultilingualNeural",
                "+0%",
            )


if __name__ == "__main__":
    unittest.main()
