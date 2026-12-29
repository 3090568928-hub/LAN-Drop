#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cross-platform on-demand launcher for LAN-Drop (default port 8803).

Starts lan_drop_server.py without keeping a console open (pythonw.exe on Windows,
detached session on POSIX) if not already healthy, waits for GET /health to confirm
{"ok": true, "port": <port>}, then opens an isolated Edge/Chrome/Chromium --app window
at http://127.0.0.1:<port>/host.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LAN_DROP_DIR = Path(__file__).resolve().parent
DEFAULT_SERVER = LAN_DROP_DIR / "lan_drop_server.py"
DEFAULT_PORT = 8803
HOST = "127.0.0.1"
ENV_INBOX_VAR = "LANDROP_INBOX"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

WIN_BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
POSIX_BROWSER_NAMES = (
    "microsoft-edge",
    "google-chrome",
    "chromium",
    "chromium-browser",
)


def _http_get(port: int, path: str, timeout: float) -> tuple[int | None, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://{HOST}:{port}{path}", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(16 * 1024)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, TimeoutError):
        return None, b""


def check_health(port: int, timeout: float = 0.6) -> bool:
    status, body = _http_get(port, "/health", timeout)
    if status != 200:
        return False
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("ok") is True and data.get("port") == port


def pick_pythonw() -> Path:
    exe = Path(sys.executable)
    if sys.platform == "win32":
        if exe.name.lower() == "pythonw.exe" and exe.exists():
            return exe
        sibling = exe.with_name("pythonw.exe")
        if sibling.exists():
            return sibling
    return exe


def _resolve_inbox_arg(cli_inbox: str | None) -> Path | None:
    if cli_inbox and cli_inbox.strip():
        return Path(cli_inbox.strip())
    env_val = os.getenv(ENV_INBOX_VAR)
    if env_val and env_val.strip():
        return Path(env_val.strip())
    return None


def spawn_server(
    server_script: Path,
    port: int,
    python_exe: Path,
    inbox_dir: Path | None = None,
    allow_cidrs: list[str] | None = None,
    lan_ip: str | None = None,
    max_upload_mb: float | None = None,
    log_file: Path | None = None,
) -> subprocess.Popen:
    cmd = [str(python_exe), "-X", "utf8", "-u", str(server_script), "--port", str(port)]
    if inbox_dir is not None:
        cmd += ["--inbox", str(inbox_dir)]
    for cidr in allow_cidrs or []:
        if cidr.strip():
            cmd += ["--allow-cidr", cidr.strip()]
    if lan_ip:
        cmd += ["--lan-ip", lan_ip]
    if max_upload_mb is not None:
        cmd += ["--max-upload-mb", str(max_upload_mb)]

    out_target = subprocess.DEVNULL
    log_fh = None
    try:
        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_fh = log_file.open("ab")
            out_target = log_fh
        popen_kwargs: dict[str, object] = {
            "cwd": str(LAN_DROP_DIR),
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": out_target,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS
        else:
            popen_kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **popen_kwargs)
    finally:
        if log_fh is not None:
            log_fh.close()


def wait_ready(port: int, timeout: float, proc: subprocess.Popen | None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check_health(port):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.15)
    return check_health(port)


def find_browser(override: str | None = None) -> Path | None:
    if override:
        cand = Path(override)
        if cand.is_file():
            return cand
        resolved = shutil.which(override)
        if resolved:
            return Path(resolved)
    if sys.platform == "win32":
        for raw in WIN_BROWSER_CANDIDATES:
            path = Path(raw)
            if path.is_file():
                return path
    for name in POSIX_BROWSER_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def build_browser_cmd(browser: Path, url: str, profile_dir: Path | None = None) -> list[str]:
    target_profile = profile_dir if profile_dir is not None else (LAN_DROP_DIR / ".browser-profile")
    target_profile.mkdir(parents=True, exist_ok=True)
    return [
        str(browser),
        f"--app={url}",
        f"--user-data-dir={target_profile}",
        "--window-size=1180,820",
        "--disable-extensions",
        "--no-first-run",
        "--no-default-browser-check",
    ]


def open_window(browser: Path, url: str, profile_dir: Path | None = None) -> bool:
    try:
        popen_kwargs: dict[str, object] = {
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = DETACHED_PROCESS
        else:
            popen_kwargs["start_new_session"] = True
        subprocess.Popen(build_browser_cmd(browser, url, profile_dir), **popen_kwargs)
        return True
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LAN-Drop on-demand launcher")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--server-script", default=str(DEFAULT_SERVER))
    parser.add_argument("--inbox", default=None)
    parser.add_argument("--allow-cidr", action="append", dest="allow_cidrs")
    parser.add_argument("--lan-ip", default=None)
    parser.add_argument("--max-upload-mb", type=float, default=None)
    parser.add_argument("--browser", default=None)
    parser.add_argument("--profile-dir", default=None)
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--ensure-only", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args(argv)

    port = args.port
    url = f"http://{HOST}:{port}/host"
    server_script = Path(args.server_script)
    inbox_path = _resolve_inbox_arg(args.inbox)
    profile_path = Path(args.profile_dir) if args.profile_dir else None
    log_path = Path(args.log_file) if args.log_file else None

    if not check_health(port):
        if not server_script.is_file():
            return 2
        python_exe = pick_pythonw()
        try:
            proc = spawn_server(
                server_script,
                port,
                python_exe,
                inbox_dir=inbox_path,
                allow_cidrs=args.allow_cidrs,
                lan_ip=args.lan_ip,
                max_upload_mb=args.max_upload_mb,
                log_file=log_path,
            )
        except OSError:
            return 3
        if not wait_ready(port, args.timeout, proc):
            return 4

    if args.ensure_only or args.no_open:
        return 0

    browser = find_browser(args.browser)
    if browser is None:
        return 5
    if not open_window(browser, url, profile_path):
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
