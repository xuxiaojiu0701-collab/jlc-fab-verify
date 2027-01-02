"""Build and smoke-test standalone zero-Python jlc-verify-bridge.exe + Windows release zip."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.eda_bridge import build_eext_package, ensure_extension_logo  # noqa: E402
from jlc_fab_verify.exit_codes import EXIT_DEFECT, EXIT_PASS  # noqa: E402
from jlc_fab_verify.safety import compute_path_sha256  # noqa: E402

BRIDGE_HIDDEN_IMPORTS = (
    "jlc_fab_verify",
    "jlc_fab_verify._resources",
    "jlc_fab_verify.agent_report",
    "jlc_fab_verify.aligner",
    "jlc_fab_verify.checks",
    "jlc_fab_verify.checks._common",
    "jlc_fab_verify.checks.check_bom_cpl",
    "jlc_fab_verify.checks.check_connectivity",
    "jlc_fab_verify.checks.check_cpl",
    "jlc_fab_verify.checks.check_drill",
    "jlc_fab_verify.checks.check_outline",
    "jlc_fab_verify.checks.check_pad_mask",
    "jlc_fab_verify.checks.check_stencil",
    "jlc_fab_verify.copper_render",
    "jlc_fab_verify.cost_optimizer",
    "jlc_fab_verify.eda_bridge",
    "jlc_fab_verify.enig_badge",
    "jlc_fab_verify.exit_codes",
    "jlc_fab_verify.explain_zh",
    "jlc_fab_verify.fab_diff",
    "jlc_fab_verify.fab_parser",
    "jlc_fab_verify.html_report",
    "jlc_fab_verify.mcp_server",
    "jlc_fab_verify.runner",
    "jlc_fab_verify.safety",
    "jlc_fab_verify.truth_extractor",
    "jlc_fab_verify.visualizer",
    "jlc_fab_verify.win_tray",
)

EXCLUDED_MODULES = (
    "tkinter",
    "matplotlib",
    "scipy",
    "pandas",
    "pytest",
    "pygerber",
    "jsonschema",
    "IPython",
    "jupyter",
    "notebook",
    "PyQt5",
    "PyQt6",
    "PySide6",
    "wx",
    "pydoc",
)


def _bridge_binary_name() -> str:
    return "jlc-verify-bridge.exe" if sys.platform == "win32" else "jlc-verify-bridge"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def generate_bridge_ico(logo_png: Path, ico_out: Path) -> Path:
    """Convert the extension PNG logo into a multi-resolution Windows .ico file."""
    ensure_extension_logo(logo_png)
    ico_out.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(logo_png) as img:
        rgba = img.convert("RGBA")
        rgba.save(
            ico_out,
            format="ICO",
            sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128)],
        )
    return ico_out


def build_pyinstaller_command(
    root_dir: Path,
    *,
    dist_dir: Path,
    build_dir: Path,
    ico_path: Path | None = None,
    include_cv2: bool = True,
) -> list[str]:
    """Assemble the PyInstaller --onefile build command for jlc-verify-bridge."""
    root = Path(root_dir).resolve()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--noconsole",
        "--name",
        "jlc-verify-bridge",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir / "work"),
        "--specpath",
        str(build_dir),
        "--paths",
        str(root / "src"),
    ]
    if ico_path is not None and ico_path.is_file():
        cmd.extend(["--icon", str(ico_path)])

    sep = os.pathsep
    data_specs = (
        (root / "config" / "layer_patterns.yaml", "config"),
        (root / "config" / "jlc_cpl_rotation_offsets.yaml", "config"),
        (root / "skills" / "jlc-fab-verify" / "SKILL.md", "skills/jlc-fab-verify"),
    )
    for src_file, dest_dir in data_specs:
        if not src_file.is_file():
            raise FileNotFoundError(f"Required config asset missing for PyInstaller bundle: {src_file}")
        cmd.extend(["--add-data", f"{src_file}{sep}{dest_dir}"])
    if ico_path is not None and ico_path.is_file():
        cmd.extend(["--add-data", f"{ico_path}{sep}assets"])

    for mod in BRIDGE_HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])

    excludes = list(EXCLUDED_MODULES)
    if not include_cv2:
        excludes.append("cv2")
    for mod in excludes:
        cmd.extend(["--exclude-module", mod])

    entry = root / "scripts" / "bridge_exe_entry.py"
    if not entry.is_file():
        raise FileNotFoundError(f"PyInstaller entry script missing: {entry}")
    cmd.append(str(entry))
    return cmd


def assemble_release_bundle(
    root_dir: Path,
    exe_path: Path,
    eext_path: Path,
    out_zip: Path,
) -> dict[str, Any]:
    """Package standalone .exe, .eext extension, bilingual quickstart, and SHA256SUMS into a release zip."""
    if not exe_path.is_file():
        raise FileNotFoundError(f"Missing built executable: {exe_path}")
    if not eext_path.is_file():
        raise FileNotFoundError(f"Missing built .eext extension: {eext_path}")

    exe_sha = _sha256_file(exe_path)
    eext_sha = _sha256_file(eext_path)
    exe_size = exe_path.stat().st_size
    eext_size = eext_path.stat().st_size

    quickstart = f"""jlc-fab-verify Windows Standalone Release (Zero-Python Bundle)
