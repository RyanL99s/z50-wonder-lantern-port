# SPDX-License-Identifier: MIT
"""Repository hygiene & reproducible-build hash verifier for z50-wonder-lantern-port.

Usage:
  python z50_c260_port/check_repro.py --hygiene-only   # CI / no Nikon firmware needed
  python z50_c260_port/check_repro.py                  # Full check incl. local output/z50_card/
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'output' / 'z50_card'
MENU_OUT = ROOT / 'output' / 'z50_card_menu_test'

EXPECTED_EG_SIZE = 31_409_130
EXPECTED_EG_SHA256 = '22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0'
EXPECTED_PATCH_SIZE = 19_520
EXPECTED_PATCH_SHA256 = '66c9be5584c98fc4930e052f18d49d64e4347a4ac280f62037e50632f84336e2'
EXPECTED_MENU_PATCH_SIZE = 27_472
EXPECTED_MENU_PATCH_SHA256 = '914d83ab10e4c41cda94dd8c436d3d81362949ec89c195d5d59650ce27a8173c'
EXPECTED_UPSTREAM_SHA256 = {
    'assembly.py': 'dd92b97ba9b1136bbb9d2b46a6bc639e3edf7bf35d69f83e92aa205e52bb87d3',
    'card.py': 'f140c4f446927715ba74eac18b24cdddedf90c193e1af0f0e14ec293b5d8e5f7',
    'features/card/loader.py': '080558b677af3c0f4c3bc011f8a182d5469af6e6a8e164528f64fb9a8b9b0810',
    'features/video/bitrate.py': '93426b847ffec8106052a02cb88bd27b4d7407291d3492ab3fb2acd08be24fb6',
    'features/video/rotation.py': '5b1d0e2c309db78fb975fa9094dda9819ddb3a074df7e787fc976bae40d513ff',
    'features/connect/mtp_fast.py': 'ed31f660dd890bde5e078c50fbb86dd745f848d34b91a8467fdbfffa53c7ed8c',
    'platform/profile.py': 'e9f06f48f8a0955616da9a7ea718903145e4bb1537dc71e4a16eb9304713bf45',
    'sound_wav.py': '85808efaad311f37be3a2837cba40b67f9c29d467f3161d55e1619c98f04a181',
}
EXPECTED_GRID_ADDRS = {
    '0x106627c2', '0x106627ce', '0x106627e2', '0x106627ee', '0x10662802', '0x1066280e',
}
FORBIDDEN_EXTS = {'.bin', '.bi', '.patch', '.cube', '.gz', '.zip', '.log'}
FORBIDDEN_TOKENS = ('C:\\Users\\', 'c:/users/', '.gemini\\antigravity')


def check_hygiene() -> int:
    errors = 0
    for p in sorted(ROOT.rglob('*')):
        if not p.is_file():
            continue
        if '.git' in p.parts or '__pycache__' in p.parts or 'output' in p.parts or 'firmware' in p.parts:
            continue
        if any(x in p.parts for x in ('wonder-lantern-z30-main', 'Fenestra-main', 'nikon-z50-firmware-tools-main', 'open-camera-firmware-main', 'github_release')):
            continue
        if p.suffix.lower() in FORBIDDEN_EXTS:
            print(f'[FAIL] Forbidden binary file in repo tree: {p.relative_to(ROOT)}')
            errors += 1
        if p.suffix.lower() in {'.py', '.md', '.c', '.json', '.yml', '.yaml', '.txt'}:
            txt = p.read_text(encoding='utf-8', errors='ignore')
            low = txt.lower()
            for tok in FORBIDDEN_TOKENS:
                if tok.lower() in low and p.name != 'check_repro.py':
                    print(f'[FAIL] Personal path token {tok!r} in {p.relative_to(ROOT)}')
                    errors += 1
    if errors == 0:
        print('[PASS] Repo hygiene check (0 forbidden binaries, 0 personal paths)')
    return errors


def check_outputs() -> int:
    errors = 0
    eg = OUT / 'EG163026.BIN'
    wp = OUT / 'Z50' / 'WL.PATCH'
    wpm = OUT / 'Z50' / 'WL.PATCH.json'
    egm = OUT / 'EG163026.json'
    for p in (eg, wp, wpm, egm):
        if not p.exists():
            print(f'[FAIL] Missing build output: {p}')
            return 1

    def _require(cond: bool, msg: str) -> None:
        if not cond:
            raise ValueError(msg)

    eg_bytes = eg.read_bytes()
    eg_sha = hashlib.sha256(eg_bytes).hexdigest()
    _require(len(eg_bytes) == EXPECTED_EG_SIZE, f'EG size {len(eg_bytes)} != {EXPECTED_EG_SIZE}')
    _require(eg_sha == EXPECTED_EG_SHA256, f'EG sha256 {eg_sha} != {EXPECTED_EG_SHA256}')
    print(f'[PASS] EG163026.BIN exact match ({len(eg_bytes):,} B, sha256={eg_sha[:16]}...)')

    wp_bytes = wp.read_bytes()
    wp_sha = hashlib.sha256(wp_bytes).hexdigest()
    _require(len(wp_bytes) == EXPECTED_PATCH_SIZE, f'WL.PATCH size {len(wp_bytes)} != {EXPECTED_PATCH_SIZE}')
    _require(wp_sha == EXPECTED_PATCH_SHA256, f'WL.PATCH sha256 {wp_sha} != {EXPECTED_PATCH_SHA256}')
    print(f'[PASS] Z50/WL.PATCH exact match ({len(wp_bytes):,} B, sha256={wp_sha[:16]}...)')

    mp = MENU_OUT / 'Z50' / 'WL.PATCH'
    mpm = MENU_OUT / 'Z50' / 'WL.PATCH.json'
    if mp.exists() and mpm.exists():
        mp_bytes = mp.read_bytes()
        mp_sha = hashlib.sha256(mp_bytes).hexdigest()
        _require(len(mp_bytes) == EXPECTED_MENU_PATCH_SIZE, f'Menu WL.PATCH size {len(mp_bytes)} != {EXPECTED_MENU_PATCH_SIZE}')
        _require(mp_sha == EXPECTED_MENU_PATCH_SHA256, f'Menu WL.PATCH sha256 {mp_sha} != {EXPECTED_MENU_PATCH_SHA256}')
        m_meta = json.loads(mpm.read_text(encoding='utf-8'))
        _require(m_meta['relocation_3base_verified'] is True, 'Menu 3-base relocation check not verified')
        print(f'[PASS] Menu Z50/WL.PATCH exact match ({len(mp_bytes):,} B, sha256={mp_sha[:16]}...)')
    else:
        print(f'[WARN] Menu output not found at {mp} (skipping menu hash check)')

    upstream_dir = ROOT / 'wonder-lantern-z30-main' / 'src' / 'z30_extensions'
    if upstream_dir.exists():
        for rel, expected_h in EXPECTED_UPSTREAM_SHA256.items():
            up = upstream_dir / rel
            _require(up.exists(), f'Missing pinned upstream file: {rel}')
            got_h = hashlib.sha256(up.read_bytes()).hexdigest()
            _require(got_h == expected_h, f'Upstream {rel} sha256 mismatch: {got_h} != {expected_h}')
        print(f'[PASS] Pinned upstream wonder-lantern-z30 ({len(EXPECTED_UPSTREAM_SHA256)} imported files exact SHA-256 match)')
    else:
        print(f'[WARN] Upstream dir not found at {upstream_dir} (skipping upstream pin check)')

    meta = json.loads(wpm.read_text(encoding='utf-8'))
    _require(meta['relocation_3base_verified'] is True, '3-base relocation check not verified')
    _require(len(meta['features']) - 1 == 16, f'Expected 16 features, got {len(meta["features"]) - 1}')
    # Enforce <180 Mbps safety cap on all bitrate rows
    for mode, row in meta['features']['bitrate_slowmo_uncap']['rows'].items():
        if row['max_mbps'] >= 180:
            print(f'[FAIL] Unsafe bitrate >= 180 Mbps in {mode}: {row}')
            errors += 1
    # Verify camera-verified 6-byte native d8 grid3x3 addresses
    _require(set(meta['features']['grid3x3']['addresses']) == EXPECTED_GRID_ADDRS, 'Unexpected grid3x3 addresses')
    eg_meta = json.loads(egm.read_text(encoding='utf-8'))
    _require(eg_meta['loader_cell'] == '0xc19015f0', f'Unexpected loader_cell: {eg_meta["loader_cell"]}')
    _require(meta['resident_id'] == eg_meta['resident_id'],
             f'resident_id mismatch between EG ({eg_meta["resident_id"]}) and WL.PATCH ({meta["resident_id"]})')
    if errors == 0:
        print('[PASS] Safety invariants (<180 Mbps, native d8 grid3x3, 3-base relocs, 16 features, loader_cell, paired resident_id)')
    return errors


def main() -> int:
    hygiene_only = '--hygiene-only' in sys.argv[1:]
    errs = check_hygiene()
    if not hygiene_only:
        errs += check_outputs()
    return 1 if errs else 0


if __name__ == '__main__':
    raise SystemExit(main())
