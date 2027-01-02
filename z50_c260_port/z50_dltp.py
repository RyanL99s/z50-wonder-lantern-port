# SPDX-License-Identifier: LicenseRef-Wonder-Lantern-Community
# Ported for Nikon Z50 (C 2.60) from WonderLantern/wonder-lantern-z30
# (src/z30_extensions/features/photo/photo_lut.py and host/photo_lut.py)
# with upstream permission.
"""Standalone DLTP v5 64 MiB YUV 3D LUT engine for Nikon Z50 (C 2.60).

WARNING: UNOFFICIAL COMMUNITY WIP PORT — BRICK RISK IS NOT 0%.
Standalone library module for Phase 1C (not yet wired into EG163026.BIN or
default WL.PATCH until load-state POOL.BIN capture confirms Issue #5 P0-3).

Design differences from upstream Z30 (Z50-specific, per Issue #5):
  - POOL_CANDIDATES = (0x10, 0x00) from Z50 idle POOL.BIN runtime sampling
    (4 and 11 contiguous 64 MiB + 36 KiB blocks, type=1).
  - POOL_DRAM_LO..HI = 0x8AF00000..0xBD26BE00 (Z50 scatter[9], 803.4 MiB).
  - POOL_TEARDOWN = 0x100E4F1E (verified 18-to-18 BL callers vs Z30 0x100CC710)
    with race-free deferred release: if ST_BUSY > 0 (e.g. jpeg_encode active),
    sets ST_DEFERRED_REL = 1 instead of freeing; dltp_end_use() completes the
    release once ST_BUSY reaches 0 (Issue #5 P1-4).
  - Dual-core DLT8 decoding uses caller-reads-SD / worker-decodes-RAM-only
    through Z50 par_for (z50_parallel.py): worker (who=1) never calls FS_READ,
    eliminating SD I/O thread-safety risk (Issue #5 P1-6).
  - Q16 table layout, D2_CR_PAD = 128 B cache-set anti-aliasing pad,
    < 0x45000 chunked DMA cache maintenance, and inverted-chroma UHADD8 NV16
    kernel are ported faithfully from upstream Z30 photo_lut.py.
  - Supports 34 card slots (Z50/LUT/LUT01..34.YF4) with 32 B ASCII header
    names and WLC2 (12 B, 8-slot) -> WLC3 (12 B, 34-slot) migration.
"""
from __future__ import annotations

import struct
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))

from z30_extensions.assembly import assemble, constant as c, invoke as n, jump  # noqa: E402

# --- Verified Z50 C 2.60 addresses (see z50_260.py & POOL_AND_TEARDOWN_EVIDENCE.md) ---
POOL_INACTIVE = 0x100E4DB2       # (pool_idx) -> 0 if active
POOL_ALLOC = 0x100E4DCC          # (owner=0, pool_idx, bytes) -> wrapper*
POOL_FREE = 0x100E4E16           # (wrapper*, pool_idx) -> rc
POOL_AVAIL = 0x100E4E78          # (pool_idx, bytes) -> contiguous free count
POOL_TEARDOWN = 0x100E4F1E       # 18 BL callers (0x10124806..0x101272D0)
# 12 B whole-instruction window (0x100E4F1E is 2-byte aligned, so jump() needs 10 B):
#   push.w {r4-r8, lr} (4 B) + mov r6, r0 (2 B) + movs r4, #1 (2 B) + add.w r1, r0, r6, lsl #1 (4 B)
POOL_TEARDOWN_EXPECTED = bytes.fromhex('2de9f0410646012400eb4601')
POOL_TEARDOWN_RESUME = POOL_TEARDOWN + len(POOL_TEARDOWN_EXPECTED)  # 0x100E4F2A

POOL_OWNER_TAG = 0
POOL_CANDIDATES = (0x10, 0x00)
POOL_DRAM_LO = 0x8AF00000        # Z50 scatter[9] start (verified from eg1630_026000.bi)
POOL_DRAM_HI = 0xBD26BE00        # Z50 scatter[9] end   (803.4 MiB)

CACHE_CLEAN_INVALIDATE = 0x101DB080
MS_CLOCK = 0xC18FFFF0
FS_MEMSET = 0x10173018
FS_SET_PATH = 0x102E3642
FS_OPEN = 0x102E3646
FS_READ = 0x102E37B8
FS_CLOSE = 0x102E36D2
FS_OK = 0x04390080

