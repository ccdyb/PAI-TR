#!/usr/bin/env python3
"""stop_signal 自测：仅使用临时端口，不触碰正式端口 18761/18762。"""

import os
import random
import subprocess
import sys
import unittest

import stop_signal

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "stop_signal.py")
RESERVED = {stop_signal.ADAPTER_PORT, stop_signal.LLAMA_PORT}


def _temp_pair():
    while True:
        a = random.randint(30000, 60000)
        b = random.randint(30000, 60000)
        if a != b and not ({a, b} & RESERVED):
            return a, b


@unittest.skipUnless(os.name == "nt", "Windows only")
class StopSignalTests(unittest.TestCase):
    def test_listen_receives_stop_and_stays_requested(self):
        a, b = _temp_pair()
        with stop_signal.listen(a, b) as requested:
            self.assertFalse(requested())
            self.assertTrue(stop_signal.send_stop(a, b))
            self.assertTrue(requested())
            self.assertTrue(requested())  # 手动复位事件保持置位

    def test_duplicate_listener_raises_file_exists(self):
        a, b = _temp_pair()
        with stop_signal.listen(a, b):
            with self.assertRaises(FileExistsError):
                with stop_signal.listen(a, b):
                    pass

    def test_other_ports_are_independent(self):
        a, b = _temp_pair()
        c, d = _temp_pair()
        while (c, d) == (a, b):
            c, d = _temp_pair()
        with stop_signal.listen(a, b) as ra:
            with stop_signal.listen(c, d) as rb:
                self.assertTrue(stop_signal.send_stop(c, d))
                self.assertFalse(ra())
                self.assertTrue(rb())

    def test_release_allows_relisten_and_missing_returns_false(self):
        a, b = _temp_pair()
        self.assertFalse(stop_signal.send_stop(a, b))
        with stop_signal.listen(a, b):
            pass
        self.assertFalse(stop_signal.send_stop(a, b))
        with stop_signal.listen(a, b) as requested:
            self.assertTrue(stop_signal.send_stop(a, b))
            self.assertTrue(requested())

    def test_event_name_stable_and_distinct(self):
        a, b = _temp_pair()
        n1 = stop_signal._event_name(a, b)
        self.assertEqual(n1, stop_signal._event_name(a, b))
        self.assertTrue(n1.startswith("Local\\PAI-TR-"))
        self.assertTrue(n1.endswith("-%d-%d" % (a, b)))
        self.assertNotEqual(n1, stop_signal._event_name(b, a))
        c = a + 1
        while c in (a, b) or c in RESERVED:
            c += 1
        self.assertNotEqual(n1, stop_signal._event_name(c, b))

    def test_cli_sends_and_reports_missing(self):
        a, b = _temp_pair()
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            "-u",
            SCRIPT,
            "--port",
            str(a),
            "--llama-port",
            str(b),
        ]
        absent = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=20
        )
        self.assertEqual(absent.returncode, 0, absent.stderr)
        self.assertIn("未发现", absent.stdout)

        with stop_signal.listen(a, b) as requested:
            sent = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", timeout=20
            )
            self.assertEqual(sent.returncode, 0, sent.stderr)
            self.assertIn("已发送", sent.stdout)
            self.assertTrue(requested())

    def test_cli_relative_path_from_root_matches_listener(self):
        a, b = _temp_pair()
        root = os.path.dirname(HERE)
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            "-u",
            os.path.join("PAI-R", "stop_signal.py"),
            "--port",
            str(a),
            "--llama-port",
            str(b),
        ]
        with stop_signal.listen(a, b) as requested:
            sent = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(sent.returncode, 0, sent.stderr)
            self.assertIn("已发送", sent.stdout)
            self.assertTrue(requested())


class NonWindowsFallbackTests(unittest.TestCase):
    def test_fallback_always_false(self):
        a, b = _temp_pair()
        old = stop_signal._IS_WINDOWS
        stop_signal._IS_WINDOWS = False
        try:
            with stop_signal.listen(a, b) as requested:
                self.assertFalse(requested())
                self.assertFalse(stop_signal.send_stop(a, b))
        finally:
            stop_signal._IS_WINDOWS = old


if __name__ == "__main__":
    unittest.main()
