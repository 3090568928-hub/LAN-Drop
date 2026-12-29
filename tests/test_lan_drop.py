#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit and integration test suite for LAN-Drop (zero external deps)."""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import clipboard_win32  # noqa: E402
import lan_drop_server  # noqa: E402
import launch_lan_drop  # noqa: E402
import qr_pure  # noqa: E402


def _build_multipart(
    parts: list[tuple[str, str | None, bytes, bool]],
    boundary: str = "LanDropTestBoundary",
) -> tuple[str, bytes]:
    """Build multipart/form-data payload. Each part is (field, filename, data, use_rfc5987)."""
    chunks: list[bytes] = []
    b = boundary.encode("ascii")
    for field, filename, data, use_star in parts:
        chunks.append(b"--" + b + b"\r\n")
        if filename is None:
            disp = f'form-data; name="{field}"'
        elif use_star:
            disp = f"""form-data; name="{field}"; filename*=UTF-8''{quote(filename, safe="")}"""
        else:
            disp = f'form-data; name="{field}"; filename="{filename}"'
        chunks.append(f"Content-Disposition: {disp}\r\n".encode("utf-8"))
        chunks.append(b"Content-Type: application/octet-stream\r\n\r\n")
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(b"--" + b + b"--\r\n")
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def _decode_qr_independent(matrix: list[list[bool]]) -> tuple[int, str, int, bytes]:
    """Independent ISO/IEC 18004 QR decoder (v1..10, ECC L/M, Byte Mode) for verification."""
    size = len(matrix)
    assert size >= 21 and (size - 17) % 4 == 0
    version = (size - 17) // 4
    assert 1 <= version <= 10

    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(7):
            for dc in range(7):
                expected = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                assert matrix[top + dr][left + dc] is expected, f"finder mismatch at ({top + dr},{left + dc})"

    for idx in range(8, size - 8):
        assert matrix[6][idx] is (idx % 2 == 0)
        assert matrix[idx][6] is (idx % 2 == 0)

    assert matrix[size - 8][8] is True

    copy1_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    fmt1 = 0
    for r, c in copy1_coords:
        fmt1 = (fmt1 << 1) | int(matrix[r][c])
    fmt2 = 0
    for i in range(7):
        fmt2 = (fmt2 << 1) | int(matrix[size - 1 - i][8])
    for i in range(8):
        fmt2 = (fmt2 << 1) | int(matrix[8][size - 8 + i])
    assert fmt1 == fmt2, "format info copies differ"

    unmasked_fmt = fmt1 ^ 0x5412
    rem = unmasked_fmt
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= 0x537 << (bit - 10)
    assert rem == 0, "format BCH(15,5) check failed"

    ecc_bits = (unmasked_fmt >> 13) & 0x3
    mask = (unmasked_fmt >> 10) & 0x7
    ecc = {0b01: "L", 0b00: "M"}[ecc_bits]

    if version >= 7:
        ver1 = 0
        ver2 = 0
        for i in range(18):
            a = size - 11 + (i % 3)
            b = i // 3
            ver1 |= int(matrix[a][b]) << i
            ver2 |= int(matrix[b][a]) << i
        assert ver1 == ver2, "version info copies differ"
        assert (ver1 >> 12) == version, "version info mismatch"
        vrem = ver1
        for bit in range(17, 11, -1):
            if (vrem >> bit) & 1:
                vrem ^= 0x1F25 << (bit - 12)
        assert vrem == 0, "version BCH(18,6) check failed"

    _, is_func = qr_pure._build_base_matrix(version)  # noqa: SLF001

    bits: list[int] = []
    right = size - 1
    upward = True
    while right > 0:
        if right == 6:
            right -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for dc in (0, -1):
                c = right + dc
                if not is_func[r][c]:
                    val = matrix[r][c]
                    if qr_pure._mask_condition(mask, r, c):  # noqa: SLF001
                        val = not val
                    bits.append(int(val))
        upward = not upward
        right -= 2

    total_cw = qr_pure._TOTAL_CODEWORDS[version]  # noqa: SLF001
    codewords: list[int] = []
    for i in range(total_cw):
        val = 0
        for b in bits[i * 8 : (i + 1) * 8]:
            val = (val << 1) | b
        codewords.append(val)

    ec_per_block, num_blocks = qr_pure._ECC_SPEC[ecc][version]  # noqa: SLF001
    short_total = total_cw // num_blocks
    num_long = total_cw % num_blocks
    num_short = num_blocks - num_long
    short_data = short_total - ec_per_block
    long_data = short_data + 1

    data_blocks = [[] for _ in range(num_blocks)]
    idx = 0
    max_data = long_data if num_long > 0 else short_data
    for col in range(max_data):
        for bi in range(num_blocks):
            blk_cap = short_data if bi < num_short else long_data
            if col < blk_cap:
                data_blocks[bi].append(codewords[idx])
                idx += 1

    ec_blocks = [[] for _ in range(num_blocks)]
    for col in range(ec_per_block):
        for bi in range(num_blocks):
            ec_blocks[bi].append(codewords[idx])
            idx += 1
    assert idx == total_cw

    for bi in range(num_blocks):
        full_block = data_blocks[bi] + ec_blocks[bi]
        for root_pow in range(ec_per_block):
            alpha_pow = qr_pure._GF_EXP[root_pow]  # noqa: SLF001
            acc = 0
            for coeff in full_block:
                acc = qr_pure.gf_mul(acc, alpha_pow) ^ coeff
            assert acc == 0, f"RS syndrome nonzero for v{version}-{ecc} block {bi} root {root_pow}"

    data_bits: list[int] = []
    for blk in data_blocks:
        for cw in blk:
            for shift in range(7, -1, -1):
                data_bits.append((cw >> shift) & 1)

    def read_int(pos: int, length: int) -> int:
        val = 0
        for j in range(length):
            val = (val << 1) | data_bits[pos + j]
        return val

    mode = read_int(0, 4)
    assert mode == 0b0100, f"expected byte mode 0100, got {mode:04b}"
    cc_len = 8 if version <= 9 else 16
    byte_count = read_int(4, cc_len)
    cursor = 4 + cc_len
    decoded = bytes(read_int(cursor + i * 8, 8) for i in range(byte_count))
    return version, ecc, mask, decoded


