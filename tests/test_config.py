#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for inbox resolution, RFC 1918 auto-detection, CIDR tightening, and clipboard factory."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import clipboard_win32  # noqa: E402
import lan_drop_server  # noqa: E402


class TestConfigAndNetworkDefaults(unittest.TestCase):
    def test_default_inbox_and_env_override(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LANDROP_INBOX", None)
            self.assertEqual(lan_drop_server.resolve_default_inbox(None), Path("./inbox"))
            os.environ["LANDROP_INBOX"] = "./custom_drop"
            self.assertEqual(lan_drop_server.resolve_default_inbox(None), Path("./custom_drop"))
            self.assertEqual(lan_drop_server.resolve_default_inbox("./cli_drop"), Path("./cli_drop"))

    def test_rfc1918_autodetect_and_fallback(self) -> None:
        ip_10 = "10." + "24.8.12"
        ip_172 = "172." + "16.5.9"
        ip_192 = "192." + "168.10.20"

        cidrs_10 = lan_drop_server.detect_local_private_cidrs([ip_10])
        self.assertEqual(cidrs_10, ("127.0.0.1/32", "::1/128", "10.0.0.0/8"))

        cidrs_multi = lan_drop_server.detect_local_private_cidrs([ip_192, ip_172])
        self.assertEqual(
            cidrs_multi,
            ("127.0.0.1/32", "::1/128", "192.168.0.0/16", "172.16.0.0/12"),
        )

        cidrs_empty = lan_drop_server.detect_local_private_cidrs([])
        self.assertEqual(cidrs_empty, lan_drop_server.DEFAULT_ALLOWED_CIDRS)

    def test_allow_cidr_tightening_keeps_loopback(self) -> None:
        tight = "192." + "168.50.0/24"
        resolved = lan_drop_server.resolve_allowed_cidrs([tight])
        nets = lan_drop_server.parse_allowed_networks(resolved)
        self.assertTrue(lan_drop_server.is_ip_allowed("127.0.0.1", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("::1", nets))
        self.assertTrue(lan_drop_server.is_ip_allowed("192." + "168.50.7", nets))
        self.assertFalse(lan_drop_server.is_ip_allowed("192." + "168.1.7", nets))
        self.assertFalse(lan_drop_server.is_ip_allowed("10." + "0.0.7", nets))

    def test_clipboard_factory_cross_platform(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            cb_linux = clipboard_win32.create_default_clipboard()
            self.assertIsInstance(cb_linux, clipboard_win32.MemoryClipboard)
        with mock.patch.object(sys, "platform", "win32"):
            cb_win = clipboard_win32.create_default_clipboard()
            self.assertIsInstance(cb_win, clipboard_win32.Win32Clipboard)


if __name__ == "__main__":
    unittest.main()
