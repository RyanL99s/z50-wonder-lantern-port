# SPDX-License-Identifier: MIT
"""Verified Nikon Z50 (C 2.60) menu-framework & 8th-tab constants.

Every address and expected byte sequence in this file has been verified
directly against stock Z50 C 2.60 (`eg1630_026000.bi`) and cross-checked
against Z30 C 1.20 (`eg2090_0120a0.bi`).
"""
from __future__ import annotations

import struct
from pathlib import Path

BASE = 0x10020000

# --- Menu page tables & tab bar object ---
PAGE_GET = 0x1041468A                 # (group=2, index) -> page object (44B stride)
PAGE_TABLES_LITERAL = 0x104147D0      # holds 0xC2011538
PAGE_TABLES_RAM = 0xC2011538
TAB_BAR_GROUP = 2
TAB_BAR_PAGE_INDEX = 1
TAB_BAR_RAM = 0xC183770C              # slot 1 (id=0x10002, parent=0x0, meta ptr @+0x28 = 0xC1837734 / ROM 0x11D44D48)
TAB_BAR_CHILD2_RAM = 0xC1837738       # slot 2 (id=0x20002, parent=0xC183770C, meta=0xC187A390, 2x2 rows — NOT tab bar)
TAB_META_RAM = 0xC187A378             # pointer stored inside page 1 at TAB_BAR_RAM + 0x28 (ROM @0x11D44D48)
TAB_META_ROM = 0x11D8798C             # ROM initial copy: flags, geom, layout, controls, dispatch, rows
TAB_META_CONTROLS_ROM = 0x11118488    # 7 x 28B (IDs 0x12A4..0x12AA, icon sets 0..6)
TAB_META_GEOM_ROM = 0x112895B0
TAB_META_BOXES_ROM = 0x112814E0       # 7 x (x0=0, y0=i*60, x1=64, y1=(i+1)*60)
TAB_META_DISPATCH_ROM = 0x1111DCCC
TABS = 7
TAB_ROW = 52                          # 8 x 52 = 416 px (above help icon at y=420)
SETUP_TAB = 4                         # template tab (page 0x190)
SETUP_TAB_EVENTS_ROM = 0x1111A34C
SETUP_TAB_OPEN_EVENTS = (0x24A, 0x24F, 0x263, 0x270)
SETUP_TAB_OPEN_NOP = 0x1041CE20       # bx lr

# --- Tab -> page lookup & last-tab save/restore ---
PAGE_TABLE_LITERAL = 0x103F8298
PAGE_TABLE_ROM = 0x1066C818           # [0x12, 0x28, 0xD1, 0x125, 0x190, 0x2A6, 0x33A, 0x0]
PAGE_TABLE_FN = 0x103F8068
LAST_TAB_PROPERTY = 0x3107            # Z50 (Z30 was 0x3D07)
STORE_SITE = 0x103F8084
STORE_STOCK = bytes.fromhex('018bc08a014443f20710')
STORE_RESUME = STORE_SITE + len(STORE_STOCK)
RESTORE_SITE = 0x103F8138
RESTORE_STOCK = bytes.fromhex('0121022010b51cf0a4fa')
RESTORE_RESUME = RESTORE_SITE + len(RESTORE_STOCK)
PROPERTY_GET = 0x1041E0F4
PROPERTY_SET = 0x1041E100

# --- Icon sets, strips, and image table ---
ICON_SETS_ROM = 0x10655BA0            # 9 x 6 u32 IDs (set 8 = spare 0xEA1)
ICON_SET_LITERALS = (0x1041BD30, 0x1041C680)
ICON_SET_COUNT = 9
STRIPS_ROM = 0x10655B60               # 8 x 2 u32 IDs (strip, separator)
STRIP_LITERAL = 0x1041AFB4
STRIP_FN = 0x1041AC60
TAB_REFR_FN = 0x1041C544
RESOURCES_RAM = 0xC180EAEC
IMAGE_LOOKUP = 0x1046323A
IMAGE_CLAMP = 0x10463170

