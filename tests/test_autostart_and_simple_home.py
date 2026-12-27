"""Tests for Windows HKCU autostart toggle and minimalist one-click panel home screen."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.eda_bridge import (  # noqa: E402
    DEFAULT_BRIDGE_PORT,
    _render_bridge_status_html,
    _resolve_cli_argv,
    build_parser,
    create_bridge_server,
)
from jlc_fab_verify.win_tray import (  # noqa: E402
    AUTOSTART_REG_PATH,
    AUTOSTART_VALUE_NAME,
    build_autostart_command,
    get_autostart_status,
    set_autostart_enabled,
)


class _FakeRegKey:
    def __init__(self, store: dict[tuple[str, str], str], path: str) -> None:
        self._store = store
        self._path = path

    def __enter__(self) -> "_FakeRegKey":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class _FakeWinreg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def OpenKey(self, root: object, path: str, _reserved: int, _access: int) -> _FakeRegKey:
        if root is not self.HKEY_CURRENT_USER:
            raise AssertionError("Autostart must strictly target HKEY_CURRENT_USER.")
        return _FakeRegKey(self.store, path)

    def CreateKeyEx(self, root: object, path: str, _reserved: int, _access: int) -> _FakeRegKey:
        if root is not self.HKEY_CURRENT_USER:
            raise AssertionError("Autostart must strictly target HKEY_CURRENT_USER.")
        return _FakeRegKey(self.store, path)

    def QueryValueEx(self, key: _FakeRegKey, name: str) -> tuple[str, int]:
        k = (key._path, name)
        if k not in self.store:
            raise FileNotFoundError(name)
        return self.store[k], self.REG_SZ

    def SetValueEx(self, key: _FakeRegKey, name: str, _reserved: int, val_type: int, value: str) -> None:
        assert val_type == self.REG_SZ
        self.store[(key._path, name)] = value

    def DeleteValue(self, key: _FakeRegKey, name: str) -> None:
        k = (key._path, name)
        if k not in self.store:
            raise FileNotFoundError(name)
        del self.store[k]


class TestAutostartAndSimpleHome(unittest.TestCase):
    def test_build_autostart_command_modes(self) -> None:
        frozen_cmd = build_autostart_command(
            executable=r"C:\Program Files\FabVerify\jlc-verify-bridge.exe",
            is_frozen=True,
        )
        self.assertEqual(
            frozen_cmd,
            r'"C:\Program Files\FabVerify\jlc-verify-bridge.exe" serve --tray --silent',
        )
        py_cmd = build_autostart_command(
            executable=r"C:\Python312\python.exe",
            is_frozen=False,
        )
        self.assertEqual(
            py_cmd,
            r'"C:\Python312\python.exe" -m jlc_fab_verify.eda_bridge serve --tray --silent',
        )

    def test_autostart_registry_roundtrip_and_guards(self) -> None:
        fake_reg = _FakeWinreg()
        with tempfile.TemporaryDirectory() as td:
            fake_exe = Path(td) / "jlc-verify-bridge.exe"
            fake_exe.write_bytes(b"MZ")

            non_win = get_autostart_status(platform="linux", reg_mod=fake_reg)
            self.assertFalse(non_win["supported"])
            self.assertFalse(non_win["enabled"])

            st0 = get_autostart_status(platform="win32", reg_mod=fake_reg)
            self.assertTrue(st0["supported"])
            self.assertFalse(st0["enabled"])

            st1 = set_autostart_enabled(
                True,
                executable=str(fake_exe),
                is_frozen=True,
                platform="win32",
                reg_mod=fake_reg,
            )
            self.assertTrue(st1["enabled"])
            self.assertIn("--tray --silent", st1["command"])
            self.assertEqual(
                fake_reg.store[(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME)],
                st1["command"],
            )

            st2 = get_autostart_status(platform="win32", reg_mod=fake_reg)
            self.assertTrue(st2["enabled"])

            st3 = set_autostart_enabled(False, platform="win32", reg_mod=fake_reg)
            self.assertFalse(st3["enabled"])
            self.assertNotIn((AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME), fake_reg.store)

            # Disabling again is idempotent
            st4 = set_autostart_enabled(False, platform="win32", reg_mod=fake_reg)
            self.assertFalse(st4["enabled"])

            # Non-existent exe rejected
            with self.assertRaises(ValueError):
                set_autostart_enabled(
                    True,
                    executable=str(Path(td) / "missing.exe"),
                    is_frozen=True,
                    platform="win32",
                    reg_mod=fake_reg,
                )

            # Non-bool rejected
            with self.assertRaises(ValueError):
                set_autostart_enabled("yes", platform="win32", reg_mod=fake_reg)  # type: ignore[arg-type]

    def test_cli_argv_routes_silent_and_tray_flags_to_serve(self) -> None:
        self.assertEqual(
            _resolve_cli_argv([]),
            ["serve", "--host", "127.0.0.1", "--port", str(DEFAULT_BRIDGE_PORT)],
        )
        self.assertEqual(
            _resolve_cli_argv(["--tray", "--silent"]),
            ["serve", "--host", "127.0.0.1", "--port", str(DEFAULT_BRIDGE_PORT), "--tray", "--silent"],
        )
        self.assertEqual(
            _resolve_cli_argv(["--silent"]),
            ["serve", "--host", "127.0.0.1", "--port", str(DEFAULT_BRIDGE_PORT), "--silent"],
        )
        self.assertEqual(_resolve_cli_argv(["status"]), ["status"])

        parsed = build_parser().parse_args(_resolve_cli_argv(["--tray", "--silent"]))
        self.assertEqual(parsed.command, "serve")
        self.assertTrue(parsed.tray)
        self.assertTrue(parsed.silent)

    def test_bridge_autostart_http_endpoints_and_status_html(self) -> None:
        html = _render_bridge_status_html().decode("utf-8")
        self.assertIn('id="autostart-checkbox"', html)
        self.assertIn("开机静默常驻托盘", html)
        self.assertNotIn("innerHTML", html)

        server = create_bridge_server(host="127.0.0.1", port=0)
        port = int(server.server_address[1])
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with (
                mock.patch(
                    "jlc_fab_verify.eda_bridge.get_autostart_status",
                    return_value={"supported": True, "enabled": False, "command": None},
                ),
                mock.patch(
                    "jlc_fab_verify.eda_bridge.set_autostart_enabled",
                    side_effect=lambda en: {
                        "supported": True,
                        "enabled": bool(en),
                        "command": '"x.exe" serve --tray --silent' if en else None,
                    },
                ) as mock_set,
            ):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/autostart", timeout=3) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertFalse(data["autostart"]["enabled"])

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/autostart",
                    data=json.dumps({"enabled": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    post_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(post_data["ok"])
                self.assertTrue(post_data["autostart"]["enabled"])
                mock_set.assert_called_once_with(True)

                # Invalid non-boolean payload -> 400
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/autostart",
                    data=json.dumps({"enabled": "true"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(ctx.exception.code, 400)

                # Disallowed cross-origin -> 403
                evil_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/autostart",
                    headers={"Origin": "https://evil.example"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(evil_req, timeout=3)
                self.assertEqual(ctx2.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()
            t.join(timeout=2.0)

    def test_iframe_minimal_simple_home_screen(self) -> None:
        html_path = REPO_ROOT / "extensions" / "easyeda-pro" / "iframe" / "index.html"
        html = html_path.read_text(encoding="utf-8")

        self.assertIn("hero-verify-btn", html)
        self.assertIn('<details id="live-advanced-opts" class="advanced-details">', html)
        self.assertNotIn('<details id="live-advanced-opts" class="advanced-details" open', html)
        self.assertIn('id="findings-filter-bar" class="controls hidden"', html)
        self.assertIn("welcome-card", html)
        self.assertIn('id="btn-verify-live"', html)
        self.assertIn('id="live-project-path"', html)
        self.assertIn('id="live-variant"', html)
        self.assertNotIn("innerHTML", html)


if __name__ == "__main__":
    unittest.main()
