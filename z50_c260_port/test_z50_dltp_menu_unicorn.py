# SPDX-License-Identifier: MIT
"""Unicorn verification for integrated Z50 menu + DLTP v5 WL.PATCH (z50_dltp_menu.py)."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_CPSR,
)

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import z50_dltp as dltp  # noqa: E402
import z50_dltp_menu as dm  # noqa: E402

LINK_BASE = dm.wl_card.LINK_BASE
STACK_BASE = 0xC5F00000
STACK_SIZE = 0x10000
STOP_ADDR = 0xC5FF0000


def main() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = '') -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f'FAIL: {name} ({detail})')
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 Menu + DLTP v5 Integration Unicorn Tests ===')
    blob, meta = dm.build_dltp_menu_patch()
    info = meta['features']
    di = info['dltp']
    li = di.get('loader', {})
    check('3-base relocated DLTP menu WL.PATCH builds cleanly (with loader + teardown hook)',
          len(blob) > 32000 and meta['edits_count'] == 37 and di['teardown_hooked'] is True
          and {'format_slot_path', 'scan_headers', 'load_slot'}.issubset(set(li.get('entries', {}))),
          f"size={meta['size']} edits={meta['edits_count']} relocs={meta['tail_relocs']}")

    # Extract raw TAIL section directly from the generated WL.PATCH
    hdr_sz = dm.wl_card.HEADER.size
    sec_kind, _, sec_len = dm.wl_card.SECTION.unpack_from(blob, hdr_sz)
    assert sec_kind == dm.wl_card.TAIL
    tail = blob[hdr_sz + dm.wl_card.SECTION.size:hdr_sz + dm.wl_card.SECTION.size + sec_len]

    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(LINK_BASE, 0x20000, UC_PROT_ALL)
    uc.mem_map(STACK_BASE, STACK_SIZE, UC_PROT_ALL)
    uc.mem_map(0xC5FE0000, 0x20000, UC_PROT_ALL)
    uc.mem_write(LINK_BASE, tail)

    # Replace jpeg_stub entry with `bx lr` so we verify r0..r3 arrive completely intact
    jpeg_stub = int(di['jpeg_stub'], 16) & ~1
    uc.mem_write(jpeg_stub, struct.pack('<H', 0x4770))

    disp = int(di['path_dispatch'], 16) & ~1
    state = int(di['state_addr'], 16)
    yuv_ptr = int(info['photo_lut']['lut_yuv_ptr_word'], 16)

    def call_disp(r0=0x1111, r1=0x2222, r2=0x3333, r3=0x4444):
        uc.reg_write(UC_ARM_REG_CPSR, 0x30)
        uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x400)
        uc.reg_write(UC_ARM_REG_R0, r0)
        uc.reg_write(UC_ARM_REG_R1, r1)
        uc.reg_write(UC_ARM_REG_R2, r2)
        uc.reg_write(UC_ARM_REG_R3, r3)
        uc.reg_write(UC_ARM_REG_LR, STOP_ADDR | 1)
        uc.emu_start(disp | 1, STOP_ADDR, count=100_000)
        return (
            struct.unpack('<I', uc.mem_read(state + dltp.ST_ACTIVE_PATH, 4))[0],
            (uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
             uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3)),
        )

    # 1. Both DLTP & WL3L absent -> SKIP (0), regs preserved
    uc.mem_write(state + dltp.ST_TABLE, struct.pack('<I', 0))
    uc.mem_write(state + dltp.ST_LOADED_SLOT, struct.pack('<I', 0))
    uc.mem_write(state + dltp.ST_DEFERRED_REL, struct.pack('<I', 0))
    uc.mem_write(yuv_ptr, struct.pack('<I', 0))
    p, regs = call_disp()
    check('path_dispatch marks SKIP when neither table is active & preserves r0..r3',
          dltp.format_active_path(p) == 'SKIP' and regs == (0x1111, 0x2222, 0x3333, 0x4444))

    # 2. WL3L fallback active -> 128K (1)
    uc.mem_write(yuv_ptr, struct.pack('<I', 0xC5020000))
    p, regs = call_disp()
    check('path_dispatch marks 128K when WL3L fallback is active & preserves r0..r3',
          dltp.format_active_path(p) == '128K' and regs == (0x1111, 0x2222, 0x3333, 0x4444))

    # 3. DLTP v5 64 MiB active -> 64M (2)
    uc.mem_write(state + dltp.ST_TABLE, struct.pack('<I', 0x90000000))
    uc.mem_write(state + dltp.ST_LOADED_SLOT, struct.pack('<I', 1))
    uc.mem_write(state + dltp.ST_DEFERRED_REL, struct.pack('<I', 0))
    p, regs = call_disp()
    check('path_dispatch marks 64M when DLTP v5 lease is loaded & active',
          dltp.format_active_path(p) == '64M' and regs == (0x1111, 0x2222, 0x3333, 0x4444))

    # 4. Deferred teardown pending -> drops safely from 64M to 128K (or SKIP)
    uc.mem_write(state + dltp.ST_DEFERRED_REL, struct.pack('<I', 1))
    p, _ = call_disp()
    check('path_dispatch falls back to 128K when ST_DEFERRED_REL=1', dltp.format_active_path(p) == '128K')
    uc.mem_write(yuv_ptr, struct.pack('<I', 0))
    p, _ = call_disp()
    check('path_dispatch falls back to SKIP when ST_DEFERRED_REL=1 and no WL3L', dltp.format_active_path(p) == 'SKIP')

    print(f'\nALL {passed} Z50 MENU + DLTP v5 INTEGRATION TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
