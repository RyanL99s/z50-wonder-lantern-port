# SPDX-License-Identifier: MIT
"""Verify the Nikon Z50 C 2.60 CameraProfile scaffold against unpacked eg1630_026000.bi."""
from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from z50_260 import CONTAINER_SHA256, CONTAINER_SIZE, UNVERIFIED_ITEMS, z50_c260  # noqa: E402

Z50_BIN = ROOT / 'firmware' / 'Z_50_0260.bin'
Z50_EG = ROOT / 'firmware' / 'z50_unpacked' / 'eg1630_026000.bi'


def main() -> int:
    profile = z50_c260()
    print(f'Profile: {profile.model} {profile.firmware} ({profile.key})')

    container_errors = 0
    if Z50_BIN.exists():
        raw = Z50_BIN.read_bytes()
        h = hashlib.sha256(raw).hexdigest()
        ok = (len(raw) == CONTAINER_SIZE and h == CONTAINER_SHA256)
        print(f'Container Z_50_0260.bin: size={len(raw)} sha256={h} -> {"OK" if ok else "MISMATCH"}')
        if not ok:
            container_errors = 1
    else:
        print(f'Container not found at {Z50_BIN} (skipping outer check)')

    if not Z50_EG.exists():
        print(f'ERROR: Unpacked EG module not found at {Z50_EG}')
        return 1

    eg = Z50_EG.read_bytes()
    problems = profile.verify(eg)
    missing = profile.missing()

    print(f'\nVerified EG module: {Z50_EG.name} ({len(eg)} bytes)')
    print(f'  Base          : 0x{profile.base:08X}')
    print(f'  Code (RW alias): 0x{profile.code[0]:08X}..0x{profile.code[1]:08X} (alias +0x{profile.alias:08X})')
    print(f'  RAM           : 0x{profile.ram[0]:08X}..0x{profile.ram[1]:08X}')
    print(f'  Scatter[0]    : {[hex(x) for x in profile.scatter]}')
    print(f'  Natives set   : {len(profile.natives)}')
    print(f'  Data set      : {len(profile.data)}')
    print(f'  Anchors set   : {len(profile.anchors)}')
    print(f'  Exports set   : {len(profile.exports)}')

    # Verify Wi-Fi 34-record country table matches 22 valid AA slots (Z50 has 11 unique reserved slots)
    wifi_ref, wifi_bytes = profile.export('wifi.country_table_ref')
    tbase = struct.unpack('<I', wifi_bytes)[0]
    valid = tuple(range(1, 11)) + tuple(range(14, 26))
    actual_bytes = eg[tbase - profile.base : tbase - profile.base + 34 * 12]
    valid_ok = all(
        actual_bytes[i * 12 : i * 12 + 8] == struct.pack('<4sI', b'AA\0\0', i)
        for i in valid
    )
    reserved_nonzero = sum(
        1 for i in range(34) if i not in valid and any(actual_bytes[i * 12 : (i + 1) * 12])
    )
    print(f'  Wi-Fi table @ 0x{tbase:08X}: {"OK (22 valid AA slots; " + str(reserved_nonzero) + " non-zero Z50 reserved slots)" if valid_ok else "DIFFERS"}')

    # Verify video stock matrix
    mat_addr, _ = profile.export('video.stock_matrix')
    mat = [hex(x) for x in struct.unpack_from('<9I', eg, mat_addr - profile.base)]
    print(f'  Video matrix @ 0x{mat_addr:08X}: {mat}')

    # Verify actual EG1630??.BIN updater table entry
    upd_ok = b'EG1630??.BIN' in eg and b'Z_50_???.BIN' in eg
    print(f'  Standalone EG1630??.BIN in updater table: {"YES" if upd_ok else "NO"}')

    # Check if problems are ONLY missing items (i.e. ZERO mismatched bytes/hashes/anchors!)
    real_errors = [p for p in problems if not p.startswith('missing ')]
    if container_errors:
        real_errors.insert(0, f'Container Z_50_0260.bin size/sha256 mismatch (expected {CONTAINER_SIZE} B / {CONTAINER_SHA256})')
    print(f'\nByte/hash/anchor verification errors: {len(real_errors)}')
    for e in real_errors:
        print(f'  ERROR: {e}')

    print(f'\nStill missing from REQUIRED ({len(missing)}):')
    for m in missing:
        print(f'  - {m}')

    print('\nAdditional porting items to verify before flashing:')
    for item in UNVERIFIED_ITEMS:
        print(f'  * {item}')

    return 0 if not real_errors else 2


if __name__ == '__main__':
    raise SystemExit(main())
