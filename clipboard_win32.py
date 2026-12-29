#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure ctypes Win32 clipboard adapter (CF_UNICODETEXT) with cross-platform fallback.

Zero external executables and zero third-party dependencies.
Safe to import on Linux/macOS; Win32 APIs are resolved lazily on Windows only.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
_OPEN_RETRIES = 6
_OPEN_RETRY_DELAY = 0.02


def encode_utf16_clipboard(text: str) -> bytes:
    """Encode Python str as null-terminated UTF-16LE bytes for CF_UNICODETEXT."""
    return (text + "\x00").encode("utf-16-le")


def decode_utf16_clipboard(raw: bytes) -> str:
    """Decode CF_UNICODETEXT raw bytes stopping at the first UTF-16 null terminator."""
    if not raw:
        return ""
    even_len = len(raw) - (len(raw) % 2)
    text = raw[:even_len].decode("utf-16-le", errors="replace")
    nul = text.find("\x00")
    return text[:nul] if nul >= 0 else text


class ClipboardBackend:
    """Abstract thread-safe clipboard interface."""

    def get_text(self) -> str:
        raise NotImplementedError

    def set_text(self, text: str) -> None:
        raise NotImplementedError


class MemoryClipboard(ClipboardBackend):
    """In-memory clipboard backend for offline tests and non-Windows environments."""

    def __init__(self, initial: str = "") -> None:
        self._lock = threading.Lock()
        self._text = str(initial)

    def get_text(self) -> str:
        with self._lock:
            return self._text

    def set_text(self, text: str) -> None:
        with self._lock:
            self._text = str(text)


class Win32Clipboard(ClipboardBackend):
    """Windows clipboard reader/writer backed directly by user32/kernel32 via ctypes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._user32 = None
        self._kernel32 = None
        self._initialized = False

    def _ensure_api(self) -> None:
        if self._initialized:
            return
        if sys.platform != "win32":
            raise RuntimeError("Win32Clipboard is only available on Windows")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL

        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL

        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE

        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HANDLE

        kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalLock.restype = ctypes.c_void_p

        kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalUnlock.restype = wintypes.BOOL

        kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
        kernel32.GlobalFree.restype = wintypes.HANDLE

        kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
        kernel32.GlobalSize.restype = ctypes.c_size_t

        self._user32 = user32
        self._kernel32 = kernel32
        self._initialized = True

    def _open_with_retry(self) -> None:
        self._ensure_api()
        for attempt in range(_OPEN_RETRIES):
            if self._user32.OpenClipboard(None):
                return
            if attempt < _OPEN_RETRIES - 1:
                time.sleep(_OPEN_RETRY_DELAY)
        err = ctypes.get_last_error()
        raise OSError(f"OpenClipboard failed after {_OPEN_RETRIES} attempts (winerr={err})")

    def get_text(self) -> str:
        with self._lock:
            self._open_with_retry()
            try:
                if not self._user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return ""
                handle = self._user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return ""
                size = int(self._kernel32.GlobalSize(handle))
                if size <= 0:
                    return ""
                ptr = self._kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    raw = ctypes.string_at(ptr, size)
                    return decode_utf16_clipboard(raw)
                finally:
                    self._kernel32.GlobalUnlock(handle)
            finally:
                self._user32.CloseClipboard()

    def set_text(self, text: str) -> None:
        payload = encode_utf16_clipboard(str(text))
        with self._lock:
            self._open_with_retry()
            hmem = None
            transferred = False
            try:
                if not self._user32.EmptyClipboard():
                    err = ctypes.get_last_error()
                    raise OSError(f"EmptyClipboard failed (winerr={err})")
                hmem = self._kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
                if not hmem:
                    err = ctypes.get_last_error()
                    raise OSError(f"GlobalAlloc failed (winerr={err})")
                ptr = self._kernel32.GlobalLock(hmem)
                if not ptr:
                    err = ctypes.get_last_error()
                    raise OSError(f"GlobalLock failed (winerr={err})")
                try:
                    ctypes.memmove(ptr, payload, len(payload))
                finally:
                    self._kernel32.GlobalUnlock(hmem)
                res = self._user32.SetClipboardData(CF_UNICODETEXT, hmem)
                if not res:
                    err = ctypes.get_last_error()
                    raise OSError(f"SetClipboardData failed (winerr={err})")
                # Ownership transferred to Windows clipboard on success
                transferred = True
            finally:
                if hmem and not transferred:
                    self._kernel32.GlobalFree(hmem)
                self._user32.CloseClipboard()


def create_default_clipboard() -> ClipboardBackend:
    """Return Win32Clipboard on Windows and MemoryClipboard on other platforms."""
    if sys.platform == "win32":
        return Win32Clipboard()
    return MemoryClipboard()