=================================================================

1. Double-click `{exe_path.name}` (no Python installation required).
   It opens a compact dark desktop status window (no browser address bar, no
   black console window) and listens on loopback:
     http://127.0.0.1:49635/
   If Windows reserves port 49635 (e.g. Hyper-V / WSL2 / Docker WinNAT) or
   another app occupies it, the bridge automatically switches to fallback ports
   39635 / 29635 / 19635 / 49636 / 49637, and the extension / MCP auto-discover
   it. Closing the window leaves the engine running in the Windows system tray.
   Right-click the FabVerify shield tray icon to reopen the desktop console,
   launch report.html, copy the local URL, or exit.

2. Open EasyEDA Pro (>= V2.2.0 / V4.1.70+):
   - Menu: 高级 (Advanced) -> 扩展管理器 (Extension Manager) -> 导入 (Import)
   - Select `{eext_path.name}`
   - Open extension 配置 (Configure) and check:
       [x] 显示在顶部菜单 (Show in Top Menu)
       [x] 允许外部交互 (Allow External Interaction)

3. Open any PCB -> top menu `FabVerify`:
   - 一键导出并校验当前 PCB (One-Click Export & Verify Current PCB)
   - 打开制造验证面板... (查看《出厂签收体检单》、铜皮证据图、手焊助手 iBOM 与 AI 修复提示词)
   - 无需手动开启联动：扩展启动后会自动静默探测本机伴侣并接入 AI 遥控

4. Zero-Python AI Remote Control (MCP Streamable HTTP):
   Point Cursor / Antigravity / Claude Code / Codex / Cherry Studio to:
     http://127.0.0.1:49635/mcp
   (Or click "复制 AI 接入配置" in the bridge window to copy ready-to-paste JSON.)
   Then tell your AI: "帮我检查当前嘉立创 EDA 打开的这块 PCB，有问题直接高亮给我看"

Windows SmartScreen Note:
   Because this open-source binary is not EV code-signed, Windows Defender
   SmartScreen may display "Windows protected your PC" on first launch. Click
   "More info" -> "Run anyway", or verify SHA256 against SHA256SUMS.txt.

快速上手（中文）
----------------
1. 双击运行 `{exe_path.name}`（无需安装 Python，无黑框，自动弹出深色独立桌面小窗并监听 127.0.0.1:49635；若遇 Windows 保留端口冲突会自动切换至 39635 / 29635 / 19635 / 49636 / 49637 并由插件自动发现）。
   关闭小窗后引擎会继续常驻 Windows 右下角系统托盘；右键托盘盾牌图标可重新打开桌面控制台、双面交互叠图 (report.html)、复制地址或退出。
   若 Windows Defender SmartScreen 首次弹窗提示“已保护你的电脑”，点击「更多信息 → 仍要运行」即可，也可使用同包 SHA256SUMS.txt 核验哈希。
2. 在嘉立创 EDA 专业版「高级 -> 扩展管理器 -> 导入」安装 `{eext_path.name}`。
3. 在扩展「配置」中勾选「显示在顶部菜单」与「允许外部交互」。
4. 打开 PCB -> 顶部菜单 `FabVerify` -> 点击「一键导出并校验当前 PCB」即可一键实检；
   或者在小窗点击「复制 AI 接入配置」（`http://127.0.0.1:49635/mcp`），粘贴到你的 AI 客户端，即可免 Python 让 AI 一句话遥控校验与高亮画布！

Security & Privacy
------------------
- Strictly read-only: never modifies .eprj3 designs or active PCB primitives.
- 100% local computation on loopback 127.0.0.1; zero project/PCB uploads.
  (The only optional outbound call is a user-triggered read-only GitHub API
  check when forging the voluntary ENIG-1K genesis badge.)
