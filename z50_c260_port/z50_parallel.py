# SPDX-License-Identifier: LicenseRef-Wonder-Lantern-Community
# Ported for Nikon Z50 (C 2.60) from WonderLantern/wonder-lantern-z30
# (src/z30_extensions/features/photo/parallel.py) with upstream permission.
"""Dual-core par_for low-priority worker task for Nikon Z50 C 2.60.

All 8 RTOS/clock addresses were byte-matched directly against unmodified
Z50 C 2.60 `eg1630_026000.bi`:
  - MS_CLOCK     = 0xC18FFFF0 (HW verified)
  - RTOS_SLEEP   = 0x10036090 (tk_dly_tsk, 40 B exact 1-of-1 match to Z30)
  - ZERO_FILL    = 0x10173018 (bzero, 32 B exact 1-of-1 match to Z30)
  - TASK_BUILD   = 0x10172C6A (32 B exact 1-of-1 match to Z30)
  - TASK_START   = 0x10172E5A (mov r1, r0; b.w 0x10172D14)
  - EVENT_CREATE = 0x101730F4 (32 B exact 1-of-1 match to Z30)
  - EVENT_POST   = 0x10172E60 (adds r0, #0x20; b.w 0x10173180)
  - DISPATCH     = 0x10172E14 (exact instruction match to Z30 0x10199C90)

par_for(r0=fn, r1=arg, r2=count, r3=step) -> (worker_chunks | flags)
  Calls fn(arg, begin, end, who) concurrently across [0, count) in chunks of
  `step` units on caller (who=0) and core-1 worker (who=1), returning once all
  chunks complete. Falls back cleanly to single-core if the worker is not
  created, failed, still busy, or count <= step.
"""
from __future__ import annotations

from z30_extensions.assembly import assemble, constant as c, invoke as n

PAR_BYTES = 64 + 256
P_FN, P_ARG, P_COUNT, P_STEP, P_NEXT, P_BUSY, P_DONE, P_READY, P_RC = range(0, 36, 4)
P_TASK, P_CONFIG = 64, 192
JOB_BYTES = 256

WORKER_CORE = 2          # bit mask of processors: 2 = second core
WORKER_PRIORITY = 29     # below watchdog/LV/AF/SD/OpenVG (same as Z30)
WORKER_STACK = 2048
WORKER_NAME = b'WL-PARW\0'
PAR_TIMEOUT_MS = 2000

# Verified Z50 C 2.60 addresses
MS_CLOCK = 0xC18FFFF0
RTOS_SLEEP = 0x10036090
ZERO_FILL = 0x10173018
TASK_BUILD = 0x10172C6A
TASK_START = 0x10172E5A
EVENT_CREATE = 0x101730F4
EVENT_POST = 0x10172E60
DISPATCH = 0x10172E14

CODE_BYTES = 768