class _SpoofableHandler(lan_drop_server.LanDropRequestHandler):
    """Test handler allowing a header to simulate client source IP for allowlist tests."""

    def _get_client_ip(self) -> str:
        forced = self.headers.get("X-Test-Client-IP")
        if forced:
            return forced.strip()
        return super()._get_client_ip()


def _test_lan_ip() -> str:
    return "192.0.2.42"


class TestQrPure(unittest.TestCase):
    def test_qr_versions_1_to_10_roundtrip_and_syndromes(self) -> None:
        sample_cases = [
            (1, "L", b"hi"),
            (1, "M", b"hello"),
            (2, "L", b"LAN-Drop v2-L check"),
            (2, "M", b"https://example.invalid/ab"),
            (4, "M", b"X" * 58),
            (5, "M", b"http://198.51.100.10:8803/?t=" + b"A" * 48),
            (7, "L", b"Y" * 145),
            (7, "M", b"Z" * 115),
            (10, "L", b"L" * 260),
            (10, "M", b"M" * 205),
        ]
        for expected_v, ecc, payload in sample_cases:
            with self.subTest(version=expected_v, ecc=ecc):
                ver, matrix = qr_pure.encode_qr(payload, ecc=ecc)
                self.assertEqual(ver, expected_v)
                dec_v, dec_ecc, _, dec_bytes = _decode_qr_independent(matrix)
                self.assertEqual(dec_v, expected_v)
                self.assertEqual(dec_ecc, ecc)
                self.assertEqual(dec_bytes, payload)

    def test_qr_svg_output_and_capacity_guard(self) -> None:
        svg = qr_pure.render_qr_svg("http://198.51.100.10:8803/?t=" + "B" * 48)
        self.assertTrue(svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"'))
        self.assertIn('fill="#121826"', svg)
        self.assertIn('fill="#f8fafc"', svg)
        self.assertNotIn("#000", svg.lower())
        with self.assertRaises(ValueError):
            qr_pure.encode_qr(b"Q" * 300, ecc="L")


class TestSecurityHelpers(unittest.TestCase):
    def test_token_entropy_and_ip_allowlist(self) -> None:
        t1 = lan_drop_server.generate_token()
        t2 = lan_drop_server.generate_token()
        self.assertEqual(len(t1), 48)
        self.assertNotEqual(t1, t2)
        self.assertTrue(lan_drop_server.verify_token(t1, t1))
        self.assertFalse(lan_drop_server.verify_token("bad-" + "x" * 44, t1))

        nets = lan_drop_server.parse_allowed_networks(lan_drop_server.DEFAULT_ALLOWED_CIDRS)
        self.assertTrue(lan_drop_server.is_ip_allowed("127.0.0.1", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("::1", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("192." + "168.1.100", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("10." + "0.0.5", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("172." + "16.0.5", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("::ffff:" + "192." + "168.1.12", nets))
        self.assertFalse(lan_drop_server.is_ip_allowed("203.0.113.10", nets))
        self.assertFalse(lan_drop_server.is_ip_allowed("198.51.100.5", nets))
        self.assertFalse(lan_drop_server.is_ip_allowed("::ffff:203.0.113.10", nets))

    def test_filename_validation_and_win32_clipboard_helpers(self) -> None:
        stem, ext = lan_drop_server.validate_and_sanitize_filename("夏季样衣 (1).JPG")
        self.assertEqual(ext, ".jpg")
        self.assertIn("夏季样衣", stem)

        stem_con, ext_con = lan_drop_server.validate_and_sanitize_filename("CON.png")
        self.assertEqual(stem_con, "file_CON")
        self.assertEqual(ext_con, ".png")

        for bad in ("../evil.jpg", r"..\evil.jpg", r"C:\evil.jpg", "a\x00b.jpg", "bad.exe", "bad.svg", ".jpg"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    lan_drop_server.validate_and_sanitize_filename(bad)

        raw = clipboard_win32.encode_utf16_clipboard("中文测试 OK")
        self.assertEqual(clipboard_win32.decode_utf16_clipboard(raw), "中文测试 OK")
        if sys.platform == "win32":
            cb = clipboard_win32.Win32Clipboard()
            cb._ensure_api()  # noqa: SLF001
            self.assertIsNotNone(cb._user32.SetClipboardData.argtypes)  # noqa: SLF001
            self.assertIsNotNone(cb._kernel32.GlobalAlloc.restype)  # noqa: SLF001


class TestLanDropServerIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.inbox_dir = self.tmp_dir / "inbox"
        self.share_dir = self.tmp_dir / "shares"
        self.share_dir.mkdir(parents=True, exist_ok=True)
        self.clipboard = clipboard_win32.MemoryClipboard("initial desktop clip")
        self.lan_ip = _test_lan_ip()
        self.server = lan_drop_server.create_server(
            host="127.0.0.1",
            port=0,
            inbox_dir=self.inbox_dir,
            allowed_cidrs=lan_drop_server.DEFAULT_ALLOWED_CIDRS,
            lan_ip=self.lan_ip,
            max_upload_bytes=1024 * 64,
            clipboard=self.clipboard,
            handler_class=_SpoofableHandler,
        )
        self.port = self.server.server_port
        self.token = self.server.state.token
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self) -> None:
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join(timeout=3.0)
        self.server.server_close()
        self._tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            hdrs = dict(headers or {})
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def _auth_hdr(self) -> dict[str, str]:
        return {lan_drop_server.TOKEN_HEADER_NAME: self.token}

    def test_health_minimal_no_secret_leak(self) -> None:
        status, _, data = self._req("GET", "/health")
        self.assertEqual(status, 200)
        payload = json.loads(data.decode("utf-8"))
        self.assertEqual(payload, {"ok": True, "port": self.port})
        self.assertNotIn(self.token, data.decode("utf-8"))
        self.assertNotIn(self.lan_ip, data.decode("utf-8"))

    def test_favicon_svg_route(self) -> None:
        disk = (REPO_ROOT / "ui" / "favicon.svg").read_bytes()
        for route in ("/assets/favicon.svg", "/favicon.ico"):
            with self.subTest(route=route):
                st, hdrs, body = self._req("GET", route)
                self.assertEqual(st, 200)
                self.assertIn("image/svg+xml", hdrs.get("content-type", ""))
                self.assertEqual(body, disk)

    def test_auth_required_on_all_protected_routes(self) -> None:
        protected = [
            ("GET", "/"),
            ("GET", "/api/status"),
            ("GET", "/api/files"),
            ("GET", "/api/clipboard"),
            ("POST", "/api/clipboard"),
            ("POST", "/api/upload"),
            ("GET", "/api/download/in_0123456789abcdef"),
            ("POST", "/api/shares/add"),
            ("POST", "/api/shutdown"),
        ]
        for method, route in protected:
            with self.subTest(method=method, route=route):
                status, _, _ = self._req(method, route)
                self.assertEqual(status, 401)

    def test_wrong_token_and_cookie_exchange(self) -> None:
        bad_tok = "wrong-" + "z" * 42
        st_q, _, _ = self._req("GET", f"/?t={bad_tok}")
        self.assertEqual(st_q, 401)
        st_h, _, _ = self._req("GET", "/api/status", headers={lan_drop_server.TOKEN_HEADER_NAME: bad_tok})
        self.assertEqual(st_h, 401)

        st_ok, hdrs, _ = self._req("GET", f"/?t={self.token}")
        self.assertEqual(st_ok, 302)
        self.assertEqual(hdrs.get("location"), "/")
        self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")
        cookie_hdr = hdrs.get("set-cookie", "")
        self.assertIn("HttpOnly", cookie_hdr)
        self.assertIn("SameSite=Strict", cookie_hdr)
        self.assertIn("Path=/", cookie_hdr)
        cookie_pair = cookie_hdr.split(";", 1)[0]

        st_home, _, home_body = self._req("GET", "/", headers={"Cookie": cookie_pair})
        self.assertEqual(st_home, 200)
        self.assertIn("LAN-Drop 闪传", home_body.decode("utf-8"))

        st_stat, _, stat_body = self._req("GET", "/api/status", headers={"Cookie": cookie_pair})
        self.assertEqual(st_stat, 200)
        self.assertTrue(json.loads(stat_body.decode("utf-8"))["ok"])

        st_csrf, _, _ = self._req(
            "POST",
            "/api/clipboard",
            body=json.dumps({"text": "csrf check"}).encode("utf-8"),
            headers={
                "Cookie": cookie_pair,
                "Content-Type": "application/json",
                "Origin": "http://evil.invalid",
            },
        )
        self.assertEqual(st_csrf, 403)

    def test_header_auth_succeeds(self) -> None:
        st, _, body = self._req("GET", "/api/status", headers=self._auth_hdr())
        self.assertEqual(st, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["port"], self.port)
        self.assertNotIn(self.token, body.decode("utf-8"))

    def test_non_lan_ip_403_and_host_loopback_only(self) -> None:
        lan_client = "192." + "168.1.88"
        for ip in ("203.0.113.10", "198.51.100.5"):
            st, _, _ = self._req("GET", "/health", headers={"X-Test-Client-IP": ip})
            self.assertEqual(st, 403)

        st_lan_health, _, _ = self._req("GET", "/health", headers={"X-Test-Client-IP": lan_client})
        self.assertEqual(st_lan_health, 200)

        st_host_lan, _, _ = self._req("GET", "/host", headers={"X-Test-Client-IP": lan_client})
        self.assertEqual(st_host_lan, 403)

        st_info_lan, _, _ = self._req(
            "GET",
            "/api/host-info",
            headers={**self._auth_hdr(), "X-Test-Client-IP": lan_client},
        )
        self.assertEqual(st_info_lan, 403)

        st_host_ok, hdrs, body = self._req("GET", "/host")
        self.assertEqual(st_host_ok, 200)
        self.assertIn("HttpOnly", hdrs.get("set-cookie", ""))
        self.assertIn("LAN-Drop", body.decode("utf-8"))

        st_info_ok, _, info_body = self._req("GET", "/api/host-info", headers=self._auth_hdr())
        self.assertEqual(st_info_ok, 200)
        info = json.loads(info_body.decode("utf-8"))
        self.assertIn("<svg", info["qr_svg"])
        self.assertIn(f"{self.lan_ip}:{self.port}/?t={self.token}", info["pair_url"])

    def test_multi_image_upload_sha256_and_dedup(self) -> None:
        jpg_bytes = b"\xff\xd8\xff\xe0" + b"JPEGDATA" * 10
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"PNGDATA" * 12
        cr2_bytes = b"II\x2a\x00\x10\x00\x00\x00CR" + b"RAW" * 15
        cn_bytes = b"\xff\xd8\xff\xe1" + b"CNPHOTO" * 8

        ctype, body = _build_multipart(
            [
                ("files", "polo.jpg", jpg_bytes, False),
                ("files", "detail.png", png_bytes, False),
                ("files", "shot.cr2", cr2_bytes, False),
                ("files", "夏季样衣.jpg", cn_bytes, True),
            ]
        )
        st, _, resp = self._req("POST", "/api/upload", body=body, headers={**self._auth_hdr(), "Content-Type": ctype})
        self.assertEqual(st, 200)
        saved = json.loads(resp.decode("utf-8"))["saved"]
        self.assertEqual(len(saved), 4)

        expected = {
            "polo.jpg": jpg_bytes,
            "detail.png": png_bytes,
            "shot.cr2": cr2_bytes,
            "夏季样衣.jpg": cn_bytes,
        }
        for rec in saved:
            disk_path = self.inbox_dir / rec["rel_path"]
            self.assertTrue(disk_path.is_file())
            raw = disk_path.read_bytes()
            self.assertEqual(raw, expected[rec["filename"]])
            self.assertEqual(rec["sha256"], hashlib.sha256(raw).hexdigest())

        ctype2, body2 = _build_multipart([("files", "polo.jpg", b"DUP" * 10, False)])
        st2, _, resp2 = self._req("POST", "/api/upload", body=body2, headers={**self._auth_hdr(), "Content-Type": ctype2})
        self.assertEqual(st2, 200)
        rec2 = json.loads(resp2.decode("utf-8"))["saved"][0]
        self.assertEqual(rec2["filename"], "polo_1.jpg")

    def test_upload_rejects_traversal_bad_ext_and_oversized(self) -> None:
        for bad_name in ("../evil.jpg", r"..\evil.jpg", r"C:\evil.jpg", "a.exe", "b.ps1", "c.html", "d.svg"):
            with self.subTest(bad_name=bad_name):
                ctype, body = _build_multipart([("files", bad_name, b"data1234", False)])
                st, _, _ = self._req("POST", "/api/upload", body=body, headers={**self._auth_hdr(), "Content-Type": ctype})
                self.assertEqual(st, 400)

        ctype_big, body_big = _build_multipart([("files", "huge.jpg", b"A" * (64 * 1024 + 512), False)])
        st_big, _, _ = self._req("POST", "/api/upload", body=body_big, headers={**self._auth_hdr(), "Content-Type": ctype_big})
        self.assertEqual(st_big, 413)

        leftovers = list(self.inbox_dir.rglob("*.part"))
        self.assertEqual(leftovers, [])

    def test_reparse_point_rejected(self) -> None:
        sample = self.share_dir / "item.png"
        sample.write_bytes(b"pngbytes")
        with mock.patch.object(lan_drop_server, "is_reparse_or_symlink", return_value=True):
            st_share, _, _ = self._req(
                "POST",
                "/api/shares/add",
                body=json.dumps({"path": str(sample)}).encode("utf-8"),
                headers={**self._auth_hdr(), "Content-Type": "application/json"},
            )
            self.assertEqual(st_share, 400)

            ctype, body = _build_multipart([("files", "reparse.jpg", b"abc123", False)])
            st_up, _, _ = self._req("POST", "/api/upload", body=body, headers={**self._auth_hdr(), "Content-Type": ctype})
            self.assertEqual(st_up, 400)

        ctype2, body2 = _build_multipart([("files", "ok.jpg", b"abc123", False)])
        st_up2, _, resp2 = self._req("POST", "/api/upload", body=body2, headers={**self._auth_hdr(), "Content-Type": ctype2})
        self.assertEqual(st_up2, 200)
        fid = json.loads(resp2.decode("utf-8"))["saved"][0]["id"]
        with mock.patch.object(lan_drop_server, "is_reparse_or_symlink", return_value=True):
            st_dl, _, _ = self._req("GET", f"/api/download/{fid}", headers=self._auth_hdr())
            self.assertEqual(st_dl, 404)

    def test_clipboard_bidirectional_mock(self) -> None:
        st_pull0, _, body0 = self._req("GET", "/api/clipboard", headers=self._auth_hdr())
        self.assertEqual(st_pull0, 200)
        self.assertEqual(json.loads(body0.decode("utf-8"))["current"], "initial desktop clip")

        st_push, _, body_push = self._req(
            "POST",
            "/api/clipboard",
            body=json.dumps({"text": "色号 #38BDF8 样衣", "apply_to_host": True, "source": "phone"}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json"},
        )
        self.assertEqual(st_push, 200)
        res_push = json.loads(body_push.decode("utf-8"))
        self.assertTrue(res_push["applied"])
        self.assertEqual(self.clipboard.get_text(), "色号 #38BDF8 样衣")

        st_hist, _, body_hist = self._req(
            "POST",
            "/api/clipboard",
            body=json.dumps({"text": "仅存历史记录", "apply_to_host": False, "source": "phone"}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json"},
        )
        self.assertEqual(st_hist, 200)
        hist_item = json.loads(body_hist.decode("utf-8"))["item"]
        self.assertEqual(self.clipboard.get_text(), "色号 #38BDF8 样衣")

        st_apply, _, _ = self._req(
            "POST",
            "/api/clipboard/apply",
            body=json.dumps({"id": hist_item["id"]}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json"},
        )
        self.assertEqual(st_apply, 200)
        self.assertEqual(self.clipboard.get_text(), "仅存历史记录")

    def test_shares_listing_download_and_traversal_block(self) -> None:
        lan_client = "192." + "168.1.22"
        shared_file = self.share_dir / "成品_final.png"
        shared_bytes = b"\x89PNG\r\n\x1a\nFINALOUT" * 20
        shared_file.write_bytes(shared_bytes)

        st_lan, _, _ = self._req(
            "POST",
            "/api/shares/add",
            body=json.dumps({"path": str(shared_file)}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json", "X-Test-Client-IP": lan_client},
        )
        self.assertEqual(st_lan, 403)

        st_add, _, body_add = self._req(
            "POST",
            "/api/shares/add",
            body=json.dumps({"path": str(shared_file)}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json"},
        )
        self.assertEqual(st_add, 200)
        share_id = json.loads(body_add.decode("utf-8"))["file"]["id"]

        st_list, _, body_list = self._req("GET", "/api/files", headers=self._auth_hdr())
        self.assertEqual(st_list, 200)
        ids = [f["id"] for f in json.loads(body_list.decode("utf-8"))["files"]]
        self.assertIn(share_id, ids)

        st_dl, hdrs_dl, dl_bytes = self._req("GET", f"/api/download/{share_id}", headers=self._auth_hdr())
        self.assertEqual(st_dl, 200)
        self.assertEqual(dl_bytes, shared_bytes)
        self.assertIn("attachment", hdrs_dl.get("content-disposition", ""))

        for bad_path in ("/api/download/..%2fsecret", "/api/download/%2e%2e", "/api/download/a%5cb"):
            with self.subTest(bad_path=bad_path):
                st_bad, _, _ = self._req("GET", bad_path, headers=self._auth_hdr())
                self.assertEqual(st_bad, 400)

        st_rm, _, _ = self._req(
            "POST",
            "/api/shares/remove",
            body=json.dumps({"id": share_id}).encode("utf-8"),
            headers={**self._auth_hdr(), "Content-Type": "application/json"},
        )
        self.assertEqual(st_rm, 200)
        st_gone, _, _ = self._req("GET", f"/api/download/{share_id}", headers=self._auth_hdr())
        self.assertEqual(st_gone, 404)

    def test_graceful_shutdown_releases_server(self) -> None:
        lan_client = "192." + "168.1.33"
        st_lan, _, _ = self._req("POST", "/api/shutdown", headers={**self._auth_hdr(), "X-Test-Client-IP": lan_client})
        self.assertEqual(st_lan, 403)

        st, _, body = self._req("POST", "/api/shutdown", headers=self._auth_hdr())
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body.decode("utf-8"))["shutting_down"])
        self.thread.join(timeout=3.0)
        self.assertFalse(self.thread.is_alive())

    def test_launcher_health_and_browser_cmd(self) -> None:
        self.assertTrue(launch_lan_drop.check_health(self.port))
        with tempfile.TemporaryDirectory() as td:
            profile_dir = Path(td) / ".browser-profile"
            cmd = launch_lan_drop.build_browser_cmd(
                Path("browser-bin"),
                f"http://127.0.0.1:{self.port}/host",
                profile_dir,
            )
            self.assertIn(f"--user-data-dir={profile_dir}", cmd)
            self.assertIn(f"--app=http://127.0.0.1:{self.port}/host", cmd)
            self.assertTrue(profile_dir.is_dir())


class TestStaticUiAndLauncherHygiene(unittest.TestCase):
    def test_ui_no_interval_no_external_urls_no_pure_black(self) -> None:
        ui_dir = REPO_ROOT / "ui"
        expected_files = ("styles.css", "host.html", "host.js", "mobile.html", "mobile.js", "favicon.svg")
        combined_css = ""
        for name in expected_files:
            path = ui_dir / name
            self.assertTrue(path.is_file(), f"missing UI file {name}")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("setInterval", text, f"setInterval found in {name}")
            if name != "favicon.svg":
                self.assertIsNone(re.search(r"https?://", text, re.IGNORECASE), f"external URL found in {name}")
            else:
                self.assertNotIn("<script", text.lower())
            self.assertIsNone(re.search(r"#000(?:000)?\b", text, re.IGNORECASE), f"pure black hex found in {name}")
            self.assertIsNone(
                re.search(r"rgba?\(\s*0\s*,\s*0\s*,\s*0\b", text, re.IGNORECASE),
                f"pure black rgb found in {name}",
            )
            if name == "styles.css":
                combined_css = text.lower()
        self.assertIn("#121826", combined_css)
        self.assertIn("#1a2234", combined_css)

    def test_cmd_launcher_is_pure_ascii_no_bom(self) -> None:
        cmd_path = REPO_ROOT / "launch_lan_drop.cmd"
        raw = cmd_path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "CMD launcher must not have UTF-8 BOM")
        self.assertTrue(all(b < 128 for b in raw), "CMD launcher must be 100% pure ASCII")
        self.assertIn(b"launch_lan_drop.py", raw)


if __name__ == "__main__":
    unittest.main()
