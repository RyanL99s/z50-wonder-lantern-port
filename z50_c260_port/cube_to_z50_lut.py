# SPDX-License-Identifier: MIT
"""Convert any standard Adobe .cube 3D LUT into Z50's compact WL3L binary (Z50/LUT.BIN).

Format (WL3L v1, 14,747 bytes total for N=17):
  offset 0: magic b'WL3L' (4 bytes)
  offset 4: u16 size (17)
  offset 6: u16 flags (0)
  offset 8: size^3 * 3 bytes of u8 RGB output (R fastest, then G, then B)

Usage:
  python cube_to_z50_lut.py <input.cube> <output_LUT.BIN>
  python cube_to_z50_lut.py --self-test
"""
from __future__ import annotations

import struct
import sys
import tempfile
from pathlib import Path

N = 17
MAGIC = b'WL3L'
EXPECTED_BYTES = 8 + N * N * N * 3


def parse_cube_with_domain(
    text: str,
) -> tuple[int, list[tuple[float, float, float]], tuple[float, float, float], tuple[float, float, float]]:
    size = 0
    rows: list[tuple[float, float, float]] = []
    domain_min = (0.0, 0.0, 0.0)
    domain_max = (1.0, 1.0, 1.0)
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith('LUT_1D_SIZE'):
            raise ValueError('1D .cube LUTs are not supported; provide a 3D LUT (LUT_3D_SIZE).')
        if upper.startswith('LUT_3D_SIZE'):
            size = int(line.split()[1])
            continue
        if upper.startswith('DOMAIN_MIN'):
            parts = line.split()
            if len(parts) >= 4:
                domain_min = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if upper.startswith('DOMAIN_MAX'):
            parts = line.split()
            if len(parts) >= 4:
                domain_max = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if line[0].isalpha():
            continue
        parts = line.split()
        if len(parts) >= 3:
            rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
    if size < 2 or len(rows) != size ** 3:
        raise ValueError(f'Invalid .cube LUT: size={size}, entries={len(rows)}')
    for c in range(3):
        if domain_max[c] <= domain_min[c]:
            raise ValueError(f'Invalid .cube domain: {domain_min}..{domain_max}')
    return size, rows, domain_min, domain_max


def parse_cube_text(text: str) -> tuple[int, list[tuple[float, float, float]]]:
    size, rows, _, _ = parse_cube_with_domain(text)
    return size, rows


def load_cube(path: Path) -> tuple[int, list[tuple[float, float, float]]]:
    return parse_cube_text(path.read_text(encoding='utf-8', errors='ignore'))


def _norm_domain(v: float, dmin: float, dmax: float) -> float:
    return max(0.0, min(1.0, (v - dmin) / (dmax - dmin)))