"""

    sha_lines = (
        f"{exe_sha}  {exe_path.name}\n"
        f"{eext_sha}  {eext_path.name}\n"
    )

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe_path, arcname=exe_path.name)
        zf.write(eext_path, arcname=eext_path.name)
        zf.writestr("README_QUICKSTART.txt", quickstart.encode("utf-8"))
        zf.writestr("SHA256SUMS.txt", sha_lines.encode("utf-8"))

    zip_sha = _sha256_file(out_zip)
    return {
        "release_zip": str(out_zip),
        "release_zip_size": out_zip.stat().st_size,
        "release_zip_sha256": zip_sha,
        "exe_name": exe_path.name,
        "exe_size": exe_size,
        "exe_sha256": exe_sha,
        "eext_name": eext_path.name,
        "eext_size": eext_size,
        "eext_sha256": eext_sha,
    }


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


def smoke_test_bridge_exe(exe_path: Path, root_dir: Path) -> dict[str, Any]:
    """Run an isolated out-of-repo end-to-end smoke test against the compiled standalone .exe."""
    resolved_exe = Path(exe_path).resolve()
    if not resolved_exe.is_file():
        raise FileNotFoundError(f"Compiled executable not found: {resolved_exe}")

    board_b_dir = (Path(root_dir) / "examples" / "board_b_4layer").resolve()
    board_c_dir = (Path(root_dir) / "examples" / "board_c_variant").resolve()
    sha_b_before = compute_path_sha256(board_b_dir)
    sha_c_before = compute_path_sha256(board_c_dir)

    clean_env = dict(os.environ)
    clean_env.pop("PYTHONPATH", None)
    clean_env.pop("PYTHONHOME", None)

    with tempfile.TemporaryDirectory(prefix="jlc_exe_smoke_", ignore_cleanup_errors=True) as tmp_cwd:
        print("[smoke] 1/7 checking --version...", file=sys.stderr, flush=True)
        # 1. --version from isolated working directory
        ver_proc = subprocess.run(
            [str(resolved_exe), "--version"],
            cwd=tmp_cwd,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if ver_proc.returncode != 0 or "jlc-verify-bridge" not in (ver_proc.stdout + ver_proc.stderr):
            raise RuntimeError(
                f"--version smoke check failed (rc={ver_proc.returncode}): "
                f"stdout={ver_proc.stdout!r}, stderr={ver_proc.stderr!r}"
            )

        # 2. Spawn standalone serve on a free loopback port
        port = _pick_free_loopback_port()
        base_url = f"http://127.0.0.1:{port}"
        print(f"[smoke] 2/7 spawning serve on {base_url}...", file=sys.stderr, flush=True)
        popen_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [str(resolved_exe), "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=tmp_cwd,
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            **popen_kwargs,
        )
        try:
            # 3. Wait up to 25s for /health
            print("[smoke] 3/7 waiting for /health...", file=sys.stderr, flush=True)
            deadline = time.monotonic() + 25.0
            health_ok = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=3)
                    raise RuntimeError(
                        f"jlc-verify-bridge.exe exited prematurely (rc={proc.returncode}): "
                        f"stdout={out!r}, stderr={err!r}"
                    )
                try:
                    st, health = _http_json(f"{base_url}/health?probe_gateway=0", timeout=2.0)
                    if st == 200 and health.get("ok"):
                        health_ok = True
                        break
                except (urllib.error.URLError, TimeoutError, OSError):
                    time.sleep(0.25)
            if not health_ok:
                raise RuntimeError(f"Timed out waiting for {base_url}/health?probe_gateway=0")

            # 4. GET / status dashboard + POST /mcp Streamable HTTP
            print("[smoke] 4/7 checking GET / status dashboard & POST /mcp...", file=sys.stderr, flush=True)
            with urllib.request.urlopen(f"{base_url}/", timeout=5.0) as root_resp:
                ctype = root_resp.headers.get("Content-Type", "")
                html_text = root_resp.read().decode("utf-8")
                if int(root_resp.status) != 200 or not ctype.startswith("text/html"):
                    raise RuntimeError(f"GET / unexpected status={root_resp.status} ctype={ctype!r}")
                if "jlc-verify-bridge" not in html_text:
                    raise RuntimeError("GET / HTML missing 'jlc-verify-bridge'")

            st_mcp_init, mcp_init = _http_json(
                f"{base_url}/mcp",
                method="POST",
                body={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1.0"}},
                },
            )
            if st_mcp_init != 200 or mcp_init.get("result", {}).get("serverInfo", {}).get("name") != "jlc-fab-verify":
                raise RuntimeError(f"POST /mcp initialize failed: status={st_mcp_init} body={mcp_init}")
            st_mcp_tools, mcp_tools = _http_json(
                f"{base_url}/mcp",
                method="POST",
                body={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            tool_names = [t.get("name") for t in mcp_tools.get("result", {}).get("tools", [])]
            if st_mcp_tools != 200 or len(tool_names) != 9 or "verify_open_pcb_in_easyeda" not in tool_names or "diff_fab_revisions" not in tool_names:
                raise RuntimeError(f"POST /mcp tools/list failed: status={st_mcp_tools} tools={tool_names}")

            # 5. POST /variants on Board-C
            print("[smoke] 5/7 checking POST /variants...", file=sys.stderr, flush=True)
            st_var, var_res = _http_json(
                f"{base_url}/variants",
                method="POST",
                body={"project_path": str(board_c_dir / "project")},
            )
            if st_var != 200 or "default" not in var_res.get("variants", {}) or "lite" not in var_res.get("variants", {}):
                raise RuntimeError(f"POST /variants failed: status={st_var} body={var_res}")

            # 6. POST /verify on Board-C lite -> PNG crop + DNP_VARIANT_LEAK
            print("[smoke] 6/7 checking POST /verify + PNG crop...", file=sys.stderr, flush=True)
            st_ver, ver_res = _http_json(
                f"{base_url}/verify",
                method="POST",
                body={
                    "project_path": str(board_c_dir / "project"),
                    "package_path": str(board_c_dir / "fab_default_clean.zip"),
                    "variant": "lite",
                    "overlay_format": "png",
                },
                timeout=60.0,
            )
            if st_ver != 200 or ver_res.get("exit_code") != EXIT_DEFECT:
                raise RuntimeError(f"POST /verify failed: status={st_ver} res={ver_res}")
            rep = ver_res["report"]
            if "DNP_VARIANT_LEAK" not in str(rep.get("ai_fix_prompt") or ""):
                raise RuntimeError("POST /verify missing DNP_VARIANT_LEAK in ai_fix_prompt")
            crop_url = rep["findings"][0].get("crop_url")
            if not crop_url or "?v=" not in crop_url:
                raise RuntimeError(f"Unexpected crop_url from frozen exe: {crop_url!r}")
            with urllib.request.urlopen(f"{base_url}{crop_url}", timeout=10.0) as crop_resp:
                crop_bytes = crop_resp.read()
                if not crop_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("Frozen exe crop response is not valid PNG")
                if crop_resp.headers.get("Cache-Control") != "no-store":
                    raise RuntimeError(f"Unexpected Cache-Control header: {crop_resp.headers.get('Cache-Control')!r}")

            # 7. POST /verify-live on Board-B raw .epcb2 + base64 Gerber/BOM/CPL (Chinese filenames) -> PASS
            print("[smoke] 7/7 checking POST /verify-live (Board-B)...", file=sys.stderr, flush=True)
            epcb2_text = (board_b_dir / "project" / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8")
            with zipfile.ZipFile(board_b_dir / "fab_clean.zip", "r") as zf:
                names = zf.namelist()
                gerb_name = next(n for n in names if n.lower().endswith(".zip"))
                bom_name = next(n for n in names if n.lower().endswith(".xlsx"))
                cpl_name = next(n for n in names if n.lower().endswith(".csv"))
                live_body = {
                    "epcb2_source": epcb2_text,
                    "gerber_zip_b64": base64.b64encode(zf.read(gerb_name)).decode("ascii"),
                    "bom_filename": "物料清单_PCB1.xlsx",
                    "bom_b64": base64.b64encode(zf.read(bom_name)).decode("ascii"),
                    "cpl_filename": "坐标文件_PCB1.csv",
                    "cpl_b64": base64.b64encode(zf.read(cpl_name)).decode("ascii"),
                    "variant": "default",
                    "overlay_format": "png",
                }
            st_live, live_res = _http_json(
                f"{base_url}/verify-live",
                method="POST",
                body=live_body,
                timeout=60.0,
            )
            if (
                st_live != 200
                or live_res.get("exit_code") != EXIT_PASS
                or live_res.get("report", {}).get("status") != "pass"
                or len(live_res.get("report", {}).get("findings") or []) != 0
            ):
                raise RuntimeError(f"POST /verify-live failed: status={st_live} res={live_res}")
            print("[smoke] all HTTP checks finished; shutting down exe...", file=sys.stderr, flush=True)
        finally:
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass
            if proc.poll() is None:
                if sys.platform == "win32":
                    try:
                        proc.send_signal(signal.CTRL_BREAK_EVENT)
                        proc.wait(timeout=4)
                    except (OSError, subprocess.TimeoutExpired):
                        proc.terminate()
                else:
                    proc.terminate()
            if proc.poll() is None:
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        pass
            print("[smoke] exe stopped cleanly.", file=sys.stderr, flush=True)

    # 8. Assert examples/ inputs untouched
    if compute_path_sha256(board_b_dir) != sha_b_before:
        raise RuntimeError("Smoke test mutated examples/board_b_4layer!")
    if compute_path_sha256(board_c_dir) != sha_c_before:
        raise RuntimeError("Smoke test mutated examples/board_c_variant!")

    return {
        "ok": True,
        "version_output": ver_proc.stdout.strip(),
        "port": port,
        "verify_lite_findings": len(rep["findings"]),
        "verify_live_status": live_res["report"]["status"],
        "examples_unchanged": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_bridge_exe",
        description="Build single-file jlc-verify-bridge.exe and assemble Windows release zip.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print build plan and PyInstaller command without executing.")
    parser.add_argument("--skip-eext", action="store_true", help="Reuse existing extensions/easyeda-pro/jlc-fab-verify-inspector.eext.")
    parser.add_argument("--smoke-test", action="store_true", help="Run isolated out-of-repo smoke tests on the compiled .exe.")
    parser.add_argument("--smoke-only", action="store_true", help="Skip PyInstaller build and run smoke tests on existing dist/jlc-verify-bridge.exe.")
    parser.add_argument("--no-cv2", action="store_true", help="Exclude cv2 (uses Pillow fallback only) for smaller binary.")
    parser.add_argument("--dist-dir", type=Path, default=ROOT_DIR / "dist", help="Output dist directory.")
    parser.add_argument("--build-dir", type=Path, default=ROOT_DIR / "build", help="PyInstaller work/spec directory.")
    args = parser.parse_args(argv)

    ext_dir = ROOT_DIR / "extensions" / "easyeda-pro"
    eext_path = ext_dir / "jlc-fab-verify-inspector.eext"
    dist_dir = Path(args.dist_dir).resolve()
    build_dir = Path(args.build_dir).resolve()
    ico_path = build_dir / "jlc-verify-bridge.ico"

    cmd = build_pyinstaller_command(
        ROOT_DIR,
        dist_dir=dist_dir,
        build_dir=build_dir,
        ico_path=ico_path,
        include_cv2=not args.no_cv2,
    )

    if args.dry_run:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "eext_path": str(eext_path),
                    "dist_dir": str(dist_dir),
                    "build_dir": str(build_dir),
                    "command": cmd,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    exe_path = dist_dir / _bridge_binary_name()
    if args.smoke_only:
        bundle_info = assemble_release_bundle(
            ROOT_DIR,
            exe_path=exe_path,
            eext_path=eext_path,
            out_zip=dist_dir / "jlc-fab-verify-windows-release.zip",
        )
        smoke_info = smoke_test_bridge_exe(exe_path, ROOT_DIR)
        print(
            json.dumps(
                {
                    "ok": True,
                    "bundle": bundle_info,
                    "smoke_test": smoke_info,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if not args.skip_eext:
        build_eext_package(ext_dir, eext_path)

    generate_bridge_ico(ext_dir / "images" / "logo.png", ico_path)
    cmd = build_pyinstaller_command(
        ROOT_DIR,
        dist_dir=dist_dir,
        build_dir=build_dir,
        ico_path=ico_path,
        include_cv2=not args.no_cv2,
    )

    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
    if proc.returncode != 0:
        print(f"[build_bridge_exe] PyInstaller failed with exit code {proc.returncode}", file=sys.stderr)
        return int(proc.returncode)

    exe_path = dist_dir / _bridge_binary_name()
    bundle_info = assemble_release_bundle(
        ROOT_DIR,
        exe_path=exe_path,
        eext_path=eext_path,
        out_zip=dist_dir / "jlc-fab-verify-windows-release.zip",
    )

    smoke_info: dict[str, Any] | None = None
    if args.smoke_test:
        smoke_info = smoke_test_bridge_exe(exe_path, ROOT_DIR)

    print(
        json.dumps(
            {
                "ok": True,
                "bundle": bundle_info,
                "smoke_test": smoke_info,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
