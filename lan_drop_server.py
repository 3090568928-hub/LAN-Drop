#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LAN-Drop: Zero-dependency LAN original-photo uploader & bidirectional clipboard server.

Pure Python 3.12 standard library only.
Designed for on-demand launch on port 8803 with ephemeral 48-char pairing token,
automatic RFC 1918 private-subnet allowlist (tightenable via --allow-cidr),
streaming multipart upload with SHA-256 verification, and pure ctypes Win32
clipboard integration (with in-memory fallback on non-Windows hosts).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import stat
import sys
import threading
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import clipboard_win32  # noqa: E402
import qr_pure  # noqa: E402

DEFAULT_PORT = 8803
DEFAULT_BIND = "0.0.0.0"
DEFAULT_INBOX_DIR = Path("./inbox")
ENV_INBOX_VAR = "LANDROP_INBOX"

LOOPBACK_CIDRS: tuple[str, ...] = ("127.0.0.1/32", "::1/128")
RFC1918_CIDRS: tuple[str, ...] = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
_RFC1918_NETWORKS: tuple[ipaddress.IPv4Network, ...] = tuple(
    ipaddress.IPv4Network(cidr) for cidr in RFC1918_CIDRS
)
DEFAULT_ALLOWED_CIDRS: tuple[str, ...] = LOOPBACK_CIDRS + RFC1918_CIDRS

ALLOWED_UPLOAD_EXTS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".heic", ".cr2", ".dng"}
)
INLINE_IMAGE_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
DEFAULT_MAX_UPLOAD_BYTES = 80 * 1024 * 1024
MAX_TOTAL_MULTIPART_CAP = 512 * 1024 * 1024
MAX_CLIPBOARD_CHARS = 500_000
MAX_CLIPBOARD_HISTORY = 50
MAX_UPLOAD_RECORDS = 100
MAX_INBOX_LIST = 200
MAX_JSON_BODY = 2 * 1024 * 1024
MAX_PART_HEADER_BYTES = 16 * 1024
MAX_DRAIN_BYTES = 4 * 1024 * 1024
STREAM_CHUNK_BYTES = 64 * 1024

SESSION_COOKIE_NAME = "lan_drop_session"
TOKEN_HEADER_NAME = "X-Drop-Token"
_WIN_REPARSE_FLAG = 0x0400

_UI_DIR = HERE / "ui"
_ALLOWED_ASSETS: dict[str, str] = {
    "styles.css": "text/css; charset=utf-8",
    "host.js": "application/javascript; charset=utf-8",
    "mobile.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
}

_WIN_RESERVED_STEMS = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }
)
_SAFE_STEM_RE = re.compile(r"[^\w\u4e00-\u9fff.-]+")
_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^\s;]+))', re.IGNORECASE)
_DISP_FILENAME_STAR_RE = re.compile(r"""filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)""")
_DISP_FILENAME_RE = re.compile(r"""filename\s*=\s*(?:"([^"]*)"|([^;\s]+))""", re.IGNORECASE)
_DISP_NAME_RE = re.compile(r"""\bname\s*=\s*(?:"([^"]*)"|([^;\s]+))""", re.IGNORECASE)
_UNSAFE_ID_CHARS_RE = re.compile(r"(?:\.\.|/|\\|:|\x00|%2e|%2f|%5c)", re.IGNORECASE)


class UploadTooLargeError(Exception):
    """Raised when an uploaded file or multipart request exceeds configured size limit."""


class BadUploadError(Exception):
    """Raised when a multipart upload payload or filename is invalid."""


def generate_token() -> str:
    """Generate a 48-character URL-safe pairing token."""
    return secrets.token_urlsafe(36)


