"""
Regression tests for the USB trust/block hardening:

- a known blocked device was only re-deauthorized when add notifications were
  on and the add was not inside the dedupe window;
- device-reported names reached notify-send/dunstify where a leading "-" was
  parsed as an option;
- the trust/block lists were written world-readable through a predictable
  temp file, and an unreadable block list was silently replaced by an empty one.
"""

import json
import stat
import tempfile
import unittest
from pathlib import Path

from context import RecordingChildren, buswatchd, identity, make_daemon, usb_event


class TestBlockedDeviceAlwaysEnforced(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._dev = tempfile.TemporaryDirectory()
        self.dev_path = Path(self._dev.name)
        self.auth = self.dev_path / "authorized"

    def tearDown(self):
        self._tmp.cleanup()
        self._dev.cleanup()

    def _plug(self, daemon, ident):
        self.auth.write_text("1", encoding="utf-8")
        daemon._handle_usb_add(usb_event(ident=ident, name="Sketchy Stick", sys_path=str(self.dev_path)))
        return self.auth.read_text(encoding="utf-8")

    def test_enforced_with_add_notifications_off(self):
        daemon = make_daemon(self._tmp.name, cfg={"usb": {"notify_add": False}})
        ident = identity()
        daemon.state.mark_blocked(ident, {})

        self.assertEqual(self._plug(daemon, ident), "0")
        self.assertEqual(daemon.test_notifier.sent, [], "notify_add=false must stay silent")

    def test_enforced_again_on_replug_inside_dedupe_window(self):
        daemon = make_daemon(self._tmp.name, cfg={"usb": {"dedupe_window_ms": 60000}})
        ident = identity()
        daemon.state.mark_blocked(ident, {})

        self.assertEqual(self._plug(daemon, ident), "0")
        self.assertEqual(self._plug(daemon, ident), "0", "replug inside the window was let through")
        self.assertEqual(len(daemon.test_notifier.sent), 1, "the repeat should still be debounced")


class TestNotificationArguments(unittest.TestCase):
    def _backend(self, kind):
        children = RecordingChildren(stdout="")
        backend = buswatchd.NotificationBackend(timeout_ms=1000, children=children)
        backend.kind = kind
        return backend, children

    def test_text_follows_end_of_options(self):
        for kind in ("notify-send", "dunstify"):
            backend, children = self._backend(kind)
            backend.notify("USB trusted", "--urgency=critical")
            backend.prompt_actions("USB add: x", "-v", [("trust", "Trust")])
            for cmd, _ in children.calls:
                with self.subTest(kind=kind, cmd=cmd):
                    self.assertEqual(cmd[-3], "--")
                    self.assertTrue(cmd[-1].startswith("-"))


class TestStateFiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_state_files_are_private(self):
        store = buswatchd.StateStore(self.dir)
        store.mark_blocked(identity(), {})
        for p in (store.trusted_path, store.blocked_path):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)

    def test_no_temp_files_left_behind(self):
        store = buswatchd.StateStore(self.dir)
        store.mark_trusted(identity(), {})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["blocked.json", "trusted.json"])

    def test_unreadable_block_list_is_moved_aside_not_overwritten(self):
        (self.dir / "blocked.json").write_text('{"1234:5678:ABC": {', encoding="utf-8")

        store = buswatchd.StateStore(self.dir)
        store.mark_trusted(identity(serial="OTHER"), {})

        aside = list(self.dir.glob("blocked.json.corrupt-*"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_text(encoding="utf-8"), '{"1234:5678:ABC": {')

    def test_non_object_block_list_is_moved_aside(self):
        (self.dir / "blocked.json").write_text(json.dumps(["1234:5678:ABC"]), encoding="utf-8")
        buswatchd.StateStore(self.dir)
        self.assertEqual(len(list(self.dir.glob("blocked.json.corrupt-*"))), 1)


if __name__ == "__main__":
    unittest.main()
