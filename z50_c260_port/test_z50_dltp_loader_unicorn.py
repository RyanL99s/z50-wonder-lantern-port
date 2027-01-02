# SPDX-License-Identifier: MIT
"""Unicorn ARMv7 verification suite for Z50 DLTP v5 .YF4 loader & header cache."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
)

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import z50_dltp as dltp  # noqa: E402
import z50_dltp_loader as dl  # noqa: E402
from test_z50_dltp_unicorn import TinyPlan, encode_dltc_plane  # noqa: E402

TAIL_BASE = 0xC5010000
STACK_BASE = 0xC5F00000
STACK_SIZE = 0x10000
STOP_ADDR = 0xC5FF0000
FAKE_DRAM = 0x90000000


def main() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = '') -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f'FAIL: {name} ({detail})')
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 DLTP v5 .YF4 Loader & Header Cache Unicorn Tests ===')
    plan = TinyPlan(TAIL_BASE)
    di = dltp.build_dltp_module(plan, install_teardown_hook=False)
    li = dl.build_dltp_loader(plan, di)
    state = int(di['state_addr'], 16)
    cache_buf = int(li['cache_buf'], 16)
    cache_valid = int(li['cache_valid'], 16)
    le = {k: int(v, 16) & ~1 for k, v in li['entries'].items()}

    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(TAIL_BASE, 0x20000, UC_PROT_ALL)
    uc.mem_map(STACK_BASE, STACK_SIZE, UC_PROT_ALL)
    uc.mem_map(0xC5FE0000, 0x20000, UC_PROT_ALL)
    uc.mem_map(0x100E4000, 0x2000, UC_PROT_ALL)
    uc.mem_map(0x10173000, 0x1000, UC_PROT_ALL)
    uc.mem_map(0x101DB000, 0x1000, UC_PROT_ALL)
    uc.mem_map(0x102E3000, 0x1000, UC_PROT_ALL)
    uc.mem_map(0xC18FF000, 0x2000, UC_PROT_ALL)
    uc.mem_map(FAKE_DRAM, 0x04020000, UC_PROT_ALL)
    uc.mem_write(TAIL_BASE, bytes(plan.tail))

    # Build a valid synthetic 1-batch (4 Cr planes) DLTP v5 file for testing!
    dict_vals = [0, 1, 2, 0x00010001] + [i * 3 for i in range(4, 256)]
    plane_words = []
    for r in range(256):
        row = [0x10203040]
        for ci in range(1, 256):
            row.append((row[-1] + dict_vals[(ci + r) % 4]) & 0xFFFFFFFF)
        plane_words.extend(row)
    pstream, psum = encode_dltc_plane(plane_words, dict_vals)
    batch_raw = pstream * 4
    pad = (-len(batch_raw)) % 512
    batch_padded = bytes(pad) + batch_raw
    sz_word = len(batch_padded) | pad  # bits 9+ = padded bytes, bits 0..8 = front zeros

    dltc_block = bytearray(dltp.DLTC_BLOCK_BYTES)
    struct.pack_into('<256I', dltc_block, 0, *dict_vals)
    for p_i in range(4):
        struct.pack_into('<I', dltc_block, 1024 + p_i * 4, psum)
    struct.pack_into('<I', dltc_block, 2048, sz_word)

    good_hdr = bytearray(dltp.YF4_HEADER_BYTES)
    struct.pack_into('<II', good_hdr, 0, dltp.YF4_MAGIC, dltp.DLTP_VERSION)
    good_hdr[0x10:0x10 + 10] = b'ClassicNeg'

    bad_hdr = bytearray(dltp.YF4_HEADER_BYTES)
    struct.pack_into('<II', bad_hdr, 0, 0xDEADBEEF, 99)

    vfs = {
        r'A:\Z50\LUT\LUT01.YF4': bytes(good_hdr) + bytes(dltc_block) + batch_padded,
        r'A:\Z50\LUT\LUT02.YF4': bytes(bad_hdr),
        r'A:\Z50\LUT\LUT05.YF4': bytes(good_hdr)[:512],  # header ok, short read on block
    }
    fs_cur = {'path': '', 'pos': 0, 'opens': 0, 'closes': 0}
    wrap_addr, desc_addr = 0xC5FE0100, 0xC5FE0120
    freed = []
    clock = {'ms': 1000}

    def _cstr(addr: int) -> str:
        raw = bytes(uc.mem_read(addr, 64))
        return raw.split(b'\x00', 1)[0].decode('ascii', 'replace')

    def _memset(uc_):
        a, n = uc_.reg_read(UC_ARM_REG_R0), uc_.reg_read(UC_ARM_REG_R1)
        uc_.mem_write(a, bytes(n))
        uc_.reg_write(UC_ARM_REG_R0, 0)

    def _cache_ci(uc_):
        uc_.reg_write(UC_ARM_REG_R0, 0)

    def _set_path(uc_):
        fs_cur['path'] = _cstr(uc_.reg_read(UC_ARM_REG_R1))
        uc_.reg_write(UC_ARM_REG_R0, 0)

    def _open(uc_):
        fs_cur['opens'] += 1
        if fs_cur['path'] in vfs:
            fs_cur['pos'] = 0
            uc_.reg_write(UC_ARM_REG_R0, dltp.FS_OK)
        else:
            uc_.reg_write(UC_ARM_REG_R0, 1)

    def _read(uc_):
        dst, n, cnt_ptr = uc_.reg_read(UC_ARM_REG_R1), uc_.reg_read(UC_ARM_REG_R2), uc_.reg_read(UC_ARM_REG_R3)
        data = vfs.get(fs_cur['path'], b'')
        chunk = data[fs_cur['pos']:fs_cur['pos'] + n]
        fs_cur['pos'] += len(chunk)
        uc_.mem_write(dst, chunk)
        uc_.mem_write(cnt_ptr, struct.pack('<I', len(chunk)))
        uc_.reg_write(UC_ARM_REG_R0, dltp.FS_OK)

    def _close(uc_):
        fs_cur['closes'] += 1
        uc_.reg_write(UC_ARM_REG_R0, dltp.FS_OK)

    def _pool_inactive(uc_):
        uc_.reg_write(UC_ARM_REG_R0, 0 if uc_.reg_read(UC_ARM_REG_R0) == 0x10 else 1)

    def _pool_avail(uc_):
        uc_.reg_write(UC_ARM_REG_R0, 1 if uc_.reg_read(UC_ARM_REG_R0) == 0x10 else 0)

    def _pool_alloc(uc_):
        uc_.mem_write(desc_addr, struct.pack('<II', FAKE_DRAM, dltp.D2_POOL_ALLOC_BYTES))
        uc_.mem_write(wrap_addr, struct.pack('<II', 0, desc_addr))
        uc_.reg_write(UC_ARM_REG_R0, wrap_addr)

    def _pool_free(uc_):
        freed.append((uc_.reg_read(UC_ARM_REG_R0), uc_.reg_read(UC_ARM_REG_R1)))
        uc_.reg_write(UC_ARM_REG_R0, 0)

    stubs = {
        dltp.FS_MEMSET: _memset,
        dltp.CACHE_CLEAN_INVALIDATE: _cache_ci,
        dltp.FS_SET_PATH: _set_path,
        dltp.FS_OPEN: _open,
        dltp.FS_READ: _read,
        dltp.FS_CLOSE: _close,
        dltp.POOL_INACTIVE: _pool_inactive,
        dltp.POOL_AVAIL: _pool_avail,
        dltp.POOL_ALLOC: _pool_alloc,
        dltp.POOL_FREE: _pool_free,
    }
    for addr in stubs:
        uc.mem_write(addr, struct.pack('<H', 0x4770))

    def _hook(uc_, address, size, user_data):
        fn = stubs.get(address)
        if fn is not None:
            sp_now = uc_.reg_read(UC_ARM_REG_SP)
            if (sp_now & 7) != 0:
                raise AssertionError(f'AAPCS SP misaligned ({sp_now:#x}, mod8={sp_now & 7}) calling stub {address:#x}')
            fn(uc_)
            uc_.reg_write(UC_ARM_REG_PC, uc_.reg_read(UC_ARM_REG_LR))

    for page in (0x100E4000, 0x10173000, 0x101DB000, 0x102E3000):
        uc.hook_add(UC_HOOK_CODE, _hook, begin=page, end=page + 0x1000)

    def call(addr: int, r0=0, r1=0, r2=0, r3=0) -> int:
        uc.mem_write(dltp.MS_CLOCK, struct.pack('<I', clock['ms']))
        uc.reg_write(UC_ARM_REG_CPSR, 0x30)
        uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x400)
        uc.reg_write(UC_ARM_REG_R0, r0)
        uc.reg_write(UC_ARM_REG_R1, r1)
        uc.reg_write(UC_ARM_REG_R2, r2)
        uc.reg_write(UC_ARM_REG_R3, r3)
        uc.reg_write(UC_ARM_REG_LR, STOP_ADDR | 1)
        uc.emu_start(addr | 1, STOP_ADDR, count=5_000_000)
        return uc.reg_read(UC_ARM_REG_R0)

    # 1. Path formatter
    pbuf = 0xC5FE0200
    rc1 = call(le['format_slot_path'], r0=pbuf, r1=1)
    s1 = _cstr(pbuf)
    rc34 = call(le['format_slot_path'], r0=pbuf, r1=34)
    s34 = _cstr(pbuf)
    rc_bad = call(le['format_slot_path'], r0=pbuf, r1=35)
    check('format_slot_path formats LUT01..34.YF4 & rejects 35',
          rc1 == 0 and s1 == r'A:\Z50\LUT\LUT01.YF4'
          and rc34 == 0 and s34 == r'A:\Z50\LUT\LUT34.YF4' and rc_bad == 1,
          f'{s1} / {s34}')

    # 2. Header scan + RAM cache (zero SD opens on second call!)
    vcnt = call(le['scan_headers'], r0=cache_valid, r1=cache_buf, r2=1)
    opens_first = fs_cur['opens']
    name1 = _cstr(cache_buf + 4)
    v2 = uc.mem_read(cache_buf + dl.SLOT_CACHE_STRIDE, 1)[0]
    vcnt2 = call(le['scan_headers'], r0=cache_valid, r1=cache_buf, r2=0)
    check('scan_headers caches 34-slot .YF4 ASCII names & skips SD on cache hit',
          vcnt == 2 and vcnt2 == 2 and name1 == 'ClassicNeg' and v2 == 0 and fs_cur['opens'] == opens_first,
          f'valid={vcnt} name1={name1!r} opens={opens_first}->{fs_cur["opens"]}')

    # 3. Partial load (batch_count=1) expands bit-exact, must NOT mark PATH_64M!
    rc_ld = call(le['load_slot'], r0=state, r1=1, r2=1)
    st_slot = struct.unpack('<I', uc.mem_read(state + dltp.ST_LOADED_SLOT, 4))[0]
    st_path = struct.unpack('<I', uc.mem_read(state + dltp.ST_ACTIVE_PATH, 4))[0]
    out_p0 = struct.unpack_from('<256I', uc.mem_read(FAKE_DRAM + 128 * dltp.D2_PLANE_STRIDE, 1024), 0)
    check('load_slot expands DLTP v5 batch bit-exact & partial (1/64) does NOT mark PATH_64M',
          rc_ld == dltp.R_OK and st_slot == 1 and dltp.format_active_path(st_path) == 'SKIP'
          and out_p0 == tuple(plane_words[:256]),
          f'rc={rc_ld} slot={st_slot} path={dltp.format_active_path(st_path)}')

    # 3b. batch_count > 64 rejected cleanly with R_FS_HDR
    rc_oob = call(le['load_slot'], r0=state, r1=1, r2=65)
    check('load_slot rejects batch_count=65 with R_FS_HDR', rc_oob == dltp.R_FS_HDR, f'rc={rc_oob}')

    # 3c. Empty card leaves cache_valid == 0 so future card insert rescans
    saved_vfs = dict(vfs)
    vfs.clear()
    vcnt_empty = call(le['scan_headers'], r0=cache_valid, r1=cache_buf, r2=1)
    cv_empty = struct.unpack('<I', uc.mem_read(cache_valid, 4))[0]
    vfs.update(saved_vfs)
    check('scan_headers leaves cache_valid=0 on empty card', vcnt_empty == 0 and cv_empty == 0)

    # 4. Corrupt header rejected cleanly WITHOUT wiping active lease
    freed.clear()
    rc_bad_hdr = call(le['load_slot'], r0=state, r1=2, r2=1)
    st_slot_kept = struct.unpack('<I', uc.mem_read(state + dltp.ST_LOADED_SLOT, 4))[0]
    check('load_slot rejects corrupt header, closes fd, keeps existing lease intact',
          rc_bad_hdr == dltp.R_FS_HDR and not freed and st_slot_kept == 1,
          f'rc={rc_bad_hdr} kept_slot={st_slot_kept} freed={freed}')

    # 5. Short read rejected cleanly & releases pool
    freed.clear()
    rc_short = call(le['load_slot'], r0=state, r1=5, r2=1)
    check('load_slot rejects short read cleanly -> R_FS_READ', rc_short == dltp.R_FS_READ and freed == [(wrap_addr, 0x10)],
          f'rc={rc_short} freed={freed}')

    print(f'\nALL {passed} Z50 DLTP v5 LOADER UNICORN TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