def verify_token(candidate: str | None, expected: str) -> bool:
    """Constant-time token comparison using hmac.compare_digest."""
    if not candidate or not expected:
        return False
    if not isinstance(candidate, str) or not isinstance(expected, str):
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def is_reparse_or_symlink(path: Path) -> bool:
    """Return True if path is a symlink or Windows reparse point (junction/symlink)."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & _WIN_REPARSE_FLAG:
            return True
    except OSError:
        return False
    return False


def resolve_default_inbox(cli_inbox: str | None = None) -> Path:
    """Resolve inbox path with precedence: CLI --inbox > LANDROP_INBOX > ./inbox."""
    if cli_inbox is not None and str(cli_inbox).strip():
        return Path(str(cli_inbox).strip())
    env_val = os.getenv(ENV_INBOX_VAR)
    if env_val and env_val.strip():
        return Path(env_val.strip())
    return DEFAULT_INBOX_DIR


def parse_allowed_networks(
    cidrs: list[str] | tuple[str, ...],
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in cidrs:
        text = raw.strip()
        if text:
            nets.append(ipaddress.ip_network(text, strict=False))
    return nets


def _normalize_ip(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not ip_str:
        return None
    clean = ip_str.strip().split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def is_loopback_ip(ip_str: str) -> bool:
    addr = _normalize_ip(ip_str)
    return bool(addr is not None and addr.is_loopback)


def is_ip_allowed(
    ip_str: str,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    addr = _normalize_ip(ip_str)
    if addr is None:
        return False
    for net in networks:
        if addr.version == net.version and addr in net:
            return True
    return False


def _is_rfc1918_ipv4(ip_str: str) -> bool:
    addr = _normalize_ip(ip_str)
    if not isinstance(addr, ipaddress.IPv4Address):
        return False
    if addr.is_loopback or addr.is_link_local:
        return False
    return any(addr in net for net in _RFC1918_NETWORKS)


def detect_local_lan_ips() -> list[str]:
    """Detect local RFC 1918 IPv4 addresses without sending network traffic."""
    candidates: list[str] = []
    for probe in (("192.0.2.1", 80), ("10.255.255.255", 1)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.2)
                sock.connect(probe)
                ip_val = sock.getsockname()[0]
                if ip_val and _is_rfc1918_ipv4(ip_val) and ip_val not in candidates:
                    candidates.append(ip_val)
        except OSError:
            pass

    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in infos:
            ip_val = info[4][0]
            if ip_val and _is_rfc1918_ipv4(ip_val) and ip_val not in candidates:
                candidates.append(ip_val)
    except OSError:
        pass

    return candidates


def detect_lan_ip(preferred_prefix: str | None = None) -> str:
    """Return the preferred local RFC 1918 IPv4 address, or 127.0.0.1 if offline."""
    candidates = detect_local_lan_ips()
    if preferred_prefix:
        for ip_val in candidates:
            if ip_val.startswith(preferred_prefix):
                return ip_val
    if candidates:
        return candidates[0]
    return "127.0.0.1"


def detect_local_private_cidrs(local_ips: list[str] | None = None) -> tuple[str, ...]:
    """Return loopback plus RFC 1918 supernets matching detected local interfaces.

    Falls back to loopback + all RFC 1918 ranges when no local RFC 1918 IP is detected.
    """
    ips = detect_local_lan_ips() if local_ips is None else local_ips
    matched: list[str] = list(LOOPBACK_CIDRS)
    for ip_val in ips:
        addr = _normalize_ip(ip_val)
        if not isinstance(addr, ipaddress.IPv4Address):
            continue
        for net in _RFC1918_NETWORKS:
            cidr = str(net)
            if addr in net and cidr not in matched:
                matched.append(cidr)
    if len(matched) == len(LOOPBACK_CIDRS):
        return DEFAULT_ALLOWED_CIDRS
    return tuple(matched)


def resolve_allowed_cidrs(cli_cidrs: list[str] | tuple[str, ...] | None = None) -> tuple[str, ...]:
    """Resolve effective allowlist CIDRs.

    Explicit --allow-cidr entries tighten LAN access while keeping loopback enabled
    so the local /host console remains reachable.
    """
    if cli_cidrs:
        ordered: list[str] = list(LOOPBACK_CIDRS)
        for raw in cli_cidrs:
            text = raw.strip()
            if text and text not in ordered:
                # Validate CIDR syntax early
                ipaddress.ip_network(text, strict=False)
                ordered.append(text)
        return tuple(ordered)
    return detect_local_private_cidrs()


def validate_and_sanitize_filename(raw_name: str) -> tuple[str, str]:
    """Validate raw uploaded filename against traversal and extension rules.

    Returns (safe_stem, lower_ext). Raises ValueError with machine code on rejection.
    """
    if not raw_name or not isinstance(raw_name, str):
        raise ValueError("empty_filename")
    if "\x00" in raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name or ":" in raw_name:
        raise ValueError("path_traversal_detected")
    leaf = Path(raw_name).name
    if not leaf or leaf in (".", "..") or leaf != raw_name.strip():
        if leaf != raw_name.strip():
            raise ValueError("path_traversal_detected")
        raise ValueError("invalid_filename")

    suffix = Path(leaf).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTS:
        raise ValueError("disallowed_extension")

    raw_stem = leaf[: -len(suffix)]
    stem = _SAFE_STEM_RE.sub("_", raw_stem).strip("._- ")
    if not stem:
        stem = "image"
    if stem.upper() in _WIN_RESERVED_STEMS:
        stem = f"file_{stem}"
    if len(stem) > 100:
        stem = stem[:100].rstrip("._- ") or "image"
    return stem, suffix


def unique_dest_path(date_dir: Path, stem: str, ext: str) -> Path:
    """Return a non-colliding file path inside date_dir."""
    candidate = date_dir / f"{stem}{ext}"
    counter = 1
    while candidate.exists() or is_reparse_or_symlink(candidate):
        candidate = date_dir / f"{stem}_{counter}{ext}"
        counter += 1
    return candidate


def _is_within_dir(target: Path, base: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def _make_inbox_file_id(rel_path: str) -> str:
    digest = hashlib.sha256(rel_path.replace("\\", "/").encode("utf-8")).hexdigest()[:16]
    return f"in_{digest}"


def _format_content_disposition(disposition: str, filename: str) -> str:
    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or "download"
    encoded = quote(filename, safe="")
    return f"""{disposition}; filename="{ascii_fallback}"; filename*=UTF-8''{encoded}"""


def _parse_cookie_value(cookie_header: str | None, name: str) -> str | None:
    if not cookie_header:
        return None
    try:
        jar = SimpleCookie()
        jar.load(cookie_header)
        morsel = jar.get(name)
        if morsel is not None:
            return morsel.value
    except CookieError:
        pass
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == name:
            return v.strip().strip('"')
    return None


def _extract_boundary(content_type: str) -> bytes:
    if not content_type or "multipart/form-data" not in content_type.lower():
        raise BadUploadError("invalid_content_type")
    match = _BOUNDARY_RE.search(content_type)
    if not match:
        raise BadUploadError("missing_boundary")
    raw = match.group(1) or match.group(2) or ""
    if not raw or len(raw) > 200 or any(ch in raw for ch in ("\r", "\n")):
        raise BadUploadError("invalid_boundary")
    return raw.encode("latin-1")


def _parse_part_headers(raw_header_block: bytes) -> dict[str, str]:
    text = raw_header_block.decode("utf-8", errors="replace")
    headers: dict[str, str] = {}
    for line in text.split("\r\n"):
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        headers[k.strip().lower()] = v.strip()
    return headers


def _extract_disposition_info(disp: str) -> tuple[str, str | None]:
    name = ""
    m_name = _DISP_NAME_RE.search(disp)
    if m_name:
        name = m_name.group(1) if m_name.group(1) is not None else (m_name.group(2) or "")

    filename: str | None = None
    m_star = _DISP_FILENAME_STAR_RE.search(disp)
    if m_star:
        filename = unquote(m_star.group(1).strip().strip('"'))
    else:
        m_fn = _DISP_FILENAME_RE.search(disp)
        if m_fn:
            filename = m_fn.group(1) if m_fn.group(1) is not None else m_fn.group(2)
    return name, filename


class _BoundedReader:
    """Reads at most `total` bytes from a binary stream in chunks."""

    def __init__(self, stream: BinaryIO, total: int) -> None:
        self._stream = stream
        self.remaining = total

    def read_chunk(self, size: int = STREAM_CHUNK_BYTES) -> bytes:
        if self.remaining <= 0:
            return b""
        to_read = min(size, self.remaining)
        data = self._stream.read(to_read)
        if not data:
            self.remaining = 0
            return b""
        self.remaining -= len(data)
        return data

    def drain_bounded(self, max_bytes: int = MAX_DRAIN_BYTES) -> bool:
        drained = 0
        while self.remaining > 0 and drained < max_bytes:
            chunk = self.read_chunk(min(STREAM_CHUNK_BYTES, max_bytes - drained))
            if not chunk:
                break
            drained += len(chunk)
        return self.remaining == 0


class LanDropState:
    """Thread-safe in-memory state for a LAN-Drop server session."""

    def __init__(
        self,
        *,
        inbox_dir: Path,
        allowed_cidrs: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_CIDRS,
        lan_ip: str | None = None,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        token: str | None = None,
        clipboard: clipboard_win32.ClipboardBackend | None = None,
    ) -> None:
        self.token = token if token is not None else generate_token()
        self.inbox_dir = Path(inbox_dir)
        self.allowed_cidrs = tuple(allowed_cidrs)
        self.allowed_networks = parse_allowed_networks(self.allowed_cidrs)
        self.lan_ip = lan_ip or detect_lan_ip()
        self.max_upload_bytes = int(max_upload_bytes)
        self.clipboard = clipboard if clipboard is not None else clipboard_win32.create_default_clipboard()
        self._lock = threading.Lock()
        self.clipboard_history: list[dict[str, Any]] = []
        self.upload_records: list[dict[str, Any]] = []
        self.session_shares: dict[str, Path] = {}
        self.inbox_file_map: dict[str, Path] = {}

    def ensure_inbox_dir(self) -> Path:
        if is_reparse_or_symlink(self.inbox_dir):
            raise BadUploadError("reparse_point_rejected")
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        if is_reparse_or_symlink(self.inbox_dir):
            raise BadUploadError("reparse_point_rejected")
        return self.inbox_dir

    def save_uploaded_part(
        self,
        date_str: str,
        temp_path: Path,
        stem: str,
        ext: str,
        orig_name: str,
        size: int,
        sha256_hex: str,
    ) -> dict[str, Any]:
        inbox_root = self.ensure_inbox_dir()
        date_dir = inbox_root / date_str
        if is_reparse_or_symlink(date_dir):
            raise BadUploadError("reparse_point_rejected")
        with self._lock:
            dest = unique_dest_path(date_dir, stem, ext)
            if is_reparse_or_symlink(dest) or not _is_within_dir(dest, inbox_root):
                raise BadUploadError("path_traversal_detected")
            shutil.move(str(temp_path), str(dest))
            rel_path = dest.relative_to(inbox_root).as_posix()
            file_id = _make_inbox_file_id(rel_path)
            self.inbox_file_map[file_id] = dest
            record = {
                "id": file_id,
                "filename": dest.name,
                "orig_name": orig_name,
                "rel_path": rel_path,
                "date_dir": date_str,
                "size": size,
                "sha256": sha256_hex,
                "ext": ext,
                "is_image": ext in INLINE_IMAGE_MIME,
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "download_url": f"/api/download/{file_id}",
            }
            self.upload_records.insert(0, record)
            if len(self.upload_records) > MAX_UPLOAD_RECORDS:
                del self.upload_records[MAX_UPLOAD_RECORDS:]
            return dict(record)

    def add_clipboard_item(self, text: str, source: str, apply_to_host: bool) -> tuple[dict[str, Any], bool]:
        applied = False
        if apply_to_host:
            self.clipboard.set_text(text)
            applied = True
        item = {
            "id": f"cb_{secrets.token_hex(6)}",
            "text": text,
            "length": len(text),
            "source": source,
            "applied": applied,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._lock:
            self.clipboard_history.insert(0, item)
            if len(self.clipboard_history) > MAX_CLIPBOARD_HISTORY:
                del self.clipboard_history[MAX_CLIPBOARD_HISTORY:]
        return dict(item), applied

    def get_clipboard_snapshot(self) -> dict[str, Any]:
        current = self.clipboard.get_text()
        with self._lock:
            history = [dict(x) for x in self.clipboard_history]
        return {"current": current, "history": history}

    def apply_history_item(self, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            found = next((x for x in self.clipboard_history if x["id"] == item_id), None)
        if found is None:
            return None
        self.clipboard.set_text(found["text"])
        with self._lock:
            found["applied"] = True
            return dict(found)

    def add_session_share(self, raw_path: str) -> dict[str, Any]:
        if not raw_path or not isinstance(raw_path, str):
            raise ValueError("empty_path")
        if "\x00" in raw_path:
            raise ValueError("invalid_path")
        parts = re.split(r"[\\/]+", raw_path)
        if any(p == ".." for p in parts):
            raise ValueError("path_traversal_detected")
        target = Path(raw_path)
        if is_reparse_or_symlink(target):
            raise ValueError("reparse_point_rejected")
        if not target.exists() or not target.is_file():
            raise ValueError("file_not_found")
        resolved = target.resolve()
        st = resolved.stat()
        ext = resolved.suffix.lower()
        share_id = f"sh_{secrets.token_hex(6)}"
        with self._lock:
            self.session_shares[share_id] = resolved
        return {
            "id": share_id,
            "name": resolved.name,
            "source": "share",
            "rel_path": resolved.name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "ext": ext,
            "is_image": ext in INLINE_IMAGE_MIME,
            "download_url": f"/api/download/{share_id}",
        }

    def remove_session_share(self, share_id: str) -> bool:
        with self._lock:
            return self.session_shares.pop(share_id, None) is not None

    def list_files(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        new_inbox_map: dict[str, Path] = {}

        with self._lock:
            shares_snapshot = list(self.session_shares.items())

        for share_id, target in shares_snapshot:
            if is_reparse_or_symlink(target) or not target.is_file():
                continue
            try:
                st = target.stat()
            except OSError:
                continue
            ext = target.suffix.lower()
            entries.append(
                {
                    "id": share_id,
                    "name": target.name,
                    "source": "share",
                    "rel_path": target.name,
                    "size": st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "sort_ts": st.st_mtime,
                    "ext": ext,
                    "is_image": ext in INLINE_IMAGE_MIME,
                    "download_url": f"/api/download/{share_id}",
                }
            )

        inbox_items: list[dict[str, Any]] = []
        if self.inbox_dir.is_dir() and not is_reparse_or_symlink(self.inbox_dir):
            inbox_resolved = self.inbox_dir.resolve()
            for dirpath, dirnames, filenames in os.walk(self.inbox_dir):
                dp = Path(dirpath)
                dirnames[:] = [
                    d for d in sorted(dirnames) if not is_reparse_or_symlink(dp / d)
                ]
                for fn in sorted(filenames):
                    fp = dp / fn
                    if is_reparse_or_symlink(fp) or fn.startswith(".tmp_"):
                        continue
                    ext = fp.suffix.lower()
                    if ext not in ALLOWED_UPLOAD_EXTS:
                        continue
                    if not _is_within_dir(fp, inbox_resolved):
                        continue
                    try:
                        rel_path = fp.resolve().relative_to(inbox_resolved).as_posix()
                        st = fp.stat()
                    except (ValueError, OSError):
                        continue
                    file_id = _make_inbox_file_id(rel_path)
                    new_inbox_map[file_id] = fp.resolve()
                    inbox_items.append(
                        {
                            "id": file_id,
                            "name": fp.name,
                            "source": "inbox",
                            "rel_path": rel_path,
                            "size": st.st_size,
                            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                            "sort_ts": st.st_mtime,
                            "ext": ext,
                            "is_image": ext in INLINE_IMAGE_MIME,
                            "download_url": f"/api/download/{file_id}",
                        }
                    )

        inbox_items.sort(key=lambda x: x["sort_ts"], reverse=True)
        inbox_items = inbox_items[:MAX_INBOX_LIST]
        with self._lock:
            self.inbox_file_map = new_inbox_map

        combined = entries + inbox_items
        for item in combined:
            item.pop("sort_ts", None)
        return combined

    def resolve_download_file(self, file_id: str) -> tuple[Path, str] | None:
        if not file_id or _UNSAFE_ID_CHARS_RE.search(file_id):
            raise ValueError("invalid_file_id")

        with self._lock:
            share_target = self.session_shares.get(file_id)
            inbox_target = self.inbox_file_map.get(file_id)

        if share_target is not None:
            if is_reparse_or_symlink(share_target) or not share_target.is_file():
                return None
            return share_target, "share"

        if inbox_target is None:
            self.list_files()
            with self._lock:
                inbox_target = self.inbox_file_map.get(file_id)

        if inbox_target is None:
            return None
        if is_reparse_or_symlink(self.inbox_dir) or is_reparse_or_symlink(inbox_target):
            return None
        if not _is_within_dir(inbox_target, self.inbox_dir) or not inbox_target.is_file():
            return None
        return inbox_target, "inbox"

    def summary_counts(self) -> dict[str, int]:
        files = self.list_files()
        inbox_count = sum(1 for f in files if f["source"] == "inbox")
        share_count = sum(1 for f in files if f["source"] == "share")
        with self._lock:
            cb_count = len(self.clipboard_history)
        return {
            "inbox_count": inbox_count,
            "share_count": share_count,
            "clipboard_count": cb_count,
        }


def parse_and_save_multipart(
    stream: BinaryIO,
    content_type: str,
    content_length: int,
    state: LanDropState,
) -> list[dict[str, Any]]:
    """Stream multipart/form-data uploads directly into inbox/<YYYYMMDD>/ with SHA-256."""
    boundary = _extract_boundary(content_type)
    if content_length <= 0:
        raise BadUploadError("empty_body")

    max_total = min(
        max(state.max_upload_bytes * 20, state.max_upload_bytes + 1_048_576),
        MAX_TOTAL_MULTIPART_CAP,
    )
    reader = _BoundedReader(stream, content_length)
    if content_length > max_total:
        reader.drain_bounded()
        raise UploadTooLargeError("request_too_large")

    inbox_root = state.ensure_inbox_dir()
    date_str = datetime.now().strftime("%Y%m%d")
    date_dir = inbox_root / date_str
    if is_reparse_or_symlink(date_dir):
        raise BadUploadError("reparse_point_rejected")
    date_dir.mkdir(parents=True, exist_ok=True)
    if is_reparse_or_symlink(date_dir):
        raise BadUploadError("reparse_point_rejected")

    open_boundary = b"--" + boundary
    part_marker = b"\r\n--" + boundary
    buf = bytearray()
    mode = "preamble"
    saved: list[dict[str, Any]] = []

    current_fh: BinaryIO | None = None
    current_tmp: Path | None = None
    current_hash: Any = None
    current_size = 0
    current_stem = ""
    current_ext = ""
    current_orig = ""
    discard_part = False

    def cleanup_current() -> None:
        nonlocal current_fh, current_tmp
        if current_fh is not None:
            try:
                current_fh.close()
            except OSError:
                pass
            current_fh = None
        if current_tmp is not None:
            try:
                current_tmp.unlink(missing_ok=True)
            except OSError:
                pass
            current_tmp = None

    def write_part_data(chunk: bytes) -> None:
        nonlocal current_size
        if not chunk or discard_part or current_fh is None:
            return
        current_size += len(chunk)
        if current_size > state.max_upload_bytes:
            cleanup_current()
            raise UploadTooLargeError("file_too_large")
        current_fh.write(chunk)
        current_hash.update(chunk)

    def finalize_part() -> None:
        nonlocal current_fh, current_tmp, current_hash, current_size, discard_part
        if discard_part:
            discard_part = False
            return
        if current_fh is None or current_tmp is None:
            return
        tmp_path = current_tmp
        size_val = current_size
        digest_val = current_hash.hexdigest()
        try:
            current_fh.close()
        finally:
            current_fh = None
        current_tmp = None
        if size_val <= 0:
            tmp_path.unlink(missing_ok=True)
            raise BadUploadError("empty_file")
        record = state.save_uploaded_part(
            date_str=date_str,
            temp_path=tmp_path,
            stem=current_stem,
            ext=current_ext,
            orig_name=current_orig,
            size=size_val,
            sha256_hex=digest_val,
        )
        saved.append(record)
        current_hash = None
        current_size = 0

    def refill() -> bool:
        chunk = reader.read_chunk(STREAM_CHUNK_BYTES)
        if not chunk:
            return False
        buf.extend(chunk)
        return True

    try:
        eof = False
        while mode != "done":
            if mode == "preamble":
                idx = buf.find(open_boundary)
                if idx >= 0:
                    need = idx + len(open_boundary) + 2
                    while len(buf) < need and not eof:
                        if not refill():
                            eof = True
                    if len(buf) < need:
                        raise BadUploadError("truncated_multipart")
                    tail = bytes(buf[idx + len(open_boundary) : need])
                    del buf[:need]
                    if tail == b"--":
                        mode = "done"
                    elif tail == b"\r\n":
                        mode = "headers"
                    else:
                        raise BadUploadError("malformed_boundary")
                else:
                    if len(buf) > len(open_boundary) + 2:
                        del buf[: len(buf) - (len(open_boundary) + 2)]
                    if eof or not refill():
                        raise BadUploadError("missing_opening_boundary")

            elif mode == "headers":
                sep = buf.find(b"\r\n\r\n")
                if sep >= 0:
                    if sep > MAX_PART_HEADER_BYTES:
                        raise BadUploadError("part_header_too_large")
                    raw_hdr = bytes(buf[:sep])
                    del buf[: sep + 4]
                    hdrs = _parse_part_headers(raw_hdr)
                    disp = hdrs.get("content-disposition", "")
                    _, filename = _extract_disposition_info(disp)
                    if filename is None:
                        discard_part = True
                    else:
                        try:
                            stem, ext = validate_and_sanitize_filename(filename)
                        except ValueError as exc:
                            raise BadUploadError(str(exc)) from exc
                        if is_reparse_or_symlink(date_dir):
                            raise BadUploadError("reparse_point_rejected")
                        tmp_name = f".tmp_{secrets.token_hex(8)}.part"
                        tmp_path = date_dir / tmp_name
                        current_fh = tmp_path.open("wb")
                        current_tmp = tmp_path
                        current_hash = hashlib.sha256()
                        current_size = 0
                        current_stem = stem
                        current_ext = ext
                        current_orig = filename
                        discard_part = False
                    mode = "body"
                else:
                    if len(buf) > MAX_PART_HEADER_BYTES:
                        raise BadUploadError("part_header_too_large")
                    if eof or not refill():
                        raise BadUploadError("truncated_headers")

            elif mode == "body":
                idx = buf.find(part_marker)
                if idx >= 0:
                    need = idx + len(part_marker) + 2
                    while len(buf) < need and not eof:
                        if not refill():
                            eof = True
                    if len(buf) < need:
                        raise BadUploadError("truncated_multipart")
                    write_part_data(bytes(buf[:idx]))
                    tail = bytes(buf[idx + len(part_marker) : need])
                    del buf[:need]
                    finalize_part()
                    if tail == b"--":
                        mode = "done"
                    elif tail == b"\r\n":
                        mode = "headers"
                    else:
                        raise BadUploadError("malformed_boundary")
                else:
                    safe_len = len(buf) - (len(part_marker) + 2)
                    if safe_len > 0:
                        write_part_data(bytes(buf[:safe_len]))
                        del buf[:safe_len]
                    if eof or not refill():
                        raise BadUploadError("truncated_multipart")
    except (UploadTooLargeError, BadUploadError):
        cleanup_current()
        reader.drain_bounded()
        raise
    except Exception:
        cleanup_current()
        reader.drain_bounded()
        raise

    if not saved:
        raise BadUploadError("no_files_uploaded")
    return saved


class LanDropHTTPServer(ThreadingHTTPServer):
    """Multi-threaded LAN-Drop HTTP server with clean shutdown support."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        state: LanDropState,
    ) -> None:
        self.state = state
        super().__init__(server_address, handler_class)


class LanDropRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler enforcing IP allowlist, 48-char token auth, and loopback-only host controls."""

    protocol_version = "HTTP/1.1"
    server: LanDropHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _get_client_ip(self) -> str:
        return self.client_address[0] if self.client_address else ""

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.wfile.flush()

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8", extra_headers)

    def _send_session_cookie_value(self) -> str:
        return f"{SESSION_COOKIE_NAME}={self.server.state.token}; HttpOnly; SameSite=Strict; Path=/"

    def _is_authenticated(self) -> tuple[bool, bool]:
        """Return (authenticated, via_header)."""
        expected = self.server.state.token
        hdr_tok = self.headers.get(TOKEN_HEADER_NAME)
        if hdr_tok and verify_token(hdr_tok.strip(), expected):
            return True, True
        cookie_tok = _parse_cookie_value(self.headers.get("Cookie"), SESSION_COOKIE_NAME)
        if cookie_tok and verify_token(cookie_tok, expected):
            return True, False
        return False, False

    def _check_csrf_same_origin(self, via_header: bool) -> bool:
        if via_header:
            return True
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        parsed = urlsplit(origin)
        if not host or parsed.netloc.lower() != host:
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ValueError("missing_content_length")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("invalid_content_length") from exc
        if length < 0 or length > MAX_JSON_BODY:
            raise ValueError("payload_too_large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("json_object_required")
        return data

    def _check_ip_gate(self) -> str | None:
        client_ip = self._get_client_ip()
        if not is_ip_allowed(client_ip, self.server.state.allowed_networks):
            self.close_connection = True
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden_ip"})
            return None
        return client_ip

    def _serve_ui_file(
        self,
        filename: str,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        target = _UI_DIR / filename
        if is_reparse_or_symlink(target) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "asset_not_found"})
            return
        body = target.read_bytes()
        self._send_bytes(HTTPStatus.OK, body, content_type, extra_headers)

    def do_GET(self) -> None:  # noqa: N802
        client_ip = self._check_ip_gate()
        if client_ip is None:
            return

        parsed = urlsplit(self.path)
        route = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        # Public minimal health check (zero token, zero IP, zero username)
        if route == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "port": self.server.server_port})
            return

        # Vector icon is safe to serve to allowed LAN clients without session cookie
        if route in ("/assets/favicon.svg", "/favicon.ico"):
            self._serve_ui_file("favicon.svg", "image/svg+xml; charset=utf-8")
            return

        # Host control console is strictly loopback-only
        if route == "/host":
            if not is_loopback_ip(client_ip):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback_only"})
                return
            self._serve_ui_file(
                "host.html",
                "text/html; charset=utf-8",
                extra_headers={
                    "Set-Cookie": self._send_session_cookie_value(),
                    "Referrer-Policy": "no-referrer",
                },
            )
            return

        # Pairing URL token exchange -> HttpOnly SameSite=Strict cookie + 302 strip
        if route == "/" and "t" in query:
            cand = query["t"][0] if query["t"] else ""
            if not verify_token(cand, self.server.state.token):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "invalid_token"})
                return
            self._send_bytes(
                HTTPStatus.FOUND,
                b"",
                "text/plain; charset=utf-8",
                extra_headers={
                    "Location": "/",
                    "Set-Cookie": self._send_session_cookie_value(),
                    "Referrer-Policy": "no-referrer",
                },
            )
            return

        authed, _ = self._is_authenticated()
        if not authed:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return

        if route == "/":
            self._serve_ui_file(
                "mobile.html",
                "text/html; charset=utf-8",
                extra_headers={"Referrer-Policy": "no-referrer"},
            )
            return

        if route.startswith("/assets/"):
            asset_name = route[len("/assets/") :]
            if asset_name not in _ALLOWED_ASSETS:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not_found"})
                return
            self._serve_ui_file(asset_name, _ALLOWED_ASSETS[asset_name])
            return

        if route == "/api/status":
            counts = self.server.state.summary_counts()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "port": self.server.server_port,
                    "lan_ip": self.server.state.lan_ip,
                    "inbox_count": counts["inbox_count"],
                    "share_count": counts["share_count"],
                    "clipboard_count": counts["clipboard_count"],
                    "max_upload_mb": round(self.server.state.max_upload_bytes / (1024 * 1024), 2),
                    "allowed_exts": sorted(ALLOWED_UPLOAD_EXTS),
                },
            )
            return

        if route == "/api/host-info":
            if not is_loopback_ip(client_ip):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback_only"})
                return
            state = self.server.state
            pair_url = f"http://{state.lan_ip}:{self.server.server_port}/?t={state.token}"
            qr_svg = qr_pure.render_qr_svg(
                pair_url,
                ecc="M",
                border=4,
                dark_color="#121826",
                light_color="#f8fafc",
                title="LAN-Drop Pairing QR",
            )
            with state._lock:  # noqa: SLF001
                uploads = [dict(x) for x in state.upload_records]
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "port": self.server.server_port,
                    "lan_ip": state.lan_ip,
                    "pair_url": pair_url,
                    "qr_svg": qr_svg,
                    "inbox_dir": str(state.inbox_dir),
                    "allowed_cidrs": list(state.allowed_cidrs),
                    "max_upload_mb": round(state.max_upload_bytes / (1024 * 1024), 2),
                    "uploads": uploads,
                },
            )
            return

        if route == "/api/files":
            files = self.server.state.list_files()
            self._send_json(HTTPStatus.OK, {"ok": True, "files": files})
            return

        if route == "/api/clipboard":
            try:
                snap = self.server.state.get_clipboard_snapshot()
            except OSError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"clipboard_read_failed: {exc}"},
                )
                return
            self._send_json(HTTPStatus.OK, {"ok": True, **snap})
            return

        if route.startswith("/api/download/"):
            raw_id = route[len("/api/download/") :]
            if not raw_id or _UNSAFE_ID_CHARS_RE.search(raw_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_file_id"})
                return
            try:
                resolved = self.server.state.resolve_download_file(unquote(raw_id))
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_file_id"})
                return
            if resolved is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "file_not_found"})
                return
            target, _ = resolved
            ext = target.suffix.lower()
            inline_req = query.get("inline", ["0"])[0] == "1"
            if inline_req and ext in INLINE_IMAGE_MIME:
                ctype = INLINE_IMAGE_MIME[ext]
                disp_kind = "inline"
            else:
                guessed, _ = mimetypes.guess_type(target.name)
                ctype = guessed or "application/octet-stream"
                disp_kind = "attachment"
            try:
                file_size = target.stat().st_size
                with target.open("rb") as fh:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(file_size))
                    self.send_header(
                        "Content-Disposition",
                        _format_content_disposition(disp_kind, target.name),
                    )
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while True:
                        chunk = fh.read(STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "file_read_failed"})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        client_ip = self._check_ip_gate()
        if client_ip is None:
            return

        authed, via_header = self._is_authenticated()
        if not authed:
            self.close_connection = True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return
        if not self._check_csrf_same_origin(via_header):
            self.close_connection = True
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "origin_mismatch"})
            return

        route = urlsplit(self.path).path

        if route == "/api/upload":
            raw_len = self.headers.get("Content-Length")
            try:
                content_length = int(raw_len) if raw_len is not None else -1
            except ValueError:
                content_length = -1
            if content_length <= 0:
                self.close_connection = True
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "missing_content_length"})
                return
            ctype = self.headers.get("Content-Type", "")
            try:
                saved = parse_and_save_multipart(self.rfile, ctype, content_length, self.server.state)
            except UploadTooLargeError as exc:
                self.close_connection = True
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": str(exc)},
                )
                return
            except BadUploadError as exc:
                self.close_connection = True
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "saved": saved})
            return

        if route == "/api/clipboard":
            try:
                body = self._read_json_body()
            except ValueError as exc:
                status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE if str(exc) == "payload_too_large" else HTTPStatus.BAD_REQUEST
                self._send_json(status, {"ok": False, "error": str(exc)})
                return
            text = body.get("text")
            if not isinstance(text, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "text_required"})
                return
            if len(text) > MAX_CLIPBOARD_CHARS:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": "text_too_long"},
                )
                return
            apply_to_host = bool(body.get("apply_to_host", True))
            source = "host" if body.get("source") == "host" and is_loopback_ip(client_ip) else "phone"
            try:
                item, applied = self.server.state.add_clipboard_item(text, source, apply_to_host)
            except OSError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"clipboard_write_failed: {exc}"},
                )
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "item": item, "applied": applied})
            return

        if route == "/api/clipboard/apply":
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            item_id = body.get("id")
            if not isinstance(item_id, str) or not item_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "id_required"})
                return
            try:
                item = self.server.state.apply_history_item(item_id)
            except OSError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"clipboard_write_failed: {exc}"},
                )
                return
            if item is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "history_item_not_found"})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "item": item, "applied": True})
            return

        if route == "/api/shares/add":
            if not is_loopback_ip(client_ip):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback_only"})
                return
            try:
                body = self._read_json_body()
                raw_path = body.get("path", "")
                if not isinstance(raw_path, str):
                    raise ValueError("path_required")
                entry = self.server.state.add_session_share(raw_path)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "file": entry})
            return

        if route == "/api/shares/remove":
            if not is_loopback_ip(client_ip):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback_only"})
                return
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            share_id = body.get("id", "")
            if not isinstance(share_id, str) or not share_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "id_required"})
                return
            removed = self.server.state.remove_session_share(share_id)
            if not removed:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "share_not_found"})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "id": share_id})
            return

        if route == "/api/shutdown":
            if not is_loopback_ip(client_ip):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback_only"})
                return
            self.close_connection = True
            self._send_json(HTTPStatus.OK, {"ok": True, "shutting_down": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not_found"})

    def do_DELETE(self) -> None:  # noqa: N802
        client_ip = self._check_ip_gate()
        if client_ip is None:
            return
        authed, via_header = self._is_authenticated()
        if not authed:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return
        if not self._check_csrf_same_origin(via_header):
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "origin_mismatch"})
            return
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"ok": False, "error": "method_not_allowed"})


def create_server(
    *,
    host: str = DEFAULT_BIND,
    port: int = DEFAULT_PORT,
    inbox_dir: Path | None = None,
    allowed_cidrs: tuple[str, ...] | list[str] | None = None,
    lan_ip: str | None = None,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    token: str | None = None,
    clipboard: clipboard_win32.ClipboardBackend | None = None,
    handler_class: type[LanDropRequestHandler] = LanDropRequestHandler,
) -> LanDropHTTPServer:
    resolved_inbox = resolve_default_inbox(str(inbox_dir) if inbox_dir is not None else None)
    resolved_cidrs = resolve_allowed_cidrs(allowed_cidrs) if allowed_cidrs is not None else detect_local_private_cidrs()
    state = LanDropState(
        inbox_dir=resolved_inbox,
        allowed_cidrs=resolved_cidrs,
        lan_ip=lan_ip,
        max_upload_bytes=max_upload_bytes,
        token=token,
        clipboard=clipboard,
    )
    return LanDropHTTPServer((host, port), handler_class, state)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="LAN-Drop local original-photo & clipboard server")
    parser.add_argument("--host", default=DEFAULT_BIND)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--inbox",
        default=None,
        help="Inbox directory for uploaded files (default: LANDROP_INBOX env or ./inbox)",
    )
    parser.add_argument(
        "--allow-cidr",
        action="append",
        dest="allow_cidrs",
        help="Allowed client LAN IP CIDR (repeatable; keeps loopback enabled and tightens RFC 1918 auto-detection)",
    )
    parser.add_argument("--lan-ip", default=None)
    parser.add_argument("--max-upload-mb", type=float, default=80.0)
    args = parser.parse_args(argv)

    inbox_path = resolve_default_inbox(args.inbox)
    cidrs = resolve_allowed_cidrs(args.allow_cidrs)
    max_bytes = max(1024, int(args.max_upload_mb * 1024 * 1024))
    server = create_server(
        host=args.host,
        port=args.port,
        inbox_dir=inbox_path,
        allowed_cidrs=cidrs,
        lan_ip=args.lan_ip,
        max_upload_bytes=max_bytes,
    )
    try:
        server.state.ensure_inbox_dir()
        if sys.stdout is not None and not sys.stdout.closed:
            print(
                f"[LAN-Drop] listening on {args.host}:{server.server_port} | "
                f"host=http://127.0.0.1:{server.server_port}/host | "
                f"lan_ip={server.state.lan_ip} | inbox={server.state.inbox_dir} | "
                f"allow={','.join(server.state.allowed_cidrs)}",
                flush=True,
            )
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