def sample_trilinear(
    size: int,
    rows: list[tuple[float, float, float]],
    r: float,
    g: float,
    b: float,
    domain_min: tuple[float, float, float] = (0.0, 0.0, 0.0),
    domain_max: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> tuple[int, int, int]:
    r = _norm_domain(r, domain_min[0], domain_max[0])
    g = _norm_domain(g, domain_min[1], domain_max[1])
    b = _norm_domain(b, domain_min[2], domain_max[2])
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


def pack_wl3l(
    size: int,
    rows: list[tuple[float, float, float]],
    domain_min: tuple[float, float, float] = (0.0, 0.0, 0.0),
    domain_max: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> bytes:
    buf = bytearray(struct.pack('<4sHH', MAGIC, N, 0))
    for bi in range(N):
        b = bi / (N - 1)
        for gi in range(N):
            g = gi / (N - 1)
            for ri in range(N):
                r = ri / (N - 1)
                ro, go, bo = sample_trilinear(size, rows, r, g, b, domain_min, domain_max)
                buf.extend((ro, go, bo))
    return bytes(buf)


def build_identity_wl3l() -> bytes:
    rows = [(float(r), float(g), float(b)) for b in (0, 1) for g in (0, 1) for r in (0, 1)]
    return pack_wl3l(2, rows)


def self_test() -> int:
    # 1. Identity .cube with comments & DOMAIN_MIN/MAX
    cube_txt = '\n'.join([
        'TITLE "Self-test identity" # inline comment',
        'DOMAIN_MIN 0.0 0.0 0.0',
        'DOMAIN_MAX 1.0 1.0 1.0',
        'LUT_3D_SIZE 2',
        *(f'{r} {g} {b}' for b in (0, 1) for g in (0, 1) for r in (0, 1)),
    ])
    with tempfile.NamedTemporaryFile('w', suffix='.cube', delete=False, encoding='utf-8') as tf:
        tf.write(cube_txt)
        tpath = Path(tf.name)
    def _require(cond: bool, msg: str) -> None:
        if not cond:
            raise ValueError(msg)

    try:
        sz, rows = load_cube(tpath)
        _require(sz == 2 and len(rows) == 8, f'bad cube load: sz={sz} len={len(rows)}')
        blob = pack_wl3l(sz, rows)
        _require(len(blob) == EXPECTED_BYTES, f'bad size {len(blob)}')
        magic, n_hdr, flags = struct.unpack_from('<4sHH', blob, 0)
        _require(magic == MAGIC and n_hdr == N and flags == 0, f'bad hdr: {magic!r} {n_hdr} {flags}')
        # Black corner (0,0,0) -> (0,0,0), White corner (16,16,16) -> (255,255,255)
        _require(blob[8:11] == bytes((0, 0, 0)), f'bad black corner: {blob[8:11]!r}')
        _require(blob[-3:] == bytes((255, 255, 255)), f'bad white corner: {blob[-3:]!r}')
        # Red corner (16,0,0) -> (255,0,0)
        r_off = 8 + 16 * 3
        _require(blob[r_off:r_off + 3] == bytes((255, 0, 0)), f'bad red corner: {blob[r_off:r_off+3]!r}')
    finally:
        tpath.unlink(missing_ok=True)

    # 2. Non-default DOMAIN_MIN/MAX scales & clamps input properly
    dom_txt = '\n'.join([
        'DOMAIN_MIN 0.25 0.25 0.25',
        'DOMAIN_MAX 0.75 0.75 0.75',
        'LUT_3D_SIZE 2',
        *(f'{r} {g} {b}' for b in (0, 1) for g in (0, 1) for r in (0, 1)),
    ])
    sz2, rows2, dmin, dmax = parse_cube_with_domain(dom_txt)
    blob2 = pack_wl3l(sz2, rows2, dmin, dmax)
    # Input 0.25 (index 4/16) -> 0; input 0.75 (index 12/16) -> 255; input 0.50 (index 8/16) -> ~128
    def _px(ri, gi, bi):
        o = 8 + (ri + N * (gi + N * bi)) * 3
        return tuple(blob2[o:o + 3])
    _require(_px(0, 0, 0) == (0, 0, 0) and _px(4, 4, 4) == (0, 0, 0), 'domain min clamp failed')
    _require(_px(12, 12, 12) == (255, 255, 255) and _px(16, 16, 16) == (255, 255, 255), 'domain max clamp failed')
    _require(_px(8, 8, 8) == (128, 128, 128), f'domain mid mismatch: {_px(8, 8, 8)}')

    # 3. Reject 1D LUT explicitly
    try:
        parse_cube_text('LUT_1D_SIZE 2\n0 0 0\n1 1 1\n')
    except ValueError:
        pass
    else:
        raise AssertionError('1D LUT should have been rejected')

    print(f'cube_to_z50_lut self-test PASSED ({EXPECTED_BYTES:,} B WL3L {N}^3)')
    return 0


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == '--self-test':
        return self_test()
    if len(sys.argv) != 3:
        print('Usage: python cube_to_z50_lut.py <input.cube> <output_LUT.BIN> | --self-test')
        return 1
    text = Path(sys.argv[1]).read_text(encoding='utf-8', errors='ignore')
    size, rows, dmin, dmax = parse_cube_with_domain(text)
    out = pack_wl3l(size, rows, dmin, dmax)
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_bytes(out)
    print(f'Converted {sys.argv[1]} ({size}^3, domain {dmin}..{dmax}) -> {sys.argv[2]} ({len(out)} bytes, WL3L {N}^3)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