def build_par_for(plan) -> dict:
    """Allocate job block & assemble Z50 dual-core par_for into `plan`."""
    job_raw = plan.alloc(bytes(PAR_BYTES))
    code_addr = plan.alloc(bytes(CODE_BYTES))

    import re as _re
    # AAPCS: par_for pushes {r4-r11, lr} (36 B) + sub sp, #12 (12 B) = 48 B (8-byte aligned).
    src = _re.sub(r'//[^\n]*', '', f'''
        b.w par_for;

        par_for:
        push {{r4-r11, lr}}; sub sp, #12;
        mov r4, r0; mov r5, r1; mov r6, r2; mov r10, r3;
        bl par_job; movs r7, r0; beq pf_one;
        cmp r6, r10; bls pf_one;
        bl par_init;
        ldr r0, [r7, #{P_READY}]; cmp r0, #1; bne pf_one;
        dmb sy; ldr r0, [r7, #{P_BUSY}]; cmp r0, #0; bne pf_one;
        mvn r0, #0; str r0, [r7, #{P_NEXT}]; dmb sy;
        str r4, [r7, #{P_FN}]; str r5, [r7, #{P_ARG}];
        str r10, [r7, #{P_STEP}]; str r6, [r7, #{P_COUNT}];
        movs r0, #0; str r0, [r7, #{P_DONE}]; dmb sy;
        str r0, [r7, #{P_NEXT}]; dmb sy;
        add r0, r7, #{P_TASK}; movs r1, #1; {n(EVENT_POST)}
        pf_lp:
        bl par_take; cmp r0, #0; blt pf_fin;
        mov r2, r1; mov r1, r0; mov r0, r5; movs r3, #0; blx r4;
        b pf_lp;
        pf_fin:
        mvn r0, #0; str r0, [r7, #{P_NEXT}]; dmb sy;
        {c('r0', MS_CLOCK)} ldr r0, [r0]; str r0, [sp];
        movs r8, #0;
        pf_wait:
        dmb sy; ldr r0, [r7, #{P_BUSY}]; cmp r0, #0; beq pf_done;
        {c('r0', MS_CLOCK)} ldr r0, [r0]; ldr r1, [sp]; subs r0, r0, r1;
        {c('r1', PAR_TIMEOUT_MS)} cmp r0, r1; blo pf_sleep;
        mov r8, #0x80000000;
        pf_sleep:
        movs r0, #1; {n(RTOS_SLEEP)} b pf_wait;
        pf_done:
        dmb sy; ldr r0, [r7, #{P_DONE}]; orr r0, r0, r8;
        mrc p15, #0, r1, c0, c0, #5; and r1, r1, #3;
        cmp r1, #1; bne pf_done_c0; orr r0, r0, #0x40000000;
        pf_done_c0:
        b pf_out;
        pf_one:
        mov r0, r5; movs r1, #0; mov r2, r6; movs r3, #0; blx r4;
        movs r0, #0;
        pf_out:
        add sp, #12; pop {{r4-r11, pc}};

        par_job:
        {c('r0', job_raw + 63)} bic r0, r0, #63; bx lr;

        par_take:
        add r2, r7, #{P_NEXT};
        pt_lp:
        ldrex r0, [r2]; ldr r1, [r7, #{P_COUNT}]; cmp r0, r1; bhs pt_none;
        ldr r3, [r7, #{P_STEP}]; add r3, r0, r3;
        strex r12, r3, [r2]; cmp r12, #0; bne pt_lp;
        dmb sy;
        cmp r3, r1; it lo; movlo r1, r3;
        bx lr;
        pt_none:
        clrex; dmb sy; mvn r0, #0; bx lr;

        par_worker_cb:
        push {{r4-r8, lr}};
        bl par_job; movs r7, r0; beq pw_out;
        movs r0, #1; str r0, [r7, #{P_BUSY}]; dmb sy;
        pw_lp:
        bl par_take; cmp r0, #0; blt pw_done;
        mov r2, r1; mov r1, r0; ldr r0, [r7, #{P_ARG}];
        movs r3, #1; ldr r4, [r7, #{P_FN}]; blx r4;
        ldr r0, [r7, #{P_DONE}]; adds r0, #1; str r0, [r7, #{P_DONE}];
        b pw_lp;
        pw_done:
        dmb sy; movs r0, #0; str r0, [r7, #{P_BUSY}]; dmb sy;
        pw_out:
        pop {{r4-r8, pc}};

        par_worker_entry:
        bl par_job; add r0, r0, #{P_TASK}; {n(DISPATCH)}
        pw_hold: b pw_hold;

        par_init:
        push {{r4-r6, lr}};
        mov r4, r7;
        ldr r0, [r4, #{P_READY}]; cmp r0, #0; bne pi_out;
        movs r0, #2; str r0, [r4, #{P_READY}];
        add r6, r4, #{P_TASK}; add r5, r4, #{P_CONFIG};
        mov r0, r6; movs r1, #{JOB_BYTES - P_TASK}; {n(ZERO_FILL)}
        movs r0, #{WORKER_CORE}; str r0, [r5];
        movs r0, #{WORKER_PRIORITY}; str r0, [r5, #4];
        movw r0, #{WORKER_STACK}; str r0, [r5, #8];
        {c('r0', int.from_bytes(WORKER_NAME[:4], 'little'))} str r0, [r5, #16];
        {c('r0', int.from_bytes(WORKER_NAME[4:], 'little'))} str r0, [r5, #20];
        add r0, r6, #32; add r1, r5, #16; {n(EVENT_CREATE)}
        ldr r0, [r6, #32]; cmp r0, #0; ble pi_fail;
        adr.w r0, par_worker_cb; adds r0, #1; str r0, [r6, #44];
        movs r0, #1; str r0, [r6, #48];
        mov r0, r6; adr.w r1, par_worker_entry; adds r1, #1; mov r2, r5; {n(TASK_BUILD)}
        cmp r0, #0; bne pi_fail;
        ldr r0, [r6]; cmp r0, #0; ble pi_fail;
        mov r0, r6; {n(TASK_START)}
        cmp r0, #0; bne pi_fail;
        dmb sy; movs r0, #1; str r0, [r4, #{P_READY}];
        pi_out: pop {{r4-r6, pc}};
        pi_fail: str r0, [r4, #{P_RC}]; pop {{r4-r6, pc}};
    ''')
    plan.put(code_addr, assemble(src, code_addr, CODE_BYTES))
    return dict(
        par_for=hex(code_addr | 1),
        job_raw=hex(job_raw),
        worker_core=WORKER_CORE,
        worker_priority=WORKER_PRIORITY,
        worker_stack=WORKER_STACK,
        natives=dict(
            ms_clock=hex(MS_CLOCK),
            rtos_sleep=hex(RTOS_SLEEP),
            zero_fill=hex(ZERO_FILL),
            task_build=hex(TASK_BUILD),
            task_start=hex(TASK_START),
            event_create=hex(EVENT_CREATE),
            event_post=hex(EVENT_POST),
            dispatch=hex(DISPATCH),
        ),
    )
