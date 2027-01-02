# SPDX-License-Identifier: MIT
"""Experimental Z50 (C 2.60) menu-min + DLTP v5 integration build.

Outputs to `output/z50_card_dltp_test/Z50/WL.PATCH` so that:
  - `output/z50_card/Z50/WL.PATCH` (1B default) stays untouched.
  - `output/z50_card_menu_test/Z50/WL.PATCH` (1B menu, battery debounce only) stays untouched.
  - `EG163026.BIN` and Desktop curated kit stay untouched.

What this wiring adds on top of 1B menu-min:
  1. Embeds `z50_dltp.build_dltp_module(plan, install_teardown_hook=True)`,
     hooking stock `pool_teardown @ 0x100E4F1E` (original 12 B verified:
     `2de9f0410646012400eb4601`) with race-free `ST_BUSY` + `ST_DEFERRED_REL` release.
  2. Wraps the `jpeg_encode @ 0x100A9EBA` trampoline with `dltp_path_dispatch`:
     - Updates `ST_ACTIVE_PATH` (+0x30) on every encode:
         * `2` (`64M`)  when DLTP v5 64 MiB lease is loaded & active (`ST_TABLE != 0 && ST_LOADED_SLOT != 0 && ST_DEFERRED_REL == 0`)
         * `1` (`128K`) when WL3L fallback `lut_yuv_ptr != 0`
         * `0` (`SKIP`) otherwise (off / OOM / deferred release)
     - Preserves `r0..r3, r12, lr` and SP 100% identically when chaining to `jpeg_stub`.
  3. Exposes `dltp_info` metadata (`state_addr`, `ST_ACTIVE_PATH`, `entries`,
     `pool_candidates = [0x10, 0x00]`) in `WL.PATCH.json` for on-camera inspection.
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))

from z30_extensions.assembly import assemble, constant, jump  # noqa: E402
import build_z50_card as bzc  # noqa: E402
import z50_dltp as dltp  # noqa: E402
import z50_dltp_loader as dl  # noqa: E402
import z50_menu_min as mm  # noqa: E402

wl_card = bzc.wl_card
Z50_JPEG = 0x100A9EBA
Z50_JPEG_STOCK = bytes.fromhex('2de9f041012605460021')
DLTP_OUT_DIR = ROOT / 'output' / 'z50_card_dltp_test'


def add_dltp_integration(plan, info: dict) -> dict:
    """Wire z50_dltp + z50_dltp_loader + teardown hook + active-path dispatch into `plan`."""
    dltp_info = dltp.build_dltp_module(plan, install_teardown_hook=True)
    loader_info = dl.build_dltp_loader(plan, dltp_info)
    dltp_state = int(dltp_info['state_addr'], 16)
    lut_yuv_ptr_word = int(info['photo_lut']['lut_yuv_ptr_word'], 16)

    # Locate the existing jpeg_encode edit to recover the exact jpeg_stub target
    jpeg_edit_idx = None
    orig_jpeg_target = None
    for i, (addr, exp, repl, nm) in enumerate(plan.edits):
        if addr == Z50_JPEG:
            jpeg_edit_idx = i
            # jump() encodes `b.w` or `ldr.w pc, [pc, #0]; .word target|1`
            if len(repl) == 10:
                orig_jpeg_target = struct.unpack_from('<I', repl, 6)[0] & ~1
            elif len(repl) == 8:
                orig_jpeg_target = struct.unpack_from('<I', repl, 4)[0] & ~1
            break
    if jpeg_edit_idx is None or not orig_jpeg_target:
        raise ValueError('Could not locate existing Z50_JPEG edit to wrap with DLTP path dispatch')

    # Tiny register-preserving trampoline before jpeg_stub:
    # Updates ST_ACTIVE_PATH to 64M (2), 128K (1), or SKIP (0), then jumps straight to jpeg_stub.
    # Preserves r0..r3, r12, lr and leaves SP unchanged (8-byte aligned).
    disp_addr = plan.alloc(bytes(96))
    disp_code = assemble(f'''
        push {{r0-r3, lr}};
        {constant("r0", dltp_state)}
        ldr r1, [r0, #{dltp.ST_TABLE}];
        cmp r1, #0; beq chk_128k;
        ldr r1, [r0, #{dltp.ST_LOADED_SLOT}];
        cmp r1, #0; beq chk_128k;
        ldr r1, [r0, #{dltp.ST_DEFERRED_REL}];
        cmp r1, #0; bne chk_128k;
        movs r2, #{dltp.PATH_64M};
        b store_path;
        chk_128k:
        {constant("r1", lut_yuv_ptr_word)}
        ldr r1, [r1];
        cmp r1, #0;
        ite ne;
        movne r2, #{dltp.PATH_128K};
        moveq r2, #{dltp.PATH_SKIP};
        store_path:
        str r2, [r0, #{dltp.ST_ACTIVE_PATH}];
        pop {{r0-r3, lr}};
        .balign 4;
        ldr.w pc, [pc, #0];
        .word {orig_jpeg_target | 1};
    ''', disp_addr, 96)
    plan.put(disp_addr, disp_code)

    # Replace the Z50_JPEG edit target cleanly (preserving exact expected stock bytes)
    _, exp0, _, nm0 = plan.edits[jpeg_edit_idx]
    plan.edits[jpeg_edit_idx] = (Z50_JPEG, exp0, jump(Z50_JPEG, disp_addr, len(Z50_JPEG_STOCK)), f'{nm0}+dltp_path')

    dltp_info['path_dispatch'] = hex(disp_addr | 1)
    dltp_info['jpeg_stub'] = hex(orig_jpeg_target | 1)
    dltp_info['active_path_labels'] = list(dltp.PATH_LABELS)
    dltp_info['loader'] = loader_info
    info['dltp'] = dltp_info
    return info


def build_dltp_menu_patch(out_dir: Path = DLTP_OUT_DIR) -> tuple[bytes, dict]:
    eg_raw = bzc.Z50_EG_PATH.read_bytes()
    image = bzc.Z50StockImage(eg_raw)
    profile = bzc._z50_complete_loader_profile()
    bzc.validate_loader_cell(image, eg_raw, profile.data['loader_cell'])
    resident_id = zlib.crc32(
        b'WL-Z50-C260-v' + bzc.wl_loader.VERSION.encode('ascii') + struct.pack('<I', bzc.Z50_LOADER_CELL)
    ) & 0xFFFFFFFF

    def _asm(base: int):
        p, inf = mm._assemble_with_menu(image, profile, base)
        add_dltp_integration(p, inf)
        return p, inf

    p0, info = _asm(wl_card.LINK_BASE)
    p1, _ = _asm(wl_card.CHECK_BASES[0])
    p2, _ = _asm(wl_card.CHECK_BASES[1])

    tail0, tail1, tail2 = bytes(p0.tail), bytes(p1.tail), bytes(p2.tail)
    tail_relocs = bzc.find_relocs(tail0, [tail1, tail2])

    def _apply_relocs(buf: bytes, rels: list[tuple[int, int]], delta: int) -> bytes:
        out = bytearray(buf)
        for off, kind in rels:
            if kind == wl_card.ABS32:
                struct.pack_into('<I', out, off, (struct.unpack_from('<I', out, off)[0] + delta) & 0xFFFFFFFF)
            else:
                h1, h2 = struct.unpack_from('<HH', out, off)
                val = ((h1 & 0xF) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xFF)
                val = (val + (delta >> 16)) & 0xFFFF
                h1 = (h1 & ~0x040F) | (((val >> 11) & 1) << 10) | ((val >> 12) & 0xF)
                h2 = (h2 & ~0x70FF) | (((val >> 8) & 7) << 12) | (val & 0xFF)
                struct.pack_into('<HH', out, off, h1, h2)
        return bytes(out)

    if _apply_relocs(tail0, tail_relocs, wl_card.CHECK_BASES[1] - wl_card.LINK_BASE) != tail2:
        raise ValueError('3-base TAIL relocation check FAILED for DLTP menu build!')

    card_edits = []
    for (a0, exp0, r0, nm), (_, _, r1, _), (_, _, r2, _) in zip(p0.edits, p1.edits, p2.edits):
        erels = []
        if r0 != r1:
            for off in range(0, len(r0) - 3, 2):
                if off + 4 <= len(r0):
                    w0 = struct.unpack_from('<I', r0, off)[0]
                    w1 = struct.unpack_from('<I', r1, off)[0]
                    w2 = struct.unpack_from('<I', r2, off)[0]
                    if ((w1 - w0) & 0xFFFFFFFF) == (wl_card.CHECK_BASES[0] - wl_card.LINK_BASE) and \
                       ((w2 - w0) & 0xFFFFFFFF) == (wl_card.CHECK_BASES[1] - wl_card.LINK_BASE):
                        erels.append((off, wl_card.ABS32))
            if _apply_relocs(r0, erels, wl_card.CHECK_BASES[1] - wl_card.LINK_BASE) != r2:
                raise ValueError(f'3-base EDIT relocation check FAILED for {nm}')
        card_edits.append(wl_card.CardEdit(address=a0, expected=exp0, replacement=r0, relocs=erels, name=nm))

    def _sec(kind: int, flags: int, payload: bytes) -> bytes:
        return wl_card.SECTION.pack(kind, flags, len(payload)) + payload

    rel_payload = struct.pack(f'<{len(tail_relocs)}I', *((k << 28) | off for off, k in tail_relocs))
    edits_buf = bytearray(struct.pack('<I', len(card_edits)))
    for ce in card_edits:
        edits_buf.extend(struct.pack('<IHH', ce.address, len(ce.replacement), len(ce.relocs)))
        edits_buf.extend(ce.expected)
        edits_buf.extend(ce.replacement)
        edits_buf.extend(bytes((-2 * len(ce.replacement)) % 4))
        edits_buf.extend(struct.pack(f'<{len(ce.relocs)}I', *((k << 28) | off for off, k in ce.relocs)))
    if len(edits_buf) % 4:
        edits_buf.extend(bytes(4 - (len(edits_buf) % 4)))

    init_offs = list(p0.init_offsets)
    body = (
        _sec(wl_card.TAIL, wl_card.REQUIRED, tail0)
        + _sec(wl_card.RELOCS, wl_card.REQUIRED, rel_payload)
        + _sec(wl_card.EDITS, wl_card.REQUIRED, bytes(edits_buf))
        + _sec(wl_card.INIT, wl_card.REQUIRED, struct.pack(f'<{len(init_offs)}I', *init_offs))
    )
    crc32 = zlib.crc32(body) & 0xFFFFFFFF
    blob = wl_card.HEADER.pack(wl_card.MAGIC, wl_card.FORMAT, resident_id, wl_card.LINK_BASE, len(body), crc32) + body

    z50_dir = out_dir / 'Z50'
    z50_dir.mkdir(parents=True, exist_ok=True)
    (z50_dir / 'WL.PATCH').write_bytes(blob)
    meta = dict(
        file='Z50/WL.PATCH',
        variant='menu-min-plus-dltp-v5',
        size=len(blob),
        sha256=hashlib.sha256(blob).hexdigest(),
        resident_id=hex(resident_id),
        link_base=hex(wl_card.LINK_BASE),
        tail_size=len(tail0),
        tail_relocs=len(tail_relocs),
        edits_count=len(card_edits),
        init_count=len(init_offs),
        body_crc32=hex(crc32),
        features=info,
    )
    (z50_dir / 'WL.PATCH.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
    return blob, meta


def main() -> int:
    _, meta = build_dltp_menu_patch()
    print('=== Built EXPERIMENTAL Nikon Z50 C 2.60 Menu + DLTP v5 WL.PATCH ===')
    print(f"  Z50/WL.PATCH : {meta['size']:,} B, tail={meta['tail_size']} B, relocs={meta['tail_relocs']}, edits={meta['edits_count']}, crc32={meta['body_crc32']}")
    print(f"  SHA-256      : {meta['sha256']}")
    print(f"  Output dir   : {DLTP_OUT_DIR / 'Z50'}")
    print('  (Default output/z50_card/, 1B menu_test/, and Desktop kit were NOT modified.)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