# --- DLTP v5 / Q16 format constants (identical to upstream Z30 host/photo_lut.py) ---
YF4_MAGIC = 0x3446595A           # b'ZYF4'
YF4_HEADER_BYTES = 512
DLTP_VERSION = 5
DLT8_BATCH = 4
DLT8_BATCHES = 256 // DLT8_BATCH # 64 batches x 4 Cr planes = 256 planes
DLTC_BLOCK_BYTES = 2560          # 256 u32 dict + 256 u32 sums + 64 u32 batch sizes + pad
DLTC_MAX_BATCH_BYTES = 1024 * (8 + 16 * 16)  # 270,336 B (all literal groups)
DLTC_PAYLOAD_BYTES = DLTC_BLOCK_BYTES + DLT8_BATCHES * DLTC_MAX_BATCH_BYTES
DLTP_TRAILER_BYTES = 1024
DLTP_PAYLOAD_BYTES = DLTC_PAYLOAD_BYTES + DLTP_TRAILER_BYTES
DLTP_FILE_BYTES = YF4_HEADER_BYTES + DLTP_PAYLOAD_BYTES  # 17,306,112 B

LOAD_CHUNK = 0x40000             # 256 KiB (< 0x45000 stock cache threshold)
D2_CR_PAD = 128                  # Anti-aliasing pad between Cr planes
D2_PLANE_STRIDE = LOAD_CHUNK + D2_CR_PAD  # 0x40080 (65,568 u32)
D2_PAYLOAD_BYTES = 256 * D2_PLANE_STRIDE  # 0x04008000 (64 MiB + 32 KiB)
DLT8_RING_OFFSET = DLTC_BLOCK_BYTES       # 2 x 1 KiB row-above rings (one per core)
D2_POOL_BYTES = D2_PAYLOAD_BYTES + DLT8_RING_OFFSET + 2 * 1024  # 0x04009200 <= 0x04009400
D2_POOL_ALLOC_BYTES = 0x04009000 + 0x1000  # 64 MiB + 40 KiB (aligned with room for block + rings)
Q16_K = 0x01002000               # 256 + 1/8 in Q16
Q16_BASE_OFFSET = 128 * D2_PLANE_STRIDE   # 0x02004000 (signed Cr = 0)

# --- Card slot & config migration constants ---
LUT_MAX_SLOTS = 34
LUT_NAME_OFFSET = 0x10           # 32 B ASCII preset name in .YF4 header (0x10..0x2F)
LUT_NAME_BYTES = 32
CFG_MAGIC_V2 = 0x32434C57        # b'WLC2' (legacy 8-slot, 12 B)
CFG_MAGIC_V3 = 0x33434C57        # b'WLC3' (34-slot .YF4, 12 B)
CFG_SIZE = 12

# --- Error codes ---
R_OK = 0
R_FS_OPEN = 1
R_FS_HDR = 2
R_POOL_NO_AVAIL = 3
R_POOL_ALLOC_NULL = 4
R_POOL_RANGE = 5
R_FS_READ = 6
R_BAD_SUM = 7
R_BUSY = 8

# --- Active LUT path indicator (diagnostic badge: 64M / 128K / SKIP) ---
PATH_SKIP = 0
PATH_128K = 1
PATH_64M = 2
PATH_LABELS = ('SKIP', '128K', '64M')

# --- State layout (64 bytes, 4-byte aligned) ---
(
    ST_WRAPPER,       # +0x00 active pool wrapper* (0 = none)
    ST_POOL_IDX,      # +0x04 leased pool idx (0x10 or 0x00)
    ST_TABLE,         # +0x08 64B-aligned DRAM table base (0 = none)
    ST_LOADED_SLOT,   # +0x0C loaded slot 1..34 (0 = none)
    ST_BUSY,          # +0x10 active-use count (ldrex/strex)
    ST_DEFERRED_REL,  # +0x14 1 if pool_teardown fired while ST_BUSY != 0
    ST_LOAD_MS,       # +0x18 total load ms
    ST_LAST_ERR,      # +0x1C last R_* error code
    ST_READ_MS,       # +0x20 SD read ms
    ST_DECODE_MS,     # +0x24 DLT8 decode ms
    ST_APPLY_MS,      # +0x28 last single-shot NV16 apply ms
    ST_WPLANES,       # +0x2C planes decoded by core-1 worker
    ST_ACTIVE_PATH,   # +0x30 active LUT path: 0=SKIP, 1=128K (WL3L), 2=64M (DLTP v5)
    ST_LOCK,          # +0x34 true ldrex/strex spinlock guarding state transitions (Issue #5 P1-2)
) = range(0, 56, 4)
ST_BYTES = 64

