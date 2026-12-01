import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from app import App, TTSConfig, line_batch_directory
from page_import import Page


class LineBatchTests(unittest.TestCase):
    def test_stop_and_restart_reuses_only_matching_completed_rows(self):
        pages = [Page(1, "first line"), Page(2, "second line")]
        cfg = TTSConfig(provider="kokoro")
        calls = []

        def run(directory, stop_after_first=False):
            state = SimpleNamespace(
                _pause_event=threading.Event(),
                _cancel_event=threading.Event(),
                _ui_q=queue.Queue(),
            )
            state._pause_event.set()

            def generate(text, output, _cfg):
                calls.append(text)
                Path(output).write_bytes(b"fake audio")
                if stop_after_first:
                    state._cancel_event.set()
                return {"status": "done"}

            state._make_task_engine = lambda *_args, **_kw: SimpleNamespace(
                generate=generate, timeline={"duration": 1},
            )
            App._worker_batch_pages(state, pages, str(directory), "line", cfg)
            while not state._ui_q.empty():
                event, payload = state._ui_q.get()
                if event == "batch_done":
                    return payload

        with tempfile.TemporaryDirectory() as cache:
            directory = line_batch_directory(cache, pages, cfg)
            directory.mkdir(parents=True)
            stopped = run(directory, stop_after_first=True)
            self.assertTrue(stopped["canceled"])
            self.assertEqual([row["page"] for row in stopped["results"]], [1])
            finished = run(directory)
            self.assertEqual([row["page"] for row in finished["results"]], [1, 2])
            self.assertEqual(calls, ["first line", "second line"])
            cfg.rate = "+10%"
            self.assertNotEqual(directory, line_batch_directory(cache, pages, cfg))

    def test_pause_holds_next_line_until_resumed(self):
        state = SimpleNamespace(
            _pause_event=threading.Event(),
            _cancel_event=threading.Event(),
            _ui_q=queue.Queue(),
        )
        calls = []

        def generate(text, output, _cfg):
            calls.append(text)
            Path(output).write_bytes(b"fake audio")
            if text == "first":
                state._pause_event.clear()
            return {"status": "done"}

        state._make_task_engine = lambda *_args, **_kw: SimpleNamespace(generate=generate)
        state._pause_event.set()
        with tempfile.TemporaryDirectory() as cache:
            worker = threading.Thread(
                target=App._worker_batch_pages,
                args=(state, [Page(1, "first"), Page(2, "second")], cache, "line", TTSConfig(provider="kokoro")),
            )
            worker.start()
            try:
                self.assertEqual(state._ui_q.get(timeout=3)[0], "log")
                self.assertEqual(state._ui_q.get(timeout=3)[0], "batch_paused")
                self.assertEqual(calls, ["first"])
            finally:
                state._pause_event.set()
                worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(calls, ["first", "second"])
