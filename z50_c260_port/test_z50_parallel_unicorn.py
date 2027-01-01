# SPDX-License-Identifier: MIT
"""Dedicated Unicorn ARMv7 tests for Z50 C 2.60 dual-core par_for & telemetry.

Verifies:
  1. par_for dispatches h=528 (17 chunks @ step=32) NV16 LUT with worker_chunks > 0,
     produces BIT-EXACT output vs single-core h=528 reference, and records par_stats.
  2. par_for dispatches h=528 (17 row-pair chunks @ step=16) NV12 LUT BIT-EXACT
     vs single-core reference.
  3. par_for dispatches h=528 (17 chunks @ step=32) standalone film-grain=3
     deterministically & BIT-EXACT vs single-core reference, recording par_stats.
  4. Upstream BUSY fallback returns 0 and executes single-core cleanly without
     corrupting the job block or hanging.
  5. Upstream timeout (2000 ms) sets bit31 (0x80000000) and waits until BUSY==0
     before returning (faithful Z30 parallel.py design).
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_SP,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import test_z50_card_unicorn as tbase  # noqa: E402
import z50_parallel as zp  # noqa: E402

EG_PATH = ROOT / 'output' / 'z50_card' / 'EG163026.BIN'
REPORT_PATH = ROOT / 'output' / 'z50_card' / 'EG163026.json'
PATCH_PATH = ROOT / 'output' / 'z50_card' / 'Z50' / 'WL.PATCH'
META_PATH = ROOT / 'output' / 'z50_card' / 'Z50' / 'WL.PATCH.json'


def _make_swap_rg_wl3l() -> bytes:
    """17x17x17 WL3L LUT that swaps R and G channels (identical to card Unicorn test)."""
    hdr = struct.pack('<4sHH', b'WL3L', 17, 0)
    data = bytearray(17 * 17 * 17 * 3)
    i = 0
    for b in range(17):
        for g in range(17):
            for r in range(17):
                data[i] = g * 255 // 16
                data[i + 1] = r * 255 // 16
                data[i + 2] = b * 255 // 16
                i += 3
    return hdr + bytes(data)


def _setup_par_sim(eg, report, patch, pmeta, vfs_extra=None):
    vfs = {'A:\\Z50\\WL.PATCH': patch}
    if vfs_extra:
        vfs.update(vfs_extra)
    sim = tbase.Z50Sim(eg, report, vfs)
    cell, log = sim.run_loader_ticks(12)
    if 'S=01' not in log:
        raise RuntimeError(f'Unexpected loader log: {log}')
    tail_base = (cell >> 16) << 16
    delta = tail_base - int(pmeta['link_base'], 16)
    pinfo = pmeta['features']['photo_parallel']
    par_for = (int(pinfo['par_for'], 16) & ~1) + delta
    job_raw = int(pinfo['job_raw'], 16) + delta
    job_aligned = (job_raw + 63) & ~63
    stats_addr = int(pinfo['stats_addr'], 16) + delta
    return sim, delta, par_for, job_aligned, stats_addr


def _run_jpeg_frame(sim, delta, pmeta, w, h, fmt, y_in, c_in, simulate_worker=True, ms_val=1234):
    """Run jp_process via jpeg_encode hook with optional synchronous simulated core-1 worker."""
    sim.uc.mem_write(zp.MS_CLOCK, struct.pack('<I', ms_val))
    sim.stubs[zp.ZERO_FILL] = lambda: (
        sim.uc.mem_write(sim.uc.reg_read(UC_ARM_REG_R0), bytes(sim.uc.reg_read(UC_ARM_REG_R1))),
        sim._ret(0),
    )
    sim.stubs[zp.EVENT_CREATE] = lambda: (
        sim.uc.mem_write(sim.uc.reg_read(UC_ARM_REG_R0), struct.pack('<I', 1)),
        sim._ret(0),
    )
    sim.stubs[zp.TASK_BUILD] = lambda: (
        sim.uc.mem_write(sim.uc.reg_read(UC_ARM_REG_R0), struct.pack('<I', 1)),
        sim._ret(0),
    )
    sim.stubs[zp.TASK_START] = lambda: sim._ret(0)
    sim.stubs[zp.RTOS_SLEEP] = lambda: sim._ret(0)

    worker_chunks = [0]
    deferred_chunks = []
    pinfo = pmeta['features']['photo_parallel']
    job_aligned = ((int(pinfo['job_raw'], 16) + delta) + 63) & ~63

    def _event_post():
        if simulate_worker:
            # Claim 1 chunk from par_job and bump P_DONE now; execute the disjoint
            # worker chunk right after emu_start returns (Unicorn forbids nested emu_start).
            fn, arg, count, step, nxt = struct.unpack('<IIIII', sim.uc.mem_read(job_aligned, 20))
            if nxt < count:
                end = min(nxt + step, count)
                sim.uc.mem_write(job_aligned + zp.P_NEXT, struct.pack('<I', end))
                done = struct.unpack('<I', sim.uc.mem_read(job_aligned + zp.P_DONE, 4))[0]
                sim.uc.mem_write(job_aligned + zp.P_DONE, struct.pack('<I', done + 1))
                sim.uc.mem_write(job_aligned + zp.P_BUSY, struct.pack('<I', 0))
                arg_snapshot = bytes(sim.uc.mem_read(arg, 48))
                deferred_chunks.append((fn, arg_snapshot, nxt, end))
                worker_chunks[0] += 1
        sim._ret(0)

    sim.stubs[zp.EVENT_POST] = _event_post

    y_addr = 0xC6400000
    c_addr = 0xC6440000
    desc_addr = 0xC6480000
    desc_ptr_addr = 0xC6480100
    sim.uc.mem_write(y_addr, y_in)
    sim.uc.mem_write(c_addr, c_in)
    # Exact Z50 descriptor layout: [0]=fmt, [2]=y_stride, [4]=c_stride, [0x0A]=w, [0x0C]=h, [0x14]=y_buf, [0x18]=c_buf
    desc = bytearray(0x30)
    desc[0] = fmt
    struct.pack_into('<HH', desc, 2, w, w)
    struct.pack_into('<HH', desc, 0x0A, w, h)
    struct.pack_into('<II', desc, 0x14, y_addr, c_addr)
    sim.uc.mem_write(desc_addr, bytes(desc))
    sim.uc.mem_write(desc_ptr_addr, struct.pack('<I', desc_addr))

    jpeg_hook = int(pmeta['features']['photo_lut']['hook'], 16)
    caller = int(pmeta['features']['photo_lut']['callers'][0], 16) + 5

    def _mock_jpeg_resume():
        sp = sim.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<6I', sim.uc.mem_read(sp, 24))  # push.w {r4-r8, lr}
        sim.uc.reg_write(UC_ARM_REG_SP, sp + 24)
        sim.uc.reg_write(UC_ARM_REG_PC, regs[5])

    sim.stubs[jpeg_hook + 10] = _mock_jpeg_resume
    # Stub cache maintenance calls so we measure pure pixel output.
    for addr in (0x101DB010, 0x101DB04C, 0x101DB080):
        sim.stubs[addr] = lambda: sim._ret(0)
    sim.uc.reg_write(UC_ARM_REG_SP, tbase.STACK_BASE + tbase.STACK_SIZE - 0x100)
    sim.uc.reg_write(UC_ARM_REG_LR, caller)
    sim.uc.reg_write(UC_ARM_REG_R0, desc_ptr_addr)
    sim.uc.reg_write(UC_ARM_REG_R4, 0)
    sim.uc.emu_start(jpeg_hook | 1, caller & ~1, count=50_000_000)
    for idx, (fn, arg_snap, nxt, end) in enumerate(deferred_chunks):
        arg_a = 0xC6481000 + idx * 0x40
        sim.uc.mem_write(arg_a, arg_snap)
        sim.call_thumb(fn & ~1, r0=arg_a, r1=nxt, r2=end, r3=1, max_insns=10_000_000)
    return bytes(sim.uc.mem_read(y_addr, len(y_in))), bytes(sim.uc.mem_read(c_addr, len(c_in))), worker_chunks[0]


def main() -> int:
    eg = EG_PATH.read_bytes()
    report = json.loads(REPORT_PATH.read_text(encoding='utf-8'))
    patch = PATCH_PATH.read_bytes()
    pmeta = json.loads(META_PATH.read_text(encoding='utf-8'))
    wl3l = _make_swap_rg_wl3l()

    passed = 0

    def check(name: str, cond: bool, detail: str = ''):
        nonlocal passed
        if not cond:
            print(f'  [FAIL] {name}: {detail}')
            raise SystemExit(1)
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 C 2.60 Dual-Core par_for Unicorn Tests ===')

    w, h = 64, 528
    # Build varied NV16 (w*h chroma) and NV12 (w*h/2 chroma) frames
    y_in = bytes(((x * 7 + y * 3) & 0xFF) for y in range(h) for x in range(w))
    c16_in = bytes(((x * 5 + y * 11) & 0xFF) for y in range(h) for x in range(w))
    c12_in = bytes(((x * 5 + y * 13) & 0xFF) for y in range(h // 2) for x in range(w))

    # 1. NV16 LUT h=528 (17 chunks @ step=32): dual-core vs single-core BIT-EXACT + par_stats
    s1, d1, _, _, st1 = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\LUT.BIN': wl3l})
    y_1c, c_1c, wc_1c = _run_jpeg_frame(s1, d1, pmeta, w, h, 1, y_in, c16_in, simulate_worker=False)
    s2, d2, _, _, st2 = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\LUT.BIN': wl3l})
    y_2c, c_2c, wc_2c = _run_jpeg_frame(s2, d2, pmeta, w, h, 1, y_in, c16_in, simulate_worker=True)
    calls, last_rc, hits, last_ms = struct.unpack('<4I', s2.uc.mem_read(st2, 16))
    check('NV16 LUT h=528 dual-core matches single-core BIT-EXACT & records par_stats',
          wc_1c == 0 and wc_2c >= 1 and y_2c == y_1c and c_2c == c_1c
          and calls == 1 and last_rc == wc_2c and hits == 1,
          f'wc={wc_2c} stats=(calls={calls},rc={last_rc},hits={hits},ms={last_ms})')

    # 2. NV12 LUT h=528 (17 row-pair chunks @ step=16): dual-core vs single-core BIT-EXACT
    s3, d3, _, _, _ = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\LUT.BIN': wl3l})
    y12_1c, c12_1c, _ = _run_jpeg_frame(s3, d3, pmeta, w, h, 2, y_in, c12_in, simulate_worker=False)
    s4, d4, _, _, st4 = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\LUT.BIN': wl3l})
    y12_2c, c12_2c, wc12_2c = _run_jpeg_frame(s4, d4, pmeta, w, h, 2, y_in, c12_in, simulate_worker=True)
    _, rc12, _, _ = struct.unpack('<4I', s4.uc.mem_read(st4, 16))
    check('NV12 LUT h=528 dual-core matches single-core BIT-EXACT',
          wc12_2c >= 1 and y12_2c == y12_1c and c12_2c == c12_1c and rc12 == wc12_2c,
          f'wc={wc12_2c} rc={rc12}')

    # 3. Standalone film-grain=3 h=528 (17 chunks @ step=32): deterministic BIT-EXACT + par_stats
    s5, d5, _, _, _ = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\GRAIN.ON': b'3'})
    yg_1c, cg_1c, _ = _run_jpeg_frame(s5, d5, pmeta, w, h, 1, y_in, c16_in, simulate_worker=False, ms_val=4242)
    s6, d6, _, _, st6 = _setup_par_sim(eg, report, patch, pmeta, {'A:\\Z50\\GRAIN.ON': b'3'})
    yg_2c, cg_2c, wcg_2c = _run_jpeg_frame(s6, d6, pmeta, w, h, 1, y_in, c16_in, simulate_worker=True, ms_val=4242)
    gc, grc, ghits, gms = struct.unpack('<4I', s6.uc.mem_read(st6 + 16, 16))
    check('Standalone grain=3 h=528 dual-core matches single-core BIT-EXACT & records par_stats',
          wcg_2c >= 1 and yg_2c == yg_1c and cg_2c == cg_1c
          and gc == 1 and grc == wcg_2c and ghits == 1,
          f'wc={wcg_2c} gstats=(calls={gc},rc={grc},hits={ghits},ms={gms})')

    # 4. Upstream BUSY fallback: returns 0 cleanly and runs single-core
    sb, db, pf_b, job_b, _ = _setup_par_sim(eg, report, patch, pmeta)
    sb.uc.mem_write(job_b + zp.P_READY, struct.pack('<I', 1))
    sb.uc.mem_write(job_b + zp.P_BUSY, struct.pack('<I', 1))
    calls_b = []
    fn_b = 0xC6490000
    sb.stubs[fn_b] = lambda: (
        calls_b.append((sb.uc.reg_read(UC_ARM_REG_R1), sb.uc.reg_read(UC_ARM_REG_R2), sb.uc.reg_read(UC_ARM_REG_R3))),
        sb._ret(0),
    )
    rc_busy = sb.call_thumb(pf_b, r0=fn_b | 1, r1=0x1111, r2=528, r3=32)
    check('par_for BUSY fallback returns 0 & executes full range [0,528) single-core',
          rc_busy == 0 and calls_b == [(0, 528, 0)], f'rc={rc_busy:#x} calls={calls_b}')

    # 5. Upstream timeout semantics: sets bit31 (0x80000000) after 2000 ms, returns once BUSY==0
    st, dt, pf_t, job_t, _ = _setup_par_sim(eg, report, patch, pmeta)
    st.uc.mem_write(job_t + zp.P_READY, struct.pack('<I', 1))
    st.uc.mem_write(job_t + zp.P_BUSY, struct.pack('<I', 0))
    st.uc.mem_write(zp.MS_CLOCK, struct.pack('<I', 1000))
    sleep_n = [0]
    fn_t = 0xC6490004
    st.stubs[fn_t] = lambda: st._ret(0)
    st.stubs[zp.EVENT_POST] = lambda: (
        st.uc.mem_write(job_t + zp.P_BUSY, struct.pack('<I', 1)),
        st._ret(0),
    )
    def _sleep_tick():
        sleep_n[0] += 1
        if sleep_n[0] == 1:
            st.uc.mem_write(zp.MS_CLOCK, struct.pack('<I', 3500))  # +2500 ms -> triggers bit31
        elif sleep_n[0] == 2:
            st.uc.mem_write(job_t + zp.P_BUSY, struct.pack('<I', 0))  # worker exits cleanly
        st._ret(0)
    st.stubs[zp.RTOS_SLEEP] = _sleep_tick
    rc_to = st.call_thumb(pf_t, r0=fn_t | 1, r1=0, r2=64, r3=32)
    check('par_for timeout sets bit31 (0x80000000) & waits until BUSY==0 (upstream Z30 design)',
          (rc_to & 0x80000000) != 0 and sleep_n[0] == 2, f'rc={rc_to:#x} sleeps={sleep_n[0]}')

    print(f'\nALL {passed} DUAL-CORE PAR_FOR UNICORN TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
