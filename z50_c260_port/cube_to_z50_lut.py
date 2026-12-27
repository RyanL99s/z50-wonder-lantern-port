# SPDX-License-Identifier: MIT
"""Convert any standard Adobe .cube 3D LUT into Z50's compact WL3L binary (Z50/LUT.BIN).

Format (WL3L v1, 14,747 bytes total for N=17):
  offset 0: magic b'WL3L' (4 bytes)
  offset 4: u16 size (17)
  offset 6: u16 flags (0)
  offset 8: size^3 * 3 bytes of u8 RGB output (R fastest, then G, then B)

Usage:
  python cube_to_z50_lut.py input.cube output/z50_card/Z50/LUT.BIN
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

N = 17
MAGIC = b'WL3L'


def load_cube(path: Path) -> tuple[int, list[tuple[float, float, float]]]:
    size = 0
    rows: list[tuple[float, float, float]] = []
    for raw in path.read_text(encoding='utf-8', errors='ignore').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.upper().startswith('LUT_3D_SIZE'):
            size = int(line.split()[1])
            continue
        if line[0].isalpha():
            continue
        parts = line.split()
        if len(parts) >= 3:
            rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
    if size < 2 or len(rows) != size ** 3:
        raise ValueError(f'Invalid .cube LUT: size={size}, entries={len(rows)}')
    return size, rows


def sample_trilinear(size: int, rows: list[tuple[float, float, float]], r: float, g: float, b: float) -> tuple[int, int, int]:
    s = size - 1
    rf, gf, bf = r * s, g * s, b * s
    r0 = min(int(rf), s - 1); r1 = r0 + 1; dr = rf - r0
    g0 = min(int(gf), s - 1); g1 = g0 + 1; dg = gf - g0
    b0 = min(int(bf), s - 1); b1 = b0 + 1; db = bf - b0

    def at(ri, gi, bi):
        return rows[ri + size * (gi + size * bi)]

    out = [0.0, 0.0, 0.0]
    for c in range(3):
        c000 = at(r0, g0, b0)[c]; c100 = at(r1, g0, b0)[c]
        c010 = at(r0, g1, b0)[c]; c110 = at(r1, g1, b0)[c]
        c001 = at(r0, g0, b1)[c]; c101 = at(r1, g0, b1)[c]
        c011 = at(r0, g1, b1)[c]; c111 = at(r1, g1, b1)[c]
        c00 = c000 + (c100 - c000) * dr
        c10 = c010 + (c110 - c010) * dr
        c01 = c001 + (c101 - c001) * dr
        c11 = c011 + (c111 - c011) * dr
        c0 = c00 + (c10 - c00) * dg
        c1 = c01 + (c11 - c01) * dg
        out[c] = c0 + (c1 - c0) * db
    return tuple(max(0, min(255, int(round(v * 255.0)))) for v in out)  # type: ignore[return-value]


def pack_wl3l(size: int, rows: list[tuple[float, float, float]]) -> bytes:
    buf = bytearray(struct.pack('<4sHH', MAGIC, N, 0))
    for bi in range(N):
        b = bi / (N - 1)
        for gi in range(N):
            g = gi / (N - 1)
            for ri in range(N):
                r = ri / (N - 1)
                ro, go, bo = sample_trilinear(size, rows, r, g, b)
                buf.extend((ro, go, bo))
    return bytes(buf)


def build_identity_wl3l() -> bytes:
    rows = [(r / 1, g / 1, b / 1) for b in (0, 1) for g in (0, 1) for r in (0, 1)]
    return pack_wl3l(2, rows)


def main() -> int:
    if len(sys.argv) != 3:
        print('Usage: python cube_to_z50_lut.py <input.cube> <output_LUT.BIN>')
        return 1
    size, rows = load_cube(Path(sys.argv[1]))
    out = pack_wl3l(size, rows)
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_bytes(out)
    print(f'Converted {sys.argv[1]} ({size}^3) -> {sys.argv[2]} ({len(out)} bytes, WL3L {N}^3)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
