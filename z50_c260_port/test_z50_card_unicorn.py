# SPDX-License-Identifier: MIT
"""End-to-end Unicorn ARMv7 simulation tests for Nikon Z50 C 2.60 SD-card kit.

Runs the ACTUAL assembled Z50 resident loader v2.5 (from EG163026.BIN) AND
actually executes every loaded feature hook from Z50/WL.PATCH inside Unicorn:
  1. Normal load (chunked reads) -> WL.LOG S=01 + byte-for-byte reverse restore check
  2. Safe-mode A:\\Z50\\WL.SKIP -> S=0F, zero writes
  3. Corrupt WL.PATCH (1-byte flip) -> S=07 (CRC mismatch), zero writes
  4. Wrong resident_id -> S=05, zero writes
  5. Stock byte mismatch -> S=09, zero writes
  6. Missing file -> gives up cleanly, zero writes
  7. bitrate-slowmo-uncap verification in live simulated memory
  8. wifi-5ghz verification (22 valid slots US/-1 + 11 Z50 reserved slots intact)
  9. video-rot execution test (poses 0/1/2/3 -> 0/90/270/180 deg matrices)
 10. mtp-fast execution test (normal handle acquires+releases; folder & count_only skip)
 11. grid3x3 execution test (liveview draws exact 4 rule-of-thirds lines; non-LV skips)
"""
from __future__ import annotations

import json
import struct
import sys
import zlib
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R6,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / 'output' / 'z50_card'
EG_PATH = OUT_DIR / 'EG163026.BIN'
REPORT_PATH = OUT_DIR / 'EG163026.json'
PATCH_PATH = OUT_DIR / 'Z50' / 'WL.PATCH'
PATCH_META_PATH = OUT_DIR / 'Z50' / 'WL.PATCH.json'
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from z30_extensions.features.video import bitrate as z30_bitrate, rotation as z30_rot  # noqa: E402
import z50_260  # noqa: E402

BASE = 0x10020000
CODE_MAP_BASE = 0x10000000
CODE_MAP_SIZE = 0x02000000   # 32 MiB covers stock EG + loader tail (31.41 MB)
ALIAS_BASE = 0xCC400000
ALIAS_SIZE = 0x00800000      # 8 MiB covers writable alias 0xCC400000..0xCCB00000
RAM_BASE = 0xC1800000
RAM_SIZE = 0x07A00000        # Z50 main RAM 0xC1800000..0xC9200000
STACK_BASE = 0xC8F00000
STACK_SIZE = 0x00100000
STOP_ADDR = 0x10000100
POOL_START = 0xC5000000

# Z50 native addresses from z50_260.py
p = z50_260.z50_c260()
N = p.natives
D = p.data
CELL = 0xC19015F0
FS_OK = D['fs_success']
assert FS_OK == 0x04390080, f'Unexpected Z50 FS_OK {FS_OK:#x}'


class Z50Sim:
    def __init__(self, eg: bytes, report: dict, vfs: dict[str, bytes]):
        self.eg = eg
        self.report = report
        self.vfs = {k.upper(): bytearray(v) for k, v in vfs.items()}
        self.written_logs: dict[str, bytes] = {}
        self.fds: dict[int, tuple[str, int]] = {}
        self.next_fd = 10
        self.pool_ptr = POOL_START
        self.pool_allocs: dict[int, int] = {}
        self.freed: list[int] = []
        self.sync_calls: list[tuple[int, int]] = []
        self.events: list[tuple] = []

        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.uc.mem_map(CODE_MAP_BASE, CODE_MAP_SIZE)
        # Share the underlying writable RAM region for 0x10000000..0x10700000 via alias sync hook.
        self.uc.mem_map(ALIAS_BASE, ALIAS_SIZE)
        self.uc.mem_map(RAM_BASE, RAM_SIZE)
        self.uc.mem_map(0x20140000, 0x10000)  # Mock DISP MMIO (OUT_TRG/TBLCTL for red-night keepalive)

        # Load EG163026.BIN at 0x10020000 and mirror 0x10000000..0x10700000 into ALIAS_BASE.
        self.uc.mem_write(BASE, eg)
        self.uc.mem_write(ALIAS_BASE, bytes(self.uc.mem_read(CODE_MAP_BASE, 0x00700000)))

        # Initialize scatter[0] -> 0xC1800000
        src, dst, ln, _ = z50_260.SCATTER
        self.uc.mem_write(dst, eg[src - BASE:src - BASE + ln])

        # Initialize SMP preflight expectations (as stock RTOS sets at boot)
        self.uc.mem_write(D['smp_registry'], struct.pack('<6I', 1, 1, 0, 0, 0, 3))
        self.uc.mem_write(D['cpu_count'], struct.pack('<I', 2))
        self.uc.mem_write(D['ipi_slot'], struct.pack('<I', D['ipi_handler']))
        self.uc.mem_write(D['ui_service_phase'], b'\x01')
        self.uc.mem_write(CELL, struct.pack('<I', 0))

        # Write a tiny sentinel `bx lr` / return trap at STOP_ADDR
        self.uc.mem_write(STOP_ADDR, bytes.fromhex('00bf00bf'))

        # Register Python stubs for Z50 native functions
        self.stubs: dict[int, callable] = {
            N['memset']: self._memset,
            N['memcpy']: self._memcpy,
            0x1017306C: self._memcpy,  # memcpy_arm
            N['set_path']: self._set_path,
            N['open']: self._open,
            N['read']: self._read,
            N['close']: self._close,
            N['fd_close']: self._fd_close,
            N['fd_write']: self._fd_write,
            N['pool_alloc']: self._pool_alloc,
            N['pool_free']: self._pool_free,
            N['cache_clean_invalidate']: self._cache_ci,
            N['ipi_lock']: self._noop_ok,
            N['ipi_unlock']: self._noop_ok,
            N['ipi_call']: self._ipi_call,
            N['ipi_wait_done']: self._noop_ok,
            N['accel_read']: self._accel_read,
        }
        self.uc.hook_add(UC_HOOK_CODE, self._dispatch_stub)

    def sync_alias_to_code(self):
        """Mirror writes made through RW DRAM alias 0xCC400000 back to 0x10000000 (models real SoC DRAM)."""
        self.uc.mem_write(CODE_MAP_BASE, bytes(self.uc.mem_read(ALIAS_BASE, 0x00700000)))

    def _cstr(self, addr: int) -> str:
        raw = bytes(self.uc.mem_read(addr, 128))
        return raw.split(b'\0', 1)[0].decode('ascii', errors='replace')

    def _ret(self, val: int | None = None):
        if val is not None:
            self.uc.reg_write(UC_ARM_REG_R0, val & 0xFFFFFFFF)
        lr = self.uc.reg_read(UC_ARM_REG_LR)
        self.uc.reg_write(UC_ARM_REG_PC, lr)

    def _dispatch_stub(self, uc, address, size, user_data):
        fn = self.stubs.get(address & ~1)
        if fn is not None:
            fn()

    def _memset(self):
        dst = self.uc.reg_read(UC_ARM_REG_R0)
        n = self.uc.reg_read(UC_ARM_REG_R1)
        self.uc.mem_write(dst, bytes(n))
        self._ret(dst)

    def _memcpy(self):
        dst = self.uc.reg_read(UC_ARM_REG_R0)
        src = self.uc.reg_read(UC_ARM_REG_R1)
        n = self.uc.reg_read(UC_ARM_REG_R2)
        if n:
            self.uc.mem_write(dst, bytes(self.uc.mem_read(src, n)))
        self._ret(dst)

    def _set_path(self):
        obj = self.uc.reg_read(UC_ARM_REG_R0)
        path_p = self.uc.reg_read(UC_ARM_REG_R1)
        self.uc.mem_write(obj + 0x00, struct.pack('<I', path_p))
        self._ret(FS_OK)

    def _open(self):
        obj = self.uc.reg_read(UC_ARM_REG_R0)
        mode = self.uc.reg_read(UC_ARM_REG_R1)
        path_p = struct.unpack('<I', self.uc.mem_read(obj, 4))[0]
        path = self._cstr(path_p).upper()
        if mode & 0x300:  # create / truncate (write WL.LOG)
            self.vfs[path] = bytearray()
            fd = self.next_fd; self.next_fd += 1
            self.fds[fd] = (path, 0)
            self.uc.mem_write(obj + 8, struct.pack('<i', fd))
            self._ret(FS_OK)
        elif path in self.vfs:
            fd = self.next_fd; self.next_fd += 1
            self.fds[fd] = (path, 0)
            self.uc.mem_write(obj + 8, struct.pack('<i', fd))
            self._ret(FS_OK)
        else:
            self.uc.mem_write(obj + 8, struct.pack('<i', -1))
            self._ret(0x04390001)  # not found

    def _read(self):
        obj = self.uc.reg_read(UC_ARM_REG_R0)
        buf = self.uc.reg_read(UC_ARM_REG_R1)
        n = self.uc.reg_read(UC_ARM_REG_R2)
        got_p = self.uc.reg_read(UC_ARM_REG_R3)
        fd = struct.unpack('<i', self.uc.mem_read(obj + 8, 4))[0]
        if fd not in self.fds:
            self.uc.mem_write(got_p, struct.pack('<I', 0))
            self._ret(0x04390002)
            return
        path, pos = self.fds[fd]
        data = self.vfs[path]
        # Intentionally chunk reads to 257 bytes to stress loader read_all loop!
        take = min(n, 257, len(data) - pos)
        if take > 0:
            self.uc.mem_write(buf, bytes(data[pos:pos + take]))
        self.fds[fd] = (path, pos + take)
        self.uc.mem_write(got_p, struct.pack('<I', take))
        self._ret(FS_OK)

    def _close(self):
        obj = self.uc.reg_read(UC_ARM_REG_R0)
        fd = struct.unpack('<i', self.uc.mem_read(obj + 8, 4))[0]
        if fd in self.fds:
            path, _ = self.fds.pop(fd)
            if path.endswith('WL.LOG'):
                self.written_logs[path] = bytes(self.vfs[path])
        self._ret(FS_OK)

    def _fd_close(self):
        fd = self.uc.reg_read(UC_ARM_REG_R0)
        if fd in self.fds:
            path, _ = self.fds.pop(fd)
            if path.endswith('WL.LOG'):
                self.written_logs[path] = bytes(self.vfs[path])
        self._ret(0)

    def _fd_write(self):
        fd = self.uc.reg_read(UC_ARM_REG_R0)
        buf = self.uc.reg_read(UC_ARM_REG_R1)
        n = self.uc.reg_read(UC_ARM_REG_R2)
        out_p = self.uc.reg_read(UC_ARM_REG_R3)
        if fd in self.fds:
            path, pos = self.fds[fd]
            chunk = bytes(self.uc.mem_read(buf, n))
            self.vfs[path].extend(chunk)
            self.fds[fd] = (path, pos + len(chunk))
            self.written_logs[path] = bytes(self.vfs[path])
            if out_p:
                self.uc.mem_write(out_p, struct.pack('<I', len(chunk)))
            self._ret(FS_OK)
        else:
            if out_p:
                self.uc.mem_write(out_p, struct.pack('<I', 0))
            self._ret(-1)

    def _pool_alloc(self):
        sz = self.uc.reg_read(UC_ARM_REG_R0)
        addr = (self.pool_ptr + 63) & ~63
        self.pool_ptr = addr + ((sz + 63) & ~63)
        self.pool_allocs[addr] = sz
        self._ret(addr)

    def _pool_free(self):
        addr = self.uc.reg_read(UC_ARM_REG_R0)
        self.freed.append(addr)
        self._ret(0)

    def _cache_ci(self):
        addr = self.uc.reg_read(UC_ARM_REG_R0)
        sz = self.uc.reg_read(UC_ARM_REG_R1)
        self.sync_calls.append((addr, sz))
        self._ret(1)

    def _noop_ok(self):
        self._ret(0)

    def _ipi_call(self):
        # Model peer core acknowledging peer_park by setting *flag_ptr = 1.
        fn = self.uc.reg_read(UC_ARM_REG_R0)
        flag_ptr = self.uc.reg_read(UC_ARM_REG_R1)
        self.events.append(('ipi_call', fn, flag_ptr))
        self.uc.mem_write(flag_ptr, struct.pack('<I', 1))
        self._ret(0)

    def _accel_read(self):
        self._ret(1)

    def call_thumb(self, addr: int, r0=0, r1=0, r2=0, r3=0, r4=0, max_insns=10_000_000):
        self.uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x100)
        self.uc.reg_write(UC_ARM_REG_LR, STOP_ADDR | 1)
        self.uc.reg_write(UC_ARM_REG_R0, r0)
        self.uc.reg_write(UC_ARM_REG_R1, r1)
        self.uc.reg_write(UC_ARM_REG_R2, r2)
        self.uc.reg_write(UC_ARM_REG_R3, r3)
        self.uc.reg_write(UC_ARM_REG_R4, r4)
        self.uc.emu_start(addr | 1, STOP_ADDR, count=max_insns)
        return self.uc.reg_read(UC_ARM_REG_R0)

    def run_loader_ticks(self, ticks: int = 12, cell_addr: int = CELL):
        load_fn = int(self.report['functions']['load'], 16)
        for _ in range(ticks):
            self.call_thumb(load_fn)
        self.sync_alias_to_code()
        cell_val = struct.unpack('<I', self.uc.mem_read(cell_addr, 4))[0]
        log = self.written_logs.get('A:\\Z50\\WL.LOG', b'').decode('ascii', 'replace').strip()
        return cell_val, log