# --- DLT8 job block (on caller stack or test RAM, 48 bytes) ---
(
    J_POOL,           # +0x00 Q16 table base
    J_DICT,           # +0x04 DLTC block base (dict @ +0, sums @ +1024, batch_sizes @ +2048)
    J_READ,           # +0x08 batches already read into DRAM by caller (0..64)
    J_NEXT,           # +0x0C next batch index to claim (0..64, ldrex/strex)
    J_ERR,            # +0x10 0 = ok, else 0x8000 | (who << 16) | plane
    J_WPLANES,        # +0x14 planes expanded by worker (who=1)
    J_BATCH_COUNT,    # +0x18 total batches for this run (normally 64)
    J_STOP,           # +0x1C 1 when caller finishes reading all batches
) = range(0, 32, 4)
J_BYTES = 32

# --- NV16 apply descriptor (28 bytes) ---
# +0x00 yb, +0x04 cb, +0x08 w, +0x0C h, +0x10 ys, +0x14 cs, +0x18 table_base

# --- Two packed index words per load (from upstream Z30 photo_lut.py) ---
_DC_WORD = (
    'uxtb r4,r10;ubfx r5,r10,#8,#8;ubfx r6,r10,#16,#8;lsr r12,r10,#24;'
    'ldr r4,[r2,r4,lsl #2];add r9,r9,r10;ldr r5,[r2,r5,lsl #2];'
    'ldr r6,[r2,r6,lsl #2];add r4,r4,r7;ldr r12,[r2,r12,lsl #2];add r5,r5,r4;'
    'add r6,r6,r5;add r7,r12,r6;stmia r1!,{r4-r7};stmia r8!,{r4-r7};'
)
_DC_PAIR = 'ldmia r0!,{r10,r11};' + _DC_WORD + _DC_WORD.replace('r10', 'r11')


def _dltc_plane_asm() -> str:
    """dltp_dltc_plane(r0=stream, r1=q16_out, r2=dict, r3=row_ring, [sp,#32]=batch_end)
    -> r0=sum, r1=next_cursor (0 on failure). Exact port of upstream Z30 plut_dltc_plane."""
    return (
        'dltp_dltc_plane:push {r4-r12,lr};mov r8,r3;movs r9,#0;mov lr,#256;'
        'dc_row:ldr r12,[sp,#32];subs r12,r12,r0;blo dc_bad;cmp r12,#264;bhs dc_read;'
        'cmp r12,#8;blo dc_bad;ldr r3,[r0,#4];movs r4,#8;movs r5,#16;'
        'dc_len:lsls r3,r3,#2;bcs dc_copied;adds r4,#16;'
        'dc_copied:subs r5,#1;bne dc_len;cmp r4,r12;bhi dc_bad;'
        'dc_read:ldr r7,[r0],#4;ldr r3,[r0],#4;add r9,r9,r7;add r9,r9,r3;'
        'lsls r3,r3,#1;bcs dc_bad;adds r3,#1;'
        'dc_grp:bmi dc_up;' + _DC_PAIR * 2 +
        'dc_next:lsls r3,r3,#2;bcc dc_grp;cbnz r3,dc_bad;'
        'sub r8,r8,#1024;subs lr,#1;beq dc_end;'
        'tst lr,#7;bne dc_row;adds r1,#4;b dc_row;'
        'dc_up:cmp lr,#256;beq dc_bad;'
        + 'ldmia r8!,{r4-r7,r10,r12};stmia r1!,{r4-r7,r10,r12};' * 2 +
        'ldmia r8!,{r4-r7};stmia r1!,{r4-r7};b dc_next;'
        'dc_end:mov r1,r0;b dc_out;dc_bad:movs r1,#0;'
        'dc_out:mov r0,r9;pop {r4-r12,pc};'
    )


