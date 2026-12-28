# SPDX-License-Identifier: MIT
"""Automated Z30 C 1.20 -> Z50 C 2.60 feature hook scanner.

Scans every major Wonder Lantern Z30 feature module, extracts its primary stock
code hook sites (0x10020000..0x106FFFFF), and runs exact + masked Thumb-2
instruction-skeleton matching against the unpacked Nikon Z50 eg1630_026000.bi.

Produces: z50_feature_matrix.json (strictly factual; NEVER guesses addresses).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

ROOT = Path(__file__).resolve().parent.parent
WL_FEAT = ROOT / 'wonder-lantern-z30-main' / 'src' / 'z30_extensions' / 'features'
Z30_EG_PATH = ROOT / 'firmware' / 'z30_unpacked' / 'eg2090_0120a0.bi'
Z50_EG_PATH = ROOT / 'firmware' / 'z50_unpacked' / 'eg1630_026000.bi'
OUT_JSON = Path(__file__).resolve().parent / 'z50_feature_matrix.json'

BASE = 0x10020000
CODE_END = 0x10700000

# Feature name -> list of primary Z30 source files (relative to features/)
FEATURE_FILES: dict[str, tuple[str, ...]] = {
    'custom-disp':          ('liveview/custom_disp.py', 'liveview/full_info_windows.py', 'liveview/full_info.py'),
    'red-night':            ('liveview/red_night.py', 'liveview/red_night_ui.py'),
    'starlight':            ('liveview/starlight.py',),
    'shutter-sound':        ('sound/shutter_sound.py', 'sound/audio.py', 'sound/settings.py'),
    'm900':                 ('photo/long_exposure.py',),
    'mtp-fast':             ('connect/mtp_fast.py',),
    'video-rot':            ('video/rotation.py',),
    'bitrate-slowmo-uncap': ('video/bitrate.py',),
    'aspect-profiles':      ('aspect/native_lv.py', 'aspect/frame.py', 'aspect/raw_playback.py', 'aspect/xmp_crop.py'),
    'photo-zebra':          ('photo/zebra.py', 'photo/fn_zebra.py'),
    'imenu-page2':          ('photo/imenu_page2.py',),
    'wifi-5ghz':            ('connect/wifi_5ghz.py',),
    'skin-soften':          ('photo/skin_soften.py', 'photo/skin_soften_payload.py'),
    'soft-focus':           ('photo/soft_focus.py', 'photo/soft_focus_payload.py'),
    'photo-lut':            ('photo/photo_lut.py', 'lut/core.py', 'photo/color_badge.py'),
    'film-grain':           ('photo/film_grain.py', 'photo/film_grain_payload.py'),
    'date-stamp':           ('photo/date_stamp.py',),
    'portrait-ui':          ('portrait/layout.py', 'portrait/menu.py'),
    'gyro-evr':             ('gyro/evr.py', 'gyro/payload.py', 'gyro/imu_embedding.py'),
    '3d-tracking':          ('tracking3d/tracking.py', 'tracking3d/boxes.py'),
    'af-frame-colour':      ('photo/af_frame_colour.py',),
    'af-jump-confirm':      ('photo/af_jump_confirm.py', 'photo/af_jump_confirm_payload.py'),
    'af-tracker':           ('photo/af_tracker.py', 'photo/af_tracker_payload.py'),
    'focus-lock':           ('photo/focus_lock.py', 'photo/focus_lock_payload.py'),
    'iso-double-click':     ('photo/iso_double_click.py',),
    'focal-length':         ('photo/focal_length.py',),
    'nef-menu':             ('nef/compression.py', 'nef/menu.py'),
    'pre-capture':          ('research/precapture_core.py', 'research/precapture_capture.py', 'research/precapture_payload.py'),
    'live-photo':           ('research/live_photo.py', 'research/live_photo_payload.py'),
    'open-gate':            ('research/open_gate.py', 'research/native_og.py'),
    'oversampled-1080p':    ('research/oversampled_1080p.py', 'research/oversampled_copy.py'),
    'battery-percent':      ('photo/battery_percent.py',),
    'net-priority':         ('connect/net_priority.py', 'connect/net_priority_payload.py'),
    'af-priority':          ('photo/af_priority.py',),
    'subject-shield':       ('photo/subject_shield.py', 'photo/subject_shield_payload.py'),
    'track-recover':        ('photo/track_recover.py', 'photo/track_recover_payload.py'),
    'menu-framework':       ('menu/framework.py', 'menu/tab.py', 'menu/page.py', 'menu/images.py'),
}

# Match ANY assigned/listed 0x10020000..0x106FFFFF code address (named or in dicts/tuples).
CONST_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]{0,30})\s*[:=]\s*\(?\s*(0x10[0-6][0-9A-Fa-f]{5})\b')
BARE_RE = re.compile(r'\b(0x10[0-6][0-9A-Fa-f]{5})\b')
SKIP_NAMES = {'BASE', 'CODE_LO', 'CODE_HI', 'END', 'CAPACITY', 'LIMIT', 'START', 'SIZE', 'ROM_LO', 'ROM_HI'}


def extract_sites(rel_files: tuple[str, ...]) -> list[tuple[str, int]]:
    seen = set()
    out = []
    for rel in rel_files:
        p = WL_FEAT / rel
        if not p.exists():
            continue
        text = p.read_text(encoding='utf-8', errors='ignore')
        # Strip comment-only lines to focus on actual code literals
        lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith('#')]
        clean = '\n'.join(lines)
        for m in CONST_RE.finditer(clean):
            name, val_s = m.group(1), m.group(2)
            if name in SKIP_NAMES:
                continue
            addr = int(val_s, 16)
            if not (BASE <= addr < CODE_END - 32) or addr % 2 != 0 or addr in seen:
                continue
            seen.add(addr)
            out.append((name, addr))
        if len(out) < 4:
            for m in BARE_RE.finditer(clean):
                addr = int(m.group(1), 16)
                if not (BASE <= addr < CODE_END - 32) or addr % 2 != 0 or addr in seen:
                    continue
                seen.add(addr)
                out.append((f'addr_{addr:x}', addr))
                if len(out) >= 12:
                    break
    return out[:14]  # cap per feature for fast, high-signal report


def main() -> int:
    z30 = Z30_EG_PATH.read_bytes()
    z50 = Z50_EG_PATH.read_bytes()
    z50_code = z50[:CODE_END - BASE]
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    def make_regex(raw: bytes, addr: int, max_insns: int) -> tuple[bytes, int]:
        parts = []
        insns = list(md.disasm(raw, addr))[:max_insns]
        for insn in insns:
            b = bytes(insn.bytes)
            m = insn.mnemonic
            if m in ('bl', 'blx') and len(b) == 4:
                parts.append(rb'.[\xf0-\xf7].[\xc0-\xff]')
            elif m == 'ldr' and '[pc' in insn.op_str:
                parts.append((rb'.' + bytes([b[1]])) if len(b) == 2 else (re.escape(b[:2]) + rb'..'))
            elif m in ('movw', 'movt') and len(b) == 4:
                parts.append(rb'....')
            elif m in ('b', 'b.w') and len(b) == 4:
                parts.append(rb'.[\xf0-\xf7].[\x80-\xbf]')
            elif m.startswith('b') and len(b) == 2 and m not in ('bic', 'bkpt', 'bfi', 'bfc'):
                parts.append(rb'.' + bytes([b[1]]))
            else:
                parts.append(re.escape(b))
        return b''.join(parts), len(insns)

    def match_site(sname: str, addr: int) -> dict:
        off = addr - BASE
        raw = z30[off:off + 64]
        key_driven = any(tok in sname.upper() for tok in ('GETTER', 'SETTER', 'PROP', 'FLAG', 'READ_KEY', 'GET_KEY'))
        # 1. Exact 32B / 24B prefix
        for L in (32, 24):
            hits = []
            p = 0
            while len(hits) < 6:
                i = z50_code.find(raw[:L], p)
                if i < 0:
                    break
                if i % 2 == 0:
                    hits.append(BASE + i)
                p = i + 2
            if len(hits) == 1:
                return dict(status='UNIQUE', method=f'EXACT({L}B)', z50=[hex(hits[0])])
            if 1 < len(hits) <= 5:
                return dict(status='MULTI', method=f'EXACT({L}B)', z50=[hex(h) for h in hits])
        # 2. Masked Thumb-2 instruction skeleton (16 -> 12 -> 10 insns)
        for ni in (16, 12, 10):
            pat, got = make_regex(raw, addr, ni)
            if got < 6:
                continue
            hits = []
            for m in re.finditer(pat, z50_code, re.S):
                if m.start() % 2 == 0:
                    hits.append(BASE + m.start())
                    if len(hits) >= 6:
                        break
            if len(hits) == 1:
                entry = dict(status='UNIQUE', method=f'MASK({got}i)', z50=[hex(hits[0])])
                if key_driven:
                    entry['warning'] = 'MASK-only key-driven getter: verify setting key separately!'
                return entry
            if 1 < len(hits) <= 5:
                entry = dict(status='MULTI', method=f'MASK({got}i)', z50=[hex(h) for h in hits])
                if key_driven:
                    entry['warning'] = 'MASK-only key-driven getter: verify setting key separately!'
                return entry
        return dict(status='MISS', method='NONE', z50=[])

    results = {}
    print(f'{"Feature":22s} {"Sites":>5s} {"Unique":>6s} {"Multi":>5s} {"Miss":>4s} {"Warn":>4s}  Ratio')
    print('-' * 68)
    tot_s = tot_u = tot_m = tot_x = tot_w = 0
    for feat, files in FEATURE_FILES.items():
        sites = extract_sites(files)
        entries = []
        u = m = x = w = 0
        for sname, saddr in sites:
            res = match_site(sname, saddr)
            entries.append(dict(name=sname, z30=hex(saddr), **res))
            if 'warning' in res:
                w += 1
            if res['status'] == 'UNIQUE':
                u += 1
            elif res['status'] == 'MULTI':
                m += 1
            else:
                x += 1
        results[feat] = dict(files=list(files), total=len(sites), unique=u, multi=m, miss=x, warnings=w, sites=entries)
        tot_s += len(sites); tot_u += u; tot_m += m; tot_x += x; tot_w += w
        pct = (100.0 * u / len(sites)) if sites else 0.0
        print(f'{feat:22s} {len(sites):5d} {u:6d} {m:5d} {x:4d} {w:4d}  {pct:5.1f}%')

    print('-' * 68)
    pct = (100.0 * tot_u / tot_s) if tot_s else 0.0
    print(f'{"TOTAL":22s} {tot_s:5d} {tot_u:6d} {tot_m:5d} {tot_x:4d} {tot_w:4d}  {pct:5.1f}%')

    OUT_JSON.write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(f'\nSaved full matrix to {OUT_JSON}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
