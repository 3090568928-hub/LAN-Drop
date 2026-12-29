# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-29

First public release.

### Added
- `qr_pure.py`: hand-written pure Python 3.12 ISO/IEC 18004 QR code encoder (Byte Mode,
  versions 1..10, ECC L/M, GF(256) Reed-Solomon, all 8 masks with N1..N4 penalty scoring)
  and compact inline SVG renderer with zero third-party dependencies.
- `lan_drop_server.py`: multi-threaded LAN-only HTTP server with ephemeral 48-character
  URL-safe pairing token, constant-time `hmac.compare_digest` verification, `HttpOnly;
  SameSite=Strict` cookie exchange with query-string stripping, CSRF same-origin checks,
  automatic RFC 1918 private-subnet allowlist (tightenable via `--allow-cidr`), streaming
  multipart/form-data uploads with SHA-256 checksums, path-traversal and Windows
  reparse-point/symlink guards, loopback-only host console and file sharing, and graceful
  shutdown.
- `clipboard_win32.py`: pure `ctypes` Win32 `CF_UNICODETEXT` clipboard adapter with lazy
  `wintypes` import and `MemoryClipboard` fallback for POSIX/CI environments.
- `launch_lan_drop.py` & `launch_lan_drop.cmd`: cross-platform on-demand launcher with
  health-check polling, isolated Edge/Chrome/Chromium `--app` window, and `LANDROP_INBOX`
  / `--allow-cidr` pass-through (zero `.vbs` required).
- `ui/`: deep slate-blue (`#121826` / `#1a2234` / `#38bdf8`) responsive host and mobile
  web UI with inline vector `favicon.svg`, zero external URLs, zero polling intervals.
- `tests/`: offline unit & integration tests (QR independent decoder + RS syndrome check,
  auth/cookie/CSRF/IP-gate, streaming upload/dedup/limits, reparse rejection, clipboard,
  file shares, config env/CIDR precedence, UI hygiene, and privacy/binary gate).
- `.github/workflows/ci.yml`: Windows and Ubuntu Python 3.12 CI running byte-compilation
  and the full offline test suite.
