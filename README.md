# 局域网原图直传与双向剪贴板（LAN-Drop）

> 零第三方依赖、手机扫码即用、按需运行零常驻的局域网无压缩原图上传与双向剪贴板同步服务。

[![CI](https://github.com/3090568928-hub/LAN-Drop/actions/workflows/ci.yml/badge.svg)](https://github.com/3090568928-hub/LAN-Drop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/badge/release-v1.0.0-2563eb)](CHANGELOG.md)
[![Runtime](https://img.shields.io/badge/python-3.12%2B%20%7C%20Zero%20Deps-0f766e)](lan_drop_server.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-475569)](LICENSE)

在手机与电脑之间传输无压缩原图、RAW 样片（`.cr2`、`.dng`、`.heic`）或临时文本片段时，聊天软件与网盘会二次压缩并绕行公网，数据线受限于驱动与连接稳定性，重型快传应用则要求双端装包与常驻后台。LAN-Drop 仅依赖 Python `3.12+` 标准库，自带手写 ISO/IEC 18004 二维码编码器，手机系统相机扫码即可在同局域网内完成原字节流式上传与双向剪贴板同步。

## 目录导航

- [系统架构](#系统架构)
- [核心功能与实现原理](#核心功能与实现原理)
- [安装、配置与完整 CLI 速查](#安装配置与完整-cli-速查)
- [HTTP API 与安全模型](#http-api-与安全模型)
- [项目目录结构](#项目目录结构)
- [离线测试与验证](#离线测试与验证)
- [常见问题与排障](#常见问题与排障)
- [开源协议与英文摘要](#开源协议与英文摘要)

---

## 系统架构

### 常见传输方案对比

| 传输方式 | 主要局限 |
| :--- | :--- |
| 聊天软件 / 云盘转发 | 易触发图片二次压缩，需绕行公网上下行，往返耗时较高 |
| USB 数据线 | 依赖驱动与线缆稳定性，无法便捷同步双向剪贴板 |
| 重型第三方快传应用 | 要求手机与电脑双端安装应用，常驻后台进程或含广告 |

```mermaid
flowchart LR
    Phone["手机浏览器 (同局域网 Wi-Fi)"] -->|"扫码 GET /?t=48位令牌"| Srv["lan_drop_server.py (HTTP/1.1 :8803)"]
    Srv -->|"302 + HttpOnly Cookie 剥离参数"| Phone
    Phone -->|"POST /api/upload (流式 multipart)"| Inbox["inbox/YYYYMMDD/ (SHA-256 校验落盘)"]
    Phone <-->|"GET / POST /api/clipboard"| Clip["clipboard_win32.py (Win32 / 内存回退)"]
    Host["主机控制台 (/host, 仅回环)"] -->|"GET /api/host-info"| QR["qr_pure.py (ISO/IEC 18004 内联 SVG)"]
    Host -->|"共享文件 / POST /api/shutdown"| Srv
    Gate["IP 白名单 (回环 + 本机私有网段 / --allow-cidr)"] -.->|"全请求拦截"| Srv
```

---

## 核心功能与实现原理

| 模块 | 文件 | 核心能力与技术细节 |
| :--- | :--- | :--- |
| **纯标准库二维码** | `qr_pure.py` | 手写 ISO/IEC 18004 Byte Mode 编码器，覆盖版本 `1–10`、纠错等级 `L/M`、`GF(256)` Reed-Solomon 校验与全部 `8` 组掩码罚分优选，直接输出紧凑内联 SVG，零 `qrcode`/`Pillow` 依赖。 |
| **无压缩原字节上传** | `lan_drop_server.py` | `multipart/form-data` 流式写入 `.tmp_*.part` 后原子转正至 `<inbox>/<YYYYMMDD>/`，逐文件计算 SHA-256 并自动重名编号；白名单覆盖 `.jpg`、`.jpeg`、`.png`、`.webp`、`.heic`、`.cr2`、`.dng`；默认单文件上限 `80 MiB`、整包上限 `512 MiB`。 |
| **双向剪贴板同步** | `clipboard_win32.py` | Windows 通过纯 `ctypes` 调用 Win32 `CF_UNICODETEXT`（懒加载 `wintypes`）；Linux / macOS 自动切换 `MemoryClipboard` 内存后端；保留 `50` 条历史记录并支持单条写回（单次上限 `500,000` 字符）。 |
| **会话文件共享** | `lan_drop_server.py` | 主机控制台可临时添加指定本机文件供手机高速下载（`/api/shares/add`），关闭服务即清空。 |
| **无窗口按需启动** | `launch_lan_drop.py` / `.cmd` | 自动探活端口、调用 `pythonw` 拉起服务并在独立浏览器窗口打开 `/host`，点击「关闭服务」即刻释放端口，零常驻。 |

### 允许上传格式与容量边界

| 参数 / 常量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| 允许扩展名 | `.jpg` `.jpeg` `.png` `.webp` `.heic` `.cr2` `.dng` | 白名单过滤，拦截可执行文件与脚本 |
| `DEFAULT_MAX_UPLOAD_BYTES` | `80 MiB` | 单文件流式上传上限（可由 `--max-upload-mb` 调整） |
| `MAX_TOTAL_MULTIPART_CAP` | `512 MiB` | 单次 multipart 请求总上限 |
| `MAX_CLIPBOARD_CHARS` | `500,000` | 单次剪贴板推送最大字符数 |
| `MAX_CLIPBOARD_HISTORY` | `50` | 内存历史记录条数上限 |
| `MAX_UPLOAD_RECORDS` / `MAX_INBOX_LIST` | `100` / `200` | 近期上传回执与列表展示上限 |
| `MAX_JSON_BODY` / `MAX_PART_HEADER_BYTES` / `MAX_DRAIN_BYTES` | `2 MiB` / `16 KiB` / `4 MiB` | 防御超大 JSON、畸形请求头与拒绝连接时阻塞排空 |

### 二维码与局域网发现说明

- 服务启动后在 `/host` 控制台渲染的二维码内嵌本机活跃私有 IPv4 与 `48` 位随机会话令牌；手机扫码访问 `GET /?t=<token>` 后立即触发 `302` 重定向剥离查询参数并写入 `HttpOnly; SameSite=Strict` Cookie，避免令牌滞留于浏览器历史或日志中。
- 当主机同时连接虚拟网卡、VPN 或多块物理网卡时，可通过 `--lan-ip` 显式指定供手机访问的局域网地址，并配合 `--allow-cidr` 将访问范围收敛至单一子网。

---

## 安装、配置与完整 CLI 速查

### 启动方式（零 `pip install`）

需要 Python `3.12+`：

```bash
git clone https://github.com/3090568928-hub/LAN-Drop.git
cd LAN-Drop

# 跨平台启动（默认监听 8803 端口）
python lan_drop_server.py

# Windows 无控制台窗口启动
pythonw launch_lan_drop.py
# 或双击 launch_lan_drop.cmd
```

启动后在本机浏览器打开 `http://127.0.0.1:8803/host`，用同一局域网手机相机扫描页面二维码即可配对连接。

### 服务端与启动器参数表

| 入口 | 参数 / 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `lan_drop_server.py` | `--port <int>` | `8803` | HTTP 监听端口 |
| `lan_drop_server.py` | `--host <addr>` | `0.0.0.0` | 绑定地址（由请求层 IP 白名单严格拦截） |
| `lan_drop_server.py` | `--inbox <dir>` / `LANDROP_INBOX` | `./inbox` | 上传文件保存目录（按 `YYYYMMDD/` 归档） |
| `lan_drop_server.py` | `--allow-cidr <cidr>` | 自动探测本机私有网段 + 回环 | 可重复传参，用于收紧允许访问的局域网子网（回环始终保留） |
| `lan_drop_server.py` | `--lan-ip <ip>` | 自动探测本机私有 IPv4 | 覆盖写入配对二维码的局域网地址 |
| `lan_drop_server.py` | `--max-upload-mb <float>` | `80.0` | 单个上传文件体积上限（MiB） |
| `launch_lan_drop.py` | `--browser` / `--profile-dir` / `--log-file` | 自动 | 浏览器可执行文件、独立配置目录与日志路径 |
| `launch_lan_drop.py` | `--timeout <float>` / `--ensure-only` / `--no-open` | `15.0` / 关 / 关 | 就绪探活超时、仅确保运行与不弹出窗口（另透传上述服务端参数） |

### 典型实战命令

```bash
# 自定义收件目录并收紧至指定子网（以 RFC-5737 文档网段为例，实机请替换为本机局域网段）
python lan_drop_server.py --inbox ./received --allow-cidr 192.0.2.0/24

# 通过环境变量覆盖默认收件目录与端口
LANDROP_INBOX=/data/photos python lan_drop_server.py --port 8810

# 无头模式启动并透传参数
python launch_lan_drop.py --no-open --inbox ./received --max-upload-mb 120
```

---

## HTTP API 与安全模型

### 全部 API 端点

| 方法 | 路径 | 访问范围 | 说明 |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | 允许网段 | 最小健康探活（仅返回 `{"ok": true, "port": <port>}`） |
| `GET` | `/assets/favicon.svg`, `/favicon.ico` | 允许网段 | 矢量 SVG 图标 |
| `GET` | `/host` | 仅限回环 | 主机控制台（下发会话 Cookie） |
| `GET` | `/?t=<token>` | 允许网段 | 令牌交换（`302` 重定向至 `/` 剥离查询参数） |
| `GET` | `/` | 已认证 | 手机端上传与剪贴板网页 UI |
| `GET` | `/api/status` | 已认证 | 当前数量统计、体积上限与允许扩展名 |
| `GET` | `/api/host-info` | 仅回环 + 已认证 | 配对 URL、内联 SVG 二维码与近期上传记录 |
| `POST` | `/api/upload` | 已认证 | 流式 multipart 原图上传，返回 SHA-256 回执 |
| `GET` | `/api/files` | 已认证 | 列出临时共享与收件箱文件（收件箱列表上限 `200`） |
| `GET` | `/api/download/<id>` | 已认证 | 流式下载（加 `?inline=1` 支持图片预览） |
| `GET` / `POST` | `/api/clipboard` | 已认证 | 读取或推送剪贴板文本（可选写入主机剪贴板） |
| `POST` | `/api/clipboard/apply` | 已认证 | 将指定历史条目重新写回主机剪贴板 |
| `POST` | `/api/shares/add`, `/api/shares/remove` | 仅回环 + 已认证 | 添加或移除临时下载共享文件 |
| `POST` | `/api/shutdown` | 仅回环 + 已认证 | 优雅关闭服务并释放端口 |

### 纵深安全机制

- **全请求 IP 白名单**：自动探测活跃本机 RFC 1918 私有网段（`10.x.x.x`、`172.16-31.x.x`、`192.168.x.x`）与回环地址，离线时回退至默认私有网段表，公网 IP 一律返回 `403`；建议在公共办公网络中使用 `--allow-cidr` 收紧至单一子网。
- **回环控制面隔离**：`/host`、`/api/host-info`、`/api/shares/add`、`/api/shares/remove` 与 `/api/shutdown` 严格拒绝任何非回环客户端（`403`）。
- **一次性会话令牌与 CSRF 防护**：每次启动通过 `secrets.token_urlsafe(36)` 生成 `48` 位随机令牌，`hmac.compare_digest` 常量时间比对（支持 `X-Drop-Token` 请求头或扫码交换 `HttpOnly; SameSite=Strict` Cookie）；下发 `Referrer-Policy: no-referrer`，对 Cookie 鉴权的 `POST` 请求校验同源 `Origin`。
- **流式上传与路径加固**：严格扩展名白名单、文件名净化（阻断 `..`、`/`、`\`、`:`、NUL 及 Windows 保留名）、有界请求排空（`MAX_DRAIN_BYTES = 4 MiB`、JSON 上限 `2 MiB`、分片头上限 `16 KiB`），并拒绝符号链接与 Windows NTFS 重解析点（`0x0400`）。

---

## 项目目录结构

```text
LAN-Drop/
├── .github/workflows/ci.yml      # windows-latest + ubuntu-latest Python 3.12 CI
├── .gitignore
├── CHANGELOG.md                  # v1.0.0 变更记录
├── LICENSE                       # MIT 许可证
├── README.md                     # 项目首页文档
├── lan_drop_server.py            # HTTP 服务、IP 白名单、流式上传与 API 主模块
├── launch_lan_drop.py / .cmd     # 跨平台启动器与 Windows 无控制台入口
├── qr_pure.py                    # 纯标准库 ISO/IEC 18004 二维码 SVG 编码器
├── clipboard_win32.py            # Win32 ctypes / 内存双向剪贴板适配器
├── ui/                           # host.html/js、mobile.html/js、styles.css、favicon.svg
└── tests/
    ├── test_config.py            # 4 项环境变量与 CIDR 优先级测试
    ├── test_lan_drop.py          # 19 项二维码解码、安全门禁、流式上传与 API 测试
    └── test_privacy.py           # 3 项隐私与禁用资产门禁
```

---

## 离线测试与验证

CI 在 `windows-latest` 与 `ubuntu-latest`（Python `3.12`）运行字节编译与全部 **26** 项纯标准库离线测试（含独立 GF(256) Reed-Solomon 校验码反解二维码测试）：

```bash
python -B -m compileall -q lan_drop_server.py launch_lan_drop.py qr_pure.py clipboard_win32.py tests
python -B -m unittest discover -s tests -v
```

---

## 常见问题与排障

| 现象 | 排查与解决方法 |
| :--- | :--- |
| 手机扫码后无法加载页面 | 确认手机与主机连接同一局域网 Wi-Fi，且防火墙已放行 `8803` 端口；存在多网卡或虚拟网卡时显式传 `--lan-ip` 指定局域网地址。 |
| 手机上传提示 `403` | 确认客户端 IP 位于 `--allow-cidr` 放行范围，或二维码令牌未过期（重启服务后会生成新令牌，需重新扫码）。 |
| 上传 `.zip` 或其他非图片扩展名被拒绝 | 为防止风险文件落盘，当前仅允许白名单图片/RAW 扩展名（`.jpg`/`.jpeg`/`.png`/`.webp`/`.heic`/`.cr2`/`.dng`）。 |
| Linux/macOS 剪贴板未同步到系统 | 非 Windows 平台默认启用内存剪贴板回退（`MemoryClipboard`），历史记录仍可在网页与 API 间正常互通。 |

---

## 开源协议与英文摘要

本项目采用 [MIT License](LICENSE) 开源发布。

<details>
<summary>English Documentation</summary>

# LAN-Drop v1.0.0

Zero-app, zero-dependency **LAN original-photo uploader & bidirectional clipboard server** written purely with the Python `3.12+` standard library.

Repository: [https://github.com/3090568928-hub/LAN-Drop](https://github.com/3090568928-hub/LAN-Drop)

## Highlights

- **Pure-stdlib QR encoder (`qr_pure.py`)**: ISO/IEC 18004 Byte Mode (versions 1–10, ECC L/M, GF(256) Reed-Solomon, 8-mask penalty scoring) rendering inline SVG without external packages.
- **Lossless streaming upload**: `multipart/form-data` written to `<inbox>/<YYYYMMDD>/` via `.tmp_*.part` with SHA-256 verification and collision numbering (`.jpg`, `.jpeg`, `.png`, `.webp`, `.heic`, `.cr2`, `.dng`; default `80 MiB` per file).
- **Bidirectional clipboard (`clipboard_win32.py`)**: pure `ctypes` Win32 `CF_UNICODETEXT` adapter with clean in-memory fallback on POSIX, 50-item history.
- **Security**: loopback + auto-detected private-subnet allowlist (`--allow-cidr` tightenable), loopback-only `/host` & control endpoints, 48-char ephemeral token (`hmac.compare_digest`, `HttpOnly; SameSite=Strict` cookie, query-string strip), same-origin CSRF checks, and symlink/NTFS reparse-point blocking.

## Quick Start & Tests

```bash
python lan_drop_server.py --inbox ./received --allow-cidr 192.0.2.0/24
python -B -m unittest discover -s tests -v
```

Licensed under [MIT](LICENSE).

</details>
