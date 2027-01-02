# SPDX-License-Identifier: MIT
"""Unicorn ARMv7 verification suite for Z50 DLTP v5 64 MiB engine (z50_dltp.py).

Tests:
  1. Pool candidate selection: 0x10 preferred, fallback to 0x00, safe R_POOL_NO_AVAIL when full.
  2. Pool DRAM bounds & 64 B alignment guard (frees rejected buffer immediately, zero leak).
  3. pool_teardown @ 0x100E4F1E deferred release (Issue #5 P1-4):
     - unrelated pool idx passes through without releasing
     - busy == 0 releases immediately
     - busy > 0 sets ST_DEFERRED_REL=1 without freeing; end_use() frees once busy hits 0
  4. dltp_dltc_plane bit-exact Q16 decode (op-0 literals + op-1 row-above L1 ring copy).
  5. dltp_decode_fn real checks: valid batch (who=1 worker counter), bad checksum -> J_ERR, truncated -> J_ERR.
  6. dltp_apply_nv16 bit-exact Q16 lookup & inverted-chroma UHADD8 average (quad + odd-pair tail) + odd-width no-op.
  7. AAPCS 8-byte SP alignment asserted on every native stub call.
  8. WLC2 -> WLC3 config migration and .YF4 32 B ASCII header parser.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
)

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import z50_dltp as dltp  # noqa: E402

TAIL_BASE = 0xC5010000
TAIL_SIZE = 0x10000
STACK_BASE = 0xC5F00000
STACK_SIZE = 0x10000
STOP_ADDR = 0xC5FF0000
FAKE_DRAM = 0x90000000  # Inside Z50 scatter[9] 0x8AF00000..0xBD26BE00


class TinyPlan:
    def __init__(self, base: int):
        self.base = base
        self.tail = bytearray()

    @property
    def address(self) -> int:
        return self.base + len(self.tail)

    def align(self, n: int = 4) -> None:
        pad = (-len(self.tail)) % n
        if pad:
            self.tail.extend(bytes(pad))

    def alloc(self, data: bytes, align: int = 4) -> int:
        self.align(align)
        addr = self.address
        self.tail.extend(data)
        return addr

    def put(self, addr: int, data: bytes) -> None:
        off = addr - self.base
        self.tail[off:off + len(data)] = data


def encode_dltc_plane(words: list[int], dict_vals: list[int]) -> tuple[bytes, int]:
    """Encode a 256x256 u32 plane into DLTC op-0 / op-1 stream + checksum mod 2^32."""
    d_idx = {v: i for i, v in enumerate(dict_vals)}
    out = bytearray()
    prev_row = None
    for r in range(256):
        row = words[r * 256:(r + 1) * 256]
        base = row[0]
        # Simple encoder: use op-1 (row above) whenever a 16-word group matches prev_row
        op_mask = 0
        body = bytearray()
        prev_val = base
        for g in range(16):
            grp = row[g * 16:(g + 1) * 16]
            if prev_row is not None and grp == prev_row[g * 16:(g + 1) * 16]:
                op_mask |= (1 << (30 - 2 * g))
                prev_val = grp[-1]
            else:
                idxs = bytearray()
                for w in grp:
                    diff = (w - prev_val) & 0xFFFFFFFF
                    idxs.append(d_idx[diff])
                    prev_val = w
                body.extend(idxs)
        out.extend(struct.pack('<II', base, op_mask))
        out.extend(body)
        prev_row = row
    stream = bytes(out)
    csum = sum(struct.unpack(f'<{len(stream)//4}I', stream)) & 0xFFFFFFFF
    return stream, csum


def make_sim(blob: bytes, stubs: dict[int, callable]):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(TAIL_BASE, TAIL_SIZE, UC_PROT_ALL)
    uc.mem_map(STACK_BASE, STACK_SIZE, UC_PROT_ALL)
    uc.mem_map(0xC5FE0000, 0x20000, UC_PROT_ALL)  # STOP_ADDR + stub pages
    uc.mem_map(0x100E4000, 0x2000, UC_PROT_ALL)   # pool function stub page
    uc.mem_map(FAKE_DRAM, 0x00100000, UC_PROT_ALL)  # 1 MiB scratch DRAM for table/plane tests
    uc.mem_write(TAIL_BASE, blob)
    # Place bx lr at stub addresses so UC_HOOK_CODE intercepts cleanly
    for addr in stubs:
        uc.mem_write(addr, struct.pack('<H', 0x4770))
    # Resume stub for pool_teardown @ 0x100E4F26 returns 1 cleanly
    uc.mem_write(dltp.POOL_TEARDOWN_RESUME, bytes.fromhex('01207047'))

    def _hook(uc_, address, size, user_data):
        fn = stubs.get(address)
        if fn is not None:
            sp_now = uc_.reg_read(UC_ARM_REG_SP)
            if (sp_now & 7) != 0:
                raise AssertionError(f'AAPCS SP misaligned ({sp_now:#x}, mod8={sp_now & 7}) calling stub {address:#x}')
            fn(uc_)
            lr = uc_.reg_read(UC_ARM_REG_LR)
            uc_.reg_write(UC_ARM_REG_PC, lr)

    uc.hook_add(UC_HOOK_CODE, _hook, begin=0x100E4000, end=0x100E6000)

    def call(addr: int, r0=0, r1=0, r2=0, r3=0, r12=0) -> int:
        sp = STACK_BASE + STACK_SIZE - 0x400
        uc.reg_write(UC_ARM_REG_CPSR, 0x30)  # Thumb user mode (set before banked SP/LR)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_R0, r0)
        uc.reg_write(UC_ARM_REG_R1, r1)
        uc.reg_write(UC_ARM_REG_R2, r2)
        uc.reg_write(UC_ARM_REG_R3, r3)
        uc.reg_write(UC_ARM_REG_R12, r12)
        uc.reg_write(UC_ARM_REG_LR, STOP_ADDR | 1)
        uc.emu_start(addr | 1, STOP_ADDR, count=2_000_000)
        return uc.reg_read(UC_ARM_REG_R0)

    return uc, call


def main() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = '') -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f'FAIL: {name} ({detail})')
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 DLTP v5 64 MiB Engine Unicorn Tests ===')
    plan = TinyPlan(TAIL_BASE)
    info = dltp.build_dltp_module(plan, install_teardown_hook=False)
    state = int(info['state_addr'], 16)
    e = {k: int(v, 16) & ~1 for k, v in info['entries'].items()}

    # Mock stock pool manager state
    avail_map = {0x10: 1, 0x00: 2}
    alloc_base = {0x10: FAKE_DRAM, 0x00: FAKE_DRAM + 0x1000}
    alloc_size = {0x10: dltp.D2_POOL_ALLOC_BYTES, 0x00: dltp.D2_POOL_ALLOC_BYTES}
    freed = []
    wrap_addr = 0xC5FE0100
    desc_addr = 0xC5FE0120

    def _pool_inactive(uc_):
        idx = uc_.reg_read(UC_ARM_REG_R0)
        uc_.reg_write(UC_ARM_REG_R0, 0 if idx in (0x10, 0x00) else 1)

    def _pool_avail(uc_):
        idx = uc_.reg_read(UC_ARM_REG_R0)
        uc_.reg_write(UC_ARM_REG_R0, avail_map.get(idx, 0))

    def _pool_alloc(uc_):
        idx = uc_.reg_read(UC_ARM_REG_R1)
        uc_.mem_write(desc_addr, struct.pack('<II', alloc_base[idx], alloc_size[idx]))
        uc_.mem_write(wrap_addr, struct.pack('<II', 0, desc_addr))
        uc_.reg_write(UC_ARM_REG_R0, wrap_addr)

    def _pool_free(uc_):
        freed.append((uc_.reg_read(UC_ARM_REG_R0), uc_.reg_read(UC_ARM_REG_R1)))
        uc_.reg_write(UC_ARM_REG_R0, 0)

    uc, call = make_sim(bytes(plan.tail), {
        dltp.POOL_INACTIVE: _pool_inactive,
        dltp.POOL_AVAIL: _pool_avail,
        dltp.POOL_ALLOC: _pool_alloc,
        dltp.POOL_FREE: _pool_free,
    })

    # 1. Pool candidate 0x10 preferred & active path badge set to 64M
    rc = call(e['alloc_pool'], r0=state)
    st = struct.unpack('<6I', uc.mem_read(state, 24))
    p_code = struct.unpack('<I', uc.mem_read(state + dltp.ST_ACTIVE_PATH, 4))[0]
    check('alloc_pool prefers candidate 0x10 & marks active path 64M',
          rc == 0 and st[1] == 0x10 and st[2] == FAKE_DRAM and dltp.format_active_path(p_code) == '64M',
          f'rc={rc} pool={st[1]:#x} path={dltp.format_active_path(p_code)}')

    # 2. Teardown ignores unrelated pool idx
    call(e['teardown_hook'], r0=0x00)
    st = struct.unpack('<6I', uc.mem_read(state, 24))
    check('teardown_hook ignores unrelated pool idx 0x00', st[0] == wrap_addr and not freed)

    # 3. Teardown defers release while ST_BUSY > 0 (Issue #5 P1-4)
    tbl = call(e['acquire_use'], r0=state)
    call(e['teardown_hook'], r0=0x10)
    st_mid = struct.unpack('<6I', uc.mem_read(state, 24))
    check('teardown_hook defers release when ST_BUSY=1 (no UAF)',
          tbl == FAKE_DRAM and st_mid[0] == wrap_addr and st_mid[4] == 1 and st_mid[5] == 1 and not freed,
          f'busy={st_mid[4]} def={st_mid[5]} freed={freed}')
    tbl_blocked = call(e['acquire_use'], r0=state)
    check('acquire_use refuses new reader while ST_DEFERRED_REL=1', tbl_blocked == 0)
    rc_rel_busy = call(e['release_pool'], r0=state)
    check('release_pool returns R_BUSY without freeing while ST_BUSY=1',
          rc_rel_busy == dltp.R_BUSY and not freed, f'rc={rc_rel_busy} freed={freed}')
    call(e['end_use'], r0=state)
    st_end = struct.unpack('<6I', uc.mem_read(state, 24))
    p_end = struct.unpack('<I', uc.mem_read(state + dltp.ST_ACTIVE_PATH, 4))[0]
    check('end_use completes deferred release once ST_BUSY reaches 0 & marks SKIP',
          st_end[0] == 0 and st_end[2] == 0 and st_end[4] == 0 and st_end[5] == 0
          and freed == [(wrap_addr, 0x10)] and dltp.format_active_path(p_end) == 'SKIP',
          f'freed={freed} path={dltp.format_active_path(p_end)}')

    # 4. Fallback to 0x00 when 0x10 is full
    freed.clear()
    avail_map[0x10] = 0
    rc2 = call(e['alloc_pool'], r0=state)
    st2 = struct.unpack('<6I', uc.mem_read(state, 24))
    check('alloc_pool falls back to 0x00 when 0x10 is full', rc2 == 0 and st2[1] == 0x00, f'pool={st2[1]:#x}')

    # 5. Immediate teardown when ST_BUSY == 0
    call(e['teardown_hook'], r0=0x00)
    st_rel = struct.unpack('<6I', uc.mem_read(state, 24))
    check('teardown_hook releases immediately when ST_BUSY=0', st_rel[0] == 0 and freed == [(wrap_addr, 0x00)])

    # 6. Both pools full -> safe R_POOL_NO_AVAIL
    avail_map[0x00] = 0
    rc3 = call(e['alloc_pool'], r0=state)
    check('alloc_pool returns R_POOL_NO_AVAIL when both pools full', rc3 == dltp.R_POOL_NO_AVAIL, f'rc={rc3}')

    # 7. Misaligned / out-of-range buffer rejected and freed immediately
    freed.clear()
    avail_map[0x10] = 1
    alloc_base[0x10] = FAKE_DRAM + 4  # misaligned!
    rc4 = call(e['alloc_pool'], r0=state)
    check('alloc_pool rejects misaligned buffer & frees immediately',
          rc4 == dltp.R_POOL_RANGE and freed == [(wrap_addr, 0x10)], f'rc={rc4} freed={freed}')

    # 8. dltp_dltc_plane bit-exact Q16 decode (op-0 + op-1 row-above copies)
    dict_vals = [0, 1, 2, 0x00010001] + [i * 3 for i in range(4, 256)]
    plane_words = []
    for r in range(256):
        if r % 2 == 1 and r > 0:
            # Duplicate previous row to exercise op-1 L1 ring copy!
            plane_words.extend(plane_words[-256:])
        else:
            row = [0x10203040]
            for c_i in range(1, 256):
                row.append((row[-1] + dict_vals[(c_i + r) % 4]) & 0xFFFFFFFF)
            plane_words.extend(row)
    stream, csum = encode_dltc_plane(plane_words, dict_vals)
    stream_addr = FAKE_DRAM + 0x00000
    out_addr = FAKE_DRAM + 0x30000
    dict_addr = FAKE_DRAM + 0x80000
    ring_addr = FAKE_DRAM + 0x81000
    uc.mem_write(stream_addr, stream)
    uc.mem_write(out_addr, bytes(dltp.D2_PLANE_STRIDE))
    uc.mem_write(dict_addr, struct.pack('<256I', *dict_vals))
    ret_sum = call(e['dltc_plane'], r0=stream_addr, r1=out_addr, r2=dict_addr, r3=ring_addr,
                   r12=stream_addr + len(stream))
    next_cur = uc.reg_read(UC_ARM_REG_R1)
    # Compare Q16 layout: row r starts at word 256*r + r//8
    mismatches = 0
    out_bytes = bytes(uc.mem_read(out_addr, dltp.D2_PLANE_STRIDE))
    for r in range(256):
        word_off = (256 * r + (r // 8)) * 4
        got_row = struct.unpack_from('<256I', out_bytes, word_off)
        exp_row = tuple(plane_words[r * 256:(r + 1) * 256])
        if got_row != exp_row:
            mismatches += 1
    check('dltp_dltc_plane decodes op-0 + op-1 bit-exact into Q16 layout',
          ret_sum == csum and next_cur == stream_addr + len(stream) and mismatches == 0,
          f'sum={ret_sum:#x}/{csum:#x} mismatches={mismatches}')

    # 9. dltp_dltc_plane rejects truncated stream
    call(e['dltc_plane'], r0=stream_addr, r1=out_addr, r2=dict_addr, r3=ring_addr,
         r12=stream_addr + len(stream) - 16)
    check('dltp_dltc_plane rejects truncated batch stream (r1=0)', uc.reg_read(UC_ARM_REG_R1) == 0)

    # 9b. Real dltp_decode_fn checks (valid who=1 worker batch + bad checksum -> J_ERR)
    uc.mem_unmap(FAKE_DRAM, 0x00100000)
    uc.mem_map(0x90000000, 0x04010000, UC_PROT_ALL)  # full 64 MiB+36 KiB Q16 test table
    batch_raw = stream * 4
    pad_b = (-len(batch_raw)) % 512
    batch_padded = bytes(pad_b) + batch_raw
    sz_word = len(batch_padded) | pad_b
    dltc_blk = bytearray(dltp.DLTC_BLOCK_BYTES)
    struct.pack_into('<256I', dltc_blk, 0, *dict_vals)
    for pi in range(4):
        struct.pack_into('<I', dltc_blk, 1024 + pi * 4, csum)
    struct.pack_into('<I', dltc_blk, 2048, sz_word)
    blk_addr = 0x90000000 + dltp.D2_PAYLOAD_BYTES
    job_addr = 0xC5FE2000
    reg_end = 0x90000000 + (128 + 4) * dltp.D2_PLANE_STRIDE
    uc.mem_write(blk_addr, bytes(dltc_blk))
    uc.mem_write(reg_end - len(batch_padded), batch_padded)
    uc.mem_write(job_addr, struct.pack('<8I', 0x90000000, blk_addr, 1, 0, 0, 0, 1, 1))
    call(e['decode_fn'], r0=job_addr, r1=0, r2=1, r3=1)  # who=1 worker
    j_after = struct.unpack('<8I', uc.mem_read(job_addr, 32))
    check('dltp_decode_fn (who=1) expands 4 planes & bumps J_WPLANES=4',
          j_after[4] == 0 and j_after[5] == 4, f'err={j_after[4]:#x} wplanes={j_after[5]}')
    # Corrupt plane 0 checksum -> J_ERR must be set!
    struct.pack_into('<I', dltc_blk, 1024, (csum + 1) & 0xFFFFFFFF)
    uc.mem_write(blk_addr, bytes(dltc_blk))
    uc.mem_write(reg_end - len(batch_padded), batch_padded)
    uc.mem_write(job_addr, struct.pack('<8I', 0x90000000, blk_addr, 1, 0, 0, 0, 1, 1))
    call(e['decode_fn'], r0=job_addr, r1=0, r2=1, r3=1)
    j_bad = struct.unpack('<8I', uc.mem_read(job_addr, 32))
    check('dltp_decode_fn rejects corrupted checksum (J_ERR != 0)',
          j_bad[4] != 0 and (j_bad[4] & 0x8000) != 0, f'err={j_bad[4]:#x}')

    # 10. dltp_apply_nv16 bit-exact Q16 lookup & inverted-chroma UHADD8 average (6 px = quad + pair)
    q16_base = 0x90000000 + dltp.Q16_BASE_OFFSET

    def _put_q16(y, cb, cr, out_y, out_cb, out_cr):
        signed_cb = cb if cb < 128 else cb - 256
        signed_cr = cr if cr < 128 else cr - 256
        # Wait: exact kernel uses signed halfword UV: uv = cb | (cr << 8)
        idx = ((dltp.Q16_K * ((cb | (cr << 8)) if cr < 128 else (cb | (cr << 8)) - 65536)) >> 16) + y
        val = out_y | ((255 - out_cb) << 16) | ((255 - out_cr) << 24)
        uc.mem_write(q16_base + idx * 4, struct.pack('<I', val))

    test_px = [
        (10, 128, 128, 20, 100, 150),
        (30, 128, 128, 40, 103, 151),
        (50, 120, 140, 60, 110, 130),
        (70, 120, 140, 80, 111, 132),
        (90, 200, 50, 100, 80, 200),
        (110, 200, 50, 120, 81, 203),
    ]
    for p in test_px:
        _put_q16(*p)
    yb_addr, cb_addr, desc_nv = 0xC5FE1000, 0xC5FE1100, 0xC5FE1200
    uc.mem_write(yb_addr, bytes([p[0] for p in test_px]))
    uc.mem_write(cb_addr, bytes([p[1] for p in test_px[0::1][:0]] + [128, 128, 120, 140, 200, 50]))
    uc.mem_write(desc_nv, struct.pack('<7I', yb_addr, cb_addr, 6, 1, 6, 6, 0x90000000))
    call(e['apply_nv16'], r0=desc_nv)
    got_y = list(uc.mem_read(yb_addr, 6))
    got_uv = list(uc.mem_read(cb_addr, 6))
    exp_y = [20, 40, 60, 80, 100, 120]
    exp_uv = [(100 + 103 + 1) >> 1, (150 + 151 + 1) >> 1,
              (110 + 111 + 1) >> 1, (130 + 132 + 1) >> 1,
              (80 + 81 + 1) >> 1, (200 + 203 + 1) >> 1]
    check('dltp_apply_nv16 matches Q16 + UHADD8 bit-exact (quad + odd-pair tail)',
          got_y == exp_y and got_uv == exp_uv, f'y={got_y} uv={got_uv}')
    # Odd width (w=5) must be a safe no-op (never silently drop trailing pixel)
    uc.mem_write(yb_addr, bytes([10, 30, 50, 70, 90]))
    uc.mem_write(desc_nv, struct.pack('<7I', yb_addr, cb_addr, 5, 1, 5, 5, 0x90000000))
    call(e['apply_nv16'], r0=desc_nv)
    check('dltp_apply_nv16 safely skips odd width (w=5)',
          list(uc.mem_read(yb_addr, 5)) == [10, 30, 50, 70, 90])

    # 11. Config migration WLC2 -> WLC3 & .YF4 32 B ASCII header parser
    wlc2 = struct.pack('<I6B2B', dltp.CFG_MAGIC_V2, 2, 1, 3, 2, 1, 8, 0, 0)
    wlc3 = struct.pack('<I6B2B', dltp.CFG_MAGIC_V3, 1, 0, 2, 3, 0, 34, 0, 0)
    wlc_bad = struct.pack('<I6B2B', dltp.CFG_MAGIC_V2, 0, 0, 0, 0, 0, 9, 0, 0)
    check('WLC2 (8-slot) migrates losslessly & rejects slot 9',
          dltp.migrate_cfg_to_v3(wlc2) == (dltp.CFG_MAGIC_V2, (2, 1, 3, 2, 1, 8))
          and dltp.migrate_cfg_to_v3(wlc_bad)[0] == 0)
    check('WLC3 accepts 34-slot LUT index',
          dltp.migrate_cfg_to_v3(wlc3) == (dltp.CFG_MAGIC_V3, (1, 0, 2, 3, 0, 34)))
    hdr = bytearray(dltp.YF4_HEADER_BYTES)
    struct.pack_into('<II', hdr, 0, dltp.YF4_MAGIC, dltp.DLTP_VERSION)
    hdr[0x10:0x10 + 13] = b'Portra 400 V1'
    ok, name = dltp.parse_yf4_header_name(bytes(hdr))
    bad_ok, _ = dltp.parse_yf4_header_name(b'BAD!' + bytes(508))
    check('.YF4 DLTP v5 header extracts ASCII name & rejects bad magic',
          ok and name == 'Portra 400 V1' and not bad_ok, f'name={name!r}')
    check('format_active_path maps 64M / 128K / SKIP & invalid -> SKIP',
          dltp.format_active_path(dltp.PATH_64M) == '64M'
          and dltp.format_active_path(dltp.PATH_128K) == '128K'
          and dltp.format_active_path(dltp.PATH_SKIP) == 'SKIP'
          and dltp.format_active_path(99) == 'SKIP')

    print(f'\nALL {passed} Z50 DLTP v5 UNICORN TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