def _decode_worker_asm() -> str:
    """dltp_decode_fn(r0=job, r1=begin, r2=end, r3=who) -> pure-RAM DLT8 batch decoder.

    Caller (who=0) reads compressed batches from SD card and publishes J_READ.
    Worker (who=1) NEVER touches SD I/O; it only claims batches with idx < J_READ
    and expands them in place in DRAM using dltp_dltc_plane (Issue #5 P1-6).
    """
    return (
        'dltp_decode_fn:push {r4-r11,lr};sub sp,#8;'
        'mov r11,r0;mov r5,r3;'
        f'ldr r6,[r11,#{J_POOL}];ldr r9,[r11,#{J_DICT}];'
        'dw_loop:dmb sy;'
        f'ldr r0,[r11,#{J_ERR}];cmp r0,#0;bne dw_out;'
        f'ldr r4,[r11,#{J_BATCH_COUNT}];'
        f'add r2,r11,#{J_NEXT};'
        'dw_claim:ldrex r7,[r2];cmp r7,r4;bhs dw_none;'
        f'ldr r1,[r11,#{J_READ}];cmp r7,r1;bhs dw_wait;'
        'adds r3,r7,#1;strex r12,r3,[r2];cmp r12,#0;bne dw_claim;dmb sy;'
        # Expand batch r7 (planes 4*r7 .. 4*r7 + 3) in place from top of Q16 region
        f'lsls r7,r7,#{DLT8_BATCH.bit_length() - 1};'
        f'eor r0,r7,#128;adds r0,#{DLT8_BATCH};{c("r1", D2_PLANE_STRIDE)}mla r0,r0,r1,r6;str r0,[sp,#0];'
        f'add r1,r9,#2048;ldr r1,[r1,r7];ubfx r2,r1,#0,#9;lsrs r1,r1,#9;lsls r1,r1,#9;'
        'subs r0,r0,r1;add r0,r0,r2;'
        'dw_plane:'
        f'eor r2,r7,#128;{c("r1", D2_PLANE_STRIDE)}mla r1,r2,r1,r6;'
        f'ldr r12,[sp,#0];add r3,r9,#{DLT8_RING_OFFSET};add r3,r3,r5,lsl #10;'
        'mov r2,r9;bl dltp_dltc_plane;cmp r1,#0;beq dw_bad;mov r12,r1;'
        'add r1,r9,r7,lsl #2;ldr r1,[r1,#1024];cmp r0,r1;bne dw_bad;mov r0,r12;'
        f'adds r7,#1;tst r7,#{DLT8_BATCH - 1};bne dw_plane;'
        'ldr r1,[sp,#0];cmp r0,r1;beq dw_batch_ok;subs r7,#1;'
        'dw_bad:orr r0,r7,r5,lsl #16;orr r0,r0,#0x8000;'
        f'str r0,[r11,#{J_ERR}];b dw_out;'
        'dw_batch_ok:cmp r5,#0;beq dw_loop;'
        f'ldr r0,[r11,#{J_WPLANES}];adds r0,#{DLT8_BATCH};str r0,[r11,#{J_WPLANES}];b dw_loop;'
        'dw_wait:clrex;'
        f'ldr r0,[r11,#{J_STOP}];cmp r0,#0;bne dw_out;'
        'b dw_loop;'
        'dw_none:clrex;'
        'dw_out:add sp,#8;pop {r4-r11,pc};'
    )


def _reg(r: str) -> int:
    return {'r12': 12, 'lr': 14}[r] if r in ('r12', 'lr') else int(r[1:])


def _smulw(rd: str, rn: str, rm: str, top: bool = False) -> str:
    """SMULWB (top: SMULWT) as raw Thumb-2 (Keystone Thumb lacks DSP)."""
    return f'.hword {0xFB30 | _reg(rn):#06x};.hword {0xF000 | _reg(rd) << 8 | (0x10 if top else 0) | _reg(rm):#06x};'


