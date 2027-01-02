# SPDX-License-Identifier: LicenseRef-Wonder-Lantern-Community
# Ported for Nikon Z50 (C 2.60) from WonderLantern/wonder-lantern-z30
# (src/z30_extensions/features/photo/photo_lut.py) with upstream permission.
"""Dynamic .YF4 SD-card scanner, header cache, and streaming DLTP v5 loader for Z50 (C 2.60).

Design constraints (Issue #5):
  - P1-6: Sequential caller-thread FS_READ only (worker NEVER touches SD I/O).
  - P1-7: 34-slot header scan cached in RAM (34 x 36 B = 1,224 B) so reopening
    the submenu does zero SD reads until explicitly invalidated.
  - Safe fallback: missing/corrupt/bad-magic/bad-version files close cleanly,
    clear ST_LOADED_SLOT, leave ST_ACTIVE_PATH = PATH_SKIP (or caller's 128K).
  - Uses ONLY verified Z50 C 2.60 addresses from z50_260.py / z50_dltp.py.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))

from z30_extensions.assembly import assemble, constant as c, invoke as n  # noqa: E402
import z50_dltp as dltp  # noqa: E402

SLOT_CACHE_STRIDE = 36           # [+0] valid u8, [+1..3] pad, [+4..35] 32 B ASCII name
SLOT_CACHE_BYTES = dltp.LUT_MAX_SLOTS * SLOT_CACHE_STRIDE  # 1,224 B
SLOT_PATH_TMPL = b'A:\\Z50\\LUT\\LUT00.YF4\0'
SLOT_PATH_DIGIT_OFF = 14         # index of tens digit '0' in b'A:\\Z50\\LUT\\LUT00.YF4\0'
SLOT_PATH_BYTES = len(SLOT_PATH_TMPL)  # 21 B


def build_dltp_loader(plan, dltp_info: dict) -> dict:
    """Assemble Thumb-2 .YF4 path formatter, header scan cache, and DLTP v5 loader.

    Exports Thumb entry points (fixed jump table at base + 4*i):
      - format_slot_path(dst, slot) -> 0 (OK) or 1 (invalid slot)
      - scan_headers(cache_valid_ptr, cache_buf, force_rescan) -> valid_count
      - load_slot(state, slot, batch_count) -> R_OK (0) or R_* error
    """
    tmpl_addr = plan.alloc(SLOT_PATH_TMPL + bytes(3))
    cache_buf = plan.alloc(bytes(SLOT_CACHE_BYTES))
    cache_valid = plan.alloc(bytes(4))  # 0 = needs scan, 1 = cached
    hdr_buf = plan.alloc(bytes(dltp.YF4_HEADER_BYTES))
    full_addr = plan.alloc(bytes(2048))

    dltp_alloc_pool = int(dltp_info['entries']['alloc_pool'], 16)
    dltp_release_pool = int(dltp_info['entries']['release_pool'], 16)
    dltp_decode_fn = int(dltp_info['entries']['decode_fn'], 16)

    src = f'''
        b.w dl_format_slot_path;
        b.w dl_scan_headers;
        b.w dl_load_slot;

        // dl_format_slot_path(r0=dst, r1=slot 1..34) -> r0=0 OK, 1 invalid
        dl_format_slot_path:
        push {{r4-r5, lr}};
        cmp r1, #1; blo fsp_bad;
        cmp r1, #{dltp.LUT_MAX_SLOTS}; bhi fsp_bad;
        mov r4, r0; mov r5, r1;
        {c('r2', tmpl_addr)}
        movs r3, #0;
        fsp_cp:
        ldrb r0, [r2, r3]; strb r0, [r4, r3];
        adds r3, #1; cmp r3, #{SLOT_PATH_BYTES}; blo fsp_cp;
        movs r0, #10; udiv r1, r5, r0; mls r2, r1, r0, r5;
        adds r1, #'0'; adds r2, #'0';
        strb r1, [r4, #{SLOT_PATH_DIGIT_OFF}];
        strb r2, [r4, #{SLOT_PATH_DIGIT_OFF + 1}];
        movs r0, #0; pop {{r4-r5, pc}};
        fsp_bad:
        movs r0, #1; pop {{r4-r5, pc}};

        // dl_dma_read(r0=fd_obj, r1=dst, r2=nbytes) -> r0=0 OK, 1 short/err
        dl_dma_read:
        push {{r4-r6, lr}}; sub sp, #8;
        mov r4, r0; mov r5, r1; mov r6, r2;
        mov r0, r5; mov r1, r6; {n(dltp.CACHE_CLEAN_INVALIDATE)}
        movs r0, #0; str r0, [sp, #0];
        mov r0, r4; mov r1, r5; mov r2, r6; mov r3, sp; {n(dltp.FS_READ)}
        {c('r1', dltp.FS_OK)} cmp r0, r1; bne dr_fail;
        ldr r1, [sp, #0]; cmp r1, r6; bne dr_fail;
        mov r0, r5; mov r1, r6; {n(dltp.CACHE_CLEAN_INVALIDATE)}
        movs r0, #0; add sp, #8; pop {{r4-r6, pc}};
        dr_fail:
        movs r0, #1; add sp, #8; pop {{r4-r6, pc}};

        // dl_scan_headers(r0=cache_valid_ptr, r1=cache_buf, r2=force_rescan) -> r0=valid_count
        // AAPCS: push {{r4-r11, lr}} (36 B) + sub sp, #76 = 112 B (8-byte aligned!)
        // Stack: [sp,#0..#47] FS obj, [sp,#48..#71] path buf (24 B), [sp,#72..#75] pad
        dl_scan_headers:
        push {{r4-r11, lr}}; sub sp, #76;
        mov r4, r0; mov r5, r1; mov r6, r2;
        cmp r6, #0; bne sh_start;
        ldr r0, [r4, #0]; cmp r0, #0; beq sh_start;
        // Cached: count valid entries with zero SD I/O
        movs r7, #0; movs r8, #1;
        sh_cnt:
        cmp r8, #{dltp.LUT_MAX_SLOTS}; bhi sh_done_cnt;
        sub r0, r8, #1; movs r1, #{SLOT_CACHE_STRIDE}; mla r0, r0, r1, r5;
        ldrb r2, [r0, #0]; cmp r2, #0; it ne; addne r7, #1;
        adds r8, #1; b sh_cnt;
        sh_done_cnt:
        mov r0, r7; add sp, #76; pop {{r4-r11, pc}};

        sh_start:
        movs r7, #0;  // valid_count
        movs r8, #1;  // slot 1..34
        sh_loop:
        cmp r8, #{dltp.LUT_MAX_SLOTS}; bhi sh_finish;
        sub r0, r8, #1; movs r1, #{SLOT_CACHE_STRIDE}; mla r9, r0, r1, r5;
        movs r0, #0; str r0, [r9, #0];
        // Format path at [sp,#48]
        add r0, sp, #48; mov r1, r8; bl dl_format_slot_path;
        // Zero & open FS obj at [sp,#0]
        mov r0, sp; movs r1, #48; {n(dltp.FS_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; add r1, sp, #48; {n(dltp.FS_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {n(dltp.FS_OPEN)}
        {c('r1', dltp.FS_OK)} cmp r0, r1; bne sh_next;
        // Read 512 B header into hdr_buf
        mov r0, sp; {c('r1', hdr_buf)} movw r2, #{dltp.YF4_HEADER_BYTES}; bl dl_dma_read;
        mov r10, r0;
        mov r0, sp; {n(dltp.FS_CLOSE)}
        cmp r10, #0; bne sh_next;
        {c('r10', hdr_buf)}
        ldr r0, [r10, #0]; {c('r1', dltp.YF4_MAGIC)} cmp r0, r1; bne sh_next;
        ldr r0, [r10, #4]; cmp r0, #{dltp.DLTP_VERSION}; bne sh_next;
        // Valid! Mark entry valid=1 and copy up to 31 printable ASCII bytes strictly within +0x10..+0x2F
        movs r0, #1; strb r0, [r9, #0];
        movs r1, #0;   // dst index (0..31)
        movs r11, #0;  // src index (0..31, bounded!)
        sh_cp_name:
        cmp r11, #{dltp.LUT_NAME_BYTES}; bhs sh_name_end;
        cmp r1, #31; bhs sh_name_end;
        adds r2, r10, #{dltp.LUT_NAME_OFFSET}; ldrb r2, [r2, r11];
        cmp r2, #0; beq sh_name_end;
        cmp r2, #0x20; blo sh_skip_ch;
        cmp r2, #0x7E; bhi sh_skip_ch;
        adds r3, r9, #4; strb r2, [r3, r1];
        adds r1, #1;
        sh_skip_ch:
        adds r11, #1; b sh_cp_name;
        sh_name_end:
        adds r3, r9, #4; movs r2, #0; strb r2, [r3, r1];
        adds r7, #1;
        sh_next:
        adds r8, #1; b sh_loop;
        sh_finish:
        // Only cache when at least 1 valid .YF4 was found (empty card/missing dir rescans cleanly!)
        cmp r7, #0; it eq; moveq r0, #0; it ne; movne r0, #1;
        str r0, [r4, #0];
        mov r0, r7; add sp, #76; pop {{r4-r11, pc}};

        // dl_load_slot(r0=state, r1=slot 1..34, r2=batch_count [0 -> 64, 1..64 valid]) -> r0=R_* (0=OK)
        // AAPCS: push {{r4-r11, lr}} (36 B) + sub sp, #108 = 144 B (8-byte aligned!)
        // Stack: [sp,#0..#47] FS obj, [sp,#48..#71] path buf, [sp,#72..#103] DLT8 job, [sp,#104..#107] pad
        dl_load_slot:
        push {{r4-r11, lr}}; sub sp, #108;
        mov r4, r0; mov r5, r1; mov r11, r2;
        cmp r11, #0; it eq; moveq r11, #{dltp.DLT8_BATCHES};
        cmp r11, #{dltp.DLT8_BATCHES}; bhi ls_hdr_fail_no_close;
        add r0, sp, #48; mov r1, r5; bl dl_format_slot_path;
        cmp r0, #0; bne ls_open_fail;
        {c('r0', dltp.MS_CLOCK)} ldr r10, [r0];  // t_start
        mov r0, sp; movs r1, #48; {n(dltp.FS_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; add r1, sp, #48; {n(dltp.FS_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {n(dltp.FS_OPEN)}
        {c('r1', dltp.FS_OK)} cmp r0, r1; bne ls_open_fail;
        // Read & validate 512 B header
        mov r0, sp; {c('r1', hdr_buf)} movw r2, #{dltp.YF4_HEADER_BYTES}; bl dl_dma_read;
        cmp r0, #0; bne ls_read_fail_keep;
        {c('r0', hdr_buf)}
        ldr r1, [r0, #0]; {c('r2', dltp.YF4_MAGIC)} cmp r1, r2; bne ls_hdr_fail_keep;
        ldr r1, [r0, #4]; cmp r1, #{dltp.DLTP_VERSION}; bne ls_hdr_fail_keep;
        // Ensure 64 MiB pool lease from (0x10, 0x00)
        mov r0, r4; {n(dltp_alloc_pool)}
        cmp r0, #0; bne ls_err_close_keep;
        ldr r6, [r4, #{dltp.ST_TABLE}];
        {c('r0', dltp.D2_PAYLOAD_BYTES)} add r9, r6, r0;  // DLTC block base
        // Read 2560 B DLTC block sequentially
        mov r0, sp; mov r1, r9; movw r2, #{dltp.DLTC_BLOCK_BYTES}; bl dl_dma_read;
        cmp r0, #0; bne ls_read_fail;
        // Zero & populate DLT8 job block at [sp,#72]
        movs r0, #0; add r1, sp, #72; movs r2, #{dltp.J_BYTES // 4};
        ls_jz: str r0, [r1], #4; subs r2, #1; bne ls_jz;
        str r6, [sp, #{72 + dltp.J_POOL}];
        str r9, [sp, #{72 + dltp.J_DICT}];
        str r11, [sp, #{72 + dltp.J_BATCH_COUNT}];
        movs r0, #1; str r0, [sp, #{72 + dltp.J_STOP}];  // caller-only deterministic decode per batch
        // Sequential caller-thread batch read + in-place DLT8 decode (Issue #5 P1-6)
        movs r7, #0;
        ls_batch:
        cmp r7, r11; bhs ls_ok;
        lsls r0, r7, #{dltp.DLT8_BATCH.bit_length() - 1};
        add r1, r9, #2048; ldr r1, [r1, r0];
        tst r1, #3; bne ls_read_fail;
        lsrs r1, r1, #9; beq ls_read_fail; lsls r1, r1, #9;
        {c('r2', dltp.DLTC_MAX_BATCH_BYTES)} cmp r1, r2; bhi ls_read_fail;
        eor r0, r7, #{dltp.DLT8_BATCHES // 2}; adds r0, #1;
        {c('r2', dltp.DLT8_BATCH * dltp.D2_PLANE_STRIDE)} mla r0, r0, r2, r6; subs r0, r0, r1;
        mov r2, r1; mov r1, r0; mov r0, sp; bl dl_dma_read;
        cmp r0, #0; bne ls_read_fail;
        adds r7, #1; str r7, [sp, #{72 + dltp.J_READ}];
        add r0, sp, #72; movs r1, #0; movs r2, #1; movs r3, #0; {n(dltp_decode_fn)}
        ldr r0, [sp, #{72 + dltp.J_ERR}]; cmp r0, #0; bne ls_sum_fail;
        b ls_batch;

        ls_ok:
        mov r0, sp; {n(dltp.FS_CLOSE)}
        str r5, [r4, #{dltp.ST_LOADED_SLOT}];
        // Only mark PATH_64M when all 64 batches are loaded! (partial test loads keep PATH_SKIP)
        cmp r11, #{dltp.DLT8_BATCHES};
        it eq; moveq r0, #{dltp.PATH_64M};
        it ne; movne r0, #{dltp.PATH_SKIP};
        str r0, [r4, #{dltp.ST_ACTIVE_PATH}];
        movs r0, #0; str r0, [r4, #{dltp.ST_LAST_ERR}];
        {c('r0', dltp.MS_CLOCK)} ldr r0, [r0]; subs r0, r0, r10; str r0, [r4, #{dltp.ST_LOAD_MS}];
        movs r0, #0; add sp, #108; pop {{r4-r11, pc}};

        ls_hdr_fail_no_close:
        movs r0, #{dltp.R_FS_HDR}; str r0, [r4, #{dltp.ST_LAST_ERR}];
        add sp, #108; pop {{r4-r11, pc}};
        ls_read_fail_keep:
        movs r0, #{dltp.R_FS_READ}; b ls_fail_keep;
        ls_hdr_fail_keep:
        movs r0, #{dltp.R_FS_HDR}; b ls_fail_keep;
        ls_err_close_keep:
        b ls_fail_keep;
        ls_fail_keep:
        mov r7, r0;
        mov r0, sp; {n(dltp.FS_CLOSE)}
        str r7, [r4, #{dltp.ST_LAST_ERR}];
        mov r0, r7; add sp, #108; pop {{r4-r11, pc}};
        ls_sum_fail:
        movs r0, #{dltp.R_BAD_SUM}; b ls_fail_close;
        ls_read_fail:
        movs r0, #{dltp.R_FS_READ}; b ls_fail_close;
        ls_fail_close:
        mov r7, r0;
        mov r0, sp; {n(dltp.FS_CLOSE)}
        mov r0, r4; {n(dltp_release_pool)}
        movs r0, #0; str r0, [r4, #{dltp.ST_LOADED_SLOT}];
        str r7, [r4, #{dltp.ST_LAST_ERR}];
        mov r0, r7; add sp, #108; pop {{r4-r11, pc}};
        ls_open_fail:
        movs r0, #{dltp.R_FS_OPEN};
        str r0, [r4, #{dltp.ST_LAST_ERR}];
        add sp, #108; pop {{r4-r11, pc}};
    '''
    blob = assemble(src, full_addr, 2048)
    plan.put(full_addr, blob)
    return dict(
        base_addr=hex(full_addr),
        code_size=len(blob),
        cache_buf=hex(cache_buf),
        cache_valid=hex(cache_valid),
        hdr_buf=hex(hdr_buf),
        entries=dict(
            format_slot_path=hex((full_addr + 0) | 1),
            scan_headers=hex((full_addr + 4) | 1),
            load_slot=hex((full_addr + 8) | 1),
        ),
    )
