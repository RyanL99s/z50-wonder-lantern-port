# SPDX-License-Identifier: MIT
"""End-to-end Unicorn ARMv7 simulation tests for minimal Z50 C 2.60 8th-tab menu.

Runs the real EG163026.BIN resident loader + experimental output/z50_card_menu_test/Z50/WL.PATCH
and verifies:
  1. Safe load (S=01, 36 edits, 2 init functions) & WL.SKIP safe mode (S=0F, zero writes)
  2. 8-tab RAM metadata (rows=8x8, 8x52px boxes, control_id=0x12CD, icon_set=8,
     99-entry event table ending at 0x307 with 4 redirected open events -> STAY_DEST 0x3A4)
  3. PAGE_TABLE_LITERAL redirected to 8-entry RAM table with slot[7] = 0x3B0
  4. STORE_SITE clamp (row 7 -> prop 0x3107 = 4 + last_tab_cell=1; row 2 -> 2 + 0)
  5. RESTORE_SITE wrap (restores tab 7 & root cursor 0, pre-populates slots 280..290, NULL guard)
  6. PAGE_GET hook (serves custom root page for (2, 0x3B0), passes stock through)
  7. open_root zeroes root page cursor (+0x16 / +0x18), calls refresh_all & focus draw
  8. Native UTF-16LE text slots (280..290, style 0x75, runtime font[2] override @ 0xC201EF28)
     with ROW_CTRL_FLAGS 0x1209 & stock ROW_RENDER preserved untouched
  9. root_cb[0] wrapper invokes stock setup_cb[0], refreshes slots & binds title/label/value
     widgets to kind 3 via WIDGET_BIND (0 -> 3), with NULL guards and idempotency
 10. cycle_row(+1/-1) wraps cleanly on all 5 rows, updates live RAM & saves 12B WLC2 WL.CFG
 11. Cold-boot reload, corrupt WL.CFG, deferred retry (0->1 / 0->2), dirty retry on EV_MENU_BACK
 12. Build-time font[2] glyph & UTF-16 length guards reject missing CJK chars / >24 code units
 13. AAPCS 8-byte SP alignment across all native calls made by menu stubs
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
    UC_ARM_REG_SP,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_z50_card as bzc  # noqa: E402
import test_z50_card_unicorn as tbase  # noqa: E402
import z50_menu_anchors as ma  # noqa: E402
import z50_menu_min as mm  # noqa: E402

EXPECTED_INITIAL = [
    (280, '微光插件'),
    (281, '日期水印'), (286, '关闭'),
    (282, '暗红夜视'), (287, '关闭'),
    (283, '星光'), (288, '关闭'),
    (284, '噪点'), (289, '关闭'),
    (285, '柔焦'), (290, '关闭'),
    (291, '色彩滤镜'), (292, '关闭'),
]


def _read_utf16z(sim, ptr: int, max_chars: int = 32) -> str:
    units = []
    for i in range(max_chars):
        u, = struct.unpack('<H', sim.uc.mem_read(ptr + i * 2, 2))
        if u == 0:
            break
        units.append(u)
    return bytes(struct.pack(f'<{len(units)}H', *units)).decode('utf-16-le')


def _init_text_slots(sim, buf_base: int = 0xC6200000) -> None:
    for slot in range(263, 293):
        sim.uc.mem_write(mm.TEXT_SLOTS_RAM + slot * 12 + 4, struct.pack('<I', buf_base + (slot - 263) * 0x40))


def _clear_text_slots(sim) -> None:
    for slot in range(263, 293):
        sim.uc.mem_write(mm.TEXT_SLOTS_RAM + slot * 12 + 4, struct.pack('<I', 0))

EG_PATH = ROOT / 'output' / 'z50_card' / 'EG163026.BIN'
REPORT_PATH = ROOT / 'output' / 'z50_card' / 'EG163026.json'
MENU_PATCH_PATH = ROOT / 'output' / 'z50_card_menu_test' / 'Z50' / 'WL.PATCH'
MENU_META_PATH = ROOT / 'output' / 'z50_card_menu_test' / 'Z50' / 'WL.PATCH.json'


def main() -> int:
    eg = EG_PATH.read_bytes()
    report = json.loads(REPORT_PATH.read_text(encoding='utf-8'))
    patch = MENU_PATCH_PATH.read_bytes()
    pmeta = json.loads(MENU_META_PATH.read_text(encoding='utf-8'))
    minfo = pmeta['features']['menu_min']
    link_base = int(pmeta['link_base'], 16)

    passed = 0

    def check(name: str, cond: bool, detail: str = ''):
        nonlocal passed
        if not cond:
            print(f'  [FAIL] {name}: {detail}')
            raise SystemExit(1)
        passed += 1
        print(f'  [PASS] {name}' + (f'  ({detail})' if detail else ''))

    print('=== Z50 C 2.60 Menu-Min v1 Unicorn ARMv7 Tests ===')

    # --- 1. WL.SKIP safe mode leaves stock code & TAB_META_RAM untouched ---
    sim_skip = tbase.Z50Sim(eg, report, {'A:\\Z50\\WL.SKIP': b'', 'A:\\Z50\\WL.PATCH': patch})
    stock_meta = bytes(sim_skip.uc.mem_read(ma.TAB_META_RAM, 28))
    _, log_skip = sim_skip.run_loader_ticks(12)
    check('Safe-mode WL.SKIP (S=0F, TAB_META untouched)',
          'S=0F' in log_skip and bytes(sim_skip.uc.mem_read(ma.TAB_META_RAM, 28)) == stock_meta, log_skip)

    # --- 2. Normal load with menu-min WL.PATCH (no .ON, no WL.CFG) ---
    sim = tbase.Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch})
    cell, log = sim.run_loader_ticks(12)
    tail_base = (cell >> 16) << 16
    delta = tail_base - link_base

    def reloc(h: str) -> int:
        return int(h, 16) + delta

    check('Menu-min patch loads cleanly (S=01, E=36)',
          'S=01' in log and 'E=00000024' in log, log)
    check('ROW_RENDER (0x1041B72C) is NOT hooked (stock bytes preserved)',
          bytes(sim.uc.mem_read(ma.ROW_RENDER, 8)) == bytes.fromhex('2de9ff4f8046806a'))

    # --- 3. Verify 8-tab RAM metadata & event table ---
    flags, geom_p, layout_p, ctrls_p, disp_p, rows, extra = struct.unpack(
        '<7I', sim.uc.mem_read(ma.TAB_META_RAM, 28)
    )
    check('TAB_META_RAM updated to 8x8 rows', rows == ((8 << 16) | 8), hex(rows))
    g_cnt, g_boxes, _, g_vals = struct.unpack('<4I', sim.uc.mem_read(geom_p, 16))
    boxes = [struct.unpack('<4h', sim.uc.mem_read(g_boxes + i * 8, 8)) for i in range(8)]
    check('8-tab geometry uses 8 x 52px rows (0..416 px)',
          g_cnt == 8 and boxes[0] == (0, 0, 64, 52) and boxes[7] == (0, 364, 64, 416), str(boxes[7]))
    c7 = struct.unpack('<7I', sim.uc.mem_read(ctrls_p + 7 * 28, 28))
    check('8th control uses free CID 0x12CD & spare icon set 7',
          c7[5] == 7 and c7[6] == mm.ROOT_CONTROL_ID, f'set={c7[5]} cid={c7[6]:#x}')
    ev_tbl = struct.unpack('<I', sim.uc.mem_read(disp_p + 7 * 4, 4))[0]
    open_root_addr = reloc(minfo['functions']['open_root'])
    redir = []
    term_idx = -1
    for i in range(120):
        ev, fn, pred, dest = struct.unpack('<4I', sim.uc.mem_read(ev_tbl + i * 16, 16))
        if fn == (open_root_addr | 1):
            redir.append((ev, pred, dest))
        if ev == mm.SETUP_TAB_TERMINATOR:
            term_idx = i
            break
    check('8th tab event table copies 99 entries (ends at 0x307) & redirects 4 open events',
          term_idx == 98 and sorted(e for e, _, _ in redir) == list(ma.SETUP_TAB_OPEN_EVENTS)
          and all(pred == 0 and dest == mm.STAY_DEST for _, pred, dest in redir),
          f'term_idx={term_idx} redir={[hex(e) for e, _, _ in redir]}')

    # --- 4. PAGE_TABLE_LITERAL ---
    pt_ptr = struct.unpack('<I', sim.uc.mem_read(ma.PAGE_TABLE_LITERAL, 4))[0]
    pages = struct.unpack('<8H', sim.uc.mem_read(pt_ptr, 16))
    check('PAGE_TABLE redirected with 8th entry = ROOT_PAGE (0x3B0)',
          pages[7] == mm.ROOT_PAGE and pages[:7] == (0x12, 0x28, 0xD1, 0x125, 0x190, 0x2A6, 0x33A),
          str([hex(x) for x in pages]))

    # --- 5. STORE_SITE clamp (row 7 -> prop 0x3107 = 4; row 2 -> 2) ---
    stored = []
    def _mock_prop_set():
        stored.append((sim.uc.reg_read(UC_ARM_REG_R0), sim.uc.reg_read(UC_ARM_REG_R1)))
        sim._ret(0)
    sim.stubs[ma.PROPERTY_SET] = _mock_prop_set
    # Stop right after bl PROPERTY_SET returns at 0x103F8092
    sim.uc.mem_write(0x103F8092, bytes.fromhex('7047'))
    fake_bar = 0xC6100000
    last_cell = reloc(minfo['last_tab_cell'])
    sim.uc.mem_write(fake_bar + 0x16, struct.pack('<HH', 7, 0))
    sim.call_thumb(ma.STORE_SITE, r0=fake_bar)
    lc1 = struct.unpack('<H', sim.uc.mem_read(last_cell, 2))[0]
    check('STORE_SITE clamps row 7 -> Setup tab (4) for prop 0x3107 & sets last_tab_cell=1',
          stored[-1] == (0x3107, 4) and lc1 == 1, f'stored={stored[-1]} last={lc1}')
    sim.uc.mem_write(fake_bar + 0x16, struct.pack('<HH', 2, 0))
    sim.call_thumb(ma.STORE_SITE, r0=fake_bar)
    lc2 = struct.unpack('<H', sim.uc.mem_read(last_cell, 2))[0]
    check('STORE_SITE preserves stock tab 2 & clears last_tab_cell=0',
          stored[-1] == (0x3107, 2) and lc2 == 0, f'stored={stored[-1]} last={lc2}')

    # --- 6. PAGE_GET hook ---
    root_obj = reloc(minfo['root_page_obj'])
    got_root = sim.call_thumb(ma.PAGE_GET, r0=2, r1=mm.ROOT_PAGE)
    check('PAGE_GET(2, 0x3B0) returns custom root page object', got_root == root_obj, hex(got_root))
    # Stock PAGE_GET(2, 1) calls 0xC2011538[2] -> mock table
    sim.uc.mem_write(ma.PAGE_TABLES_RAM + 8, struct.pack('<I', ma.TAB_BAR_RAM - 44))
    got_bar = sim.call_thumb(ma.PAGE_GET, r0=2, r1=1)
    check('PAGE_GET(2, 1) passes through to stock TAB_BAR_RAM (0xC183770C)', got_bar == ma.TAB_BAR_RAM, hex(got_bar))
    got_oob = sim.call_thumb(ma.PAGE_GET, r0=7, r1=0)
    check('PAGE_GET(7, 0) returns 0 (out-of-range)', got_oob == 0, hex(got_oob))

    # --- 7. RESTORE_SITE wrap + P1 (pre-populate slots 280..290 + NULL guard + deferred WL.CFG retry) ---
    # Track AAPCS 8-byte stack alignment across all native calls made by menu stubs.
    sp_misaligned = []
    def _wrap_aapcs(name: str, fn):
        def _w():
            sp = sim.uc.reg_read(UC_ARM_REG_SP)
            if sp % 8 != 0:
                sp_misaligned.append((name, hex(sp)))
            return fn()
        return _w
    for _nm, _addr in (
        ('MEMSET', mm.Z50_MEMSET), ('SET_PATH', mm.Z50_SET_PATH),
        ('OPEN', mm.Z50_OPEN), ('READ', mm.Z50_READ), ('CLOSE', mm.Z50_CLOSE),
        ('FD_WRITE', mm.Z50_FD_WRITE), ('FD_CLOSE', mm.Z50_FD_CLOSE),
    ):
        if _addr in sim.stubs:
            sim.stubs[_addr] = _wrap_aapcs(_nm, sim.stubs[_addr])

    rendered = []
    bad_styles = []
    def _mock_text_utf16():
        s_ptr = sim.uc.reg_read(UC_ARM_REG_R0)
        slot = sim.uc.reg_read(UC_ARM_REG_R1)
        style = sim.uc.reg_read(UC_ARM_REG_R2)
        if style != mm.UNICODE_STYLE:
            bad_styles.append((slot, style))
        # Simulate stock TEXT_UTF16_FN overwriting runtime style byte 0 back to ROM font 0x0F.
        sim.uc.mem_write(mm.RUNTIME_UNICODE_STYLE, b'\x0f\x24\x64\x02')
        rendered.append((slot, _read_utf16z(sim, s_ptr)))
        sim._ret(0)
    sim.stubs[ma.TEXT_UTF16_FN] = _wrap_aapcs('TEXT_UTF16_FN', _mock_text_utf16)

    sim.uc.mem_write(last_cell, struct.pack('<H', 1))
    sim.uc.mem_write(ma.TAB_BAR_RAM + 22, struct.pack('<HH', 4, 3))
    sim.uc.mem_write(root_obj + 22, struct.pack('<HH', 2, 1))
    # Mock RESTORE_RESUME (0x103F8142) to simulate stock restore returning via pop {r4, pc}
    def _mock_restore_resume():
        sp = sim.uc.reg_read(UC_ARM_REG_SP)
        r4, pc = struct.unpack('<II', sim.uc.mem_read(sp, 8))
        sim.uc.reg_write(UC_ARM_REG_SP, sp + 8)
        sim.uc.reg_write(UC_ARM_REG_PC, pc)
    sim.stubs[ma.RESTORE_RESUME] = _mock_restore_resume
    # 7a. When TEXT_SLOTS_RAM[280].ptr == 0 (early boot), refresh_all must safely NO-OP.
    _clear_text_slots(sim)
    rendered.clear()
    sim.call_thumb(ma.RESTORE_SITE)
    bar_row, bar_scr = struct.unpack('<HH', sim.uc.mem_read(ma.TAB_BAR_RAM + 22, 4))
    rt_row, rt_scr = struct.unpack('<HH', sim.uc.mem_read(root_obj + 22, 4))
    check('RESTORE_SITE reopens on tab 7 & root row 0 when last_tab_cell=1 (NULL slot guard safe)',
          (bar_row, bar_scr) == (7, 0) and (rt_row, rt_scr) == (0, 0) and rendered == [],
          f'bar=({bar_row},{bar_scr}) root=({rt_row},{rt_scr}) rendered={len(rendered)}')

    # 7b. Initialize TEXT_SLOTS_RAM[280..290].ptr as 0x10411702 does; even with last_tab_cell=0,
    #     opening MENU (RESTORE_SITE) must pre-populate UTF-16LE slots 280..290 & set font[2]!
    _init_text_slots(sim)
    sim.uc.mem_write(last_cell, struct.pack('<H', 0))
    rendered.clear()
    sim.call_thumb(ma.RESTORE_SITE)
    rt_font = sim.uc.mem_read(mm.RUNTIME_UNICODE_STYLE, 1)[0]
    check('RESTORE_SITE pre-populates UTF-16 slots 280..290 (style 0x75, font[2]=2)',
          rendered == EXPECTED_INITIAL and not bad_styles and rt_font == mm.HANS_FONT,
          f'font={rt_font} bad_styles={bad_styles} rendered={rendered}')

    # --- 8. Verify native 0x1209 row controls & open_root populates UTF-16 text slots 280..290 ---
    or_redraw = []
    or_focus = []
    sim.stubs[mm.PAGE_SHOW_REDRAW] = _wrap_aapcs('PAGE_SHOW_REDRAW', lambda: (
        or_redraw.append((sim.uc.reg_read(UC_ARM_REG_R0), sim.uc.reg_read(UC_ARM_REG_R1))),
        sim._ret(0),
    ))
    sim.stubs[mm.CTRL_FOCUS_DRAW] = _wrap_aapcs('CTRL_FOCUS_DRAW', lambda: (
        or_focus.append((sim.uc.reg_read(UC_ARM_REG_R0), sim.uc.reg_read(UC_ARM_REG_R1))),
        sim._ret(0),
    ))
    rm_ptr = struct.unpack('<I', sim.uc.mem_read(root_obj + 40, 4))[0]
    rc_ptr = struct.unpack('<I', sim.uc.mem_read(rm_ptr + 12, 4))[0]
    c_row0 = struct.unpack('<7I', sim.uc.mem_read(rc_ptr, 28))
    c_row4 = struct.unpack('<7I', sim.uc.mem_read(rc_ptr + 4 * 28, 28))
    c_row5 = struct.unpack('<7I', sim.uc.mem_read(rc_ptr + 5 * 28, 28))
    check('Root row controls keep flags 0x1209 (so value widgets are built) & slots 281..292',
          c_row0[0] == 281 and c_row0[4] == 0x1209 and c_row0[5] == 286 and c_row0[6] == 0x12CE
          and c_row4[0] == 285 and c_row4[4] == 0x1209 and c_row4[5] == 290 and c_row4[6] == 0x12D2
          and c_row5[0] == 291 and c_row5[4] == 0x1209 and c_row5[5] == 292 and c_row5[6] == 0x12D3,
          f'r0={c_row0} r5={c_row5}')

    sim.uc.mem_write(root_obj + 0x16, struct.pack('<HH', 2, 1))
    rendered.clear()
    rc_or = sim.call_thumb(open_root_addr)
    check('open_root zeroes cursor, redraws & focuses CID 0x12CE, returns 0',
          rc_or == 0 and struct.unpack('<HH', sim.uc.mem_read(root_obj + 0x16, 4)) == (0, 0)
          and or_redraw == [(2, mm.ROOT_PAGE)] and or_focus == [(root_obj, mm.ROW_CONTROL_IDS[0])])
    check('open_root writes UTF-16 title (280) + 6 labels + 6 values (281..292)',
          rendered == EXPECTED_INITIAL and minfo['version'] == 'min-v1-zh-hans', str(rendered))

    # --- 9. root_cb[0] wrapper: setup_cb0, NULL guards, kind 1/2/6 -> 0 -> 3 bind & idempotency ---
    cf = minfo['chinese_font']
    setup_cb0_addr = int(cf['setup_cb0'], 16) & ~1
    rcb_tbl = reloc(minfo['root_cb'])
    rcb0_ptr = struct.unpack('<I', sim.uc.mem_read(rcb_tbl, 4))[0]
    rcb0_expected = reloc(minfo['functions']['root_cb0_wrap']) | 1
    cb0_calls = []
    bind_calls = []
    find_calls = []
    layer_calls = []
    val_calls = []
    fake_title_w = 0xC6300000
    fake_lbl_ws = [0xC6300100 + i * 0x40 for i in range(6)]
    fake_val_ws = [0xC6300300 + i * 0x40 for i in range(6)]
    fake_objc = 0xC6300800
    fake_wcont = 0xC6300900
    sim.uc.mem_write(fake_wcont + 8, struct.pack('<II', 0xC6300A00, 0xC6300B00))
    sim.uc.mem_write(fake_title_w + 8, struct.pack('<II', 0x254, 6))  # stock title kind=6
    for i in range(6):
        sim.uc.mem_write(fake_lbl_ws[i] + 8, struct.pack('<II', mm.LABEL_SLOTS[i], 2))
        sim.uc.mem_write(fake_val_ws[i] + 8, struct.pack('<II', mm.VALUE_SLOTS[i], 2))
    sim.stubs[setup_cb0_addr] = _wrap_aapcs('setup_cb0', lambda: (
        cb0_calls.append(sim.uc.reg_read(UC_ARM_REG_R0)), sim._ret(0x42)
    ))
    def _mock_wfind():
        wid = sim.uc.reg_read(UC_ARM_REG_R0)
        find_calls.append((wid, sim.uc.reg_read(UC_ARM_REG_R1)))
        sim._ret(fake_title_w if wid == mm.TITLE_WIDGET_ID else 0)
    def _mock_wlayer():
        r = sim.uc.reg_read(UC_ARM_REG_R2)
        layer_calls.append(r)
        sim._ret(fake_lbl_ws[r] if r < 6 else 0)
    def _mock_wval():
        r = sim.uc.reg_read(UC_ARM_REG_R1)
        val_calls.append(r)
        sim._ret(fake_val_ws[r] if r < 6 else 0)
    def _mock_wbind():
        w = sim.uc.reg_read(UC_ARM_REG_R0)
        sl = sim.uc.reg_read(UC_ARM_REG_R1)
        kd = sim.uc.reg_read(UC_ARM_REG_R2)
        bind_calls.append((w, sl, kd))
        sim.uc.mem_write(w + 8, struct.pack('<II', sl, kd))
        sim._ret(1)
    sim.stubs[ma.WIDGET_FIND] = _wrap_aapcs('WIDGET_FIND', _mock_wfind)
    sim.stubs[ma.WIDGET_LAYER_GET] = _wrap_aapcs('WIDGET_LAYER_GET', _mock_wlayer)
    sim.stubs[ma.WIDGET_VALUE_GET] = _wrap_aapcs('WIDGET_VALUE_GET', _mock_wval)
    sim.stubs[ma.WIDGET_BIND] = _wrap_aapcs('WIDGET_BIND', _mock_wbind)

    # 9a. NULL obj_c/widgets safe no-op, while re-applying font[2] after stock reset & preserving setup_cb0 r0
    sim.uc.mem_write(mm.RUNTIME_UNICODE_STYLE, b'\x0f\x24\x64\x02')
    sim.uc.mem_write(root_obj + 12, struct.pack('<I', 0))
    sim.uc.mem_write(root_obj + 36, struct.pack('<I', 0))
    rc_cb0a = sim.call_thumb(rcb0_ptr & ~1, r0=root_obj)
    check('root_cb[0] guards NULL widget containers, preserves r0 & re-applies font[2]=2',
          rcb0_ptr == rcb0_expected and cb0_calls == [root_obj] and rc_cb0a == 0x42
          and not find_calls and not layer_calls and not val_calls and not bind_calls
          and sim.uc.mem_read(mm.RUNTIME_UNICODE_STYLE, 1)[0] == mm.HANS_FONT,
          f'cb0={cb0_calls} rc={rc_cb0a:#x} bind={len(bind_calls)}')

    # 9b. Populated widgets: all 13 transition (0, 0) -> (slot, 3) & still preserves setup_cb0 r0
    sim.uc.mem_write(root_obj + 12, struct.pack('<I', fake_objc))
    sim.uc.mem_write(root_obj + 36, struct.pack('<I', fake_wcont))
    rc_cb0b = sim.call_thumb(rcb0_ptr & ~1, r0=root_obj)
    expected_binds = []
    for w, sl in [(fake_title_w, 280)] + list(zip(fake_lbl_ws, mm.LABEL_SLOTS)) + list(zip(fake_val_ws, mm.VALUE_SLOTS)):
        expected_binds.append((w, 0, 0))
        expected_binds.append((w, sl, 3))
    check('root_cb[0] binds title + 6 labels + 6 values to UTF-16 kind 3 via 0->3 (r0 preserved)',
          bind_calls == expected_binds and find_calls == [(mm.TITLE_WIDGET_ID, fake_objc)] and rc_cb0b == 0x42,
          f'binds={len(bind_calls)} rc={rc_cb0b:#x}')

    # 9c. Idempotent re-entry: already kind=3 with matching slot -> 0 extra binds
    bind_calls.clear()
    sim.call_thumb(rcb0_ptr & ~1, r0=root_obj)
    check('root_cb[0] skips redundant WIDGET_BIND once widgets match kind=3 & slot',
          bind_calls == [], f'extra={len(bind_calls)}')

    # 9d. Non-root page passed to root_cb[0]: only forwards setup_cb0
    cb0_calls.clear(); rendered.clear()
    sim.call_thumb(rcb0_ptr & ~1, r0=ma.TAB_BAR_RAM)
    check('root_cb[0] ignores non-root page after setup_cb0',
          cb0_calls == [ma.TAB_BAR_RAM] and rendered == [] and bind_calls == [])

    # --- 10. cycle_row(+1/-1) live updates, wrap-around & WL.CFG (WLC2, 12 B) save ---
    cycle_fn = reloc(minfo['functions']['cycle_row'])
    mode_addrs_rel = tuple(reloc(x) for x in minfo['mode_addrs'])

    def _modes():
        return tuple(struct.unpack('<I', sim.uc.mem_read(a, 4))[0] for a in mode_addrs_rel)

    # Row 0: 0 -> 1 -> 2 -> 0 -> 2 (wrap both ways)
    r0a = sim.call_thumb(cycle_fn, r0=0, r1=1)
    r0b = sim.call_thumb(cycle_fn, r0=0, r1=1)
    r0c = sim.call_thumb(cycle_fn, r0=0, r1=1)
    r0d = sim.call_thumb(cycle_fn, r0=0, r1=-1)
    check('cycle_row(Date Stamp) wraps 0->1->2->0->2', (r0a, r0b, r0c, r0d) == (1, 2, 0, 2))
    # Row 1: 0 -> 3; Row 2: 0 -> 1; Row 3 (Film Grain): 0 -> 3; Row 4 (Soft Focus): 0 -> 2
    for _ in range(3):
        sim.call_thumb(cycle_fn, r0=1, r1=1)
    sim.call_thumb(cycle_fn, r0=2, r1=1)
    for _ in range(3):
        sim.call_thumb(cycle_fn, r0=3, r1=1)
    sim.call_thumb(cycle_fn, r0=4, r1=1)
    sim.call_thumb(cycle_fn, r0=4, r1=1)
    cfg_bytes = bytes(sim.vfs.get('A:\\Z50\\WL.CFG', b''))
    check('cycle_row updates live mode words & saves 12B WLC2 WL.CFG',
          _modes() == (2, 3, 1, 3, 2, 0)
          and cfg_bytes == struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 2, 3, 1, 3, 2, 0, 0, 0),
          f'modes={_modes()} cfg={cfg_bytes.hex()}')

    # Confirm refresh_all reflects new live values in native text slots
    rendered.clear()
    sim.call_thumb(reloc(minfo['functions']['refresh_all']))
    check('refresh_all writes updated UTF-16 values (日期+时间, 1/15秒, 噪点=3, 柔焦=2, 色彩滤镜=关闭)',
          (286, '日期+时间') in rendered and (287, '3') in rendered
          and (288, '1/15秒') in rendered and (289, '3') in rendered
          and (290, '2') in rendered and (292, '关闭') in rendered,
          str(rendered))

    # --- 11. Cold-boot reload: WL.CFG overrides .ON defaults ---
    sim_re = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\STAMP.ON': b'1',
        'A:\\Z50\\REDNIGHT.ON': b'1',
        'A:\\Z50\\STAR.ON': b'3',
        'A:\\Z50\\GRAIN.ON': b'1',
        'A:\\Z50\\SOFT.ON': b'1',
        'A:\\Z50\\WL.CFG': cfg_bytes,
    })
    cell_re, log_re = sim_re.run_loader_ticks(12)
    d_re = ((cell_re >> 16) << 16) - link_base
    modes_re = tuple(
        struct.unpack('<I', sim_re.uc.mem_read(int(x, 16) + d_re, 4))[0]
        for x in minfo['mode_addrs']
    )
    check('Boot reload applies WL.CFG (2,3,1,3,2,0) over .ON defaults (1,1,3,1,1,0)',
          'S=01' in log_re and modes_re == (2, 3, 1, 3, 2, 0), f'modes={modes_re}')

    # --- 12. Corrupt WL.CFG leaves .ON defaults untouched ---
    sim_bad = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\STAMP.ON': b'1',
        'A:\\Z50\\REDNIGHT.ON': b'2',
        'A:\\Z50\\STAR.ON': b'2',
        'A:\\Z50\\GRAIN.ON': b'2',
        'A:\\Z50\\SOFT.ON': b'1',
        'A:\\Z50\\WL.CFG': b'BAD!\x02\x03\x01\x03\x02\x00\x00\x00',
    })
    cell_b, log_b = sim_bad.run_loader_ticks(12)
    d_b = ((cell_b >> 16) << 16) - link_base
    modes_b = tuple(
        struct.unpack('<I', sim_bad.uc.mem_read(int(x, 16) + d_b, 4))[0]
        for x in minfo['mode_addrs']
    )
    check('Corrupt WL.CFG (BAD!) ignored; .ON defaults (1,2,2,2,1,0) preserved',
          'S=01' in log_b and modes_b == (1, 2, 2, 2, 1, 0), f'modes={modes_b}')

    # --- 13. ROUTE_FN hook: interactive key events & stock passthrough ---
    # Fresh instance at (0,0,0) to verify Left/Right/OK/Sub-OK/Touch-UP via real ROUTE_FN entry
    sim_rt = tbase.Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch})
    cell_rt, log_rt = sim_rt.run_loader_ticks(12)
    d_rt = ((cell_rt >> 16) << 16) - link_base
    rt_root = int(minfo['root_page_obj'], 16) + d_rt
    rt_modes_a = [int(x, 16) + d_rt for x in minfo['mode_addrs']]
    rt_disp = int(minfo['root_dispatch'], 16) + d_rt
    rt_ev = int(minfo['root_ev_tbl'], 16) + d_rt

    def _rt_modes():
        return tuple(struct.unpack('<I', sim_rt.uc.mem_read(a, 4))[0] for a in rt_modes_a)

    # Verify root_meta.dispatch points to valid 6-row event table ending at 0x307
    dp6 = struct.unpack('<6I', sim_rt.uc.mem_read(rt_disp, 24))
    ev_last = struct.unpack('<I', sim_rt.uc.mem_read(rt_ev + 10 * 16, 4))[0]
    check('root_meta.dispatch populated (6 rows, terminator 0x307)',
          dp6 == (rt_ev,) * 6 and ev_last == mm.SETUP_TAB_TERMINATOR, hex(ev_last))

    # Mock stock redraw helpers to prove instant LCD refresh is invoked with exact ABI
    redraw_calls = []
    focus_calls = []
    sim_rt.stubs[ma.TEXT_UTF16_FN] = lambda: sim_rt._ret(0)
    sim_rt.stubs[mm.PAGE_SHOW_REDRAW] = lambda: (
        redraw_calls.append((sim_rt.uc.reg_read(UC_ARM_REG_R0), sim_rt.uc.reg_read(UC_ARM_REG_R1))),
        sim_rt._ret(0),
    )
    sim_rt.stubs[mm.CTRL_FOCUS_DRAW] = lambda: (
        focus_calls.append((sim_rt.uc.reg_read(UC_ARM_REG_R0), sim_rt.uc.reg_read(UC_ARM_REG_R1))),
        sim_rt._ret(0),
    )

    # Z30-style PICKER_PAGE (0x3B1) interaction tests
    _init_text_slots(sim_rt)
    rt_picker = int(minfo['picker_page_obj'], 16) + d_rt
    pk_rendered = {}
    sim_rt.stubs[ma.TEXT_UTF16_FN] = lambda: (
        pk_rendered.__setitem__(sim_rt.uc.reg_read(UC_ARM_REG_R1), _read_utf16z(sim_rt, sim_rt.uc.reg_read(UC_ARM_REG_R0))),
        sim_rt._ret(0),
    )

    # Row 0 (Date Stamp, 3 options): Right opens picker, Down->1, OK commits 1 & returns to ROOT_PAGE
    sim_rt.uc.mem_write(rt_root + 0x16, struct.pack('<HH', 0, 0))
    rc_open = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_RIGHT)
    pk_scr, pk_scrl = struct.unpack('<HH', sim_rt.uc.mem_read(rt_picker + 0x16, 4))
    rc_dn = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_DOWN)
    rc_ok = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_OK)
    cfg_after_ok = bytes(sim_rt.vfs.get('A:\\Z50\\WL.CFG', b''))
    expected_cfg1 = struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 1, 0, 0, 0, 0, 0, 0, 0)
    check('ROOT Right/OK opens PICKER_PAGE with * mark; Down+OK commits, saves WLC2 WL.CFG & returns to ROOT_PAGE',
          (rc_open, rc_dn, rc_ok) == (mm.PICKER_PAGE, mm.STAY_DEST, mm.ROOT_PAGE)
          and (pk_scr, pk_scrl) == (0, 0)
          and pk_rendered.get(263) == '日期水印'
          and pk_rendered.get(264) == '关闭' and pk_rendered.get(272) == '*'
          and _rt_modes()[0] == 1 and cfg_after_ok == expected_cfg1
          and redraw_calls[-2:] == [(2, ma.TAB_BAR_PAGE_INDEX), (2, mm.ROOT_PAGE)]
          and focus_calls[-1] == (rt_root, mm.ROW_CONTROL_IDS[0]),
          f'modes={_rt_modes()} redraw_tail={redraw_calls[-2:]} pk={pk_rendered.get(263)}/{pk_rendered.get(264)}/{pk_rendered.get(272)}')

    # Cancel on PICKER_PAGE via Left & EV_MENU_BACK leaves value unchanged
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_OK_BTN)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_DOWN)
    rc_can1 = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_LEFT)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_SUB_OK)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_DOWN)
    rc_can2 = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_MENU_BACK)
    check('PICKER_PAGE Left & MENU_BACK cancel without modifying value & return to ROOT_PAGE',
          (rc_can1, rc_can2) == (mm.ROOT_PAGE, mm.ROOT_PAGE) and _rt_modes()[0] == 1,
          f'modes={_rt_modes()}')

    # Row 4 (cursor = screen 3 + scroll 1 = 4, Soft Focus): OK opens picker, Up wraps 0->3, OK commits 3
    redraw_calls.clear(); focus_calls.clear()
    sim_rt.uc.mem_write(rt_root + 0x16, struct.pack('<HH', 3, 1))
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_OK_BTN)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_UP)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_OK)
    rt_cfg = bytes(sim_rt.vfs.get('A:\\Z50\\WL.CFG', b''))
    check('ROOT screen+scroll cursor opens Soft Focus picker, Up wraps 0->3, OK saves & focuses CID 0x12D2',
          _rt_modes() == (1, 0, 0, 0, 3, 0)
          and rt_cfg == struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 1, 0, 0, 0, 3, 0, 0, 0)
          and redraw_calls[-1] == (2, mm.ROOT_PAGE) and focus_calls[-1] == (rt_root, mm.ROW_CONTROL_IDS[4]),
          f'modes={_rt_modes()} cfg={rt_cfg.hex()}')

    # Row 5 (色彩滤镜, 9 options): verify 8->9 scrolling flips to page 1 (8:夜景) and wraps back to 0 (关闭)
    sim_rt.uc.mem_write(rt_root + 0x16, struct.pack('<HH', 5, 0))
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_OK)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_UP)  # wrap 0 -> 8 (scroll=8, screen=0)
    lut_scr, lut_scrl = struct.unpack('<HH', sim_rt.uc.mem_read(rt_picker + 0x16, 4))
    p1_lbl0 = pk_rendered.get(264)
    p1_lbl1 = pk_rendered.get(265)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_DOWN)  # wrap 8 -> 0 (scroll=0, screen=0)
    lut_scr0, lut_scrl0 = struct.unpack('<HH', sim_rt.uc.mem_read(rt_picker + 0x16, 4))
    p0_lbl0 = pk_rendered.get(264)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_LEFT)
    check('9-option LUT picker scrolls cleanly 0->8 (8:夜景, empty slots cleared) and wraps 8->0 (关闭)',
          (lut_scr, lut_scrl) == (0, 8) and p1_lbl0 == '8:夜景' and p1_lbl1 == ''
          and (lut_scr0, lut_scrl0) == (0, 0) and p0_lbl0 == '关闭',
          f'p1=({lut_scr},{lut_scrl},{p1_lbl0!r},{p1_lbl1!r}) p0=({lut_scr0},{lut_scrl0},{p0_lbl0!r})')

    # Layout terminators + parent root_cb0_wrap must NOT overwrite subpage title while PICKER_PAGE is active
    r_meta = struct.unpack('<I', sim_rt.uc.mem_read(rt_root + 40, 4))[0]
    r_layout = struct.unpack('<I', sim_rt.uc.mem_read(r_meta + 8, 4))[0]
    p_meta = struct.unpack('<I', sim_rt.uc.mem_read(rt_picker + 40, 4))[0]
    p_layout = struct.unpack('<I', sim_rt.uc.mem_read(p_meta + 8, 4))[0]
    r_term_ok = bytes(sim_rt.uc.mem_read(r_layout + 32, 32)) == bytes(32)
    p_term_ok = bytes(sim_rt.uc.mem_read(p_layout + 32, 32)) == bytes(32)
    # Check 0x1041C992 path: open row 5 picker, invoke root_cb0_wrap(root), ensure slots 263 & 280 stay '色彩滤镜'
    sim_rt.uc.mem_write(rt_root + 0x16, struct.pack('<HH', 5, 0))
    pk_rendered.clear()
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_OK)
    title_open_263, title_open_280 = pk_rendered.get(263), pk_rendered.get(280)
    _setup_p_rom = 0x11D0D614 + (0xC183BBA0 - 0xC1800000)
    _rt_root_cb0 = struct.unpack('<I', sim_rt.uc.mem_read(rt_root + 16, 4))[0]
    _rt_root_cb0_fn = struct.unpack('<I', sim_rt.uc.mem_read(_rt_root_cb0, 4))[0] & ~1
    _eg_im = bzc.Z50StockImage((ROOT / 'firmware' / 'z50_unpacked' / 'eg1630_026000.bi').read_bytes())
    _scb_rom = _eg_im.words(_setup_p_rom + 16, 1)[0]
    _scb0 = _eg_im.words(_scb_rom, 1)[0] & ~1
    sim_rt.stubs[_scb0] = lambda: sim_rt._ret(0)
    sim_rt.call_thumb(_rt_root_cb0_fn, r0=rt_root)
    title_after_parent_cb0 = (pk_rendered.get(263), pk_rendered.get(280))
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_LEFT)
    title_after_close_280 = pk_rendered.get(280)
    sim_rt.call_thumb(_rt_root_cb0_fn, r0=rt_root)
    check('Layout terminators present & root_cb0_wrap skips title clobber while PICKER_PAGE is active',
          r_term_ok and p_term_ok
          and (title_open_263, title_open_280) == ('色彩滤镜', '色彩滤镜')
          and title_after_parent_cb0 == ('色彩滤镜', '色彩滤镜')
          and title_after_close_280 == '微光插件',
          f'term=({r_term_ok},{p_term_ok}) open=({title_open_263!r},{title_open_280!r}) after_cb0={title_after_parent_cb0} close={title_after_close_280!r}')

    # PAGE_GET serves PICKER_PAGE (2, 0x3B1)
    pg_pk = sim_rt.call_thumb(ma.PAGE_GET, r0=2, r1=mm.PICKER_PAGE)
    check('PAGE_GET(2, 0x3B1) returns shared PICKER_PAGE object', pg_pk == rt_picker, hex(pg_pk))

    # EV_LEFT on ROOT_PAGE redraws TAB_BAR, focuses tab 7 (0x12CD) & returns BACK_DEST (0x3A5)
    redraw_calls.clear(); focus_calls.clear()
    rc_back_tab = sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_LEFT)
    check('ROOT_PAGE EV_LEFT redraws TAB_BAR, focuses 0x12CD & returns BACK_DEST (0x3A5)',
          rc_back_tab == mm.BACK_DEST
          and redraw_calls == [(2, ma.TAB_BAR_PAGE_INDEX)]
          and focus_calls == [(ma.TAB_BAR_RAM, mm.ROOT_CONTROL_ID)],
          f'rc={rc_back_tab:#x} redraw={redraw_calls} focus={focus_calls}')

    # Stock passthrough on ROUTE_FN (non-root page AND Up event on root page)
    pass_hits = []
    def _mock_route_resume():
        pass_hits.append((sim_rt.uc.reg_read(UC_ARM_REG_R0), sim_rt.uc.reg_read(UC_ARM_REG_R1)))
        sp = sim_rt.uc.reg_read(UC_ARM_REG_SP)
        regs = struct.unpack('<8I', sim_rt.uc.mem_read(sp, 32))  # push.w {r4-r8,sb,sl,lr}
        sim_rt.uc.reg_write(UC_ARM_REG_SP, sp + 32)
        sim_rt.uc.reg_write(UC_ARM_REG_R0, 0x3A4)
        sim_rt.uc.reg_write(UC_ARM_REG_PC, regs[7])
    sim_rt.stubs[mm.ROUTE_RESUME] = _mock_route_resume
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_UP)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=ma.TAB_BAR_RAM, r1=mm.EV_OK)
    check('ROUTE_FN passes Up on root & OK on tab bar transparently to stock',
          pass_hits == [(rt_root, mm.EV_UP), (ma.TAB_BAR_RAM, mm.EV_OK)], str(pass_hits))

    # --- 14. Deferred WL.CFG retry on MENU open (simulates SD not ready at boot) ---
    # Boot without WL.CFG -> cfg_loaded == 0
    sim_def = tbase.Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch, 'A:\\Z50\\STAMP.ON': b'1'})
    cell_d, log_d = sim_def.run_loader_ticks(12)
    d_def = ((cell_d >> 16) << 16) - link_base
    cfg_flag_d = int(minfo['cfg_loaded_cell'], 16) + d_def
    modes_d_addr = [int(x, 16) + d_def for x in minfo['mode_addrs']]
    def _d_modes():
        return tuple(struct.unpack('<I', sim_def.uc.mem_read(a, 4))[0] for a in modes_d_addr)
    check('Boot without WL.CFG leaves cfg_loaded=0 & keeps .ON default (1,0,0,0,0,0)',
          struct.unpack('<I', sim_def.uc.mem_read(cfg_flag_d, 4))[0] == 0
          and _d_modes() == (1, 0, 0, 0, 0, 0),
          f'flag={struct.unpack("<I", sim_def.uc.mem_read(cfg_flag_d, 4))[0]} modes={_d_modes()}')
    # Now SD mounts with WL.CFG (2,3,1,3,2,0); opening MENU (RESTORE_SITE) retries load_cfg()!
    sim_def.vfs['A:\\Z50\\WL.CFG'] = bytearray(struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 2, 3, 1, 3, 2, 0, 0, 0))
    _init_text_slots(sim_def)
    def_rendered = []
    sim_def.stubs[ma.TEXT_UTF16_FN] = lambda: (
        def_rendered.append((sim_def.uc.reg_read(UC_ARM_REG_R1), _read_utf16z(sim_def, sim_def.uc.reg_read(UC_ARM_REG_R0)))),
        sim_def._ret(0),
    )
    def _mock_restore_resume_d():
        sp = sim_def.uc.reg_read(UC_ARM_REG_SP)
        r4, pc = struct.unpack('<II', sim_def.uc.mem_read(sp, 8))
        sim_def.uc.reg_write(UC_ARM_REG_SP, sp + 8)
        sim_def.uc.reg_write(UC_ARM_REG_PC, pc)
    sim_def.stubs[ma.RESTORE_RESUME] = _mock_restore_resume_d
    sim_def.call_thumb(ma.RESTORE_SITE)
    check('RESTORE_SITE retries load_cfg() when cfg_loaded=0, sets cfg_loaded=1 & renders loaded UTF-16 values',
          struct.unpack('<I', sim_def.uc.mem_read(cfg_flag_d, 4))[0] == 1
          and _d_modes() == (2, 3, 1, 3, 2, 0)
          and (286, '日期+时间') in def_rendered and (289, '3') in def_rendered,
          f'modes={_d_modes()} rendered={def_rendered}')
    # Once cfg_loaded=1, changing WL.CFG on disk must NOT overwrite live in-session values on MENU reopen
    sim_def.vfs['A:\\Z50\\WL.CFG'] = bytearray(struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 0, 0, 0, 0, 0, 0, 0, 0))
    sim_def.call_thumb(ma.RESTORE_SITE)
    check('RESTORE_SITE skips load_cfg() once cfg_loaded=1 (never overwrites live edits)',
          _d_modes() == (2, 3, 1, 3, 2, 0), f'modes={_d_modes()}')

    # --- 15. Missing WL.CFG retry transitions 0 -> 2 (no repeated SD OPEN on later MENU presses) ---
    sim_miss = tbase.Z50Sim(eg, report, {'A:\\Z50\\WL.PATCH': patch})
    cell_m, _ = sim_miss.run_loader_ticks(12)
    d_m = ((cell_m >> 16) << 16) - link_base
    cfg_flag_m = int(minfo['cfg_loaded_cell'], 16) + d_m
    open_cnt = [0]
    _orig_open_m = sim_miss.stubs[mm.Z50_OPEN]
    def _cnt_open_m():
        open_cnt[0] += 1
        return _orig_open_m()
    sim_miss.stubs[mm.Z50_OPEN] = _cnt_open_m
    _init_text_slots(sim_miss)
    sim_miss.stubs[ma.TEXT_UTF16_FN] = lambda: sim_miss._ret(0)
    def _mock_rr_m():
        sp = sim_miss.uc.reg_read(UC_ARM_REG_SP)
        _, pc = struct.unpack('<II', sim_miss.uc.mem_read(sp, 8))
        sim_miss.uc.reg_write(UC_ARM_REG_SP, sp + 8)
        sim_miss.uc.reg_write(UC_ARM_REG_PC, pc)
    sim_miss.stubs[ma.RESTORE_RESUME] = _mock_rr_m
    sim_miss.call_thumb(ma.RESTORE_SITE)
    first_opens = open_cnt[0]
    sim_miss.call_thumb(ma.RESTORE_SITE)
    check('Missing WL.CFG retries once (cfg_loaded=2) and skips SD OPEN on subsequent MENU opens',
          struct.unpack('<I', sim_miss.uc.mem_read(cfg_flag_m, 4))[0] == 2
          and first_opens == 1 and open_cnt[0] == 1,
          f'flag={struct.unpack("<I", sim_miss.uc.mem_read(cfg_flag_m, 4))[0]} opens={first_opens}->{open_cnt[0]}')

    # --- 16. Failed save_cfg sets save_ok=0 & cfg_dirty=1, retried on EV_MENU_BACK ---
    save_ok_rt = int(minfo['save_ok_cell'], 16) + d_rt
    dirty_rt = int(minfo['cfg_dirty_cell'], 16) + d_rt
    _orig_open_rt = sim_rt.stubs[mm.Z50_OPEN]
    sim_rt.stubs[mm.Z50_OPEN] = lambda: sim_rt._ret(0x04000001)  # simulate SD write error
    sim_rt.uc.mem_write(rt_root + 0x16, struct.pack('<HH', 0, 0))
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_RIGHT)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_DOWN)
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_picker, r1=mm.EV_OK)
    s_ok_fail = struct.unpack('<I', sim_rt.uc.mem_read(save_ok_rt, 4))[0]
    d_fail = struct.unpack('<I', sim_rt.uc.mem_read(dirty_rt, 4))[0]
    # Now SD recovers; EV_MENU_BACK retries save_cfg and passes event to stock ROUTE_RESUME
    sim_rt.stubs[mm.Z50_OPEN] = _orig_open_rt
    pass_hits.clear()
    sim_rt.call_thumb(ma.ROUTE_FN, r0=rt_root, r1=mm.EV_MENU_BACK)
    s_ok_rec = struct.unpack('<I', sim_rt.uc.mem_read(save_ok_rt, 4))[0]
    d_rec = struct.unpack('<I', sim_rt.uc.mem_read(dirty_rt, 4))[0]
    check('Failed save_cfg sets save_ok=0 & dirty=1; EV_MENU_BACK retries & clears dirty',
          (s_ok_fail, d_fail) == (0, 1) and (s_ok_rec, d_rec) == (1, 0)
          and pass_hits == [(rt_root, mm.EV_MENU_BACK)],
          f'fail=({s_ok_fail},{d_fail}) rec=({s_ok_rec},{d_rec})')

    # --- 16b. save_cfg must also report failure on Z50_FD_WRITE < 0 or Z50_CLOSE != Z50_FS_OK ---
    save_fn = reloc(minfo['functions']['save_cfg'])
    _orig_fdw = sim_rt.stubs[mm.Z50_FD_WRITE]
    _orig_cls = sim_rt.stubs[mm.Z50_CLOSE]
    def _mock_fdw_neg():
        out_p = sim_rt.uc.reg_read(UC_ARM_REG_R3)
        if out_p:
            sim_rt.uc.mem_write(out_p, struct.pack('<I', mm.CFG_SIZE))
        sim_rt._ret(0xFFFFFFFF)  # negative raw FD error
    sim_rt.stubs[mm.Z50_FD_WRITE] = _mock_fdw_neg
    rc_fdw_fail = sim_rt.call_thumb(save_fn)
    sim_rt.stubs[mm.Z50_FD_WRITE] = _orig_fdw
    sim_rt.stubs[mm.Z50_CLOSE] = lambda: (sim_rt._close(), sim_rt._ret(0x04000001))[1]
    rc_cls_fail = sim_rt.call_thumb(save_fn)
    sim_rt.stubs[mm.Z50_CLOSE] = _orig_cls
    check('save_cfg rejects Z50_FD_WRITE < 0 and Z50_CLOSE != Z50_FS_OK',
          rc_fdw_fail == 0 and rc_cls_fail == 0,
          f'fdw={rc_fdw_fail} cls={rc_cls_fail}')

    # --- 17. Build-time font[2] glyph coverage & UTF-16 length guards ---
    im_stock = bzc.Z50StockImage(bzc.Z50_EG_PATH.read_bytes())
    glyph_ok = False
    try:
        mm._verify_font_glyphs(im_stock, ['胶颗粒'], mm.HANS_FONT)
    except ValueError:
        glyph_ok = True
    len_ok = False
    try:
        mm._utf16_z('一' * 25)
    except ValueError:
        len_ok = True
    check('Build-time guards reject missing font[2] glyphs & strings >24 UTF-16 units',
          glyph_ok and len_ok, f'glyph_ok={glyph_ok} len_ok={len_ok}')

    # --- 18. AAPCS 8-byte stack alignment check across all native calls in menu stubs ---
    check('All native calls inside menu stubs are AAPCS 8-byte SP aligned',
          len(sp_misaligned) == 0, f'misaligned={sp_misaligned}')

    # --- 19. Photo LUT (Row 5: 色彩滤镜) 8-slot switching, buffer reuse, fallback, safety & boot reload ---
    def _make_wl3l(fill_byte: int) -> bytes:
        return struct.pack('<IHH', mm.WL3L_MAGIC, 17, 0) + bytes([fill_byte]) * (17 * 17 * 17 * 3)

    lut1 = _make_wl3l(0x11)
    lut2 = _make_wl3l(0x22)
    lut4_bad = struct.pack('<IHH', 0x58585858, 17, 0) + bytes(17 * 17 * 17 * 3)
    sim_lut = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\LUT01.BIN': lut1,
        'A:\\Z50\\LUT02.BIN': lut2,
        'A:\\Z50\\LUT04.BIN': lut4_bad,
    })
    cell_l, _ = sim_lut.run_loader_ticks(12)
    d_l = ((cell_l >> 16) << 16) - link_base
    lut_ptr_l = int(minfo['lut_ptr_word'], 16) + d_l
    lut_yuv_ptr_l = int(minfo['lut_yuv_ptr_word'], 16) + d_l
    lut_buf_l = int(minfo['lut_buf_cell'], 16) + d_l
    lut_yuv_buf_l = int(minfo['lut_yuv_buf_cell'], 16) + d_l
    lut_mode_l = int(minfo['mode_addrs'][5], 16) + d_l
    cyc_l = int(minfo['functions']['cycle_row'], 16) + d_l
    _init_text_slots(sim_lut)
    lut_txt = []
    sim_lut.stubs[ma.TEXT_UTF16_FN] = lambda: (
        lut_txt.append((sim_lut.uc.reg_read(UC_ARM_REG_R1), _read_utf16z(sim_lut, sim_lut.uc.reg_read(UC_ARM_REG_R0)))),
        sim_lut._ret(0),
    )[1]
    alloc_before = len([s for s in sim_lut.pool_allocs.values() if s == mm.WL3L_FILE_BYTES])
    yuv_alloc_before = len([s for s in sim_lut.pool_allocs.values() if s == mm.LUT_YUV32_BYTES])
    # Slot 0 -> 1 (LUT01.BIN)
    sim_lut.call_thumb(cyc_l, r0=5, r1=1)
    ptr1 = struct.unpack('<I', sim_lut.uc.mem_read(lut_ptr_l, 4))[0]
    yptr1 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_ptr_l, 4))[0]
    buf1 = struct.unpack('<I', sim_lut.uc.mem_read(lut_buf_l, 4))[0]
    ybuf1 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_buf_l, 4))[0]
    cfg1 = bytes(sim_lut.vfs.get('A:\\Z50\\WL.CFG', b''))
    ok_s1 = (ptr1 == buf1 + 8 and buf1 != 0 and yptr1 == ybuf1 and ybuf1 != 0
             and sim_lut.uc.mem_read(ptr1, 1)[0] == 0x11
             and cfg1[9] == 1 and (292, '1:负片') in lut_txt)
    # Slot 1 -> 2 (LUT02.BIN, MUST reuse exact same raw AND 128 KiB delta-YUV pool buffers!)
    lut_txt.clear()
    sim_lut.call_thumb(cyc_l, r0=5, r1=1)
    ptr2 = struct.unpack('<I', sim_lut.uc.mem_read(lut_ptr_l, 4))[0]
    yptr2 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_ptr_l, 4))[0]
    buf2 = struct.unpack('<I', sim_lut.uc.mem_read(lut_buf_l, 4))[0]
    ybuf2 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_buf_l, 4))[0]
    alloc_after = len([s for s in sim_lut.pool_allocs.values() if s == mm.WL3L_FILE_BYTES])
    yuv_alloc_after = len([s for s in sim_lut.pool_allocs.values() if s == mm.LUT_YUV32_BYTES])
    ok_s2 = (buf2 == buf1 and ptr2 == buf1 + 8 and ybuf2 == ybuf1 and yptr2 == ybuf1
             and sim_lut.uc.mem_read(ptr2, 1)[0] == 0x22
             and alloc_after - alloc_before == 1 and yuv_alloc_after - yuv_alloc_before == 1
             and (292, '2:正片') in lut_txt)
    # Slot 2 -> 3 (missing LUT03.BIN -> both lut_ptr and lut_yuv_ptr cleared safely)
    sim_lut.call_thumb(cyc_l, r0=5, r1=1)
    ptr3 = struct.unpack('<I', sim_lut.uc.mem_read(lut_ptr_l, 4))[0]
    yptr3 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_ptr_l, 4))[0]
    # Slot 3 -> 4 (corrupt magic LUT04.BIN -> both pointers cleared safely)
    sim_lut.call_thumb(cyc_l, r0=5, r1=1)
    ptr4 = struct.unpack('<I', sim_lut.uc.mem_read(lut_ptr_l, 4))[0]
    yptr4 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_ptr_l, 4))[0]
    # Wrap to 0 (关闭) -> both pointers 0, WL.CFG[9]=0
    for _ in range(5):
        sim_lut.call_thumb(cyc_l, r0=5, r1=1)
    ptr0 = struct.unpack('<I', sim_lut.uc.mem_read(lut_ptr_l, 4))[0]
    yptr0 = struct.unpack('<I', sim_lut.uc.mem_read(lut_yuv_ptr_l, 4))[0]
    mode0 = struct.unpack('<I', sim_lut.uc.mem_read(lut_mode_l, 4))[0]
    cfg0 = bytes(sim_lut.vfs.get('A:\\Z50\\WL.CFG', b''))
    check('Photo LUT row 5 loads LUT01/02 reusing 1 raw + 1 delta-YUV buffer, handles missing/corrupt & wraps to off',
          ok_s1 and ok_s2 and ptr3 == 0 and yptr3 == 0 and ptr4 == 0 and yptr4 == 0
          and ptr0 == 0 and yptr0 == 0 and mode0 == 0 and cfg0[9] == 0,
          f's1={ok_s1} s2={ok_s2} p3={ptr3}/{yptr3} p4={ptr4}/{yptr4} p0={ptr0}/{yptr0} m0={mode0}')

    # Boot reload with WL.CFG[9]=2 loads LUT02.BIN automatically & expands delta-YUV
    sim_lboot = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\LUT02.BIN': lut2,
        'A:\\Z50\\WL.CFG': struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 0, 0, 0, 0, 0, 2, 0, 0),
    })
    cell_lb, _ = sim_lboot.run_loader_ticks(12)
    d_lb = ((cell_lb >> 16) << 16) - link_base
    lb_ptr = struct.unpack('<I', sim_lboot.uc.mem_read(int(minfo['lut_ptr_word'], 16) + d_lb, 4))[0]
    lb_yptr = struct.unpack('<I', sim_lboot.uc.mem_read(int(minfo['lut_yuv_ptr_word'], 16) + d_lb, 4))[0]
    lb_mode = struct.unpack('<I', sim_lboot.uc.mem_read(int(minfo['mode_addrs'][5], 16) + d_lb, 4))[0]
    check('Boot reload with WL.CFG[9]=2 automatically loads & expands LUT02.BIN',
          lb_mode == 2 and lb_ptr != 0 and lb_yptr != 0 and sim_lboot.uc.mem_read(lb_ptr, 1)[0] == 0x22,
          f'mode={lb_mode} ptr={lb_ptr:#x} yptr={lb_yptr:#x}')

    # Slot 1 fallback to legacy A:\Z50\LUT.BIN when LUT01.BIN is absent, and WL.CFG[9]=0 overrides it to off
    sim_lleg = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\LUT.BIN': _make_wl3l(0x55),
        'A:\\Z50\\WL.CFG': struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 0, 0, 0, 0, 0, 0, 0, 0),
    })
    cell_ll, _ = sim_lleg.run_loader_ticks(12)
    d_ll = ((cell_ll >> 16) << 16) - link_base
    ll_ptr_a = int(minfo['lut_ptr_word'], 16) + d_ll
    ll_yptr_a = int(minfo['lut_yuv_ptr_word'], 16) + d_ll
    ll_ptr0 = struct.unpack('<I', sim_lleg.uc.mem_read(ll_ptr_a, 4))[0]
    ll_yptr0 = struct.unpack('<I', sim_lleg.uc.mem_read(ll_yptr_a, 4))[0]
    _init_text_slots(sim_lleg)
    sim_lleg.stubs[ma.TEXT_UTF16_FN] = lambda: sim_lleg._ret(0)
    sim_lleg.call_thumb(int(minfo['functions']['cycle_row'], 16) + d_ll, r0=5, r1=1)
    ll_ptr1 = struct.unpack('<I', sim_lleg.uc.mem_read(ll_ptr_a, 4))[0]
    ll_yptr1 = struct.unpack('<I', sim_lleg.uc.mem_read(ll_yptr_a, 4))[0]
    check('WL.CFG[9]=0 turns off legacy LUT.BIN at boot; selecting slot 1 falls back to LUT.BIN',
          ll_ptr0 == 0 and ll_yptr0 == 0 and ll_ptr1 != 0 and ll_yptr1 != 0
          and sim_lleg.uc.mem_read(ll_ptr1, 1)[0] == 0x55,
          f'ptr0={ll_ptr0:#x}/{ll_yptr0:#x} ptr1={ll_ptr1:#x}/{ll_yptr1:#x}')

    # --- 16. Boot-time LUT load failure arms lut_keepalive retry (fixes cold-boot no-effect) ---
    sim_lretry = tbase.Z50Sim(eg, report, {
        'A:\\Z50\\WL.PATCH': patch,
        'A:\\Z50\\WL.CFG': struct.pack('<IBBBBBBBB', mm.CFG_MAGIC, 0, 0, 0, 0, 0, 2, 0, 0),
    })
    cell_lr, _ = sim_lretry.run_loader_ticks(12)
    d_lr = ((cell_lr >> 16) << 16) - link_base
    lr_mode = int(minfo['mode_addrs'][5], 16) + d_lr
    lr_ptr = int(minfo['lut_ptr_word'], 16) + d_lr
    lr_yptr = int(minfo['lut_yuv_ptr_word'], 16) + d_lr
    lr_retry = int(minfo['lut_retry_cell'], 16) + d_lr
    lr_busy = int(minfo['lut_busy_cell'], 16) + d_lr
    lr_tick = int(pmeta['features']['net_priority']['tick_addr'], 16) + d_lr
    lr_cfg_loaded = int(minfo['cfg_loaded_cell'], 16) + d_lr
    ms_addr = 0xC18FFFF0
    m0 = struct.unpack('<I', sim_lretry.uc.mem_read(lr_mode, 4))[0]
    p0 = struct.unpack('<I', sim_lretry.uc.mem_read(lr_ptr, 4))[0]
    yp0 = struct.unpack('<I', sim_lretry.uc.mem_read(lr_yptr, 4))[0]
    cl0 = struct.unpack('<I', sim_lretry.uc.mem_read(lr_cfg_loaded, 4))[0]
    rem0, nxt0 = struct.unpack('<II', sim_lretry.uc.mem_read(lr_retry, 8))
    check('Boot with WL.CFG[9]=2 & missing LUT02.BIN keeps cfg_loaded=1, mode=2, yptr=0 & arms 5 retries',
          cl0 == 1 and m0 == 2 and p0 == 0 and yp0 == 0 and rem0 == 5 and nxt0 == 0,
          f'cl={cl0} m={m0} p={p0:#x}/{yp0:#x} retry=({rem0},{nxt0})')
    # Throttle check: ms=500 fires (rem->4, nxt=1500), ms=600 skips (still rem=4)
    sim_lretry.uc.mem_write(ms_addr, struct.pack('<I', 500))
    sim_lretry.call_thumb(lr_tick)
    rem1, nxt1 = struct.unpack('<II', sim_lretry.uc.mem_read(lr_retry, 8))
    sim_lretry.uc.mem_write(ms_addr, struct.pack('<I', 600))
    sim_lretry.call_thumb(lr_tick)
    rem2, nxt2 = struct.unpack('<II', sim_lretry.uc.mem_read(lr_retry, 8))
    check('lut_keepalive throttles retries to 1000 ms interval via ms_clock',
          rem1 == 4 and nxt1 == 1500 and rem2 == 4 and nxt2 == 1500,
          f'after500=({rem1},{nxt1}) after600=({rem2},{nxt2})')
    # Now LUT02.BIN becomes readable at ms=1500 -> auto-loads & expands WITHOUT opening menu!
    sim_lretry.vfs['A:\\Z50\\LUT02.BIN'] = bytearray(lut2)
    sim_lretry.uc.mem_write(ms_addr, struct.pack('<I', 1500))
    sim_lretry.call_thumb(lr_tick, max_insns=10_000_000)
    p_ok = struct.unpack('<I', sim_lretry.uc.mem_read(lr_ptr, 4))[0]
    yp_ok = struct.unpack('<I', sim_lretry.uc.mem_read(lr_yptr, 4))[0]
    rem_ok = struct.unpack('<I', sim_lretry.uc.mem_read(lr_retry, 4))[0]
    check('pri_tick_slot lut_keepalive auto-loads LUT02.BIN without opening menu & clears retry counter',
          p_ok != 0 and yp_ok != 0 and rem_ok == 0 and sim_lretry.uc.mem_read(p_ok, 1)[0] == 0x22,
          f'p={p_ok:#x} yp={yp_ok:#x} rem={rem_ok}')
    # Non-blocking lut_busy_cell guard: returns 0 without clearing active lut_ptr/lut_yuv_ptr
    sim_lretry.uc.mem_write(lr_busy, struct.pack('<I', 1))
    busy_rc = sim_lretry.call_thumb(int(minfo['functions']['load_lut_slot'], 16) + d_lr, r0=0)
    p_after_busy = struct.unpack('<I', sim_lretry.uc.mem_read(lr_ptr, 4))[0]
    yp_after_busy = struct.unpack('<I', sim_lretry.uc.mem_read(lr_yptr, 4))[0]
    sim_lretry.uc.mem_write(lr_busy, struct.pack('<I', 0))
    check('load_lut_slot returns 0 without clearing active LUT when lut_busy_cell=1',
          busy_rc == 0 and p_after_busy == p_ok and yp_after_busy == yp_ok,
          f'rc={busy_rc} p={p_after_busy:#x}/{yp_after_busy:#x}')

    print(f'\nALL {passed} MENU-MIN UNICORN SIMULATION TESTS PASSED!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
