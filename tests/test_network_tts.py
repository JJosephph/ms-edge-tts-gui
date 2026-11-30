# SPDX-FileCopyrightText: 2026 WangYufan (QQ 1471056247)
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from local_tts import provider_for_voice
from network_tts import (
    NETWORK_VOICES,
    load_api_key,
    save_api_key,
    synthesize_to_mp3,
)


class _Response:
    def __init__(self, payload: bytes):
        self._chunks = [payload, b""]
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size=-1):
        return self._chunks.pop(0)


@unittest.skip("TODO: Network voices shelved pending free API without key")
class NetworkVoiceTests(unittest.TestCase):
    def test_curated_network_catalogue_is_unique(self):
        codes = [voice.code for voice in NETWORK_VOICES]
        references = [voice.reference_id for voice in NETWORK_VOICES]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(len(references), len(set(references)))
        self.assertGreaterEqual(len(NETWORK_VOICES), 11)
        approximate = [
            voice.code for voice in NETWORK_VOICES if voice.approximate
        ]
        self.assertEqual(len(approximate), 3)
        self.assertEqual(provider_for_voice("fish_monkey_king"), "network")
        self.assertEqual(provider_for_voice("zf_047"), "kokoro")
        self.assertEqual(provider_for_voice("en-US-AndrewMultilingualNeural"), "edge")

    def test_fish_request_maps_speed_and_volume(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out.mp3"
            response = _Response(b"ID3test-audio")
            with mock.patch(
                "network_tts.urllib.request.urlopen", return_value=response
            ) as urlopen:
                synthesize_to_mp3(
                    "测试文本",
                    "fish_monkey_king",
                    target,
                    api_key="test-key",
                    rate="+20%",
                    volume="-10%",
                )
            request = urlopen.call_args.args[0]
            body = json.loads(request.data.decode("utf-8"))
            headers = {key.lower(): value for key, value in request.headers.items()}
            self.assertEqual(body["reference_id"], NETWORK_VOICES[-1].reference_id)
            self.assertAlmostEqual(body["prosody"]["speed"], 1.2)
            self.assertAlmostEqual(body["prosody"]["volume"], -2.0)
            self.assertEqual(headers["model"], "s2.1-pro-free")
            self.assertEqual(target.read_bytes(), b"ID3test-audio")

    def test_manbo_public_route_needs_no_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "manbo.mp3"
            lookup = _Response(
                json.dumps({"url": "https://audio.example/manbo.mp3"}).encode()
            )
            audio = _Response(b"ID3manbo")
            with mock.patch(
                "network_tts.urllib.request.urlopen",
                side_effect=[lookup, audio],
            ) as urlopen:
                synthesize_to_mp3(
                    "第一段。第二段。",
                    "fish_manbo_story",
                    target,
                    api_key="",
                )
            first_request = urlopen.call_args_list[0].args[0]
            self.assertIn("text=", first_request.full_url)
            self.assertEqual(
                urlopen.call_args_list[1].args[0].full_url,
                "https://audio.example/manbo.mp3",
            )
            self.assertEqual(target.read_bytes(), b"ID3manbo")

    def test_manbo_falls_back_to_fish_when_key_exists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "fallback.mp3"
            unavailable = _Response(
                json.dumps({"code": 404, "msg": "接口已下架"}).encode()
            )
            fish_audio = _Response(b"ID3fish-fallback")
            with mock.patch(
                "network_tts.urllib.request.urlopen",
                side_effect=[unavailable, fish_audio],
            ) as urlopen:
                synthesize_to_mp3(
                    "测试回退",
                    "fish_manbo_story",
                    target,
                    api_key="fish-key",
                )
            fish_request = urlopen.call_args_list[1].args[0]
            self.assertEqual(
                {key.lower(): value for key, value in fish_request.headers.items()}[
                    "model"
                ],
                "s2.1-pro-free",
            )
            self.assertEqual(target.read_bytes(), b"ID3fish-fallback")

    def test_api_key_round_trip_is_encrypted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "network.json"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("FISH_AUDIO_API_KEY", None)
                save_api_key("fish-secret-value", path)
                self.assertEqual(load_api_key(path), "fish-secret-value")
                self.assertNotIn(
                    "fish-secret-value", path.read_text(encoding="utf-8")
                )


if __name__ == "__main__":
    unittest.main()
