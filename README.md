# LAN-Drop

**Zero-app, zero-dependency LAN original-photo uploader & bidirectional clipboard server.**
**零 App 安装 · 纯 Python 标准库手写二维码 · 局域网原图无压缩直传 + 双向剪贴板。**

![platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-0078d4)
![python](https://img.shields.io/badge/python-3.12%2B-3776ab)
![deps](https://img.shields.io/badge/dependencies-zero%20(stdlib%20only)-34d399)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

Repository: <https://github.com/3090568928-hub/LAN-Drop>

English | [中文](#中文说明)

---

## Why LAN-Drop?

Moving full-resolution photos, RAW shots (`.cr2`, `.dng`, `.heic`), or snippets from a phone
to a workstation usually forces an ugly compromise:

| Approach | What goes wrong |
| --- | --- |
| Chat apps / cloud drives | Re-compresses photos, needs internet upload/download, slow round-trip |
| USB cable | Cables, drivers, MTP glitches, no quick clipboard sync |
| Heavy third-party transfer apps | Requires installing apps on both devices, background daemons, ads |

**LAN-Drop** runs on demand using **only Python 3.12's standard library**:

* **Zero app installation** on your phone — scan the QR code with the stock camera and use the mobile web UI.
* **Hand-written pure-Python QR encoder** (`qr_pure.py`) implementing ISO/IEC 18004 Byte Mode (versions 1–10, ECC L/M, GF(256) Reed-Solomon, 8-mask penalty scoring) and compact inline SVG rendering — zero `qrcode` / `Pillow` dependency.
* **Lossless original-byte LAN upload** — streams `multipart/form-data` straight to `<inbox>/<YYYYMMDD>/` with per-file SHA-256 verification and automatic collision numbering (`.jpg`, `.jpeg`, `.png`, `.webp`, `.heic`, `.cr2`, `.dng`).
* **Bidirectional clipboard** — pure `ctypes` Win32 `CF_UNICODETEXT` adapter on Windows (lazy `wintypes` import, clean in-memory fallback on Linux/macOS) with 50-item history and one-tap write-back.
* **48-character ephemeral pairing token** — generated per launch with `secrets.token_urlsafe(36)`, compared in constant time (`hmac.compare_digest`), exchanged for an `HttpOnly; SameSite=Strict` cookie with query-string stripping (`302` redirect + `Referrer-Policy: no-referrer`).
* **Zero idle footprint** — click **Close Service** in the host console when done; nothing stays resident.

## Architecture

```mermaid
flowchart LR
    phone["Phone browser (same Wi-Fi)"] -- "Scan QR / GET /?t=48-char-token" --> srv["lan_drop_server.py (HTTP/1.1, port 8803)"]
    srv -- "302 + HttpOnly SameSite=Strict cookie" --> phone
    phone -- "POST /api/upload (streaming multipart)" --> inbox["inbox/YYYYMMDD/ (SHA-256 verified)"]
    phone <--> |"GET / POST /api/clipboard"| clip["clipboard_win32.py (ctypes Win32 / Memory fallback)"]
    host["Host console (/host, loopback-only)"] -- "GET /api/host-info" --> qr["qr_pure.py (ISO/IEC 18004 SVG)"]
    host -- "POST /api/shares/add & /api/shutdown" --> srv
    gate["IP allowlist (loopback + auto RFC 1918 / --allow-cidr)"] -. "enforces on every request" .-> srv
```

## Quick Start

**1. Clone the repository** (Python 3.12+, zero `pip install` needed):

```bash
git clone https://github.com/3090568928-hub/LAN-Drop.git
cd LAN-Drop
```

**2. Launch the server and host console**

- **Windows (no lingering console window):** double-click `launch_lan_drop.cmd` or run:
  ```powershell
  pythonw launch_lan_drop.py
  ```
- **Cross-platform CLI (Linux / macOS / Windows):**
  ```bash
  python lan_drop_server.py
  ```
  Then open `http://127.0.0.1:8803/host` on the host machine and scan the QR code from a phone on the same Wi-Fi network.

## Configuration

| Option / Env Var | Default | Description |
| --- | --- | --- |
| `--port` | `8803` | TCP listening port |
| `--host` | `0.0.0.0` | Bind address |
| `--inbox <dir>` | `LANDROP_INBOX` or `./inbox` | Destination folder for uploaded files (organized into `YYYYMMDD/`) |
| `LANDROP_INBOX` | unset (`./inbox`) | Environment variable overriding the default inbox path |
| `--allow-cidr <cidr>` | Auto-detected local RFC 1918 supernet(s) + loopback | Repeatable flag to tighten allowed client LAN subnets (loopback always stays enabled for `/host`) |
| `--lan-ip <ip>` | Auto-detected RFC 1918 IPv4 | Override the IP encoded inside the pairing QR code |
| `--max-upload-mb <n>` | `80.0` | Maximum size per uploaded file in MiB |

Examples:

```bash
# Custom inbox and tight /24 LAN allowlist
python lan_drop_server.py --inbox ./received --allow-cidr 192.168.10.0/24

# Environment variable override
LANDROP_INBOX=/data/photos python lan_drop_server.py --port 8810

# Launcher with pass-through options (headless server only)
python launch_lan_drop.py --no-open --inbox ./received --allow-cidr 10.0.0.0/24
```

## Security Model

- **IP allowlist on every request:** automatically detects active local RFC 1918 interface(s) (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and includes loopback (`127.0.0.1/32`, `::1/128`); falls back to all RFC 1918 ranges when offline. Public IPs receive `403`. Use `--allow-cidr` to tighten further (e.g. a single `/24`).
- **Loopback-only control plane:** `/host`, `/api/host-info`, `/api/shares/add`, `/api/shares/remove`, and `/api/shutdown` strictly reject non-loopback peers with `403`.
- **Token & session hygiene:** per-launch 48-char URL-safe token (`secrets.token_urlsafe(36)`), constant-time comparison (`hmac.compare_digest`), `HttpOnly; SameSite=Strict` cookie exchange stripping `?t=` via `302`, `Referrer-Policy: no-referrer`, same-origin `Origin` CSRF check for cookie-authenticated `POST` requests.
- **Minimal `/health`:** returns only `{"ok": true, "port": <port>}` with zero token or host metadata.
- **Upload & path hardening:** strict extension allowlist, filename sanitization (blocks `..`, `/`, `\`, `:`, NUL, and Windows reserved names `CON`/`NUL`/`COM1`..), streaming write to `.tmp_*.part` with cleanup on error/oversize, SHA-256 checksum, and symlink / Windows reparse-point rejection.
- **Static UI hygiene:** zero external URLs, zero `setInterval` polling, deep slate-blue theme (`#121826` / `#1a2234` / `#38bdf8`).

## API Endpoints

| Method | Path | Access | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | Allowed LAN | Minimal health check (`{"ok": true, "port": ...}`) |
| `GET` | `/assets/favicon.svg`, `/favicon.ico` | Allowed LAN | Vector SVG app icon |
| `GET` | `/host` | Loopback only | Host console (sets session cookie) |
| `GET` | `/?t=<token>` | Allowed LAN | Token exchange (`302` -> `/`, strips query string) |
| `GET` | `/` | Authenticated | Mobile web UI |
| `GET` | `/api/status` | Authenticated | Counts, upload limit, allowed extensions |
| `GET` | `/api/host-info` | Loopback + Auth | Pairing URL, inline SVG QR code, recent uploads |
| `POST` | `/api/upload` | Authenticated | Streaming multipart upload (returns SHA-256 receipts) |
| `GET` | `/api/files` | Authenticated | List shared files and inbox files |
| `GET` | `/api/download/<id>` | Authenticated | Stream file download (`?inline=1` for image preview) |
| `GET` | `/api/clipboard` | Authenticated | Read host clipboard and sync history |
| `POST` | `/api/clipboard` | Authenticated | Push text to history (optionally write host clipboard) |
| `POST` | `/api/clipboard/apply` | Authenticated | Re-apply a history item to the host clipboard |
| `POST` | `/api/shares/add` | Loopback + Auth | Expose a specific local file for phone download |
| `POST` | `/api/shares/remove` | Loopback + Auth | Remove a session share entry |
| `POST` | `/api/shutdown` | Loopback + Auth | Gracefully stop the server |

## Tests & CI

Offline unit and integration tests cover QR encoding + independent decoding with GF(256) RS syndrome verification, token/cookie/CSRF/IP allowlisting, streaming multipart uploads, SHA-256 verification, reparse-point blocking, clipboard sync, file shares, config env/CIDR precedence, UI hygiene, and a privacy/binary gate.

```bash
python -B -m compileall -q lan_drop_server.py launch_lan_drop.py qr_pure.py clipboard_win32.py tests
python -B -m unittest discover -s tests -v
```

GitHub Actions (`.github/workflows/ci.yml`) runs this suite on both `windows-latest` and `ubuntu-latest` with Python 3.12.

---

## 中文说明

### 痛点与定位

手机往电脑传原图、RAW（`.cr2` / `.dng` / `.heic`）或临时链接文本时，常见方案各有短板：

| 方案 | 问题 |
| --- | --- |
| 聊天软件 / 网盘 | 压缩画质、绕行外网上传下载、慢且耗流量 |
| USB 数据线 | 找线麻烦、MTP 容易断连、无法顺手同步剪贴板 |
| 重型第三方快传 App | 双端装软件、后台常驻、广告与账号绑定 |

**LAN-Drop** 只用 **Python 3.12 标准库**，随开随用、零外部依赖：

* **零 App 安装**：手机自带相机扫二维码即可打开移动端网页；
* **纯 Python 手写二维码**（`qr_pure.py`）：完整实现 ISO/IEC 18004 Byte Mode（版本 1–10、纠错级别 L/M、GF(256) Reed-Solomon、8 掩码 N1–N4 罚分优选）并输出紧凑内联 SVG；
* **局域网原图无压缩直传**：流式解析 `multipart/form-data`，原字节写入 `<inbox>/<YYYYMMDD>/`，逐文件计算 SHA-256 并自动重命名防覆盖；
* **双向剪贴板**：Windows 走纯 `ctypes` Win32 `CF_UNICODETEXT`（按需懒加载 `wintypes`），Linux/macOS 自动回退内存剪贴板，带 50 条历史记录与一键写回；
* **48 位一次性令牌**：每次启动随机生成（`secrets.token_urlsafe(36)`），`hmac.compare_digest` 常量时间校验，扫码后 302 剥离 query 换取 `HttpOnly; SameSite=Strict` 会话 Cookie；
* **关窗即退、零常驻**：在电脑端控制面板点击「关闭服务」即刻释放端口。

### 快速开始

1. **克隆仓库**（需要 Python 3.12+，无需 `pip install`）：
   ```bash
   git clone https://github.com/3090568928-hub/LAN-Drop.git
   cd LAN-Drop
   ```
2. **启动服务**：
   - **Windows 无黑框启动**：双击 `launch_lan_drop.cmd` 或运行 `pythonw launch_lan_drop.py`（自动拉起服务并打开独立 Edge/Chrome 应用窗口）；
   - **跨平台命令行启动**：运行 `python lan_drop_server.py`，本机浏览器打开 `http://127.0.0.1:8803/host` 扫码即可。

### 常用参数与环境变量

- 默认收件箱为 `./inbox`，可通过 `--inbox <目录>` 或环境变量 `LANDROP_INBOX` 覆盖；
- 默认局域网白名单自动检测本机所属 RFC 1918 私有网段（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`）并保留回环地址，支持通过 `--allow-cidr <CIDR>`（可重复传参）进一步收紧至指定子网（如 `192.168.10.0/24`）；
- `--max-upload-mb` 可调整单张上传上限（默认 `80.0` MB）；
- `--lan-ip` 可在多网卡环境下显式指定二维码使用的局域网 IPv4。

### 安全与隐私边界

- 全部接口受 IP 白名单门禁保护，公网 IP 直接返回 `403`；
- `/host`、`/api/host-info`、`/api/shares/*`、`/api/shutdown` 仅限本机回环访问；
- 上传严格校验扩展名白名单、拒绝路径穿越与 Windows 保留名、拒绝符号链接/重解析点；
- `/health` 仅返回 `{"ok": true, "port": <port>}`，绝不泄露令牌或本机信息；
- 内置隐私门禁单测（`tests/test_privacy.py`），确保开源树不含私人路径、主机名、私有网段或二进制/高危脚本容器。

### 许可证

MIT — 详见 [LICENSE](LICENSE)。
