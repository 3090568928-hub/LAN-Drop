#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure Python 3.12 ISO/IEC 18004 QR Code encoder and SVG renderer.

Supports Byte Mode, Versions 1..10, Error Correction Levels L and M.
Zero third-party dependencies.
"""
from __future__ import annotations

import html
from typing import Sequence

_TOTAL_CODEWORDS: dict[int, int] = {
    1: 26,
    2: 44,
    3: 70,
    4: 100,
    5: 134,
    6: 172,
    7: 196,
    8: 242,
    9: 292,
    10: 346,
}

# Maps ECC level -> version -> (ec_codewords_per_block, num_blocks)
_ECC_SPEC: dict[str, dict[int, tuple[int, int]]] = {
    "L": {
        1: (7, 1),
        2: (10, 1),
        3: (15, 1),
        4: (20, 1),
        5: (26, 1),
        6: (18, 2),
        7: (20, 2),
        8: (24, 2),
        9: (30, 2),
        10: (18, 4),
    },
    "M": {
        1: (10, 1),
        2: (16, 1),
        3: (26, 1),
        4: (18, 2),
        5: (24, 2),
        6: (16, 4),
        7: (18, 4),
        8: (22, 4),
        9: (22, 5),
        10: (26, 5),
    },
}

_FORMAT_ECC_BITS: dict[str, int] = {
    "L": 0b01,
    "M": 0b00,
}

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

# Build GF(256) log/antilog tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _poly_mul(p: Sequence[int], q: Sequence[int]) -> list[int]:
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        if a == 0:
            continue
        for j, b in enumerate(q):
            out[i + j] ^= gf_mul(a, b)
    return out


def rs_generator(degree: int) -> list[int]:
    gen = [1]
    for i in range(degree):
        gen = _poly_mul(gen, [1, _GF_EXP[i]])
    return gen


def rs_remainder(data: Sequence[int], degree: int) -> list[int]:
    gen = rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor != 0:
            for idx in range(degree):
                rem[idx] ^= gf_mul(gen[idx + 1], factor)
    return rem


def _data_capacity_codewords(version: int, ecc: str) -> int:
    ec_per_block, num_blocks = _ECC_SPEC[ecc][version]
    return _TOTAL_CODEWORDS[version] - ec_per_block * num_blocks


def _char_count_bits(version: int) -> int:
    return 8 if version <= 9 else 16


def _select_version(data_len: int, ecc: str, min_version: int, max_version: int) -> int:
    if ecc not in _ECC_SPEC:
        raise ValueError(f"Unsupported ECC level: {ecc}")
    if min_version < 1 or max_version > 10 or min_version > max_version:
        raise ValueError(f"Version range must be within 1..10, got {min_version}..{max_version}")
    for version in range(min_version, max_version + 1):
        cap_bits = _data_capacity_codewords(version, ecc) * 8
        needed_bits = 4 + _char_count_bits(version) + data_len * 8
        if needed_bits <= cap_bits:
            return version
    raise ValueError(f"Payload of {data_len} bytes exceeds QR v{max_version}-{ecc} byte capacity")


def _encode_data_codewords(data: bytes, version: int, ecc: str) -> list[int]:
    bits: list[int] = []

    def append_bits(value: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    # Byte mode indicator: 0100
    append_bits(0b0100, 4)
    append_bits(len(data), _char_count_bits(version))
    for byte in data:
        append_bits(byte, 8)

    cap_cw = _data_capacity_codewords(version, ecc)
    cap_bits = cap_cw * 8

    # Terminator (up to 4 zero bits)
    term_len = min(4, cap_bits - len(bits))
    if term_len > 0:
        bits.extend([0] * term_len)

    # Pad to byte boundary
    rem = len(bits) % 8
    if rem:
        bits.extend([0] * (8 - rem))

    codewords: list[int] = []
    for idx in range(0, len(bits), 8):
        val = 0
        for b in bits[idx : idx + 8]:
            val = (val << 1) | b
        codewords.append(val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < cap_cw:
        codewords.append(pad_bytes[pad_idx & 1])
        pad_idx += 1
    return codewords


def _interleave_blocks(data_cw: list[int], version: int, ecc: str) -> list[int]:
    total_cw = _TOTAL_CODEWORDS[version]
    ec_per_block, num_blocks = _ECC_SPEC[ecc][version]
    short_total = total_cw // num_blocks
    num_long = total_cw % num_blocks
    num_short = num_blocks - num_long
    short_data = short_total - ec_per_block
    long_data = short_data + 1

    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for block_idx in range(num_blocks):
        length = short_data if block_idx < num_short else long_data
        blk = data_cw[offset : offset + length]
        offset += length
        data_blocks.append(blk)
        ec_blocks.append(rs_remainder(blk, ec_per_block))

    result: list[int] = []
    max_data_len = long_data if num_long > 0 else short_data
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                result.append(blk[i])
    for i in range(ec_per_block):
        for blk in ec_blocks:
            result.append(blk[i])
    return result


def compute_format_bits(ecc: str, mask: int) -> int:
    data = (_FORMAT_ECC_BITS[ecc] << 3) | (mask & 0x7)
    rem = data << 10
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def compute_version_bits(version: int) -> int:
    rem = version << 12
    for bit in range(17, 11, -1):
        if (rem >> bit) & 1:
            rem ^= 0x1F25 << (bit - 12)
    return (version << 12) | rem


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    if mask == 7:
        return (((r + c) % 2 + (r * c) % 3) % 2) == 0
    raise ValueError(f"Invalid mask: {mask}")


def _set_func_module(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    r: int,
    c: int,
    val: bool,
) -> None:
    modules[r][c] = val
    is_func[r][c] = True


def _place_finder_and_separator(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    size: int,
    top: int,
    left: int,
) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r = top + dr
            c = left + dc
            if not (0 <= r < size and 0 <= c < size):
                continue
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                is_border = dr in (0, 6) or dc in (0, 6)
                is_core = 2 <= dr <= 4 and 2 <= dc <= 4
                _set_func_module(modules, is_func, r, c, is_border or is_core)
            else:
                _set_func_module(modules, is_func, r, c, False)


def _place_alignment(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    center_r: int,
    center_c: int,
) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dist = max(abs(dr), abs(dc))
            _set_func_module(modules, is_func, center_r + dr, center_c + dc, dist != 1)


def _write_format_bits(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    size: int,
    format_word: int,
) -> None:
    # Copy 1 around top-left finder (bit 14 -> MSB, bit 0 -> LSB)
    copy1_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    for idx, (r, c) in enumerate(copy1_coords):
        bit = bool((format_word >> (14 - idx)) & 1)
        _set_func_module(modules, is_func, r, c, bit)

    # Copy 2 along bottom-left column (bits 14..8) and top-right row (bits 7..0)
    for i in range(7):
        bit = bool((format_word >> (14 - i)) & 1)
        _set_func_module(modules, is_func, size - 1 - i, 8, bit)
    for i in range(8):
        bit = bool((format_word >> (7 - i)) & 1)
        _set_func_module(modules, is_func, 8, size - 8 + i, bit)


def _write_version_bits(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    size: int,
    version: int,
) -> None:
    if version < 7:
        return
    ver_word = compute_version_bits(version)
    for i in range(18):
        bit = bool((ver_word >> i) & 1)
        a = size - 11 + (i % 3)
        b = i // 3
        _set_func_module(modules, is_func, a, b, bit)
        _set_func_module(modules, is_func, b, a, bit)


def _build_base_matrix(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 4 * version + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    # Three finder patterns + separators
    _place_finder_and_separator(modules, is_func, size, 0, 0)
    _place_finder_and_separator(modules, is_func, size, 0, size - 7)
    _place_finder_and_separator(modules, is_func, size, size - 7, 0)

    # Timing patterns (row 6 and col 6)
    for idx in range(8, size - 8):
        dark = (idx % 2) == 0
        _set_func_module(modules, is_func, 6, idx, dark)
        _set_func_module(modules, is_func, idx, 6, dark)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for r in centers:
        for c in centers:
            # Skip positions overlapping the 3 finder regions
            if (r <= 8 and c <= 8) or (r <= 8 and c >= size - 9) or (r >= size - 9 and c <= 8):
                continue
            _place_alignment(modules, is_func, r, c)

    # Reserve format info cells (values overwritten after mask selection)
    _write_format_bits(modules, is_func, size, 0)

    # Fixed dark module
    _set_func_module(modules, is_func, size - 8, 8, True)

    # Version info for v >= 7
    _write_version_bits(modules, is_func, size, version)

    return modules, is_func


def _place_codewords(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    all_codewords: Sequence[int],
) -> None:
    size = len(modules)
    bits: list[bool] = []
    for cw in all_codewords:
        for shift in range(7, -1, -1):
            bits.append(bool((cw >> shift) & 1))

    bit_idx = 0
    total_bits = len(bits)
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
                    if bit_idx < total_bits:
                        modules[r][c] = bits[bit_idx]
                        bit_idx += 1
                    else:
                        modules[r][c] = False
        upward = not upward
        right -= 2


def _line_penalty_n1_n3(line: Sequence[bool]) -> int:
    penalty = 0
    length = len(line)

    # N1: runs of 5 or more same-color modules
    run_color = line[0]
    run_len = 1
    for i in range(1, length):
        if line[i] == run_color:
            run_len += 1
        else:
            if run_len >= 5:
                penalty += 3 + (run_len - 5)
            run_color = line[i]
            run_len = 1
    if run_len >= 5:
        penalty += 3 + (run_len - 5)

    # N3: finder-like pattern with 4 light modules on either side
    pat_a = (True, False, True, True, True, False, True, False, False, False, False)
    pat_b = (False, False, False, False, True, False, True, True, True, False, True)
    t_line = tuple(line)
    for i in range(length - 10):
        window = t_line[i : i + 11]
        if window == pat_a or window == pat_b:
            penalty += 40
    return penalty


def _compute_penalty(modules: list[list[bool]]) -> int:
    size = len(modules)
    penalty = 0

    # N1 + N3 for rows
    for r in range(size):
        penalty += _line_penalty_n1_n3(modules[r])

    # N1 + N3 for columns
    for c in range(size):
        col = [modules[r][c] for r in range(size)]
        penalty += _line_penalty_n1_n3(col)

    # N2: 2x2 same-color blocks
    for r in range(size - 1):
        row_cur = modules[r]
        row_nxt = modules[r + 1]
        for c in range(size - 1):
            v = row_cur[c]
            if v == row_cur[c + 1] == row_nxt[c] == row_nxt[c + 1]:
                penalty += 3

    # N4: dark module ratio deviation from 50%
    dark = sum(sum(1 for cell in row if cell) for row in modules)
    pct = (dark * 100.0) / (size * size)
    steps = int(abs(pct - 50.0) / 5.0)
    penalty += steps * 10
    return penalty


def _apply_mask(
    base_modules: list[list[bool]],
    is_func: list[list[bool]],
    mask: int,
) -> list[list[bool]]:
    size = len(base_modules)
    out = [row[:] for row in base_modules]
    for r in range(size):
        for c in range(size):
            if not is_func[r][c] and _mask_condition(mask, r, c):
                out[r][c] = not out[r][c]
    return out


def encode_qr(
    text: str | bytes,
    ecc: str = "M",
    min_version: int = 1,
    max_version: int = 10,
) -> tuple[int, list[list[bool]]]:
    """Encode UTF-8 text or bytes into a QR matrix using Byte Mode (v1..10, ECC L/M)."""
    ecc_up = ecc.upper()
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    version = _select_version(len(data), ecc_up, min_version, max_version)
    data_cw = _encode_data_codewords(data, version, ecc_up)
    interleaved = _interleave_blocks(data_cw, version, ecc_up)

    base_modules, is_func = _build_base_matrix(version)
    _place_codewords(base_modules, is_func, interleaved)

    size = len(base_modules)
    best_matrix: list[list[bool]] | None = None
    best_penalty = 1 << 30
    for mask in range(8):
        cand = _apply_mask(base_modules, is_func, mask)
        fmt = compute_format_bits(ecc_up, mask)
        dummy_func = [[False] * size for _ in range(size)]
        _write_format_bits(cand, dummy_func, size, fmt)
        score = _compute_penalty(cand)
        if score < best_penalty:
            best_penalty = score
            best_matrix = cand
    assert best_matrix is not None
    return version, best_matrix


def render_qr_svg(
    text: str | bytes,
    ecc: str = "M",
    border: int = 4,
    dark_color: str = "#121826",
    light_color: str = "#f8fafc",
    title: str = "LAN-Drop QR",
) -> str:
    """Render QR code as a compact inline SVG string with merged horizontal runs."""
    if border < 0:
        raise ValueError("border must be non-negative")
    _, matrix = encode_qr(text, ecc=ecc)
    size = len(matrix)
    dim = size + border * 2
    parts: list[str] = []
    for r, row in enumerate(matrix):
        y = r + border
        c = 0
        while c < size:
            if not row[c]:
                c += 1
                continue
            start = c
            while c < size and row[c]:
                c += 1
            width = c - start
            parts.append(f"M{start + border} {y}h{width}v1h-{width}z")
    path_d = "".join(parts)
    safe_title = html.escape(title, quote=True)
    safe_dark = html.escape(dark_color, quote=True)
    safe_light = html.escape(light_color, quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'shape-rendering="crispEdges" role="img" aria-label="{safe_title}">'
        f'<rect width="{dim}" height="{dim}" fill="{safe_light}"/>'
        f'<path fill="{safe_dark}" d="{path_d}"/>'
        f"</svg>"
    )
