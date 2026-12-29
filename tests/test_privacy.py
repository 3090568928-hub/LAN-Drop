#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Privacy and artifact gate: ensures the open-source tree has zero personal identifiers."""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv"}
TEXT_SUFFIXES = {
    ".py", ".md", ".json", ".html", ".js", ".css", ".svg",
    ".cmd", ".yml", ".yaml", ".txt", ".toml", ".cfg", "",
}

# Generic structural patterns only. Maintainers pass personal literal identifiers
# via LANDROP_PRIVACY_DENYLIST (comma-separated) or a git-ignored .privacy-denylist
# file so personal terms never have to be committed into the public repository.
_HOST_PREFIX = "DESK" + "TOP-"

BANNED_PATTERNS = {
    "windows default hostname": re.compile(r"\b" + _HOST_PREFIX + r"[A-Z0-9]{7}\b"),
    "concrete private host IPv4": re.compile(
        r"\b(?:"
        r"192\.168\.(?!0\.0/16\b|10\.0/24\b)\d{1,3}\.(?!0/\d{1,2}\b)\d{1,3}"
        r"|10\.(?!0\.0\.0/(?:8|24)\b|255\.255\.255\b)\d{1,3}\.\d{1,3}\.(?!0/\d{1,2}\b)\d{1,3}"
        r"|172\.(?:1[6-9]|2\d|3[01])\.(?!0\.0/12\b)\d{1,3}\.(?!0/\d{1,2}\b)\d{1,3}"
        r")\b"
    ),
    "concrete user profile path": re.compile(
        r"\b[A-Za-z]:[\\/]+Users[\\/]+(?!Public\b|Default\b|<|%|\{|\$|YOUR|you\b|name\b)[^\\/\s\"'`<>|]+",
        re.IGNORECASE,
    ),
    "MAC address": re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"),
    "email address": re.compile(
        r"\b[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com\b|example\.com\b|example\.org\b|localhost\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    ),
}

BANNED_SUFFIXES = {".vbs", ".vbe", ".wsf", ".hta", ".reg", ".ico", ".exe", ".dll", ".lnk", ".url", ".scf", ".pyc"}


def _iter_text_files():
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            if fn == ".privacy-denylist" or p.suffix.lower() not in TEXT_SUFFIXES:
                continue
            try:
                yield p, p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                yield p, p.read_bytes().decode("latin-1")


def _load_denylist() -> list[str]:
    items = [x.strip() for x in os.getenv("LANDROP_PRIVACY_DENYLIST", "").split(",")]
    local_file = REPO_ROOT / ".privacy-denylist"
    if local_file.is_file():
        items += [x.strip() for x in local_file.read_text(encoding="utf-8").splitlines()]
    return [x for x in items if len(x) >= 3 and not x.startswith("#")]


def _scan_text(text: str, denylist: list[str]) -> list[str]:
    hits = [label for label, rx in BANNED_PATTERNS.items() if rx.search(text)]
    low = text.lower()
    hits += [f"denylisted #{i}" for i, lit in enumerate(denylist) if lit.lower() in low]
    return hits


class TestPrivacyGate(unittest.TestCase):
    def test_scanner_catches_seeded_literals(self) -> None:
        seeds = [
            "host " + _HOST_PREFIX + "AB12CD3",
            "ip " + "192." + "168.7.21",
            "lan " + "10." + "20.30.40",
            "C:" + "\\Users\\" + "alice\\Pictures",
            "mac " + ":".join(["a4"] * 6),
            "mail alice" + "@corp-internal.net",
        ]
        for sample in seeds:
            with self.subTest(sample=sample):
                self.assertTrue(_scan_text(sample, []))
        self.assertEqual(
            _scan_text("custom private-term-99 here", ["private-term-99"]),
            ["denylisted #0"],
        )

    def test_repo_has_zero_privacy_leaks(self) -> None:
        deny = _load_denylist()
        leaks: dict[str, list[str]] = {}
        count = 0
        for path, content in _iter_text_files():
            count += 1
            hits = _scan_text(content, deny)
            if hits:
                leaks[str(path.relative_to(REPO_ROOT))] = hits
        self.assertGreaterEqual(count, 15)
        self.assertEqual(leaks, {})

    def test_no_binaries_or_windows_script_containers(self) -> None:
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if Path(fn).suffix.lower() in BANNED_SUFFIXES:
                    found.append(str(Path(dirpath, fn).relative_to(REPO_ROOT)))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