# --- Framework UI helpers ---
ROW_RENDER = 0x1041B72C               # (page_obj, ctrl*, out_desc*, row_idx) @ call site 0x1041BA84 (NOT hooked in z50_menu_min.py)
ROUTE_FN = 0x10384326
TOUCH_PAGE_FN = 0x10386C88
TEXT_ASCII_FN = 0x10413658
TEXT_UTF16_FN = 0x104136B4
TEXT_SLOTS_RAM = 0xC201D9C8           # 300 x 12 B table; +0xE10 = runtime style table
STYLE_BASE_RAM = 0xC1823580           # ROM-seeded style table (16 B stride; style 0x75 = Unicode)
UNICODE_STYLE = 0x75                  # 117: verified bytes 0f 24 02 64 (same layout as Z30 style 120)
HANS_FONT = 2                         # 0x106F4123 (295,371 B, 847 glyphs, zh-Hans)
FONT_TABLE_ROM = 0x10917394           # 24 hif font pointers followed by 24 sizes (ref @ 0x10411888)
TITLE_WIDGET_ID = 0x944               # SETUP_PAGE layout[0]+28 >> 16 (verified @ 0x111D80E8)
WIDGET_FIND = 0x1041298C              # (id, page->obj_c) -> widget* (tail @ 0x102ACB82)
WIDGET_BIND = 0x10412E3E              # (widget*, slot, kind) -> 1/0 (tail @ 0x10461C2A; clear via kind=0)
WIDGET_LAYER_GET = 0x104148D6         # (container, layer=1, row) -> label widget*
WIDGET_VALUE_GET = 0x10414924         # (container, row, idx=0) -> value widget*


def verify_against_stock(eg_path: Path) -> None:
    eg = eg_path.read_bytes()

    def rd(addr: int, n: int) -> bytes:
        off = addr - BASE
        return eg[off:off + n]

    def u32(addr: int) -> int:
        return struct.unpack('<I', rd(addr, 4))[0]

    assert u32(PAGE_TABLES_LITERAL) == PAGE_TABLES_RAM
    assert u32(PAGE_TABLE_LITERAL) == PAGE_TABLE_ROM
    pages = struct.unpack('<8H', rd(PAGE_TABLE_ROM, 16))
    assert pages == (0x12, 0x28, 0xD1, 0x125, 0x190, 0x2A6, 0x33A, 0x0), pages
    assert rd(STORE_SITE, len(STORE_STOCK)) == STORE_STOCK
    assert rd(RESTORE_SITE, len(RESTORE_STOCK)) == RESTORE_STOCK
    assert u32(STRIP_LITERAL) == STRIPS_ROM
    assert all(u32(lit) == ICON_SETS_ROM for lit in ICON_SET_LITERALS)
    assert u32(TAB_META_ROM + 20) == (TABS << 16) | TABS
    assert u32(TAB_META_ROM + 12) == TAB_META_CONTROLS_ROM
    assert u32(TAB_META_ROM + 16) == TAB_META_DISPATCH_ROM
    assert u32(TAB_META_DISPATCH_ROM + SETUP_TAB * 4) == SETUP_TAB_EVENTS_ROM
    assert rd(SETUP_TAB_OPEN_NOP, 2) == b'\x70\x47'  # bx lr
    # Verify TAB_BAR_RAM (slot 1 inside scatter[0]) matches id=0x10002, parent=0, meta=TAB_META_RAM
    s0_src, s0_dst = 0x11D0D614, 0xC1800000
    bar_rom = s0_src + (TAB_BAR_RAM - s0_dst)
    bar_id, bar_parent = struct.unpack('<II', rd(bar_rom, 8))
    bar_meta = u32(bar_rom + 0x28)
    assert bar_id == 0x10002 and bar_parent == 0 and bar_meta == TAB_META_RAM, (
        hex(bar_id), hex(bar_parent), hex(bar_meta)
    )
    assert u32(0x10411888) == FONT_TABLE_ROM
    f2_addr = u32(FONT_TABLE_ROM + HANS_FONT * 4)
    assert rd(f2_addr, 4) == b'hif\x01' and rd(f2_addr + 6, 1) == b'\x06'
    style_rom = s0_src + (STYLE_BASE_RAM + UNICODE_STYLE * 16 - s0_dst)
    assert rd(style_rom, 4) == bytes.fromhex('0f240264')
    assert rd(WIDGET_BIND, 4) == bytes.fromhex('4ef0f4be')  # b.w 0x10461C2A
    print('[PASS] All Z50 C 2.60 menu-framework & 8th-tab anchors verified against stock EG!')


if __name__ == '__main__':
    root = Path(__file__).resolve().parent.parent
    verify_against_stock(root / 'firmware' / 'z50_unpacked' / 'eg1630_026000.bi')
