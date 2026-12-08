"""Linux-specific unit and integration tests for ClipSync.

Run:  python -m unittest test_linux.py -v
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, ".")

import app  # noqa: E402
import linux_clipboard  # noqa: E402
import linux_prefs_gtk  # noqa: E402
import linux_tray  # noqa: E402
import tray  # noqa: E402


class LinuxStartupTests(unittest.TestCase):
    def test_format_desktop_exec_escapes_spaces_and_special_chars(self):
        cmd = ["/home/user/My Apps/ClipSync", "--arg=100%", "$HOME"]
        formatted = app.ClipSyncApp._format_desktop_exec(cmd)
        self.assertEqual(formatted, '"/home/user/My Apps/ClipSync" --arg=100%% "\\$HOME"')

    def test_set_linux_startup_creates_and_removes_valid_desktop_entry(self):
        with tempfile.TemporaryDirectory() as cfg_dir:
            fake_app = object.__new__(app.ClipSyncApp)
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": cfg_dir}, clear=False), \
                    patch.object(fake_app, "_launch_arguments", return_value=["/opt/clipsync/ClipSync"]):
                fake_app._set_linux_startup(True)
                desktop = os.path.join(cfg_dir, "autostart", "clipsync.desktop")
                self.assertTrue(os.path.isfile(desktop))
                with open(desktop, encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Exec=/opt/clipsync/ClipSync", content)
                self.assertIn("X-GNOME-Autostart-enabled=true", content)

                validator = shutil.which("desktop-file-validate")
                if validator:
                    res = subprocess.run([validator, desktop], capture_output=True, text=True)
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

                fake_app._set_linux_startup(False)
                self.assertFalse(os.path.exists(desktop))

    def test_find_executable_checks_linux_user_bin(self):
        with tempfile.TemporaryDirectory() as home, \
                patch("platform.system", return_value="Linux"), \
                patch("shutil.which", return_value=None), \
                patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            local_bin = os.path.join(home, ".local", "bin")
            os.makedirs(local_bin)
            tool = os.path.join(local_bin, "ngrok")
            with open(tool, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(tool, 0o755)
            self.assertEqual(os.path.normpath(app.find_executable("ngrok")), os.path.normpath(tool))


class LinuxTrayTests(unittest.TestCase):
    def test_pil_to_sni_pixmap_produces_big_endian_argb32(self):
        img = Image.new("RGBA", (2, 1), (0x11, 0x22, 0x33, 0xFF))
        pixmaps = linux_tray._pil_to_sni_pixmap(img)
        self.assertEqual(len(pixmaps), 1)
        w, h, data = pixmaps[0]
        self.assertEqual((w, h), (2, 1))
        self.assertEqual(data, b"\xff\x11\x22\x33\xff\x11\x22\x33")

    def test_pystray_backend_selection_survives_missing_gi_typelib(self):
        if sys.platform != "linux":
            self.skipTest("Linux only")

        fake_gi = types.SimpleNamespace()

        def require_version(ns, _ver):
            if ns in ("AppIndicator3", "AyatanaAppIndicator3"):
                raise ValueError(f"Namespace {ns} not available")

        fake_gi.require_version = require_version
        env = {"DISPLAY": ":0"}
        with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, {"gi": fake_gi}):
            tray._select_pystray_backend()
            self.assertEqual(os.environ["PYSTRAY_BACKEND"], "gtk")

    def test_slot_keys_keep_fixed_items_stable_across_menu_transitions(self):
        items_boot = [
            linux_tray.MenuItem("ClipSync v2.0", None, enabled=False),
            linux_tray.MenuItem("Status: Connecting...", None, enabled=False),
            linux_tray.MenuItem("Recent clips: none", None, enabled=False),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Preferences...", lambda *_: None),
            linux_tray.MenuItem("Check for updates", lambda *_: None),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Connect", lambda *_: None),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Quit", lambda *_: None),
        ]
        items_connected = [
            linux_tray.MenuItem("ClipSync v2.0", None, enabled=False),
            linux_tray.MenuItem("Status: Connected", None, enabled=False),
            linux_tray.MenuItem("Update 2.0.1 available", None, enabled=False),
            linux_tray.MenuItem("Recent clips", linux_tray.Menu(linux_tray.MenuItem("clip1", lambda *_: None))),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Preferences...", lambda *_: None),
            linux_tray.MenuItem("Install update 2.0.1", lambda *_: None),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Disconnect", lambda *_: None),
            linux_tray.Menu.SEPARATOR,
            linux_tray.MenuItem("Quit", lambda *_: None),
        ]

        def keys_for(items):
            out = {}
            sep = 0
            for it in items:
                k = linux_tray._item_slot_key(it, sep)
                if it is linux_tray.Menu.SEPARATOR:
                    sep += 1
                out[k] = getattr(it, "text", "SEP")
            return out

        k1 = keys_for(items_boot)
        k2 = keys_for(items_connected)
        for fixed in (("leaf", "version"), ("leaf", "status"), ("leaf", "prefs"), ("leaf", "update"), ("leaf", "connect"), ("leaf", "quit"), ("sep", 0), ("sep", 1), ("sep", 2)):
            self.assertIn(fixed, k1)
            self.assertIn(fixed, k2)
        self.assertIn(("leaf", "recent_empty"), k1)
        self.assertIn(("sub", "Recent clips"), k2)
        self.assertNotIn(("leaf", "recent_empty"), k2)

    def test_clean_subprocess_env_restores_ld_library_path_when_frozen(self):
        with patch.object(sys, "frozen", True, create=True):
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/meipass", "LD_LIBRARY_PATH_ORIG": "/usr/lib"}, clear=True):
                self.assertEqual(app._clean_subprocess_env()["LD_LIBRARY_PATH"], "/usr/lib")
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/meipass"}, clear=True):
                self.assertNotIn("LD_LIBRARY_PATH", app._clean_subprocess_env())

    def test_gtk_preferences_values_match_app_preferences_values(self):
        a = app._preferences_values("LinuxBox", "wss://custom.example", "sec", True, False, False, True, 8000, True, True, True, False)
        g = linux_prefs_gtk._preferences_values("LinuxBox", "wss://custom.example", "sec", True, False, False, True, 8000, True, True, True, False)
        self.assertEqual(a, g)


class LinuxClipboardUnitTests(unittest.TestCase):
    def test_file_uri_detection(self):
        self.assertTrue(linux_clipboard._looks_like_file_uris(b"file:///home/user/a.png\n"))
        self.assertFalse(linux_clipboard._looks_like_file_uris(b"https://example.com/page\n"))

    def test_text_decoding_handles_utf8_nul_and_latin1(self):
        self.assertEqual(linux_clipboard._decode_text_bytes("café 🚀\x00".encode("utf-8"), "UTF8_STRING"), "café 🚀")
        self.assertEqual(linux_clipboard._decode_text_bytes(b"caf\xe9", "STRING"), "café")

    def test_wayland_backend_text_image_and_files(self):
        png_buf = io.BytesIO()
        Image.new("RGB", (4, 3), (10, 20, 30)).save(png_buf, "PNG")
        png_bytes = png_buf.getvalue()

        def fake_run(cmd, **_kwargs):
            if "--list-types" in cmd:
                return types.SimpleNamespace(returncode=0, stdout=b"text/plain;charset=utf-8\nimage/png\n", stderr=b"")
            if "--type" in cmd and "text/plain;charset=utf-8" in cmd:
                return types.SimpleNamespace(returncode=0, stdout=b"hello wayland", stderr=b"")
            if "--type" in cmd and "image/png" in cmd:
                return types.SimpleNamespace(returncode=0, stdout=png_bytes, stderr=b"")
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

        backend = linux_clipboard._WaylandClipboardBackend("wl-paste", "wl-copy")
        with patch.object(linux_clipboard.subprocess, "run", side_effect=fake_run):
            self.assertFalse(backend.has_files())
            self.assertEqual(backend.get_text(), "hello wayland")
            self.assertTrue(backend.has_image())
            img = backend.get_image()
            self.assertIsNotNone(img)
            self.assertEqual(img.size, (4, 3))

    def test_backend_selection_prefers_wayland_when_data_control_works(self):
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, clear=True), \
                patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name.startswith("wl-") else None), \
                patch.object(linux_clipboard, "_wl_data_control_works", return_value=True):
            backend = linux_clipboard._select_backend()
            self.assertIsInstance(backend, linux_clipboard._WaylandClipboardBackend)

    def test_backend_selection_falls_back_to_cli_without_display_or_xlib(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch("shutil.which", side_effect=lambda name: "/usr/bin/xclip" if name == "xclip" else None):
            backend = linux_clipboard._select_backend()
            self.assertIsInstance(backend, linux_clipboard._CliClipboardBackend)


class LinuxX11IntegrationTests(unittest.TestCase):
    def test_x11_inprocess_text_and_incr_image_roundtrip(self):
        if sys.platform != "linux" or not os.environ.get("DISPLAY"):
            self.skipTest("Requires Linux X11/XWayland DISPLAY")
        try:
            import Xlib  # noqa: F401
        except ImportError:
            self.skipTest("python-xlib not installed")

        backend = linux_clipboard._X11ClipboardBackend()
        orig_text = backend.get_text()
        try:
            tok0 = backend.change_token()
            self.assertIsNotNone(tok0)

            backend.set_text("ClipSync Linux X11 ✓")
            tok1 = backend.change_token()
            self.assertGreater(tok1, tok0)
            self.assertEqual(backend.get_text(), "ClipSync Linux X11 ✓")
            self.assertFalse(backend.has_files())
            self.assertFalse(backend.has_image())

            img = Image.effect_noise((600, 600), 17).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, "PNG")
            png = buf.getvalue()
            backend.set_image(png, img)
            self.assertGreater(backend.change_token(), tok1)
            self.assertTrue(backend.has_image())
            self.assertEqual(backend.get_text(), "")
            got = backend.get_image()
            self.assertIsNotNone(got)
            self.assertEqual(got.size, (600, 600))
        finally:
            backend.set_text(orig_text)
            backend.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