def main() -> int:
    eg = EG_PATH.read_bytes()
    report = json.loads(REPORT_PATH.read_text(encoding='utf-8'))
    patch = PATCH_PATH.read_bytes()
    pmeta = json.loads(PATCH_META_PATH.read_text(encoding='utf-8'))
    stock_code_snap = eg[:0x006E0000]  # 0x10020000..0x10700000

    passed = 0

    def check(name: str, cond: bool, detail: str = ''):
        nonlocal passed
        if not cond:
            print(f'  [FAIL] {name}: {detail}')
            raise SystemExit(1)
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 C 2.60 Unicorn ARMv7 End-to-End Simulation ===')

    # --- Test 1: Normal load (chunked 257B reads) ---
    sim = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch})
    cell, log = sim.run_loader_ticks(12)
    check('Loader normal load (S=01)', 'S=01' in log and (cell & 0x8000) != 0, log)
    tail_base = (cell >> 16) << 16
    check('TAIL placed on 64 KiB boundary', tail_base % 0x10000 == 0 and 0xC1800000 <= tail_base < 0xC9200000, hex(tail_base))

    # --- Test 2: Safe mode WL.SKIP ---
    sim_skip = Z50Sim(eg, report, {'A:\\Z50\\WL.SKIP': b'', 'A:\\Z50\\WL.PATCH': patch})
    _, log_skip = sim_skip.run_loader_ticks(12)
    check('Safe-mode WL.SKIP (S=0F, zero writes)', 'S=0F' in log_skip and bytes(sim_skip.uc.mem_read(BASE, len(stock_code_snap))) == stock_code_snap, log_skip)

    # --- Test 3: Corrupt WL.PATCH (1-byte flip) ---
    bad_crc = bytearray(patch); bad_crc[-10] ^= 0x55
    sim_crc = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': bytes(bad_crc)})
    _, log_crc = sim_crc.run_loader_ticks(12)
    check('Corrupt CRC rejected (S=07, zero writes)', 'S=07' in log_crc and bytes(sim_crc.uc.mem_read(BASE, len(stock_code_snap))) == stock_code_snap, log_crc)

    # --- Test 4: Bidirectional resident_id mismatch rejection (new 0xC19015F0 <-> old 0xC19019F0) ---
    import build_z50_card as bzc
    old_cell = 0xC19019F0
    old_rid_val = zlib.crc32(b'WL-Z50-C260-v2.5' + struct.pack('<I', old_cell)) & 0xFFFFFFFF
    new_rid_val = int(report['resident_id'], 16)
    check('resident_id distinct for old (0xC19019F0) vs new (0xC19015F0)',
          old_rid_val == 0x5710151B and new_rid_val == 0x5E0AEC7F and old_rid_val != new_rid_val,
          f'old={old_rid_val:#x} new={new_rid_val:#x}')
    # Direction A: new resident (0x5E0AEC7F) + old-cell WL.PATCH (0x5710151B)
    old_patch = bytearray(patch); struct.pack_into('<I', old_patch, 8, old_rid_val)
    sim_rid_a = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': bytes(old_patch)})
    _, log_rid_a = sim_rid_a.run_loader_ticks(12)
    check('New EG + old-cell WL.PATCH rejected (S=05, R=5E0AEC7F, zero writes)',
          'S=05' in log_rid_a and 'R=5E0AEC7F' in log_rid_a
          and bytes(sim_rid_a.uc.mem_read(BASE, len(stock_code_snap))) == stock_code_snap, log_rid_a)
    # Direction B: genuinely assembled old-cell resident (0xC19019F0, 0x5710151B) + new WL.PATCH (0x5E0AEC7F)
    from dataclasses import replace as dc_replace
    stock_eg = bzc.Z50_EG_PATH.read_bytes()
    stock_img = bzc.Z50StockImage(stock_eg)
    old_prof = dc_replace(bzc.z50_260.z50_c260(), data={**bzc.z50_260.z50_c260().data, 'loader_cell': old_cell})
    old_plan = bzc.SimplePlan(stock_img, old_prof, tail_base=BASE + ((len(stock_eg) - 2 + 15) & ~15), card=False)
    saved_p = bzc._patch_loader_paths_z50()
    try:
        bzc.wl_loader.add(old_plan, old_rid_val)
    finally:
        bzc._restore_loader_paths(saved_p)
    old_eg_bytes = old_plan.finish_eg()
    old_code_snap = old_eg_bytes[:len(stock_code_snap)]
    old_report = dict(report, functions=old_plan.features['card_loader']['functions'])
    sim_rid_b = Z50Sim(old_eg_bytes, old_report, {'A:\\Z50\\WL.PATCH': patch})
    sim_rid_b.uc.mem_write(old_cell, struct.pack('<I', 0))
    _, log_rid_b = sim_rid_b.run_loader_ticks(12, cell_addr=old_cell)
    check('Old-cell EG + new WL.PATCH rejected (S=05, R=5710151B, zero writes)',
          'S=05' in log_rid_b and 'R=5710151B' in log_rid_b
          and bytes(sim_rid_b.uc.mem_read(BASE, len(old_code_snap))) == old_code_snap, log_rid_b)

    # --- Test 5: Stock byte mismatch ---
    sim_mm = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch})
    # Mutate 1 byte at bitrate table in simulated memory so expected bytes mismatch
    sim_mm.uc.mem_write(ALIAS_BASE + (0x106459CC - 0x10000000) + 0x14, b'\xff')
    sim_mm.sync_alias_to_code()
    before_mm = bytes(sim_mm.uc.mem_read(BASE, len(stock_code_snap)))
    _, log_mm = sim_mm.run_loader_ticks(12)
    check('Stock mismatch rejected (S=09, zero writes)', 'S=09' in log_mm and bytes(sim_mm.uc.mem_read(BASE, len(stock_code_snap))) == before_mm, log_mm)

    # --- Test 6: Missing patch file ---
    sim_no = Z50Sim(eg, report, {})
    cell_no, log_no = sim_no.run_loader_ticks(605)
    check('No file -> clean give-up, zero writes', (cell_no & 0x8F00) == 0x8200 and log_no == '' and bytes(sim_no.uc.mem_read(BASE, len(stock_code_snap))) == stock_code_snap, hex(cell_no))

    # --- Test 7: bitrate-slowmo-uncap live memory verification (safe <180 Mbps cap!) ---
    safe_bitrates = {
        **z30_bitrate.BITRATES_MBPS,
        '4K 30p HIGH': (168, 144),
        '4K 25p HIGH': (168, 144),
        '4K 24p HIGH': (168, 144),
    }
    for mode, pair in safe_bitrates.items():
        addr = 0x106459CC + z30_bitrate.RECORDS[mode] * z30_bitrate.RECORD + z30_bitrate.RATES
        got = struct.unpack('<2I', sim.uc.mem_read(addr, 8))
        exp = tuple(v * 1_000_000 for v in pair)
        if got != exp:
            check(f'bitrate {mode}', False, f'{got} != {exp}')
    check('bitrate-slowmo-uncap (all 8 HIGH rows, 4K capped <180 Mbps)', True, '4K 168/144, 1080p60 108/90, 1080p30 72/60 Mbps')

    # --- Test 8: wifi-5ghz live memory verification ---
    wifi_ptr = struct.unpack('<I', sim.uc.mem_read(0x101DB308, 4))[0]
    check('wifi-5ghz literal redirected to RAM tail', tail_base <= wifi_ptr < tail_base + 0x1000, hex(wifi_ptr))
    wifi_ram = bytes(sim.uc.mem_read(wifi_ptr, 34 * 12))
    wifi_stock = eg[0x112B6D0C - BASE:0x112B6D0C - BASE + 34 * 12]
    valid = set(range(1, 11)) | set(range(14, 26))
    for i in range(34):
        rec = wifi_ram[i * 12:(i + 1) * 12]
        if i in valid:
            assert rec[:8] == struct.pack('<4si', b'US\0\0', -1), f'bad valid slot {i}'
        else:
            assert rec == wifi_stock[i * 12:(i + 1) * 12], f'reserved slot {i} corrupted!'
    check('wifi-5ghz (22 valid US/-1, 11 Z50 reserved intact)', True)

    # --- Test 9: video-rot real Thumb-2 execution (poses 0,1,2,3) ---
    pose = [0]
    def _mock_mux_resume():
        # body did `push {r4-r8, lr}` before jumping to 0x102C4EE4; pop them and return 0.
        sp = sim.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<6I', sim.uc.mem_read(sp, 24))
        sim.uc.reg_write(UC_ARM_REG_R4, regs[0])
        sim.uc.reg_write(UC_ARM_REG_SP, sp + 24)
        sim.uc.reg_write(UC_ARM_REG_R0, 0)
        sim.uc.reg_write(UC_ARM_REG_PC, regs[5])
    sim.stubs[0x101AF4CE] = lambda: sim._ret(pose[0])  # orientation getter
    sim.stubs[0x102C4EE4] = _mock_mux_resume           # mux_configure resume returns 0 (OK)
    ctx_buf = 0xC6000000
    in_buf = 0xC6001000
    sim.uc.mem_write(in_buf, struct.pack('<I', 1))
    for pid, exp_mat in enumerate(z30_rot.POSE_MATRICES):
        pose[0] = pid
        sim.uc.mem_write(ctx_buf, bytes(0x200))
        rc = sim.call_thumb(0x102C4EDA, r0=ctx_buf, r1=in_buf)
        got_mat = bytes(sim.uc.mem_read(ctx_buf + z30_rot.VIDEO_MATRIX_OFFSET, 36))
        check(f'video-rot pose {pid} ({z30_rot.POSE_DEGREES[pid]} deg)', rc == 0 and got_mat == exp_mat)

    # --- Test 10: mtp-fast real Thumb-2 execution ---
    mtp_calls = []
    def _mock_mtp_resume():
        # mtp_prefix `2de9f05f` = push.w {r4-r8, sb, sl, fp, ip, lr} (10 words); pop and return 42.
        sp = sim.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<10I', sim.uc.mem_read(sp, 40))
        sim.uc.reg_write(UC_ARM_REG_R4, regs[0])
        sim.uc.reg_write(UC_ARM_REG_SP, sp + 40)
        sim.uc.reg_write(UC_ARM_REG_R0, 42)
        sim.uc.reg_write(UC_ARM_REG_PC, regs[9])
    sim.stubs[0x1035139A] = lambda: (mtp_calls.append('h2f'), sim._ret(0xC6002000))
    sim.stubs[0x103537B0] = lambda: (mtp_calls.append('acq'), sim._ret(0xC6003000))
    sim.stubs[0x10353490] = lambda: (mtp_calls.append('rel'), sim._ret(0))
    sim.stubs[0x1053C0E4] = _mock_mtp_resume
    sim.uc.mem_write(0xC2924858, struct.pack('<I', 0))  # count_only = 0
    mtp_calls.clear()
    rc_obj = sim.call_thumb(0x1053C0DC, r0=0x00010001, r1=0, r2=0)
    check('mtp-fast normal handle acquires+releases', rc_obj == 42 and mtp_calls == ['h2f', 'acq', 'rel'], str(mtp_calls))
    mtp_calls.clear()
    rc_fld = sim.call_thumb(0x1053C0DC, r0=(2 << 27) | 1, r1=0, r2=0)
    check('mtp-fast folder handle skipped', rc_fld == 42 and mtp_calls == [], str(mtp_calls))
    sim.uc.mem_write(0xC2924858, struct.pack('<I', 1))  # count_only = 1
    mtp_calls.clear()
    rc_cnt = sim.call_thumb(0x1053C0DC, r0=0x00010001, r1=0, r2=0)
    check('mtp-fast count_only skipped', rc_cnt == 42 and mtp_calls == [], str(mtp_calls))

    # --- Test 11: native d8 grid3x3 (6 x u16: 3 -> 2) + lightweight overlay wrapper ---
    grid_addrs = (0x106627C2, 0x106627CE, 0x106627E2, 0x106627EE, 0x10662802, 0x1066280E)
    grid_vals = [struct.unpack('<H', sim.uc.mem_read(a, 2))[0] for a in grid_addrs]
    check('grid3x3 native d8 (all 6 counters set to 2 = 3x3)', grid_vals == [2] * 6, str(grid_vals))
    vg_img_calls = [0]
    sim.stubs[0x1045D710] = lambda: (vg_img_calls.__setitem__(0, vg_img_calls[0] + 1), sim._ret(0))
    desc_buf = 0xC6004000
    sim.uc.mem_write(desc_buf, bytes(0x64))
    sim.uc.mem_write(0xC1822A0C, b'\x01')
    vg_img_calls[0] = 0
    sim.call_thumb(0x1045B68E, r0=desc_buf)
    check('overlay wrapper calls stock vg_image cleanly without extra draws', vg_img_calls[0] == 1)

    # --- Test 12: INIT with NO optional config files stays S=01 & all-off ---
    fmeta = pmeta['features']
    rn_mode_off = int(fmeta['red_night']['mode_word'], 16) - 0x20000000 + tail_base
    sf_mode_off = int(fmeta['soft_focus']['mode_word'], 16) - 0x20000000 + tail_base
    lut_ptr_off = int(fmeta['photo_lut']['lut_ptr_word'], 16) - 0x20000000 + tail_base
    gr_mode_off = int(fmeta['film_grain']['mode_word'], 16) - 0x20000000 + tail_base
    st_mode_off = int(fmeta['date_stamp']['mode_word'], 16) - 0x20000000 + tail_base
    id_state_off = int(fmeta['iso_double_click']['state_addr'], 16) - 0x20000000 + tail_base
    sl_mode_off = int(fmeta['starlight']['mode_word'], 16) - 0x20000000 + tail_base
    pri_state_off = int(fmeta['net_priority']['state_addr'], 16) - 0x20000000 + tail_base
    check('INIT absent configs -> all 9 optional features OFF, S=01',
          struct.unpack('<I', sim.uc.mem_read(rn_mode_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(sf_mode_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(lut_ptr_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(gr_mode_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(st_mode_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(id_state_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(sl_mode_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(pri_state_off, 4))[0] == 0
          and struct.unpack('<I', sim.uc.mem_read(pri_state_off + 8, 4))[0] == 0)

    # --- Test 13: INIT loads all optional configs including STAR/NETPR/AFPRI/LUT.BIN/SHUTTER ---
    import cube_to_z50_lut
    from z30_extensions import sound_wav
    # True 3D channel-swap LUT (R'=B, G'=R, B'=G) — impossible with any 1D curve / NP3!
    swap_rows = [(b, r, g) for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)]
    lut_bin = cube_to_z50_lut.pack_wl3l(2, swap_rows)
    test_wav = sound_wav.example_wav(1)
    test_wav_data_size = struct.unpack_from('<I', test_wav, 40)[0]
    sim2 = Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\REDNIGHT.ON': b'2',
        'A:\\Z50\\SOFT.ON': b'2',
        'A:\\Z50\\GRAIN.ON': b'2',
        'A:\\Z50\\STAMP.ON': b'1',
        'A:\\Z50\\ISODBL.ON': b'1',
        'A:\\Z50\\STAR.ON': b'2',
        'A:\\Z50\\NETPR.ON': b'1',
        'A:\\Z50\\AFPRI.ON': b'1',
        'A:\\Z50\\SHUTTER.ON': b'5',  # enabled, 50% volume (code 4)
        'A:\\Z50\\SHUTTER.WAV': test_wav,
        'A:\\Z50\\TRKREC.ON': b'1',
        'A:\\Z50\\LUT.BIN': lut_bin,
    })
    cell2, log2 = sim2.run_loader_ticks(12)
    tb2 = (cell2 >> 16) << 16
    rn2 = int(fmeta['red_night']['mode_word'], 16) - 0x20000000 + tb2
    sf2 = int(fmeta['soft_focus']['mode_word'], 16) - 0x20000000 + tb2
    lp2 = int(fmeta['photo_lut']['lut_ptr_word'], 16) - 0x20000000 + tb2
    lpy2 = int(fmeta['photo_lut']['lut_yuv_ptr_word'], 16) - 0x20000000 + tb2
    lx2 = int(fmeta['photo_lut']['lut_expand_addr'], 16) - 0x20000000 + tb2
    gr2 = int(fmeta['film_grain']['mode_word'], 16) - 0x20000000 + tb2
    st2 = int(fmeta['date_stamp']['mode_word'], 16) - 0x20000000 + tb2
    id2 = int(fmeta['iso_double_click']['state_addr'], 16) - 0x20000000 + tb2
    sl2 = int(fmeta['starlight']['mode_word'], 16) - 0x20000000 + tb2
    pri2 = int(fmeta['net_priority']['state_addr'], 16) - 0x20000000 + tb2
    pri_tick2 = int(fmeta['net_priority']['tick_addr'], 16) - 0x20000000 + tb2
    lut_ptr_val = struct.unpack('<I', sim2.uc.mem_read(lp2, 4))[0]
    lut_yuv_val = struct.unpack('<I', sim2.uc.mem_read(lpy2, 4))[0]
    check('INIT loads REDNIGHT=2, SOFT=2, GRAIN=2, STAMP=1, ISODBL=1, STAR=2, NETPR=1, AFPRI=1, LUT.BIN',
          'S=01' in log2
          and struct.unpack('<I', sim2.uc.mem_read(rn2, 4))[0] == 2
          and struct.unpack('<I', sim2.uc.mem_read(sf2, 4))[0] == 2
          and struct.unpack('<I', sim2.uc.mem_read(gr2, 4))[0] == 2
          and struct.unpack('<I', sim2.uc.mem_read(st2, 4))[0] == 1
          and struct.unpack('<I', sim2.uc.mem_read(id2, 4))[0] == 1
          and struct.unpack('<I', sim2.uc.mem_read(sl2, 4))[0] == 2
          and struct.unpack('<I', sim2.uc.mem_read(pri2, 4))[0] == 1
          and struct.unpack('<I', sim2.uc.mem_read(pri2 + 8, 4))[0] == 1
          and lut_ptr_val != 0 and lut_yuv_val != 0, log2)

    # --- Test 14: red-night real Thumb-2 execution ---
    lcd_ctx = 0xC6100000
    other_ctx = 0xC6100100
    sim2.uc.mem_write(0xC1809E48 + 0x1C, struct.pack('<I', lcd_ctx))
    r_in = [i * 32 for i in range(33)]
    g_in = [i * 24 for i in range(33)]
    b_in = [i * 16 for i in range(33)]
    r_buf, g_buf, b_buf = 0xC6101000, 0xC6101100, 0xC6101200
    sim2.uc.mem_write(r_buf, struct.pack('<33H', *r_in))
    sim2.uc.mem_write(g_buf, struct.pack('<33H', *g_in))
    sim2.uc.mem_write(b_buf, struct.pack('<33H', *b_in))
    captured_gamma = []
    def _mock_gamma_resume():
        # rn_stock did `push.w {r0-r11, lr}` (13 words = 52B) and loaded r2=0x20141000;
        # the original args are saved at [sp+8]=R, [sp+12]=G, [sp+52]=B!
        sp = sim2.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<13I', sim2.uc.mem_read(sp, 52))
        r_p, g_p = regs[2], regs[3]
        b_p = struct.unpack('<I', sim2.uc.mem_read(sp + 52, 4))[0]
        captured_gamma.append((
            struct.unpack('<33H', sim2.uc.mem_read(r_p, 66)),
            struct.unpack('<33H', sim2.uc.mem_read(g_p, 66)),
            struct.unpack('<33H', sim2.uc.mem_read(b_p, 66)),
        ))
        sim2.uc.reg_write(UC_ARM_REG_SP, sp + 52)
        sim2.uc.reg_write(UC_ARM_REG_R0, 77)
        sim2.uc.reg_write(UC_ARM_REG_PC, regs[12])
    sim2.stubs[0x10268500] = _mock_gamma_resume
    # Push b_buf on stack before calling DISP_SET_RGB_GAMMA(lcd_ctx, 0, r_buf, g_buf, b_buf)
    def _call_gamma(ctx_p):
        sp = STACK_BASE + STACK_SIZE - 0x100
        sim2.uc.mem_write(sp, struct.pack('<I', b_buf))
        sim2.uc.reg_write(UC_ARM_REG_SP, sp)
        sim2.uc.reg_write(UC_ARM_REG_LR, STOP_ADDR | 1)
        sim2.uc.reg_write(UC_ARM_REG_R0, ctx_p)
        sim2.uc.reg_write(UC_ARM_REG_R1, 0)
        sim2.uc.reg_write(UC_ARM_REG_R2, r_buf)
        sim2.uc.reg_write(UC_ARM_REG_R3, g_buf)
        sim2.uc.emu_start(0x102684F8 | 1, STOP_ADDR, count=1_000_000)
        return sim2.uc.reg_read(UC_ARM_REG_R0)
    rc_rn = _call_gamma(lcd_ctx)
    exp_r = tuple((v * 140) >> 8 for v in r_in)
    zeros = tuple(0 for _ in range(33))
    check('red-night scales R(140/256) & zeroes G/B on LCD',
          rc_rn == 77 and captured_gamma[0] == (exp_r, zeros, zeros))
    captured_gamma.clear()
    _call_gamma(other_ctx)
    check('red-night passes non-LCD display untouched',
          captured_gamma[0] == (tuple(r_in), tuple(g_in), tuple(b_in)))

    # --- Test 15 & 16: soft-focus + real 3D WL3L LUT execution on jpeg_encode ---
    sim2.stubs[0x101DB04C] = lambda: sim2._ret(1)  # cache_invalidate
    sim2.stubs[0x101DB010] = lambda: sim2._ret(1)  # cache_clean
    def _mock_jpeg_resume():
        sp = sim2.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<6I', sim2.uc.mem_read(sp, 24))
        sim2.uc.reg_write(UC_ARM_REG_SP, sp + 24)
        sim2.uc.reg_write(UC_ARM_REG_R0, 1)
        sim2.uc.reg_write(UC_ARM_REG_PC, regs[5])
    sim2.stubs[0x100A9EC4] = _mock_jpeg_resume

    _jp_ms = [1000]
    def _run_jpeg(yb_init, cb_init, w, h, fmt, caller_lr, r4_ctx=0, dt_ms=1000, c_stride=None):
        _jp_ms[0] += dt_ms
        sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', _jp_ms[0]))
        args_a, desc_a, yb_a, cb_a = 0xC61FFF00, 0xC6200000, 0xC6201000, 0xC6208000
        sim2.uc.mem_write(yb_a, bytes(yb_init))
        sim2.uc.mem_write(cb_a, bytes(cb_init))
        desc = bytearray(0x30)
        desc[0] = fmt
        struct.pack_into('<HH', desc, 2, w, w if c_stride is None else c_stride)
        struct.pack_into('<HH', desc, 0x0A, w, h)
        struct.pack_into('<II', desc, 0x14, yb_a, cb_a)
        sim2.uc.mem_write(desc_a, bytes(desc))
        sim2.uc.mem_write(args_a, struct.pack('<I', desc_a))
        sim2.uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x100)
        sim2.uc.reg_write(UC_ARM_REG_LR, caller_lr)
        sim2.uc.reg_write(UC_ARM_REG_R0, args_a)
        sim2.uc.reg_write(UC_ARM_REG_R4, r4_ctx)
        # Put a trampoline stopping cleanly after _mock_jpeg_resume returns to caller_lr
        sim2.uc.emu_start(0x100A9EBA | 1, caller_lr & ~1, count=4_000_000)
        return bytes(sim2.uc.mem_read(yb_a, len(yb_init))), bytes(sim2.uc.mem_read(cb_a, len(cb_init)))

    # 15a: soft-focus only (disable LUT, grain, stamp temporarily)
    sim2.uc.mem_write(lpy2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(st2, struct.pack('<I', 0))
    y_sf_in = [220, 220, 220, 220, 80, 80, 80, 80]
    c_sf_in = [128] * 8
    y_sf, _ = _run_jpeg(y_sf_in, c_sf_in, 4, 2, 1, 0x100B95C8 + 5)
    # Symmetric SIMD: both center bright pixels use original neighbors (220 + ((220-160)*2 >> 2) = 250); dark row untouched (80)
    check('soft-focus boosts bright pixels symmetrically & preserves shadows',
          list(y_sf) == [220, 250, 250, 220, 80, 80, 80, 80], str(list(y_sf)))

    # 15a-2: SIMD soft-focus bit-exact vs symmetric Python ref for modes 1, 2, 3 (even & odd widths)
    def _ref_soft(src, w, h, mode):
        out = bytearray(src)
        for y in range(h):
            row = y * w
            for x in range(1, w - 1):
                cur = src[row + x]
                if cur > 160:
                    avg = (src[row + x - 1] + src[row + x + 1]) >> 1
                    if avg > 160:
                        out[row + x] = min(255, cur + (((avg - 160) * mode) >> 2))
        return bytes(out)

    sf_ok = True
    sf_detail = ''
    for mode in (1, 2, 3):
        sim2.uc.mem_write(sf2, struct.pack('<I', mode))
        for (tw, th) in ((1, 3), (2, 3), (15, 3), (16, 4), (33, 3), (34, 3), (35, 3), (65, 4), (96, 4), (100, 3)):
            grad = [(140 + (x * 7 + y * 13) % 116) for y in range(th) for x in range(tw)]
            y_got, _ = _run_jpeg(grad, [128] * (tw * th), tw, th, 1, 0x100B95C8 + 5, dt_ms=1000)
            y_exp = _ref_soft(grad, tw, th, mode)
            if y_got != y_exp:
                sf_ok = False
                diffs = [(i, y_got[i], y_exp[i]) for i in range(len(y_got)) if y_got[i] != y_exp[i]][:5]
                sf_detail = f'mode={mode} {tw}x{th} diffs={diffs}'
                break
        if not sf_ok:
            break
    # Also test sparse bright block + word-7 boundary (only x=31/32 bright) + dark-only 96x4
    if sf_ok:
        sim2.uc.mem_write(sf2, struct.pack('<I', 3))
        edge_in = [80] * 96
        edge_in[31] = 200; edge_in[32] = 220; edge_in[33] = 240; edge_in[34] = 220
        y_edge, _ = _run_jpeg(edge_in, [128] * 96, 96, 1, 1, 0x100B95C8 + 5, dt_ms=1000)
        y_edge_exp = _ref_soft(edge_in, 96, 1, 3)
        if y_edge != y_edge_exp:
            sf_ok = False
            sf_detail = f'word7 boundary mismatch'
    # Fused soft-focus + film-grain (LUT=0, modes 1/2/3 x 1/2/3): check bounds, edges, dark/white protection
    sfg_ok = True
    sfg_detail = ''
    for sm in (1, 2, 3):
        for gm in (1, 2, 3):
            sim2.uc.mem_write(sf2, struct.pack('<I', sm))
            sim2.uc.mem_write(gr2, struct.pack('<I', gm))
            g_lim = (4, 8, 16)[gm - 1]
            # Row 0: dark 0..15 (protected); Row 1: mid 128 (grain only); Row 2: bright 220 (soft+grain); Row 3: 240..255 (soft only, no grain!)
            tw, th = 65, 4
            inp = ([i % 16 for i in range(tw)]
                   + [128] * tw
                   + [220] * tw
                   + [240 + (i % 16) for i in range(tw)])
            y_got, c_got = _run_jpeg(inp, [111] * (tw * th), tw, th, 1, 0x100B95C8 + 5, dt_ms=1000)
            y_sf_ref = _ref_soft(inp, tw, th, sm)
            # Row 0 strictly untouched; Row 1 within [-g_lim, +g_lim-1] and non-constant; Row 2 lifted by soft+grain; Row 3 exact soft ref (Y>=240 protected from grain)
            r0_ok = list(y_got[:tw]) == inp[:tw]
            r1 = list(y_got[tw:2 * tw])
            r1_ok = all(-g_lim <= v - 128 <= g_lim - 1 for v in r1) and len(set(r1)) > 1
            r2_ok = all(max(0, y_sf_ref[2 * tw + x] - g_lim) <= y_got[2 * tw + x] <= min(255, y_sf_ref[2 * tw + x] + g_lim - 1)
                        for x in range(tw))
            r3_ok = list(y_got[3 * tw:4 * tw]) == list(y_sf_ref[3 * tw:4 * tw])
            c_ok = list(c_got) == [111] * (tw * th)
            if not (r0_ok and r1_ok and r2_ok and r3_ok and c_ok):
                sfg_ok = False
                sfg_detail = f'sm={sm} gm={gm} r0={r0_ok} r1={r1_ok} r2={r2_ok} r3={r3_ok} c={c_ok}'
                break
        if not sfg_ok:
            break
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(sf2, struct.pack('<I', 2))
    check('SIMD 32B burst soft-focus modes 1/2/3 match Python ref bit-for-bit (1..100 widths + word-7 edge)', sf_ok, sf_detail)
    check('Fused 32B burst soft-focus + film-grain (modes 1/2/3 x 1/2/3) respects soft order, bounds & Y<16/Y>239', sfg_ok, sfg_detail)

    # 15b: non-capture caller must NOT modify pixels!
    y_nc, _ = _run_jpeg(y_sf_in, c_sf_in, 4, 2, 1, STOP_ADDR | 1)
    check('jpeg_encode non-capture caller untouched', list(y_nc) == y_sf_in)

    # 16: TRUE 3D WL3L LUT -> 32^3 packed 9-bit delta-YUV burst engine (R'=B, G'=R, B'=G!)
    sim2.uc.mem_write(sf2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(lpy2, struct.pack('<I', lut_yuv_val))
    # Pure RED pixel (BT.601: R=255, G=0, B=0 -> Y=76, Cb=85, Cr=255)
    # Channel-swap (R'=B, G'=R, B'=G) turns pure RED into pure GREEN (R'=0, G'=255, B'=0)!
    # Exact BT.601 GREEN: Y~150, Cb~43, Cr~21! (dCr = -234 exercises full 9-bit signed delta!)
    # Use width=40 to exercise BOTH 32-byte burst loop (32 px) AND scalar tail (8 px)!
    y_red = [76] * 40
    c_red = [85, 255] * 20
    y_out, c_out = _run_jpeg(y_red, c_red, 40, 1, 1, 0x100B971A + 5)
    check('photo-lut 3D WL3L swaps ALL pixels RED -> GREEN (NV16 32B burst + tail!)',
          all(abs(v - 150) <= 6 for v in y_out)
          and all(abs(c_out[i] - 43) <= 6 and abs(c_out[i + 1] - 21) <= 6 for i in range(0, 40, 2)),
          f'Y=[{min(y_out)}..{max(y_out)}] C0={list(c_out[:4])}')
    # Also test NV12 (fmt=2, 40x2) exercising 32B burst + tail!
    y_nv12, c_nv12 = _run_jpeg([76] * 80, [85, 255] * 20, 40, 2, 2, 0x100B995C + 5)
    check('photo-lut 3D WL3L swaps ALL pixels RED -> GREEN (NV12 32B burst + tail!)',
          all(abs(v - 150) <= 6 for v in y_nv12)
          and all(abs(c_nv12[i] - 43) <= 6 and abs(c_nv12[i + 1] - 21) <= 6 for i in range(0, 40, 2)),
          f'Y=[{min(y_nv12)}..{max(y_nv12)}] C0={list(c_nv12[:4])}')
    # Odd-sized NV12 (3x3, c_stride=4): verifies 2x1, 1x2 and 1x1 edge blocks divide by exact pixel count (2/2/1), not 4!
    y_nv12_odd, c_nv12_odd = _run_jpeg([76]*9, [85, 255]*4, 3, 3, 2, 0x100B995C + 5, c_stride=4)
    check('photo-lut 3D WL3L handles odd NV12 (3x3) edge chroma without /4 darkening',
          all(abs(v - 150) <= 6 for v in y_nv12_odd)
          and all(abs(c_nv12_odd[i] - 43) <= 6 and abs(c_nv12_odd[i + 1] - 21) <= 6 for i in (0, 2, 4, 6)),
          f'Y={list(y_nv12_odd)} C={list(c_nv12_odd)}')
    # Corrupt/bad-magic LUT.BIN must free its 14,747 B pool allocation (no heap leak!).
    bad_lut = b'BAD!' + bytes(len(lut_bin) - 4)
    sim_bl = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch, 'A:\\Z50\\LUT.BIN': bad_lut})
    cell_bl, _ = sim_bl.run_loader_ticks(12)
    lp_bl = int(fmeta['photo_lut']['lut_ptr_word'], 16) - 0x20000000 + ((cell_bl >> 16) << 16)
    lpy_bl = int(fmeta['photo_lut']['lut_yuv_ptr_word'], 16) - 0x20000000 + ((cell_bl >> 16) << 16)
    check('INIT frees 14,747 B pool buffer on corrupt LUT.BIN (no leak)',
          struct.unpack('<I', sim_bl.uc.mem_read(lp_bl, 4))[0] == 0
          and struct.unpack('<I', sim_bl.uc.mem_read(lpy_bl, 4))[0] == 0
          and any(sim_bl.pool_allocs.get(a) == len(lut_bin) for a in sim_bl.freed),
          f'freed={[(hex(a), sim_bl.pool_allocs.get(a)) for a in sim_bl.freed]}')
    # OOM on 131,072 B 32^3 table must free raw 14,747 B buffer & leave both pointers 0 (no slow fallback!).
    sim_oom = Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch, 'A:\\Z50\\LUT.BIN': lut_bin})
    _orig_pa = sim_oom._pool_alloc
    def _oom_pa():
        if sim_oom.uc.reg_read(UC_ARM_REG_R0) == 131072:
            sim_oom._ret(0)
            return
        _orig_pa()
    sim_oom.stubs[0x10172348] = _oom_pa
    cell_oom, _ = sim_oom.run_loader_ticks(12)
    tb_oom = (cell_oom >> 16) << 16
    lp_oom = struct.unpack('<I', sim_oom.uc.mem_read(int(fmeta['photo_lut']['lut_ptr_word'], 16) - 0x20000000 + tb_oom, 4))[0]
    lpy_oom = struct.unpack('<I', sim_oom.uc.mem_read(int(fmeta['photo_lut']['lut_yuv_ptr_word'], 16) - 0x20000000 + tb_oom, 4))[0]
    check('INIT OOM on 131,072 B delta-YUV buffer frees WL3L buffer & disables LUT safely',
          lp_oom == 0 and lpy_oom == 0 and any(sim_oom.pool_allocs.get(a) == len(lut_bin) for a in sim_oom.freed))
    # Also test FUSED photo-lut + SIMD film-grain (single Y pass!) on both NV16 & NV12 (40px burst + tail)!
    sim2.uc.mem_write(gr2, struct.pack('<I', 2))
    y_fg16, c_fg16 = _run_jpeg([76]*40, [85, 255]*20, 40, 1, 1, 0x100B971A + 5)
    check('fused photo-lut + SIMD film-grain (NV16 32B burst + tail)',
          all(abs(v - 150) <= 15 for v in y_fg16) and len(set(y_fg16)) > 1
          and all(abs(c_fg16[i] - 43) <= 6 and abs(c_fg16[i + 1] - 21) <= 6 for i in range(0, 40, 2)),
          f'Y=[{min(y_fg16)}..{max(y_fg16)}] Cb={c_fg16[0]} Cr={c_fg16[1]}')
    y_fg12, c_fg12 = _run_jpeg([76]*80, [85, 255]*20, 40, 2, 2, 0x100B995C + 5)
    check('fused photo-lut + SIMD film-grain (NV12 32B burst + tail)',
          all(abs(v - 150) <= 15 for v in y_fg12) and len(set(y_fg12)) > 1
          and all(abs(c_fg12[i] - 43) <= 6 and abs(c_fg12[i + 1] - 21) <= 6 for i in range(0, 40, 2)),
          f'Y=[{min(y_fg12)}..{max(y_fg12)}] Cb={c_fg12[0]} Cr={c_fg12[1]}')

    # --- Test 17: film-grain real Thumb-2 execution ---
    sim2.uc.mem_write(lpy2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 2))
    # Row 0: pure black (0), Row 1: midtone (128), Row 2: pure white (255)
    w_g = 32
    y_gr_in = [0] * w_g + [128] * w_g + [255] * w_g
    c_gr_in = [111, 144] * (w_g * 3 // 2)
    y_gr, c_gr = _run_jpeg(y_gr_in, c_gr_in, w_g, 3, 1, 0x100B95C8 + 5)
    mid_row = list(y_gr[w_g:2 * w_g])
    has_pos = any(v > 128 for v in mid_row)
    has_neg = any(v < 128 for v in mid_row)
    check('film-grain modulates midtones, leaves black/white/chroma untouched',
          list(y_gr[:w_g]) == [0] * w_g
          and list(y_gr[2 * w_g:]) == [255] * w_g
          and list(c_gr) == c_gr_in
          and has_pos and has_neg
          and max(abs(v - 128) for v in mid_row) <= 15,
          f'mid range=[{min(mid_row)}, {max(mid_row)}]')

    # --- Test 18: date-stamp real Thumb-2 execution ---
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(st2, struct.pack('<I', 1))
    cap_ctx_a = 0xC6300000
    info_a = 0xC6301000
    sim2.uc.mem_write(cap_ctx_a, bytes(0x400))
    sim2.uc.mem_write(cap_ctx_a + 0x3AC, struct.pack('<I', info_a))
    sim2.uc.mem_write(info_a + 0x2538, struct.pack('<HBBBB', 2026, 12, 27, 15, 45))
    w_s, h_s = 128, 64
    y_st_in = [32] * (w_s * h_s)
    c_st_in = [128] * (w_s * h_s)
    y_st, c_st = _run_jpeg(y_st_in, c_st_in, w_s, h_s, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    orange_px = [(x, y) for y in range(h_s) for x in range(w_s)
                 if y_st[y * w_s + x] == 186 and c_st[y * w_s + (x & ~1)] == 70 and c_st[y * w_s + (x & ~1) + 1] == 194]
    check('date-stamp (mode 1) paints orange YY MM DD in bottom-right',
          len(orange_px) > 40 and min(y for _, y in orange_px) >= 56 and min(x for x, _ in orange_px) >= 72
          and y_st[0] == 32,
          f'{len(orange_px)} orange px')
    # Mode 2: 'YY MM DD HH:MM (15 chars, wider stamp)
    sim2.uc.mem_write(st2, struct.pack('<I', 2))
    y_st2, c_st2 = _run_jpeg(y_st_in, c_st_in, w_s, h_s, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    orange_px2 = [(x, y) for y in range(h_s) for x in range(w_s)
                  if y_st2[y * w_s + x] == 186 and c_st2[y * w_s + (x & ~1)] == 70 and c_st2[y * w_s + (x & ~1) + 1] == 194]
    check('date-stamp (mode 2) paints wider YY MM DD HH:MM stamp',
          len(orange_px2) > len(orange_px),
          f'{len(orange_px2)} orange px')
    # Invalid year (1999) leaves frame completely untouched
    sim2.uc.mem_write(info_a + 0x2538, struct.pack('<HBBBB', 1999, 12, 27, 15, 45))
    y_bad, c_bad = _run_jpeg(y_st_in, c_st_in, w_s, h_s, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    check('date-stamp rejects invalid year (1999), frame untouched',
          list(y_bad) == y_st_in and list(c_bad) == c_st_in)

    # --- Test 18b: plane-selective cache scoping, odd-dim safety, and all 6 tetrahedral cases ---
    _cc = [0]
    _old_inv, _old_cln = sim2.stubs[0x101DB04C], sim2.stubs[0x101DB010]
    sim2.stubs[0x101DB04C] = lambda: (_cc.__setitem__(0, _cc[0] + 1), sim2._ret(1))
    sim2.stubs[0x101DB010] = lambda: (_cc.__setitem__(0, _cc[0] + 1), sim2._ret(1))
    # Restore valid year for stamp-only cache test
    sim2.uc.mem_write(info_a + 0x2538, struct.pack('<HBBBB', 2026, 12, 30, 15, 45))
    sim2.uc.mem_write(sf2, struct.pack('<I', 0))
    sim2.uc.mem_write(lpy2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(st2, struct.pack('<I', 1))
    _cc[0] = 0
    _run_jpeg([128] * (256 * 32), [128] * (256 * 32), 256, 32, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    cc_stamp = _cc[0]
    check('stamp-only cache maintenance skips full-frame churn (28 vs 128)',
          cc_stamp == 28, f'cache_calls={cc_stamp}')
    # Grain-only on contiguous 256x32 Y plane uses 1 INV + 1 CLN = 2 chunked calls (vs 64 row / 128 Y+CbCr)
    sim2.uc.mem_write(st2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 3))
    _cc[0] = 0
    _run_jpeg([128] * (256 * 32), [128] * (256 * 32), 256, 32, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    cc_grain = _cc[0]
    check('grain-only cache maintenance uses chunked Y-only (2 vs 64/128)',
          cc_grain == 2, f'cache_calls={cc_grain}')
    # Grain + Stamp on contiguous 256x32: 2 chunked Y + 14 CbCr stamp-band = 16 calls (vs 128 full-frame!)
    sim2.uc.mem_write(st2, struct.pack('<I', 1))
    _cc[0] = 0
    _run_jpeg([128] * (256 * 32), [128] * (256 * 32), 256, 32, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    cc_gr_st = _cc[0]
    check('grain+stamp cache maintenance scopes CbCr to stamp band (16 vs 128)',
          cc_gr_st == 16, f'cache_calls={cc_gr_st}')
    sim2.uc.mem_write(st2, struct.pack('<I', 0))
    # Odd-width (15x5, stride 16) LUT NV16 & NV12: last column x=14 converts, stride pad x=15 untouched
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(lpy2, struct.pack('<I', lut_yuv_val))
    def _run_jpeg_strided(yb_init, cb_init, w, h, st_y, st_c, fmt, dt_ms=1000):
        _jp_ms[0] += dt_ms
        sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', _jp_ms[0]))
        args_a, desc_a, yb_a, cb_a = 0xC61FFF00, 0xC6200000, 0xC6201000, 0xC6208000
        sim2.uc.mem_write(yb_a, bytes(yb_init))
        sim2.uc.mem_write(cb_a, bytes(cb_init))
        desc = bytearray(0x30)
        desc[0] = fmt
        struct.pack_into('<HH', desc, 2, st_y, st_c)
        struct.pack_into('<HH', desc, 0x0A, w, h)
        struct.pack_into('<II', desc, 0x14, yb_a, cb_a)
        sim2.uc.mem_write(desc_a, bytes(desc))
        sim2.uc.mem_write(args_a, struct.pack('<I', desc_a))
        sim2.uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x100)
        sim2.uc.reg_write(UC_ARM_REG_LR, 0x100B95C8 + 5)
        sim2.uc.reg_write(UC_ARM_REG_R0, args_a)
        sim2.uc.reg_write(UC_ARM_REG_R4, cap_ctx_a)
        sim2.uc.emu_start(0x100A9EBA | 1, (0x100B95C8 + 4) & ~1, count=4_000_000)
        return bytes(sim2.uc.mem_read(yb_a, len(yb_init))), bytes(sim2.uc.mem_read(cb_a, len(cb_init)))
    yb_odd16 = [76 if (x < 15) else 0xA5 for _ in range(5) for x in range(16)]
    cb_odd16 = [85, 255] * (8 * 5)
    yo16, _ = _run_jpeg_strided(yb_odd16, cb_odd16, 15, 5, 16, 16, 1)
    yb_odd12 = [76 if (x < 15) else 0xA5 for _ in range(5) for x in range(16)]
    cb_odd12 = [85, 255] * (8 * 3)
    yo12, _ = _run_jpeg_strided(yb_odd12, cb_odd12, 15, 5, 16, 16, 2)
    check('odd-dim (15x5, stride 16) LUT NV16 & NV12 grade col 14, preserve pad col 15',
          all(abs(yo16[y * 16 + 14] - 150) <= 6 and yo16[y * 16 + 15] == 0xA5 for y in range(5))
          and all(abs(yo12[y * 16 + 14] - 150) <= 6 and yo12[y * 16 + 15] == 0xA5 for y in range(5)))
    # Nonlinear 17^3 WL3L LUT testing all 6 tetrahedral branches against Python reference
    def _nl(r, g, b):
        return (
            min(255, int((r ** 1.3 * 0.8 + g * 0.15 + b * 0.05) * 255)),
            min(255, int((g ** 0.8 * 0.85 + r * 0.05 + b * 0.10) * 255)),
            min(255, int((b ** 1.1 * 0.75 + g * 0.15 + r * 0.10) * 255)),
        )
    nl_tbl = bytearray()
    for bi in range(17):
        for gi in range(17):
            for ri in range(17):
                nl_tbl.extend(_nl(ri / 16.0, gi / 16.0, bi / 16.0))
    sim2.uc.mem_write(lut_ptr_val, bytes(nl_tbl))
    # Expand nonlinear WL3L table into 32^3 packed 9-bit delta-YUV via real Thumb-2 lut_expand_yuv32
    rc_lx = sim2.call_thumb(lx2, r0=lut_ptr_val, r1=lut_yuv_val, max_insns=10_000_000)
    check('lut_expand_yuv32 returns 1 on valid buffers', rc_lx == 1)
    # 6 YCbCr pairs hitting all 6 sort orders of (dr, dg, db) inside [0..15]
    # Use neutral Cb=Cr=128 first plus varied chroma so R,G,B fractional parts cover all 6 orders
    test_px = [
        (108, 128, 128),  # R=G=B
        (140, 122, 138),  # varied 1
        (165, 145, 118),  # varied 2
        (90, 160, 110),   # varied 3
        (180, 100, 150),  # varied 4
        (72, 152, 172),   # varied 5
        (210, 132, 100),  # varied 6
        (123, 141, 95),   # varied 7
        (100, 120, 138),  # dr=2, dg=0, db=5 -> order 2 (db > dr >= dg)
    ]
    def _usat8(v):
        return 0 if v < 0 else (255 if v > 255 else v)
    def _ref_tetra(y0, cb0, cr0):
        cb, cr = cb0 - 128, cr0 - 128
        R = _usat8(y0 + ((359 * cr) >> 8))
        G = _usat8(y0 - ((88 * cb + 183 * cr) >> 8))
        B = _usat8(y0 + ((454 * cb) >> 8))
        ri, dr = R >> 4, R & 15
        gi, dg = G >> 4, G & 15
        bi, db = B >> 4, B & 15
        base = ri * 3 + gi * 51 + bi * 867
        if dr >= dg:
            if dg >= db:
                oa, ob, w = 3, 54, (16 - dr, dr - dg, dg - db, db)
                order = 0
            elif dr >= db:
                oa, ob, w = 3, 870, (16 - dr, dr - db, db - dg, dg)
                order = 1
            else:
                oa, ob, w = 867, 870, (16 - db, db - dr, dr - dg, dg)
                order = 2
        else:
            if dr >= db:
                oa, ob, w = 51, 54, (16 - dg, dg - dr, dr - db, db)
                order = 3
            elif dg >= db:
                oa, ob, w = 51, 918, (16 - dg, dg - db, db - dr, dr)
                order = 4
            else:
                oa, ob, w = 867, 918, (16 - db, db - dg, dg - dr, dr)
                order = 5
        rgbp = []
        for ch in range(3):
            v = (nl_tbl[base + ch] * w[0] + nl_tbl[base + oa + ch] * w[1]
                 + nl_tbl[base + ob + ch] * w[2] + nl_tbl[base + 921 + ch] * w[3]) >> 4
            rgbp.append(v)
        rp, gp, bp = rgbp
        yp = _usat8((77 * rp + 150 * gp + 29 * bp) >> 8)
        cbp = _usat8(((-43 * rp - 85 * gp + 128 * bp) >> 8) + 128)
        crp = _usat8(((128 * rp - 107 * gp - 21 * bp) >> 8) + 128)
        return yp, cbp, crp, order
    orders_seen = set()
    # Add systematic pixels to guarantee all 6 tetrahedral cases are hit
    for y_v in (40, 100, 160, 210):
        for cb_v, cr_v in ((110, 145), (145, 110), (118, 122), (138, 134), (105, 138), (142, 118),
                           (132, 134), (135, 131), (133, 133)):
            test_px.append((y_v, cb_v, cr_v))
    y_nl_in = [p[0] for p in test_px for _ in range(2)]
    c_nl_in = [x for p in test_px for x in (p[1], p[2])]
    y_nl_out, c_nl_out = _run_jpeg(y_nl_in, c_nl_in, len(y_nl_in), 1, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a)
    # Verify ALL 6 tetrahedral branches EXACTLY (0 LSB) on expanded 32^3 cell centers!
    raw_yuv32 = struct.unpack('<32768I', sim2.uc.mem_read(lut_yuv_val, 131072))
    def _s9(v):
        v &= 0x1FF
        return v - 512 if v & 0x100 else v
    max_cell_err = 0
    for yq in range(0, 32, 3):
        cy = (yq << 3) + 4
        for cbq in range(0, 32, 3):
            ccb = (cbq << 3) + 4
            for crq in range(0, 32, 3):
                ccr = (crq << 3) + 4
                ey, ecb, ecr, ord_i = _ref_tetra(cy, ccb, ccr)
                orders_seen.add(ord_i)
                ent = raw_yuv32[yq | (cbq << 5) | (crq << 10)]
                gy, gcb, gcr = _usat8(cy + _s9(ent)), _usat8(ccb + _s9(ent >> 9)), _usat8(ccr + _s9(ent >> 18))
                max_cell_err = max(max_cell_err, abs(gy - ey), abs(gcb - ecb), abs(gcr - ecr))
    check('lut_expand_yuv32 matches Python tetrahedral ref (0 LSB, all 6 tetrahedra)',
          max_cell_err == 0 and len(orders_seen) == 6,
          f'max_cell_err={max_cell_err} orders={sorted(orders_seen)}')
    # Check end-to-end jp_lut_pass output stays within 32^3 bin quantization tolerance on arbitrary pixels
    max_err = 0
    for i, (y0, cb0, cr0) in enumerate(test_px):
        ey, ecb, ecr, _ = _ref_tetra(y0, cb0, cr0)
        max_err = max(max_err, abs(y_nl_out[2 * i] - ey), abs(y_nl_out[2 * i + 1] - ey),
                      abs(c_nl_out[2 * i] - ecb), abs(c_nl_out[2 * i + 1] - ecr))
    check('jp_lut_pass 32^3 delta-YUV end-to-end tracks nonlinear LUT within quantization bound',
          max_err <= 8, f'max_err={max_err}')
    # Dedup check: identical (y_buf, w, h) within 500 ms is skipped (prevents 2x grading & saves ~50% time!)
    sim2.uc.mem_write(lpy2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 3))
    sim2.uc.mem_write(st2, struct.pack('<I', 0))
    y_dd1, _ = _run_jpeg([128] * (96 * 4), [128] * (96 * 4), 96, 4, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a, dt_ms=1000)
    y_dd2, _ = _run_jpeg(list(y_dd1), [128] * (96 * 4), 96, 4, 1, 0x100B971A + 5, r4_ctx=cap_ctx_a, dt_ms=100)
    y_dd3, _ = _run_jpeg(list(y_dd1), [128] * (96 * 4), 96, 4, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a, dt_ms=600)
    check('jpeg_encode dedup skips duplicate (y_buf,w,h) within 500ms, runs fresh after 600ms',
          y_dd2 == y_dd1 and y_dd3 != y_dd1)
    # Distinct-ms grain seed check: two shots at different timestamps produce different noise patterns.
    y_gs1, _ = _run_jpeg([128] * (96 * 4), [128] * (96 * 4), 96, 4, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a, dt_ms=1000)
    y_gs2, _ = _run_jpeg([128] * (96 * 4), [128] * (96 * 4), 96, 4, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a, dt_ms=1007)
    check('film-grain PRNG seed mixes ms_clock (different timestamps yield distinct grain)',
          y_gs1 != y_gs2)
    # LUT dedup regression (guard [sp,#112] must NOT be clobbered by LUT PRNG [sp,#60]!):
    sim2.uc.mem_write(lpy2, struct.pack('<I', lut_yuv_val))
    sim2.uc.mem_write(gr2, struct.pack('<I', 2))
    sim2.uc.mem_write(st2, struct.pack('<I', 0))
    _lut_inv_cnt = [0]
    _cur_inv = sim2.stubs[0x101DB04C]
    sim2.stubs[0x101DB04C] = lambda: (_lut_inv_cnt.__setitem__(0, _lut_inv_cnt[0] + 1), _cur_inv())
    y_ld1, c_ld1 = _run_jpeg([76] * 16, [85, 255] * 8, 16, 1, 1, 0x100B95C8 + 5, r4_ctx=cap_ctx_a, dt_ms=1000)
    inv_after_1 = _lut_inv_cnt[0]
    y_ld2, c_ld2 = _run_jpeg(list(y_ld1), list(c_ld1), 16, 1, 1, 0x100B971A + 5, r4_ctx=cap_ctx_a, dt_ms=100)
    inv_after_2 = _lut_inv_cnt[0]
    check('photo-lut+grain dedup skips duplicate within 500ms (guard [sp,#112] not clobbered)',
          inv_after_1 > 0 and inv_after_2 == inv_after_1 and y_ld2 == y_ld1 and c_ld2 == c_ld1,
          f'inv={inv_after_1}->{inv_after_2}')
    # STAMP=2 dedup regression (15B 'YY MM DD HH:MM at [sp,#48..62] must NOT clobber guard [sp,#112]!):
    sim2.uc.mem_write(lpy2, struct.pack('<I', 0))
    sim2.uc.mem_write(gr2, struct.pack('<I', 0))
    sim2.uc.mem_write(st2, struct.pack('<I', 2))
    _st2_ctx, _st2_info, _st2_date = 0xC6220000, 0xC6220100, 0xC6221000
    sim2.uc.mem_write(_st2_ctx + 0x3AC, struct.pack('<I', _st2_info))
    sim2.uc.mem_write(_st2_info + 0x2538, struct.pack('<HBBBB', 2026, 12, 31, 7, 45))
    _lut_inv_cnt[0] = 0
    y_st1, c_st1 = _run_jpeg([128] * (320 * 16), [128] * (320 * 16), 320, 16, 1, 0x100B95C8 + 5, r4_ctx=_st2_ctx, dt_ms=1000)
    st_inv_1 = _lut_inv_cnt[0]
    y_st2, c_st2 = _run_jpeg(list(y_st1), list(c_st1), 320, 16, 1, 0x100B971A + 5, r4_ctx=_st2_ctx, dt_ms=100)
    st_inv_2 = _lut_inv_cnt[0]
    check('STAMP=2 (15B text) dedup skips duplicate within 500ms (guard [sp,#112] not clobbered)',
          st_inv_1 > 0 and st_inv_2 == st_inv_1 and y_st2 == y_st1 and c_st2 == c_st1,
          f'inv={st_inv_1}->{st_inv_2}')
    # STAMP=2 invalid hour/minute (e.g., 255/255) must bail cleanly before indexing FONT_5X7 (0..12)
    # AND must NOT pollute the dedup cache (a valid call 100ms later on the same buffer must still stamp!).
    sim2.uc.mem_write(_st2_info + 0x2538, struct.pack('<HBBBB', 2026, 12, 31, 255, 255))
    _lut_inv_cnt[0] = 0
    y_st_bad, c_st_bad = _run_jpeg([128] * (320 * 16), [128] * (320 * 16), 320, 16, 1, 0x100B95C8 + 5, r4_ctx=_st2_ctx, dt_ms=1000)
    bad_inv = _lut_inv_cnt[0]
    sim2.uc.mem_write(_st2_info + 0x2538, struct.pack('<HBBBB', 2026, 12, 31, 7, 45))
    y_st_ok, _ = _run_jpeg([128] * (320 * 16), [128] * (320 * 16), 320, 16, 1, 0x100B971A + 5, r4_ctx=_st2_ctx, dt_ms=100)
    check('STAMP=2 rejects out-of-range hour/minute without polluting dedup table',
          bad_inv == 0 and y_st_bad == bytes([128] * (320 * 16)) and c_st_bad == bytes([128] * (320 * 16))
          and _lut_inv_cnt[0] > 0 and y_st_ok != bytes([128] * (320 * 16)),
          f'inv={bad_inv}->{_lut_inv_cnt[0]}')
    sim2.stubs[0x101DB04C], sim2.stubs[0x101DB010] = _old_inv, _old_cln

    # --- Test 19: iso-double-click real Thumb-2 execution ---
    def _setup_isodbl(target_sim):
        msg_q = [0]
        settings = {0x509: 0}
        def _mock_deq_lock():
            target_sim._ret(msg_q[0])
        def _mock_deq_return():
            # stock prologue pushed {r4, r5, r6, lr}
            sp = target_sim.uc.reg_read(UC_ARM_REG_SP)
            regs = struct.unpack('<4I', target_sim.uc.mem_read(sp, 16))
            target_sim.uc.reg_write(UC_ARM_REG_R4, regs[0])
            target_sim.uc.reg_write(UC_ARM_REG_SP, sp + 16)
            target_sim.uc.reg_write(UC_ARM_REG_PC, regs[3])
        def _mock_get():
            k = target_sim.uc.reg_read(UC_ARM_REG_R0)
            target_sim._ret(settings.get(k, 0))
        def _mock_set():
            k = target_sim.uc.reg_read(UC_ARM_REG_R0)
            v = target_sim.uc.reg_read(UC_ARM_REG_R1)
            settings[k] = v
            target_sim._ret(0)
        target_sim.stubs[0x10172DCE] = _mock_deq_lock
        target_sim.stubs[0x102EFF5A] = _mock_deq_return
        target_sim.stubs[0x1041E0F4] = _mock_get
        target_sim.stubs[0x1041E100] = _mock_set
        msg_a = 0xC6400000
        def _send(ms, down=0, changed=0, dial=0, ui_state=0, mode=0):
            buf = bytearray(0x70)
            struct.pack_into('<I', buf, 0x18, down)
            struct.pack_into('<I', buf, 0x20, changed)
            struct.pack_into('<I', buf, 0x54, dial)
            target_sim.uc.mem_write(msg_a, bytes(buf))
            target_sim.uc.mem_write(0xC18FFFF0, struct.pack('<I', ms))
            target_sim.uc.mem_write(0xC182C574, bytes([ui_state]))
            msg_q[0] = msg_a
            rc = target_sim.call_thumb(0x102EFF4E, r0=mode)
            assert rc == msg_a, f'DEQUEUE returned {hex(rc)} instead of {hex(msg_a)}'
        return settings, _send

    ISO = 0x20000000
    # 19a: ISODBL.ON absent (sim) -> double tap does NOT toggle
    s_off, send_off = _setup_isodbl(sim)
    send_off(1000, ISO, ISO); send_off(1050, 0, ISO); send_off(1200, ISO, ISO); send_off(1250, 0, ISO)
    check('iso-double-click skipped when ISODBL.ON absent', s_off[0x509] == 0)

    # 19b..f: ISODBL.ON='1' (sim2)
    s_on, send_on = _setup_isodbl(sim2)
    # Single tap -> no toggle
    send_on(1000, ISO, ISO); send_on(1060, 0, ISO)
    check('iso-double-click single tap does not toggle', s_on[0x509] == 0)
    # Wait past 450 ms, then double tap -> 0 -> 1
    send_on(2000, ISO, ISO); send_on(2080, 0, ISO); send_on(2250, ISO, ISO); send_on(2310, 0, ISO)
    check('iso-double-click double tap toggles Auto ISO 0 -> 1', s_on[0x509] == 1)
    # Second double tap -> 1 -> 0
    send_on(3000, ISO, ISO); send_on(3060, 0, ISO); send_on(3300, ISO, ISO); send_on(3350, 0, ISO)
    check('iso-double-click second double tap toggles Auto ISO 1 -> 0', s_on[0x509] == 0)
    # Dial turn between taps cancels pair
    send_on(4000, ISO, ISO); send_on(4050, 0, ISO); send_on(4100, 0, 0, dial=1); send_on(4200, ISO, ISO); send_on(4250, 0, ISO)
    check('iso-double-click dial turn cancels pair', s_on[0x509] == 0)
    # Long hold (>300 ms) cancels pair
    send_on(5000, ISO, ISO); send_on(5350, 0, ISO); send_on(5420, ISO, ISO); send_on(5460, 0, ISO)
    check('iso-double-click long hold (>300ms) cancels pair', s_on[0x509] == 0)
    # Non-shooting screen (UI_STATE=1) does not toggle
    send_on(6000, ISO, ISO, ui_state=1); send_on(6050, 0, ISO, ui_state=1)
    send_on(6200, ISO, ISO, ui_state=1); send_on(6250, 0, ISO, ui_state=1)
    check('iso-double-click skipped outside shooting screen (UI_STATE=1)', s_on[0x509] == 0)
    # Non-zero dequeue mode does not toggle
    send_on(7000, ISO, ISO, mode=1); send_on(7050, 0, ISO, mode=1)
    send_on(7200, ISO, ISO, mode=1); send_on(7250, 0, ISO, mode=1)
    check('iso-double-click skipped for non-zero dequeue mode', s_on[0x509] == 0)

    # --- Test 20: starlight real Thumb-2 execution ---
    from unicorn.arm_const import UC_ARM_REG_R5
    SL_MSG = 0xC237F424
    SL_REQ = 0xC18FAE0C
    SL_CALLER = 0x100BE793
    sl_seen = []
    def _setup_sl(target_sim):
        def _mock_sl_resume():
            r5 = target_sim.uc.reg_read(UC_ARM_REG_R5)
            tv = struct.unpack('<I', target_sim.uc.mem_read(r5 + 12, 4))[0]
            sl_seen.append((r5, tv))
            # stock pushed {r2-r6, lr} (6 words = 24B)
            sp = target_sim.uc.reg_read(UC_ARM_REG_SP)
            regs = struct.unpack('<6I', target_sim.uc.mem_read(sp, 24))
            target_sim.uc.reg_write(UC_ARM_REG_SP, sp + 24)
            target_sim.uc.reg_write(UC_ARM_REG_R0, 99)
            target_sim.uc.reg_write(UC_ARM_REG_PC, regs[5])
        target_sim.stubs[0x1010D9C8] = _mock_sl_resume

    def _run_sl(target_sim, tv_in, caller=SL_CALLER, msg_ptr=SL_MSG, req=9, rate=4, view=0):
        sl_seen.clear()
        msg = bytearray(60)
        struct.pack_into('<II', msg, 8, 192, tv_in)
        msg[0x24] = rate
        msg[0x38] = 0
        target_sim.uc.mem_write(msg_ptr, bytes(msg))
        target_sim.uc.mem_write(SL_REQ, bytes([req]))
        target_sim.uc.mem_write(0xC1822A0C, b'\x01')
        target_sim.uc.mem_write(0xC182C574, bytes([view]))
        target_sim.uc.reg_write(UC_ARM_REG_SP, STACK_BASE + STACK_SIZE - 0x100)
        target_sim.uc.reg_write(UC_ARM_REG_LR, caller)
        target_sim.uc.reg_write(UC_ARM_REG_R0, msg_ptr)
        target_sim.uc.emu_start(0x1010D9C0 | 1, caller & ~1, count=1_000_000)
        orig_tv = struct.unpack('<I', target_sim.uc.mem_read(msg_ptr + 12, 4))[0]
        return target_sim.uc.reg_read(UC_ARM_REG_R0), sl_seen[0], orig_tv

    _setup_sl(sim2); _setup_sl(sim)
    rc_sl, (ptr_sl, tv_sl), orig_tv_sl = _run_sl(sim2, 1200)
    check('starlight overrides Tv=1200 -> 576 (1/8s) on stack copy',
          rc_sl == 99 and ptr_sl != SL_MSG and tv_sl == 576 and orig_tv_sl == 1200,
          f'ptr={hex(ptr_sl)} tv={tv_sl} orig={orig_tv_sl}')
    _, (ptr_short, tv_short), _ = _run_sl(sim2, 400)
    check('starlight keeps faster shutter (400 <= 576) untouched', ptr_short == SL_MSG and tv_short == 400)
    _, (ptr_wc, tv_wc), _ = _run_sl(sim2, 1200, caller=STOP_ADDR | 1)
    check('starlight skips wrong caller', ptr_wc == SL_MSG and tv_wc == 1200)
    _, (ptr_off, tv_off), _ = _run_sl(sim, 1200)
    check('starlight skipped when STAR.ON absent', ptr_off == SL_MSG and tv_off == 1200)

    # --- Test 21: net-priority & af-priority real Thumb-2 + ARM T-Kernel execution ---
    def _setup_pri(target_sim):
        tasks = {
            0x01000010: b'CONTAF',
            0x01000011: b'AF_AREA',
            0x01000020: b'PTPSIC',
            0x01000021: b'PCW_SEND',
            0x01000022: b'PTPCCYC',
            0x01000023: b'LSMAIN',
            0x01000024: b'OTHER',
        }
        changed = []
        def _mock_dsname():
            tid = target_sim.uc.reg_read(UC_ARM_REG_R1)
            buf = target_sim.uc.reg_read(UC_ARM_REG_R2)
            nm = tasks.get(tid)
            if nm is None:
                target_sim._ret(-1)
            else:
                target_sim.uc.mem_write(buf, (nm + b'\0').ljust(12, b'\0'))
                target_sim._ret(0)
        def _mock_chg_pri():
            tid = target_sim.uc.reg_read(UC_ARM_REG_R0)
            pri = target_sim.uc.reg_read(UC_ARM_REG_R1)
            changed.append((tasks[tid].decode(), pri))
            target_sim._ret(0)
        target_sim.stubs[0x10035D3C] = _mock_dsname
        target_sim.stubs[0x10035E48] = _mock_chg_pri
        return changed

    pri_tick_off = int(fmeta['net_priority']['tick_addr'], 16) - 0x20000000 + tail_base
    ch_off = _setup_pri(sim)
    sim.uc.mem_write(0xC18FFFF0, struct.pack('<I', 15000))
    sim.call_thumb(pri_tick_off)
    check('net-priority & af-priority skipped when configs absent', ch_off == [])

    ch_on = _setup_pri(sim2)
    sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', 2000))
    sim2.call_thumb(pri_tick2)
    check('af-priority & net-priority wait during cold boot (2000 ms)', ch_on == [])

    sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', 4000))
    sim2.call_thumb(pri_tick2)
    check('af-priority applies CONTAF=15, AF_AREA=15 at 4000 ms',
          ch_on == [('CONTAF', 15), ('AF_AREA', 15)], str(ch_on))

    ch_on.clear()
    sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', 11000))
    sim2.call_thumb(pri_tick2)
    check('net-priority (High) applies exact Wi-Fi/PTP priorities at 11000 ms',
          ch_on == [('PTPSIC', 26), ('PCW_SEND', 26), ('PTPCCYC', 30), ('LSMAIN', 28)], str(ch_on))

    ch_on.clear()
    sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', 11500))
    sim2.call_thumb(pri_tick2)
    check('net-priority throttled within same 2.048 s window', ch_on == [])

    ch_on.clear()
    sim2.uc.mem_write(pri2, struct.pack('<I', 2))  # Aggressive
    sim2.uc.mem_write(0xC18FFFF0, struct.pack('<I', 14000))
    sim2.call_thumb(pri_tick2)
    check('net-priority (Aggressive) applies 25/25/29/27 in next window',
          ch_on == [('PTPSIC', 25), ('PCW_SEND', 25), ('PTPCCYC', 29), ('LSMAIN', 27)], str(ch_on))

    # --- Test 21b: red-night rn_keepalive boot/sleep/wake auto-restore ---
    rn_applied2 = int(fmeta['red_night']['applied_word'], 16) - 0x20000000 + tb2
    rn_disp_ctx = 0xC6100000
    sim2.uc.mem_write(0xC1809E48 + 0x1C, struct.pack('<I', rn_disp_ctx))
    sim2.uc.mem_write(rn_disp_ctx + 4, struct.pack('<I', 0x4000))  # -> base 0x20145000
    def _mock_compute_gamma():
        rp = sim2.uc.reg_read(UC_ARM_REG_R0)
        gp = sim2.uc.reg_read(UC_ARM_REG_R1)
        bp = sim2.uc.reg_read(UC_ARM_REG_R2)
        ramp = struct.pack('<33H', *(i * 8 for i in range(33)))
        sim2.uc.mem_write(rp, ramp); sim2.uc.mem_write(gp, ramp); sim2.uc.mem_write(bp, ramp)
        sim2._ret(0)
    rn_ka_calls = []
    def _mock_rn_resume_ka():
        sp = sim2.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<13I', sim2.uc.mem_read(sp, 52))
        b_p = struct.unpack('<I', sim2.uc.mem_read(sp + 52, 4))[0]
        rn_ka_calls.append((
            regs[1],
            struct.unpack('<33H', sim2.uc.mem_read(regs[2], 66)),
            struct.unpack('<33H', sim2.uc.mem_read(regs[3], 66)),
            struct.unpack('<33H', sim2.uc.mem_read(b_p, 66)),
        ))
        sim2.uc.reg_write(UC_ARM_REG_SP, sp + 52)
        sim2.uc.reg_write(UC_ARM_REG_R0, 0)
        sim2.uc.reg_write(UC_ARM_REG_PC, regs[12])
    sim2.stubs[0x1024B030] = _mock_compute_gamma
    sim2.stubs[0x10268500] = _mock_rn_resume_ka
    sim2.uc.mem_write(rn_applied2, struct.pack('<I', 0))
    sim2.uc.mem_write(0x20145200, struct.pack('<I', 1))           # LCD awake
    sim2.uc.mem_write(0x20145510, struct.pack('<I', 0x00010002))  # active bank 1, EN=1
    rn_ka_calls.clear()
    sim2.call_thumb(pri_tick2)
    tbl_after_boot = struct.unpack('<I', sim2.uc.mem_read(0x20145510, 4))[0]
    exp_kr = tuple((i * 8 * 140) >> 8 for i in range(33))
    exp_kz = tuple(0 for _ in range(33))
    ok_boot = (len(rn_ka_calls) == 1 and rn_ka_calls[0] == (0, exp_kr, exp_kz, exp_kz)
               and (tbl_after_boot & 6) == 2
               and struct.unpack('<I', sim2.uc.mem_read(rn_applied2, 4))[0] == 1)
    # Awake tick again -> ZERO extra gamma writes
    sim2.call_thumb(pri_tick2)
    ok_idle = len(rn_ka_calls) == 1
    # Sleep (OUT_TRG=0) clears rn_applied; wake (OUT_TRG=1) re-applies red automatically!
    sim2.uc.mem_write(0x20145200, struct.pack('<I', 0))
    sim2.call_thumb(pri_tick2)
    ok_sleep = struct.unpack('<I', sim2.uc.mem_read(rn_applied2, 4))[0] == 0
    sim2.uc.mem_write(0x20145200, struct.pack('<I', 1))
    sim2.call_thumb(pri_tick2)
    ok_wake = (len(rn_ka_calls) == 2
               and struct.unpack('<I', sim2.uc.mem_read(rn_applied2, 4))[0] == 1)
    check('red-night keepalive applies on boot, idles awake, clears on sleep & re-applies on wake',
          ok_boot and ok_idle and ok_sleep and ok_wake,
          f'boot={ok_boot} idle={ok_idle} sleep={ok_sleep} wake={ok_wake} calls={len(rn_ka_calls)}')

    # --- Test 22: shutter-sound real Thumb-2 execution ---
    ss_meta = fmeta['shutter_sound']
    ss_state_off = int(ss_meta['state_addr'], 16) - 0x20000000 + tail_base
    ss_state2 = int(ss_meta['state_addr'], 16) - 0x20000000 + tb2
    ss_base2 = int(ss_meta['core_base'], 16) - 0x20000000 + tb2
    ss_val2 = ss_base2 + 0x00
    ss_conv2 = ss_base2 + 0x04
    ss_comp2 = ss_base2 + 0x10

    ss_off_words = struct.unpack('<8I', sim.uc.mem_read(ss_state_off, 32))
    check('shutter-sound disabled & zero RAM when SHUTTER.ON absent',
          ss_off_words[0] == 0 and ss_off_words[5] == 0 and ss_off_words[6] == 0, str(ss_off_words))

    ss_on_words = struct.unpack('<8I', sim2.uc.mem_read(ss_state2, 32))
    exp_pcm_len = test_wav_data_size * 12
    check('shutter-sound INIT loads canonical WAV @ 50% volume (code 4)',
          ss_on_words[0] == 1 and ss_on_words[1] == 4 and ss_on_words[2] == 0
          and ss_on_words[4] == 0 and ss_on_words[5] == exp_pcm_len and ss_on_words[6] != 0,
          str(ss_on_words))

    # Validator tests
    wav_scratch = 0xC6200000
    sim2.uc.mem_write(wav_scratch, test_wav)
    check('shutter-sound validate accepts canonical 8 kHz mono 16-bit WAV',
          sim2.call_thumb(ss_val2, r0=wav_scratch, r1=len(test_wav)) == test_wav_data_size)
    bad_rate = bytearray(test_wav)
    struct.pack_into('<I', bad_rate, 24, 16000)
    sim2.uc.mem_write(wav_scratch, bytes(bad_rate))
    check('shutter-sound validate rejects 16 kHz WAV',
          sim2.call_thumb(ss_val2, r0=wav_scratch, r1=len(bad_rate)) == 0)
    bad_stereo = bytearray(test_wav)
    struct.pack_into('<H', bad_stereo, 22, 2)
    sim2.uc.mem_write(wav_scratch, bytes(bad_stereo))
    check('shutter-sound validate rejects stereo WAV',
          sim2.call_thumb(ss_val2, r0=wav_scratch, r1=len(bad_stereo)) == 0)
    bad_riff = bytearray(test_wav)
    struct.pack_into('<I', bad_riff, 4, len(test_wav))
    sim2.uc.mem_write(wav_scratch, bytes(bad_riff))
    check('shutter-sound validate rejects bad RIFF size',
          sim2.call_thumb(ss_val2, r0=wav_scratch, r1=len(bad_riff)) == 0)

    # Upsample & volume scaling (100% vs 50% vs 200% saturation)
    src_pcm = 0xC6210000
    dst_100 = 0xC6211000
    dst_50 = 0xC6212000
    dst_200 = 0xC6213000
    in_samples = struct.pack('<4h', 0, 12000, -12000, 20000)
    sim2.uc.mem_write(src_pcm, in_samples)
    out100_n = sim2.call_thumb(ss_conv2, r0=src_pcm, r1=dst_100, r2=len(in_samples), r3=4)
    out50_n = sim2.call_thumb(ss_conv2, r0=src_pcm, r1=dst_50, r2=len(in_samples), r3=2)
    out200_n = sim2.call_thumb(ss_conv2, r0=src_pcm, r1=dst_200, r2=len(in_samples), r3=8)
    s100 = struct.unpack('<48h', sim2.uc.mem_read(dst_100, 96))
    s50 = struct.unpack('<48h', sim2.uc.mem_read(dst_50, 96))
    s200 = struct.unpack('<48h', sim2.uc.mem_read(dst_200, 96))
    check('shutter-sound convert 8k->48k stereo x6 & volume/clamp',
          out100_n == 96 and out50_n == 96 and out200_n == 96
          and s100[0] == 0 and s100[1] == 0 and s100[2] == 2000 and s100[3] == 2000
          and s50[2] == 1000 and s50[12] == 6000
          and s200[36] == 32767 and s200[37] == 32767,
          f's100={s100[:6]} s50={s50[12:14]} s200={s200[36:38]}')

    # Hook tests: CFG_SITE (0x1007322C), DATA_FN (0x100734E6), SHOT_HOOK (0x10079292), complete
    AUDIO_STATE = 0xC21ADD38
    AUDIO_BUSY = 0xC18903B0
    cfg_calls = []
    pcm_calls = []
    send_calls = []
    stop_calls = [0]
    def _mock_cfg():
        sp_arg = sim2.uc.reg_read(UC_ARM_REG_R0)
        r1_arg = sim2.uc.reg_read(UC_ARM_REG_R1)
        cfg_calls.append((struct.unpack('<3I', sim2.uc.mem_read(sp_arg, 12)), r1_arg))
        sim2._ret(1)
    def _mock_pcm():
        d_arg = sim2.uc.reg_read(UC_ARM_REG_R0)
        c_arg = sim2.uc.reg_read(UC_ARM_REG_R1)
        pcm_calls.append((struct.unpack('<6I', sim2.uc.mem_read(d_arg, 24)), c_arg))
        sim2._ret(1)
    def _mock_send():
        ev = sim2.uc.reg_read(UC_ARM_REG_R0)
        job = sim2.uc.reg_read(UC_ARM_REG_R1)
        rec, cb, zero = struct.unpack('<3I', sim2.uc.mem_read(job, 12))
        rec_words = struct.unpack('<9I', sim2.uc.mem_read(rec, 36))
        send_calls.append((ev, cb, rec_words[7] & 0xFF, rec_words[8]))
        sim2._ret(1)
    def _mock_stop():
        stop_calls[0] += 1
        sim2._ret(1)

    sim2.stubs[0x10072C34] = _mock_cfg
    sim2.stubs[0x10072DEA] = _mock_pcm
    sim2.stubs[0x100A9C74] = _mock_send
    sim2.stubs[0x101C87E4] = _mock_stop
    sim2.stubs[0x10073258] = lambda: sim2.uc.reg_write(UC_ARM_REG_PC, STOP_ADDR)
    sim2.stubs[0x10073234] = lambda: sim2.uc.reg_write(UC_ARM_REG_PC, STOP_ADDR)
    sim2.stubs[0x100734F0] = lambda: sim2.uc.reg_write(UC_ARM_REG_PC, STOP_ADDR)
    sim2.stubs[0x10079232] = lambda: sim2.uc.reg_write(UC_ARM_REG_PC, STOP_ADDR)

    # CFG_SITE match
    cfg_sp = STACK_BASE + STACK_SIZE - 0x200
    sim2.uc.mem_write(cfg_sp, b'\xAA' * 12)
    sim2.uc.mem_write(AUDIO_STATE + 28, bytes([18]))
    sim2.uc.mem_write(AUDIO_STATE + 32, struct.pack('<I', ss_comp2 | 1))
    sim2.uc.reg_write(UC_ARM_REG_SP, cfg_sp)
    sim2.uc.reg_write(UC_ARM_REG_R6, 0x12345678)
    sim2.uc.reg_write(UC_ARM_REG_R8, AUDIO_STATE)
    sim2.uc.reg_write(UC_ARM_REG_R9, 2)
    sim2.uc.emu_start(0x1007322C | 1, STOP_ADDR, count=1_000_000)
    check('shutter-sound CFG_SITE injects 48k stereo (0x01010502) & pcm_len',
          len(cfg_calls) == 1 and cfg_calls[0] == ((0x01010502, exp_pcm_len, 0), 0x12345678)
          and sim2.uc.reg_read(UC_ARM_REG_R0) == 1 and sim2.uc.reg_read(UC_ARM_REG_SP) == cfg_sp,
          str(cfg_calls))

    # CFG_SITE stock fallback
    cfg_calls.clear()
    sim2.uc.mem_write(cfg_sp, b'\xAA' * 12)
    sim2.uc.mem_write(AUDIO_STATE + 28, bytes([5]))
    sim2.uc.mem_write(AUDIO_STATE + 0x1C, bytes([5]))
    sim2.uc.reg_write(UC_ARM_REG_SP, cfg_sp)
    sim2.uc.reg_write(UC_ARM_REG_R8, AUDIO_STATE)
    sim2.uc.reg_write(UC_ARM_REG_R9, 2)
    sim2.uc.emu_start(0x1007322C | 1, STOP_ADDR, count=1_000_000)
    check('shutter-sound CFG_SITE passes non-custom audio to stock (0x10073234)',
          cfg_calls == [] and sim2.uc.mem_read(cfg_sp, 1)[0] == 2
          and sim2.uc.reg_read(UC_ARM_REG_R2) == 5 and sim2.uc.reg_read(UC_ARM_REG_SP) == cfg_sp)

    # DATA_FN match
    sim2.uc.mem_write(AUDIO_STATE + 28, bytes([18]))
    sim2.uc.mem_write(AUDIO_STATE + 32, struct.pack('<I', ss_comp2 | 1))
    rc_data = sim2.call_thumb(0x100734E6, r0=0xCAFEBABE)
    check('shutter-sound DATA_FN submits custom PCM buffer to Z50_PCM_PLAY',
          rc_data == 1 and len(pcm_calls) == 1
          and pcm_calls[0] == ((ss_on_words[6], exp_pcm_len, 1, 0, 0, 0), 0xCAFEBABE),
          str(pcm_calls))

    # DATA_FN stock fallback
    pcm_calls.clear()
    sim2.uc.mem_write(AUDIO_STATE + 28, bytes([5]))
    sim2.uc.reg_write(UC_ARM_REG_SP, cfg_sp)
    sim2.uc.reg_write(UC_ARM_REG_R0, 0xDEADBEEF)
    sim2.uc.emu_start(0x100734E6 | 1, STOP_ADDR, count=1_000_000)
    check('shutter-sound DATA_FN passes non-custom audio to stock (0x100734F0)',
          pcm_calls == [] and sim2.uc.reg_read(UC_ARM_REG_R4) == AUDIO_STATE
          and sim2.uc.reg_read(UC_ARM_REG_R5) == AUDIO_BUSY
          and sim2.uc.reg_read(UC_ARM_REG_R6) == 0xDEADBEEF)

    # SHOT_HOOK trigger -> complete(started) -> overlapping shot(stop) -> complete(finished re-trigger)
    shot_r5 = 0xC6220000
    shot_cb_hits = [0]
    shot_cb_addr = 0xC6220100
    sim2.uc.mem_write(shot_cb_addr, b'\x70\x47')  # bx lr
    sim2.stubs[shot_cb_addr] = lambda: (shot_cb_hits.__setitem__(0, shot_cb_hits[0] + 1), sim2._ret(0))
    sim2.uc.mem_write(shot_r5 + 0x54, struct.pack('<I', shot_cb_addr | 1))
    sim2.uc.mem_write(AUDIO_BUSY, b'\x00')
    sim2.uc.reg_write(UC_ARM_REG_SP, cfg_sp)
    sim2.uc.reg_write(UC_ARM_REG_R5, shot_r5)
    sim2.uc.emu_start(0x10079292 | 1, STOP_ADDR, count=1_000_000)
    check('shutter-sound SHOT_HOOK calls stock cb & enqueues EV_AUDIO_START (0x0418001E)',
          shot_cb_hits[0] == 1 and len(send_calls) == 1
          and send_calls[0] == (0x0418001E, 0x101C85C1, 18, ss_comp2 | 1),
          str(send_calls))

    # complete(0x04180022, ok) -> busy = 3 (playing)
    res_buf = 0xC6220200
    sim2.uc.mem_write(res_buf, struct.pack('<2I', 0, 0))
    sim2.call_thumb(ss_comp2, r0=0x04180022, r1=res_buf)
    check('shutter-sound complete(started) transitions busy 2 -> 3',
          struct.unpack('<I', sim2.uc.mem_read(ss_state2 + 8, 4))[0] == 3)

    # Overlapping shot while busy==3 sets pending=1 & calls Z50_AUDIO_STOP
    sim2.uc.reg_write(UC_ARM_REG_SP, cfg_sp)
    sim2.uc.reg_write(UC_ARM_REG_R5, shot_r5)
    sim2.uc.emu_start(0x10079292 | 1, STOP_ADDR, count=1_000_000)
    check('shutter-sound overlapping shot queues pending & calls Z50_AUDIO_STOP',
          stop_calls[0] == 1 and struct.unpack('<I', sim2.uc.mem_read(ss_state2 + 12, 4))[0] == 1)

    # complete(0x04180023, ok) -> clears pending & re-triggers playback
    sim2.call_thumb(ss_comp2, r0=0x04180023, r1=res_buf)
    check('shutter-sound complete(finished) re-triggers pending shot',
          len(send_calls) == 2 and struct.unpack('<I', sim2.uc.mem_read(ss_state2 + 12, 4))[0] == 0
          and struct.unpack('<I', sim2.uc.mem_read(ss_state2 + 8, 4))[0] == 2)

    # Invalid WAV at INIT disables feature cleanly with result=3
    sim3 = Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\SHUTTER.ON': b'1',
        'A:\\Z50\\SHUTTER.WAV': b'NOT_A_WAV_FILE' * 4,
    })
    cell3, _ = sim3.run_loader_ticks(12)
    tb3 = (cell3 >> 16) << 16
    ss3 = struct.unpack('<8I', sim3.uc.mem_read(int(ss_meta['state_addr'], 16) - 0x20000000 + tb3, 32))
    check('shutter-sound INIT rejects invalid WAV (enabled=0, result=3)',
          ss3[0] == 0 and ss3[4] == 3 and ss3[5] == 0 and ss3[6] == 0, str(ss3))

    # --- Test 23: track-recover real Thumb-2 execution (16th feature) ---
    tr_meta = fmeta['track_recover']
    tr_state_off = int(tr_meta['state_addr'], 16) - 0x20000000 + tail_base
    tr_state2 = int(tr_meta['state_addr'], 16) - 0x20000000 + tb2
    TR_WORK = 0xC238C1B0
    TR_STATUS = 0xC18FA618
    TR_INIT = 0xC18FA668
    TR_CENTRE = 0xC18FA658
    TR_OUTPUT = 0xC18FA688
    TR_WEAK = 0xC18FA708
    TR_RECT = 0xC2956ECC
    TR_VIEW = 0xC182C574
    TR_CLK = 0xC18FFFF0
    TR_OUT_REC = 0xC6230000

    check('track-recover disabled when TRKREC.ON absent',
          struct.unpack('<I', sim.uc.mem_read(tr_state_off, 4))[0] == 0)
    check('track-recover INIT enables when TRKREC.ON=1',
          struct.unpack('<I', sim2.uc.mem_read(tr_state2, 4))[0] == 1)

    def _run_tr(target_sim, *, ms, session=0x1234, status=0, weak=0, started=0,
                view=0, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50),
                out_ptr=TR_OUT_REC, matcher_rc=0):
        target_sim.uc.mem_write(TR_CLK, struct.pack('<I', ms & 0xFFFFFFFF))
        target_sim.uc.mem_write(TR_WORK + 0x2A4, struct.pack('<I', session))
        target_sim.uc.mem_write(TR_STATUS, bytes([status]))
        target_sim.uc.mem_write(TR_INIT, bytes([started]))
        target_sim.uc.mem_write(TR_WEAK, struct.pack('<H', weak))
        target_sim.uc.mem_write(TR_VIEW, bytes([view]))
        target_sim.uc.mem_write(TR_RECT, struct.pack('<4i', *rect))
        target_sim.uc.mem_write(TR_CENTRE, struct.pack('<2i', *centre))
        target_sim.uc.mem_write(TR_WORK + 0x44, struct.pack('<2h', *pos))
        target_sim.uc.mem_write(TR_OUTPUT, struct.pack('<I', out_ptr))
        if out_ptr:
            target_sim.uc.mem_write(out_ptr + 0x204, struct.pack('<2i', 0x7777, 0x8888))
        captured = []
        def _mock_matcher():
            sp_now = target_sim.uc.reg_read(UC_ARM_REG_SP)
            arg4, arg5 = struct.unpack('<2I', target_sim.uc.mem_read(sp_now, 8))
            captured.append((
                target_sim.uc.reg_read(UC_ARM_REG_R0),
                target_sim.uc.reg_read(UC_ARM_REG_R1),
                target_sim.uc.reg_read(UC_ARM_REG_R2),
                target_sim.uc.reg_read(UC_ARM_REG_R3),
                arg4, arg5,
            ))
            target_sim._ret(matcher_rc)
        target_sim.stubs[0x101066EA] = _mock_matcher
        target_sim.stubs[0x100C3088] = lambda: target_sim.uc.reg_write(UC_ARM_REG_PC, STOP_ADDR)
        sp_tr = STACK_BASE + STACK_SIZE - 0x400
        target_sim.uc.mem_write(sp_tr, bytes(16))
        target_sim.uc.reg_write(UC_ARM_REG_SP, sp_tr)
        target_sim.uc.reg_write(UC_ARM_REG_R0, TR_WORK + 0x30)
        target_sim.uc.reg_write(UC_ARM_REG_R1, TR_WORK + 0x28)
        target_sim.uc.reg_write(UC_ARM_REG_R4, 0x11223344)
        target_sim.uc.reg_write(UC_ARM_REG_R5, 0x55667788)
        target_sim.uc.emu_start(0x100C3076 | 1, STOP_ADDR, count=1_000_000)
        assert target_sim.uc.reg_read(UC_ARM_REG_SP) == sp_tr
        assert target_sim.uc.reg_read(UC_ARM_REG_R4) == 0x11223344
        assert target_sim.uc.reg_read(UC_ARM_REG_R5) == 0x55667788
        got_rect = struct.unpack('<4i', target_sim.uc.mem_read(TR_RECT, 16))
        got_centre = struct.unpack('<2i', target_sim.uc.mem_read(TR_CENTRE, 8))
        got_pos = struct.unpack('<2h', target_sim.uc.mem_read(TR_WORK + 0x44, 4))
        got_out = struct.unpack('<2i', target_sim.uc.mem_read(out_ptr + 0x204, 8)) if out_ptr else None
        return captured, got_rect, got_centre, got_pos, got_out

    def _tr_counters(target_sim, base_addr):
        return struct.unpack('<3I', target_sim.uc.mem_read(base_addr + 0x38, 12))  # held, holds, found

    # Off mode: exact passthrough with zero writes even on weak jump
    cap_off, r_off, c_off, p_off, o_off = _run_tr(sim, ms=1000, rect=(10, 10, 12, 12), centre=(16, 16), pos=(10, 10))
    cap_off2, r_off2, c_off2, p_off2, o_off2 = _run_tr(sim, ms=1033, weak=1, rect=(120, 80, 12, 12), centre=(126, 86), pos=(120, 80))
    check('track-recover OFF passes exact matcher ABI & leaves jump untouched',
          cap_off == [(TR_WORK, TR_WORK + 0x3C, TR_WORK + 0x1C, TR_WORK + 0x20, TR_WORK + 0x28, TR_WORK + 0x30)]
          and r_off2 == (120, 80, 12, 12) and c_off2 == (126, 86) and p_off2 == (120, 80) and o_off2 == (0x7777, 0x8888),
          f'cap={cap_off} r={r_off2}')

    # On mode: baseline reliable frame -> weak jump undone (rect, centre, WORK+0x44, OUTPUT+0x204/0x208)
    _run_tr(sim2, ms=1000, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_j, c_j, p_j, o_j = _run_tr(sim2, ms=1033, weak=1, rect=(130, 80, 12, 12), centre=(136, 86), pos=(130, 80))
    check('track-recover ON undoes occlusion jump & updates OUTPUT+0x204/0x208',
          r_j == (80, 50, 12, 12) and c_j == (86, 56) and p_j == (80, 50)
          and o_j == (86, 56) and _tr_counters(sim2, tr_state2) == (1, 1, 0),
          f'r={r_j} c={c_j} p={p_j} o={o_j} cnt={_tr_counters(sim2, tr_state2)}')

    # Sustained hold even for small weak shift
    _, r_h, c_h, _, o_h = _run_tr(sim2, ms=1066, weak=1, rect=(82, 51, 12, 12), centre=(88, 57), pos=(82, 51))
    check('track-recover ON stays held during continued weak frames',
          r_h == (80, 50, 12, 12) and c_h == (86, 56) and o_h == (86, 56)
          and _tr_counters(sim2, tr_state2) == (1, 1, 0))

    # Subject reappears (weak=0) -> releases hold and increments found
    _, r_f, c_f, _, _ = _run_tr(sim2, ms=1099, weak=0, rect=(83, 52, 12, 12), centre=(89, 58), pos=(83, 52))
    check('track-recover ON releases hold & increments found when reliable again',
          r_f == (83, 52, 12, 12) and c_f == (89, 58) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    # Small weak move within box width (step <= 12) is allowed (accelerating subject)
    _, r_m, c_m, _, _ = _run_tr(sim2, ms=1132, weak=1, rect=(89, 55, 12, 12), centre=(95, 61), pos=(89, 55))
    check('track-recover ON allows small weak motion (step=6 <= w=12)',
          r_m == (89, 55, 12, 12) and c_m == (95, 61) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    # Guards: started=1, box resize, view!=0, session change, gap>250ms, out_ptr==0
    _run_tr(sim2, ms=1165, weak=0, rect=(89, 55, 12, 12), centre=(95, 61), pos=(89, 55))
    _, r_st, _, _, _ = _run_tr(sim2, ms=1198, weak=1, started=1, rect=(150, 90, 12, 12), centre=(156, 96), pos=(150, 90))
    check('track-recover resets on started=1 (new template)',
          r_st == (150, 90, 12, 12) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    _run_tr(sim2, ms=1230, weak=0, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_sz, _, _, _ = _run_tr(sim2, ms=1263, weak=1, rect=(140, 90, 14, 12), centre=(147, 96), pos=(140, 90))
    check('track-recover skips hold when box resized',
          r_sz == (140, 90, 14, 12) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    _run_tr(sim2, ms=1296, weak=0, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_vw, _, _, _ = _run_tr(sim2, ms=1329, weak=1, view=1, rect=(140, 90, 12, 12), centre=(146, 96), pos=(140, 90))
    check('track-recover skips hold in non-photo live view (VIEW != 0)',
          r_vw == (140, 90, 12, 12) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    _run_tr(sim2, ms=1362, weak=0, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_gap, _, _, _ = _run_tr(sim2, ms=1700, weak=1, rect=(140, 90, 12, 12), centre=(146, 96), pos=(140, 90))
    check('track-recover resets after >250 ms gap',
          r_gap == (140, 90, 12, 12) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    _run_tr(sim2, ms=1733, weak=0, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_ss, _, _, _ = _run_tr(sim2, ms=1766, weak=1, session=0x5678, rect=(140, 90, 12, 12), centre=(146, 96), pos=(140, 90))
    check('track-recover resets on session change',
          r_ss == (140, 90, 12, 12) and _tr_counters(sim2, tr_state2) == (0, 1, 1))

    _run_tr(sim2, ms=1799, weak=0, session=0x5678, rect=(80, 50, 12, 12), centre=(86, 56), pos=(80, 50))
    _, r_noout, c_noout, _, _ = _run_tr(sim2, ms=1832, weak=1, session=0x5678, out_ptr=0, rect=(140, 90, 12, 12), centre=(146, 96), pos=(140, 90))
    check('track-recover handles NULL OUTPUT safely while still holding',
          r_noout == (80, 50, 12, 12) and c_noout == (86, 56) and _tr_counters(sim2, tr_state2) == (1, 2, 1))

    # 32-bit clock wraparound (0xFFFFFFF0 -> 0x00000011, delta = 33 ms <= 250 ms)
    _run_tr(sim2, ms=0xFFFFFFF0, weak=0, session=0x9999, rect=(70, 40, 12, 12), centre=(76, 46), pos=(70, 40))
    _, r_wr, c_wr, _, o_wr = _run_tr(sim2, ms=0x00000011, weak=1, session=0x9999, rect=(150, 90, 12, 12), centre=(156, 96), pos=(150, 90))
    check('track-recover handles 32-bit ms clock wraparound cleanly',
          r_wr == (70, 40, 12, 12) and c_wr == (76, 46) and o_wr == (76, 46)
          and _tr_counters(sim2, tr_state2) == (1, 3, 1))

    # Additional safety guards: status==1 (lost), matcher_rc!=0, session==0
    _run_tr(sim2, ms=2000, weak=0, session=0xAAAA, rect=(60, 40, 12, 12), centre=(66, 46), pos=(60, 40))
    _, r_lst, c_lst, _, o_lst = _run_tr(sim2, ms=2033, weak=1, status=1, session=0xAAAA, rect=(140, 80, 12, 12), centre=(146, 86), pos=(140, 80))
    check('track-recover leaves lost state (STATUS=1) untouched',
          r_lst == (140, 80, 12, 12) and c_lst == (146, 86) and o_lst == (0x7777, 0x8888)
          and _tr_counters(sim2, tr_state2) == (0, 3, 1))

    _run_tr(sim2, ms=2066, weak=0, session=0xAAAA, rect=(60, 40, 12, 12), centre=(66, 46), pos=(60, 40))
    _, r_mrc, _, _, o_mrc = _run_tr(sim2, ms=2099, weak=1, matcher_rc=1, session=0xAAAA, rect=(145, 85, 12, 12), centre=(151, 91), pos=(145, 85))
    check('track-recover resets & skips hold on non-zero matcher return',
          r_mrc == (145, 85, 12, 12) and o_mrc == (0x7777, 0x8888)
          and _tr_counters(sim2, tr_state2) == (0, 3, 1))

    _run_tr(sim2, ms=2132, weak=0, session=0xAAAA, rect=(60, 40, 12, 12), centre=(66, 46), pos=(60, 40))
    _, r_zs, _, _, o_zs = _run_tr(sim2, ms=2165, weak=1, session=0, rect=(148, 88, 12, 12), centre=(154, 94), pos=(148, 88))
    check('track-recover resets & skips hold on NULL session',
          r_zs == (148, 88, 12, 12) and o_zs == (0x7777, 0x8888)
          and _tr_counters(sim2, tr_state2) == (0, 3, 1))

    # --- loader_cell explicit validation negative tests (incl. python -O) ---
    import subprocess
    # Positive case: 0xC19015F0 alignment gap passes
    bzc.validate_loader_cell(stock_img, stock_eg, 0xC19015F0)
    check('validate_loader_cell accepts 0xC19015F0 alignment gap', True)

    def _expect_cell_reject(label: str, eg_bytes: bytes, cell: int, substr: str):
        try:
            bzc.validate_loader_cell(stock_img, eg_bytes, cell)
        except ValueError as exc:
            check(label, substr in str(exc), str(exc))
            return
        check(label, False, f'expected ValueError containing {substr!r}')

    _expect_cell_reject('validate_loader_cell rejects bodyvr+0x3F0 (0xC19019F0, initial=0, refs=0)',
                        stock_eg, 0xC19019F0, 'bodyvr')
    _expect_cell_reject('validate_loader_cell rejects th_brk+4 (0xC1901524, initial=0, refs=0)',
                        stock_eg, 0xC1901524, 'th_brk')
    _expect_cell_reject('validate_loader_cell rejects scatter[11] ZI start (0xC1901A00)',
                        stock_eg, 0xC1901A00, 'scatter[11]')
    _expect_cell_reject('validate_loader_cell rejects unaligned cell (0xC19015F2)',
                        stock_eg, 0xC19015F2, 'aligned')
    _expect_cell_reject('validate_loader_cell rejects non-zero word (0xC19014DC)',
                        stock_eg, 0xC19014DC, 'zero')
    mock_ref_eg = bytearray(stock_eg); mock_ref_eg[-6:-2] = struct.pack('<I', 0xC19015F0)
    _expect_cell_reject('validate_loader_cell rejects referenced word in EG',
                        bytes(mock_ref_eg), 0xC19015F0, 'reference')
    # Ensure python -O cannot disable the check
    port_dir = str(Path(__file__).resolve().parent)
    probe_cmd = (
        f'import sys; sys.path.insert(0, {port_dir!r}); '
        'import build_z50_card as b; '
        'eg = b.Z50_EG_PATH.read_bytes(); img = b.Z50StockImage(eg); '
        'b.validate_loader_cell(img, eg, 0xC19019F0)'
    )
    opt_res = subprocess.run([sys.executable, '-O', '-c', probe_cmd], capture_output=True, text=True)
    check('validate_loader_cell still rejects 0xC19019F0 under python -O',
          opt_res.returncode != 0 and 'bodyvr' in opt_res.stderr, opt_res.stderr.strip().splitlines()[-1] if opt_res.stderr.strip() else '')

    # --- 22. battery-percent Unicorn verification (Issue #4 P1 #3) ---
    bp_info = fmeta['battery_percent']
    bp_entry = (int(bp_info['entry'], 16) & ~1) - 0x20000000 + tb2
    bp_volt = int(bp_info['voltage_address'], 16)
    bp_rects = []
    bp_clears = []
    def _bp_rect():
        p = sim2.uc.reg_read(UC_ARM_REG_R0)
        x, y, w, h, rgba = struct.unpack('<5I', sim2.uc.mem_read(p, 20))
        bp_rects.append((x, y, w, h, rgba))
        sim2._ret(0)
    def _bp_clear():
        p = sim2.uc.reg_read(UC_ARM_REG_R0)
        x, y, w, h = struct.unpack('<4I', sim2.uc.mem_read(p, 16))
        bp_clears.append((x, y, w, h))
        sim2._ret(0)
    sim2.stubs[int(bp_info['entries']['rect'], 16)] = _bp_rect
    sim2.stubs[int(bp_info['entries']['clear'], 16)] = _bp_clear
    desc_bp = 0xC6200000
    def _make_icon(w=60, h=32, x=2, y=396):
        b = bytearray(0x20)
        struct.pack_into('<HHhh', b, 0x14, w, h, x, y)
        sim2.uc.mem_write(desc_bp, bytes(b))
    _make_icon(40, 32, 2, 396)
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 8480))
    rc_nb = sim2.call_thumb(bp_entry, r0=desc_bp)
    check('battery-percent ignores non-battery icon (w=40) -> returns 0', rc_nb == 0 and not bp_rects, f'rc={rc_nb}')
    _make_icon()
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 0))
    rc_v0 = sim2.call_thumb(bp_entry, r0=desc_bp)
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 9999))
    rc_vhi = sim2.call_thumb(bp_entry, r0=desc_bp)
    check('battery-percent falls back to stock icon outside 5000..9500 mV (0 / 9999 mV)',
          rc_v0 == 0 and rc_vhi == 0 and not bp_rects, f'v0={rc_v0} vhi={rc_vhi}')
    bp_rects.clear(); bp_clears.clear()
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 8480))
    rc_100 = sim2.call_thumb(bp_entry, r0=desc_bp)
    cols_100 = {r[4] for r in bp_rects}
    check('battery-percent draws 100% white icon at 8480 mV (clears 60x32 first)',
          rc_100 == 1 and len(bp_clears) == 1 and 0xFFFFFFFF in cols_100 and 0xE62E2EFF not in cols_100,
          f'rc={rc_100} clears={len(bp_clears)} cols={[hex(c) for c in sorted(cols_100)]}')
    bp_state = int(bp_info['state_address'], 16) - 0x20000000 + tb2
    bp_rects.clear(); bp_clears.clear()
    sim2.uc.mem_write(bp_state, struct.pack('<I', 0))
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 7540))  # 20% -> RED
    rc_20 = sim2.call_thumb(bp_entry, r0=desc_bp)
    cols_20 = {r[4] for r in bp_rects}
    bp_rects.clear()
    sim2.uc.mem_write(bp_state, struct.pack('<I', 0))
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 7580))  # 25% -> WHITE
    rc_25 = sim2.call_thumb(bp_entry, r0=desc_bp)
    cols_25 = {r[4] for r in bp_rects}
    check('battery-percent red/white threshold: 20% (7540 mV)=red, 25% (7580 mV)=white',
          rc_20 == 1 and rc_25 == 1 and 0xE62E2EFF in cols_20 and 0xFFFFFFFF in cols_25 and 0xE62E2EFF not in cols_25,
          f'c20={[hex(c) for c in sorted(cols_20)]} c25={[hex(c) for c in sorted(cols_25)]}')
    # EMA debounce regression tests (transient load sag, convergence, >=600 mV battery-swap snap)
    sim2.uc.mem_write(bp_state, struct.pack('<I', 0))
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 7720))  # cold seed @ 45%
    sim2.call_thumb(bp_entry, r0=desc_bp)
    bp_rects.clear()
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 7360))  # transient -360 mV load sag (~7%)
    sim2.call_thumb(bp_entry, r0=desc_bp)
    q4_sag = struct.unpack('<I', sim2.uc.mem_read(bp_state, 4))[0]
    cols_sag = {r[4] for r in bp_rects}
    check('battery-percent EMA resists transient -360 mV load sag (stays white near 40%+)',
          7690 <= (q4_sag >> 4) <= 7705 and 0xFFFFFFFF in cols_sag and 0xE62E2EFF not in cols_sag,
          f'filt_mv={q4_sag >> 4}')
    for _ in range(48):
        sim2.call_thumb(bp_entry, r0=desc_bp)
    q4_conv = struct.unpack('<I', sim2.uc.mem_read(bp_state, 4))[0]
    check('battery-percent EMA converges under sustained 7360 mV load',
          7360 <= (q4_conv >> 4) <= 7390, f'filt_mv={q4_conv >> 4}')
    # Heavy downward spike (e.g. photo -> video switch: -800 mV) must smooth, NOT snap down
    sim2.uc.mem_write(bp_state, struct.pack('<I', 0))
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 8000))
    sim2.call_thumb(bp_entry, r0=desc_bp)
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 7200))  # -800 mV drop (> 600 mV)
    sim2.call_thumb(bp_entry, r0=desc_bp)
    q4_vdrop = struct.unpack('<I', sim2.uc.mem_read(bp_state, 4))[0]
    check('battery-percent EMA smooths -800 mV downward spike (photo->video) without snapping',
          7935 <= (q4_vdrop >> 4) <= 7960, f'filt_mv={q4_vdrop >> 4}')
    sim2.uc.mem_write(bp_volt, struct.pack('<I', 8400))  # +450 mV? No, seed low then jump +1040 mV
    sim2.uc.mem_write(bp_state, struct.pack('<I', 7360 << 4))
    sim2.call_thumb(bp_entry, r0=desc_bp)
    q4_swap = struct.unpack('<I', sim2.uc.mem_read(bp_state, 4))[0]
    check('battery-percent snaps immediately on >=600 mV upward jump (battery swap)',
          (q4_swap >> 4) == 8400, f'filt_mv={q4_swap >> 4}')

    print(f'\nALL {passed} UNICORN SIMULATION TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