def _uxtab(rd: str, rn: str, rm: str, ror: int = 0) -> str:
    """UXTAB rd, rn, rm[, ROR #n] as raw Thumb-2."""
    hw1 = 0xFA50 | _reg(rn)
    hw2 = 0xF080 | _reg(rd) << 8 | ((ror // 8) << 4) | _reg(rm)
    return f'.hword {hw1:#06x};.hword {hw2:#06x};'


def _uhadd8(rd: str, rn: str, rm: str) -> str:
    """UHADD8 rd, rn, rm as raw Thumb-2."""
    return f'.hword {0xFA80 | _reg(rn):#06x};.hword {0xF060 | _reg(rd) << 8 | _reg(rm):#06x};'


def _pkh(rd: str, rn: str, rm: str, top: bool = False) -> str:
    """PKHBT (top=False) / PKHTB (top=True) as raw Thumb-2."""
    return f'.hword {0xEAC0 | _reg(rn):#06x};.hword {0x4000 | _reg(rd) << 8 | (0x20 if top else 0) | _reg(rm):#06x};'


def _apply_nv16_asm() -> str:
    """dltp_apply_nv16(r0=desc {yb, cb, w, h, ys, cs, table_base})
    Zero-interpolation Q16 100%-strength NV16 lookup kernel (in-place)."""
    return (
        'dltp_apply_nv16:push {r4-r11,lr};sub sp,#24;'
        'ldr r4,[r0,#0];ldr r5,[r0,#4];'      # yb, cb
        'ldr r1,[r0,#8];'                     # width (must be non-zero even for NV16!)
        'cmp r1,#0;beq n16_done;tst r1,#1;bne n16_done;'
        'str r1,[sp,#0];'
        'ldr r1,[r0,#12];str r1,[sp,#4];'      # rows left
        'ldr r1,[r0,#16];str r1,[sp,#8];'      # y stride
        'ldr r1,[r0,#20];str r1,[sp,#12];'     # uv stride
        f'ldr r8,[r0,#24];{c("r1", Q16_BASE_OFFSET)}add r8,r8,r1;'
        f'movw r11,#{Q16_K & 0xFFFF};movt r11,#{Q16_K >> 16};'
        'n16_row:ldr r1,[sp,#4];cmp r1,#0;beq n16_done;'
        'str r4,[sp,#16];str r5,[sp,#20];'
        'ldr r9,[sp,#0];'
        'n16_quad:cmp r9,#4;blo n16_pair;'
        'ldr r12,[r4];ldr r0,[r5];'
        + _smulw('r2', 'r11', 'r0', True) + _smulw('r0', 'r11', 'r0', False)
        + _uxtab('r1', 'r0', 'r12', 8) + _uxtab('r0', 'r0', 'r12', 0)
        + _uxtab('r3', 'r2', 'r12', 24) + _uxtab('r2', 'r2', 'r12', 16)
        + 'ldr r0,[r8,r0,lsl #2];ldr r1,[r8,r1,lsl #2];'
        + 'ldr r2,[r8,r2,lsl #2];ldr r3,[r8,r3,lsl #2];'
        + 'bfi r0,r1,#8,#8;bfi r2,r3,#8,#8;'
        + _uhadd8('r12', 'r0', 'r1') + _uhadd8('r1', 'r2', 'r3')
        + _pkh('r0', 'r0', 'r2', False) + _pkh('r3', 'r1', 'r12', True) + 'mvn r3,r3;'
        + 'str r0,[r4],#4;str r3,[r5],#4;'
        + 'subs r9,r9,#4;b n16_quad;'
        'n16_pair:cmp r9,#2;blo n16_next_row;'
        'ldrb r0,[r4,#0];ldrb r1,[r4,#1];ldrh r2,[r5,#0];'
        + _smulw('r2', 'r11', 'r2', False)
        + 'add r0,r0,r2;ldr r0,[r8,r0,lsl #2];'
        + 'add r1,r1,r2;ldr r3,[r8,r1,lsl #2];'
        + _uhadd8('r1', 'r0', 'r3') + 'mvn r1,r1;'
        + 'strb r0,[r4,#0];strb r3,[r4,#1];'
        + 'ubfx r2,r1,#16,#8;strb r2,[r5,#0];'
        + 'ubfx r2,r1,#24,#8;strb r2,[r5,#1];'
        + 'adds r4,#2;adds r5,#2;subs r9,#2;b n16_pair;'
        'n16_next_row:'
        'ldr r4,[sp,#16];ldr r1,[sp,#8];add r4,r4,r1;'
        'ldr r5,[sp,#20];ldr r1,[sp,#12];add r5,r5,r1;'
        'ldr r1,[sp,#4];subs r1,#1;str r1,[sp,#4];b n16_row;'
        'n16_done:add sp,#24;pop {r4-r11,pc};'
    )


def build_dltp_module(plan, state_addr: int | None = None, install_teardown_hook: bool = False) -> dict:
    """Assemble standalone Z50 DLTP v5 module into `plan`.

    Exports Thumb entry points:
      - release_pool(state) -> 0
      - alloc_pool(state) -> 0 (OK) or R_POOL_*
      - acquire_use(state) -> table_base or 0
      - end_use(state) -> 0 (completes deferred release if ST_DEFERRED_REL == 1)
      - teardown_hook(pool_idx) -> chains original pool_teardown @ 0x100E4F1E
      - dltc_plane(stream, q16_out, dict, ring, [sp+0]=batch_end) -> (sum, next)
      - decode_fn(job, begin, end, who) -> pure-RAM DLT8 batch decoder
      - apply_nv16(desc) -> in-place Q16 NV16 lookup
    """
    if state_addr is None:
        state_addr = plan.alloc(bytes(ST_BYTES))
    cand_addr = plan.alloc(bytes(POOL_CANDIDATES))
    full_addr = plan.alloc(bytes(2560))

    jt_src = (
        'b.w dltp_release_pool;'
        'b.w dltp_alloc_pool;'
        'b.w dltp_acquire_use;'
        'b.w dltp_end_use;'
        'b.w dltp_teardown_hook;'
        'b.w dltp_dltc_plane;'
        'b.w dltp_decode_fn;'
        'b.w dltp_apply_nv16;'
    )
    src = f'''
        {jt_src}

        // Internal helper: dltp_lock_acq(r0=state) / dltp_lock_rel(r0=state)
        // True CAS spinlock on ST_LOCK (+0x34) with dmb sy; never held across POOL_FREE!
        dltp_lock_acq:
        add r2, r0, #{ST_LOCK};
        dla_lp:
        ldrex r1, [r2];
        cmp r1, #0; bne dla_spin;
        movs r3, #1;
        strex r12, r3, [r2];
        cmp r12, #0; bne dla_lp;
        dmb sy;
        bx lr;
        dla_spin:
        clrex;
        b dla_lp;

        dltp_lock_rel:
        dmb sy;
        movs r1, #0;
        str r1, [r0, #{ST_LOCK}];
        dmb sy;
        bx lr;

        // AAPCS: push {{r4-r6, lr}} = 16 B (8-byte aligned!)
        // Returns 0 on release (or already empty), R_BUSY if ST_BUSY > 0 (defers release!).
        dltp_release_pool:
        push {{r4-r6, lr}};
        mov r4, r0;
        bl dltp_lock_acq;
        ldr r5, [r4, #{ST_WRAPPER}];
        cmp r5, #0; beq drp_empty;
        ldr r1, [r4, #{ST_BUSY}];
        cmp r1, #0; bne drp_busy;
        ldr r6, [r4, #{ST_POOL_IDX}];
        movs r2, #0;
        str r2, [r4, #{ST_WRAPPER}];
        str r2, [r4, #{ST_TABLE}];
        str r2, [r4, #{ST_LOADED_SLOT}];
        str r2, [r4, #{ST_DEFERRED_REL}];
        str r2, [r4, #{ST_ACTIVE_PATH}];
        mov r0, r4; bl dltp_lock_rel;
        // Free outside lock (SP is 8-byte aligned: 16 B frame)
        mov r0, r5; mov r1, r6; {n(POOL_FREE)}
        movs r0, #0; pop {{r4-r6, pc}};
        drp_busy:
        movs r2, #1; str r2, [r4, #{ST_DEFERRED_REL}];
        mov r0, r4; bl dltp_lock_rel;
        movs r0, #{R_BUSY}; pop {{r4-r6, pc}};
        drp_empty:
        mov r0, r4; bl dltp_lock_rel;
        movs r0, #0; pop {{r4-r6, pc}};

        // AAPCS: push {{r4-r8, lr}} = 24 B (8-byte aligned!)
        dltp_alloc_pool:
        push {{r4-r8, lr}};
        mov r4, r0;
        ldr r0, [r4, #{ST_TABLE}];
        cmp r0, #0; bne dap_ok;
        {c('r5', cand_addr)}
        movs r6, #0;
        movs r8, #{R_POOL_NO_AVAIL};
        dap_loop:
        cmp r6, #{len(POOL_CANDIDATES)}; bhs dap_fail;
        ldrb r7, [r5, r6];
        mov r0, r7; {n(POOL_INACTIVE)}
        cmp r0, #0; bne dap_next;
        mov r0, r7; {c('r1', D2_POOL_ALLOC_BYTES)} {n(POOL_AVAIL)}
        cmp r0, #1; blo dap_next;
        {c('r0', POOL_OWNER_TAG)} mov r1, r7; {c('r2', D2_POOL_ALLOC_BYTES)} {n(POOL_ALLOC)}
        cmp r0, #0; bne dap_got;
        movs r8, #{R_POOL_ALLOC_NULL}; b dap_next;
        dap_got:
        push {{r0, r1}};  // +8 B (still 8-byte aligned)
        ldr r1, [r0, #4]; cmp r1, #0; beq dap_bad_range;
        ldr r2, [r1, #0]; ldr r3, [r1, #4];
        {c('r12', D2_POOL_ALLOC_BYTES)} cmp r3, r12; blo dap_bad_range;
        {c('r3', POOL_DRAM_LO)} cmp r2, r3; blo dap_bad_range;
        {c('r3', POOL_DRAM_HI)} subs r3, r3, r12; cmp r2, r3; bhi dap_bad_range;
        tst r2, #0x3f; bne dap_bad_range;
        pop {{r0, r1}};
        // Publish lease under ST_LOCK
        push {{r0, r2}};
        mov r0, r4; bl dltp_lock_acq;
        pop {{r0, r2}};
        str r0, [r4, #{ST_WRAPPER}];
        str r7, [r4, #{ST_POOL_IDX}];
        str r2, [r4, #{ST_TABLE}];
        movs r0, #0; str r0, [r4, #{ST_DEFERRED_REL}]; str r0, [r4, #{ST_LAST_ERR}];
        movs r0, #{PATH_64M}; str r0, [r4, #{ST_ACTIVE_PATH}];
        mov r0, r4; bl dltp_lock_rel;
        dap_ok:
        movs r0, #0; pop {{r4-r8, pc}};
        dap_bad_range:
        pop {{r0, r1}}; mov r1, r7; {n(POOL_FREE)}
        movs r8, #{R_POOL_RANGE};
        dap_next:
        adds r6, #1; b dap_loop;
        dap_fail:
        str r8, [r4, #{ST_LAST_ERR}];
        mov r0, r8; pop {{r4-r8, pc}};

        // AAPCS: push {{r4-r5, lr}}? No: push {{r4-r6, lr}} = 16 B (8-byte aligned!)
        dltp_acquire_use:
        push {{r4-r6, lr}};
        mov r4, r0;
        bl dltp_lock_acq;
        ldr r1, [r4, #{ST_WRAPPER}];
        cmp r1, #0; beq dau_fail;
        ldr r1, [r4, #{ST_DEFERRED_REL}];
        cmp r1, #0; bne dau_fail;
        ldr r1, [r4, #{ST_BUSY}];
        adds r1, #1;
        str r1, [r4, #{ST_BUSY}];
        ldr r5, [r4, #{ST_TABLE}];
        mov r0, r4; bl dltp_lock_rel;
        mov r0, r5; pop {{r4-r6, pc}};
        dau_fail:
        mov r0, r4; bl dltp_lock_rel;
        movs r0, #0; pop {{r4-r6, pc}};

        // AAPCS: push {{r4-r6, lr}} = 16 B (8-byte aligned!)
        dltp_end_use:
        push {{r4-r6, lr}};
        mov r4, r0;
        bl dltp_lock_acq;
        ldr r1, [r4, #{ST_BUSY}];
        cmp r1, #0; beq deu_unlock_done;
        subs r1, #1;
        str r1, [r4, #{ST_BUSY}];
        cmp r1, #0; bne deu_unlock_done;
        ldr r0, [r4, #{ST_DEFERRED_REL}];
        cmp r0, #0; beq deu_unlock_done;
        // Detach lease inside lock, free outside lock!
        ldr r5, [r4, #{ST_WRAPPER}];
        ldr r6, [r4, #{ST_POOL_IDX}];
        movs r2, #0;
        str r2, [r4, #{ST_WRAPPER}];
        str r2, [r4, #{ST_TABLE}];
        str r2, [r4, #{ST_LOADED_SLOT}];
        str r2, [r4, #{ST_DEFERRED_REL}];
        str r2, [r4, #{ST_ACTIVE_PATH}];
        mov r0, r4; bl dltp_lock_rel;
        cmp r5, #0; beq deu_ret;
        mov r0, r5; mov r1, r6; {n(POOL_FREE)}
        deu_ret:
        movs r0, #0; pop {{r4-r6, pc}};
        deu_unlock_done:
        mov r0, r4; bl dltp_lock_rel;
        movs r0, #0; pop {{r4-r6, pc}};

        // AAPCS: push {{r0-r6, lr}} = 32 B (8-byte aligned!)
        dltp_teardown_hook:
        push {{r0-r6, lr}};
        mov r4, r0;
        {c('r5', state_addr)}
        mov r0, r5; bl dltp_lock_acq;
        ldr r2, [r5, #{ST_WRAPPER}]; cmp r2, #0; beq dth_unlock_chain;
        ldr r3, [r5, #{ST_POOL_IDX}]; cmp r3, r4; bne dth_unlock_chain;
        ldr r1, [r5, #{ST_BUSY}];
        cmp r1, #0; bne dth_defer;
        // Safe to detach inside lock and free outside lock!
        mov r6, r2;
        movs r1, #0;
        str r1, [r5, #{ST_WRAPPER}];
        str r1, [r5, #{ST_TABLE}];
        str r1, [r5, #{ST_LOADED_SLOT}];
        str r1, [r5, #{ST_DEFERRED_REL}];
        str r1, [r5, #{ST_ACTIVE_PATH}];
        mov r0, r5; bl dltp_lock_rel;
        mov r0, r6; mov r1, r4; {n(POOL_FREE)}
        b dth_chain;
        dth_defer:
        movs r1, #1; str r1, [r5, #{ST_DEFERRED_REL}];
        dth_unlock_chain:
        mov r0, r5; bl dltp_lock_rel;
        dth_chain:
        pop {{r0-r6, lr}};
        push.w {{r4-r8, lr}}; mov r6, r0; movs r4, #1; add.w r1, r0, r6, lsl #1;
        .balign 4; ldr.w pc, [pc, #0]; .word {POOL_TEARDOWN_RESUME | 1};

        {_dltc_plane_asm()}
        {_decode_worker_asm()}
        {_apply_nv16_asm()}
    '''
    full_blob = assemble(src, full_addr, 2560)
    plan.put(full_addr, full_blob)

    if install_teardown_hook:
        plan.edit(
            POOL_TEARDOWN,
            jump(POOL_TEARDOWN, full_addr + 16, len(POOL_TEARDOWN_EXPECTED)),
            'dltp:pool_teardown',
            POOL_TEARDOWN_EXPECTED,
        )

    return dict(
        state_addr=hex(state_addr),
        cand_addr=hex(cand_addr),
        base_addr=hex(full_addr),
        code_size=len(full_blob),
        pool_candidates=list(POOL_CANDIDATES),
        pool_alloc_bytes=D2_POOL_ALLOC_BYTES,
        dram_range=[hex(POOL_DRAM_LO), hex(POOL_DRAM_HI)],
        teardown_site=hex(POOL_TEARDOWN),
        teardown_hooked=bool(install_teardown_hook),
        entries=dict(
            release_pool=hex((full_addr + 0) | 1),
            alloc_pool=hex((full_addr + 4) | 1),
            acquire_use=hex((full_addr + 8) | 1),
            end_use=hex((full_addr + 12) | 1),
            teardown_hook=hex((full_addr + 16) | 1),
            dltc_plane=hex((full_addr + 20) | 1),
            decode_fn=hex((full_addr + 24) | 1),
            apply_nv16=hex((full_addr + 28) | 1),
        ),
    )


def migrate_cfg_to_v3(raw: bytes) -> tuple[int, tuple[int, int, int, int, int, int]]:
    """Parse WL.CFG (WLC2 8-slot legacy or WLC3 34-slot) and return (magic, modes6).

    Preserves all existing WLC2 slot indices (0..8) without data loss.
    Returns (0, (0,0,0,0,0,0)) if invalid or corrupt.
    """
    if len(raw) != CFG_SIZE:
        return 0, (0, 0, 0, 0, 0, 0)
    magic = struct.unpack_from('<I', raw, 0)[0]
    stamp, rn, star, grain, soft, lut = struct.unpack_from('<6B', raw, 4)
    if magic == CFG_MAGIC_V2:
        if stamp > 2 or rn > 3 or star > 3 or grain > 3 or soft > 3 or lut > 8:
            return 0, (0, 0, 0, 0, 0, 0)
        return CFG_MAGIC_V2, (stamp, rn, star, grain, soft, lut)
    if magic == CFG_MAGIC_V3:
        if stamp > 2 or rn > 3 or star > 3 or grain > 3 or soft > 3 or lut > LUT_MAX_SLOTS:
            return 0, (0, 0, 0, 0, 0, 0)
        return CFG_MAGIC_V3, (stamp, rn, star, grain, soft, lut)
    return 0, (0, 0, 0, 0, 0, 0)


def parse_yf4_header_name(hdr: bytes) -> tuple[bool, str]:
    """Validate a 512 B DLTP v5 .YF4 header and extract its 32 B ASCII preset name."""
    if len(hdr) < YF4_HEADER_BYTES:
        return False, ''
    magic, version = struct.unpack_from('<II', hdr, 0)
    if magic != YF4_MAGIC or version != DLTP_VERSION:
        return False, ''
    raw_name = hdr[LUT_NAME_OFFSET:LUT_NAME_OFFSET + LUT_NAME_BYTES].split(b'\x00', 1)[0]
    # Keep printable ASCII only (matching Z30 kind=2 list rendering, zero CJK glyph gaps)
    name = ''.join(chr(b) for b in raw_name if 0x20 <= b <= 0x7E).strip()
    return True, name


def format_active_path(path_code: int) -> str:
    """Return short ASCII badge for active LUT path: '64M', '128K', or 'SKIP'."""
    if 0 <= path_code < len(PATH_LABELS):
        return PATH_LABELS[path_code]
    return 'SKIP'
