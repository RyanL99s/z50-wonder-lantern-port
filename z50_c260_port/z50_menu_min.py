# SPDX-License-Identifier: MIT
"""Minimal v1 Nikon Z50 (C 2.60) 8th-tab in-camera menu (Simplified Chinese, Route 1).

Exposes 5 toggles inside a new 8th tab ("WL") on the stock Z50 menu tab bar,
with live RAM updates and A:\\Z50\\WL.CFG (WLC2, 12 B) persistence:
  - Row 0: 日期水印 (关闭 / 日期 / 日期+时间        -> stamp_mode_addr)
  - Row 1: 暗红夜视 (关闭 / 1 / 2 / 3             -> rn_mode_addr)
  - Row 2: 星光     (关闭 / 1/15秒 / 1/8秒 / 1/4秒 -> star_mode_addr)
  - Row 3: 噪点     (关闭 / 1 / 2 / 3             -> grain_mode_addr)
  - Row 4: 柔焦     (关闭 / 1 / 2 / 3             -> soft_mode_addr)
  - Row 5: 色彩滤镜 (关闭 / 1:负片 .. 8:夜景       -> lut_mode_addr + lut_ptr_addr via LUT01..08.BIN)

Design & safety:
  - Route 1: runs purely inside SD-card Z50/WL.PATCH (NO reflash of EG163026.BIN).
  - Reuses stock Z50 zh-Hans font[2] @ 0x106F4123 (847 glyphs) by calling
    TEXT_UTF16_FN (0x104136B4) with style 0x75 and overriding runtime style
    byte 0 (0xC201EF28) to font index 2, matching Z30 text.py's pattern.
  - Build-time _verify_font_glyphs() parses font[2] directly from stock EG
    (using ValueError, never assert) and rejects any missing glyph or string >24 UTF-16 units.
  - Keeps ROW_CTRL_FLAGS = 0x1209 and NO ROW_RENDER hook; wraps root_cb[0]
    (dispatched by stock 0x1041C4B2/0x1041C480/0x1041C35C after page_build)
    to refresh slots and bind ROOT_PAGE title/label/value widgets to UTF-16 kind 3
    via stock WIDGET_BIND (0x10412E3E, clearing via kind 0 first).
  - Outputs to a separate directory `output/z50_card_menu_test/` so the
    default `output/z50_card/` build and verified Desktop kit stay untouched.
  - Reuses stock unused 6-state icon set 7 (0xeac..0xeb0) so IMAGE_LOOKUP is not hooked.
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))

from z30_extensions.assembly import assemble, constant, jump  # noqa: E402
import build_z50_card as bzc  # noqa: E402
wl_card = bzc.wl_card
import z50_260  # noqa: E402
import z50_menu_anchors as ma  # noqa: E402

# --- Verified Z50 C 2.60 constants beyond z50_menu_anchors.py ---
STAY_DEST = 0x3A4                  # Verified in ROUTE_FN (0x1038432E: movw sb, #0x3a4)
BACK_DEST = 0x3A5                  # Verified in 0x190 row 0 [5] ev=0x249 (back to tab bar; Z30 was 0x3BC)
ROOT_PAGE = 0x3B0                  # Free index strictly above group-2 max (0x3A3), STAY (0x3A4), BACK (0x3A5)
PICKER_PAGE = 0x3B1                # Z30-style shared choice picker subpage (2..9 choices, '*' mark, scroll)
PICKER_MAX_CHOICES = 9             # Covers 色彩滤镜 (关闭 + 1..8)
PICKER_VIS_MAX = 8                 # Max rows visible on screen (8 x 52px)
SETUP_PAGE = 0x190                 # Stock Setup menu page index
SETUP_PAGE_OBJ = 0xC183BBA0        # Stock page 0x190 RAM object
SETUP_TAB_TERMINATOR = 0x307       # Index 98 in 0x1111A34C (99 entries x 16 B)
ROOT_CONTROL_ID = 0x12CD           # Verified 0 occurrences in stock eg1630_026000.bi
ROW_CONTROL_IDS = (0x12CE, 0x12CF, 0x12D0, 0x12D1, 0x12D2, 0x12D3)  # Private to ROOT_PAGE meta
PICKER_CONTROL_IDS = tuple(0x12D4 + i for i in range(PICKER_MAX_CHOICES))  # Private to PICKER_PAGE meta
SPARE_ICON_SET = 7                 # Unused complete 6-state stock icon set (0xeac..0xeb0; matches stock dark bg)
TAB_ICON = 0x254                   # Fallback icon ID stored at control +0 (matches Setup tab)

# Stock hook bytes verified directly against eg1630_026000.bi
PAGE_GET_STOCK = bytes.fromhex('072802464ff0000008d2')  # 10 B @ 0x1041468A
PAGE_GET_RESUME = 0x10414694
PAGE_GET_BHS = 0x104146A6
ROUTE_STOCK = bytes.fromhex('2de9f04705000e4640f2a439')  # 12 B @ 0x10384326
ROUTE_RESUME = 0x10384332

# Native Z50 text slot IDs in 0xC201D9C8 (300 x 12 B table; root=280..292, picker=263..279)
TITLE_SLOT = 280
LABEL_SLOTS = (281, 282, 283, 284, 285, 291)
VALUE_SLOTS = (286, 287, 288, 289, 290, 292)
PICKER_TITLE_SLOT = 263
PICKER_LABEL_SLOTS = tuple(264 + i for i in range(PICKER_VIS_MAX))  # 264..271
PICKER_MARK_SLOTS = tuple(272 + i for i in range(PICKER_VIS_MAX))   # 272..279
TITLE_STR = '微光插件'
MARK_STR = '*'
EMPTY_STR = ''
TEXT_SLOTS_RAM = ma.TEXT_SLOTS_RAM  # 0xC201D9C8 (300 x 12 B table; [entry+4] is 0x33 B buffer ptr)
UNICODE_STYLE = ma.UNICODE_STYLE    # 0x75 (117)
HANS_FONT = ma.HANS_FONT            # 2 (0x106F4123, 847 glyphs, zh-Hans)
RUNTIME_UNICODE_STYLE = TEXT_SLOTS_RAM + 0xE10 + UNICODE_STYLE * 16  # 0xC201EF28
TITLE_WIDGET_ID = ma.TITLE_WIDGET_ID  # 0x944
ROW_CTRL_FLAGS = 0x1209             # Keep 0x1209 so value widget is created; root_cb[0] binds kind 3
PICKER_CTRL_FLAGS = 0x3009          # Native UTF-16 kind 3 (bit 13=1, bit 9=0; Z50 0x1041B76E & Z30 framework.py:658)

# Verified Z50 menu event IDs (from key table 0x1065BD14 via 0x102AFB58, ROUTE_FN @ 0x103843C2..E2 & 0x190 row 0 @ 0x111EE258)
EV_MENU_BACK = 0x242               # key=0x001C (MENU button)
EV_UP = 0x247                      # key=0x0004 (D-pad Up)
EV_DOWN = 0x248                    # key=0x0005 (D-pad Down)
EV_LEFT = 0x249                    # key=0x0003 (D-pad Left)  -> Cycles current row -1 inside ROOT_PAGE
EV_RIGHT = 0x24A                   # key=0x0002 (D-pad Right) -> Cycles current row +1
EV_OK = 0x24F                      # key=0x000A (D-pad center alias) -> Saves WL.CFG without cycling
EV_DIAL_PREV = 0x261               # key=0x0040
EV_DIAL_NEXT = 0x262               # key=0x0041
EV_SUB_OK = 0x263                  # key=0x0042 -> Saves WL.CFG without cycling
EV_OK_BTN = 0x270                  # key=0x001B (dedicated OK button, also touch-up @ 0x10386F4E) -> Saves WL.CFG without cycling
EV_TOUCH_UP = EV_OK_BTN            # Legacy alias (0x270 is shared by OK button & touch-up on ROOT_PAGE)
EV_FN_BACK = 0x1041CE23
EV_FN_UP = 0x1041CE07
EV_FN_DOWN = 0x1041CE13
EV_FN_NOP = 0x1041CE21
EV_PRED_DIAL = 0x1041CEA1
# Verified Z50 stock redraw helpers (cross-matched 1-of-1 against Z30 C 1.20)
PAGE_SHOW_REDRAW = 0x1041CADA      # Z30 0x1045F732: (group=2, page_idx) -> redraw & post-draw (0x10412728)
PAGE_HISTORY_BACK = 0x1041CAF4     # Z30 0x1045F74C: proves sentinel range 0x3A5..0x3AD (cmp r1, #8)
CTRL_FOCUS_DRAW = 0x1041AA18       # Z30 0x1045D54C (exact 16 B match): (page_obj, control_id)
UI_POST_DRAW = 0x10412728          # Z30 0x10453FAC (exact 16 B match): called by PAGE_SHOW_REDRAW

# Z50 filesystem natives (from z50_260.py / build_z50_card.py)
Z50_FS_OK = 0x04390080
Z50_FS_CREATE = 0x301
Z50_MEMSET = 0x10173018
Z50_SET_PATH = 0x102E3642
Z50_OPEN = 0x102E3646
Z50_READ = 0x102E37B8
Z50_CLOSE = 0x102E36D2
Z50_FD_CLOSE = 0x1029247E
Z50_FD_WRITE = 0x102924FA
Z50_POOL_ALLOC = 0x10172348
WL3L_MAGIC = 0x4C334C57
WL3L_FILE_BYTES = 8 + 17 * 17 * 17 * 3
LUT_YUV32_BYTES = 32 * 32 * 32 * 4
LUT_SLOT_COUNT = 8
LUT_ROW_IDX = 5

CFG_PATH = b'A:\\Z50\\WL.CFG\0'
LUT_LEGACY_PATH = b'A:\\Z50\\LUT.BIN\0'
LUT_SLOT_PATHS = tuple(f'A:\\Z50\\LUT{i:02d}.BIN\0'.encode('ascii') for i in range(1, LUT_SLOT_COUNT + 1))
CFG_MAGIC = 0x32434C57  # b'WLC2' little-endian
CFG_SIZE = 12           # magic(4) + stamp(1) + rn(1) + star(1) + grain(1) + soft(1) + lut(1) + reserved(2)

MENU_OUT_DIR = ROOT / 'output' / 'z50_card_menu_test'

# Simplified Chinese UI strings (Route 1: every character verified in stock Z50 font[2] @ 0x106F4123)
ROW_SPECS = (
    ('日期水印', ('关闭', '日期', '日期+时间'), 2),
    ('暗红夜视', ('关闭', '1', '2', '3'), 3),
    ('星光', ('关闭', '1/15秒', '1/8秒', '1/4秒'), 3),
    ('噪点', ('关闭', '1', '2', '3'), 3),
    ('柔焦', ('关闭', '1', '2', '3'), 3),
    ('色彩滤镜', ('关闭', '1:负片', '2:正片', '3:人像', '4:暖调', '5:电影', '6:黑白', '7:冷调', '8:夜景'), LUT_SLOT_COUNT),
)
ROW_COUNT = len(ROW_SPECS)


def _utf16_z(text: str) -> bytes:
    _require('\0' not in text, f'Embedded NUL in UI string: {text!r}')
    raw = text.encode('utf-16-le')
    _require(len(raw) <= 48, f'UTF-16 UI string exceeds 24 code units: {text!r} ({len(raw) // 2})')
    return raw + b'\0\0'


def _load_hif_cmap(im: bzc.Z50StockImage, font_idx: int) -> set[str]:
    font_addr = im.words(ma.FONT_TABLE_ROM + font_idx * 4, 1)[0]
    hdr = im.read(font_addr, 0x80)
    _require(hdr[:4] == b'hif\x01' and hdr[6] == 6,
             f'Font[{font_idx}] @ {font_addr:#x} is not a supported hif v6 font')
    sections, desc_len = struct.unpack_from('<HI', hdr, 0x40)
    descriptors = 5 * (sections - 1)
    _require(2 <= sections <= 8 and desc_len == descriptors + 6,
             f'Unexpected font[{font_idx}] section descriptors: sec={sections} len={desc_len}')
    cursor = 0x40 + 6 + descriptors
    run_count, = struct.unpack_from('<H', hdr, cursor)
    cmap_raw = im.read(font_addr + cursor + 2, run_count * 6)
    chars: set[str] = set()
    for first, _glyph, run in struct.iter_unpack('<3H', cmap_raw):
        for cp in range(first, first + run):
            chars.add(chr(cp))
    return chars


def _verify_font_glyphs(im: bzc.Z50StockImage, strings: list[str], font_idx: int = HANS_FONT) -> int:
    chars = _load_hif_cmap(im, font_idx)
    missing: list[tuple[str, str]] = []
    for s in strings:
        bad = ''.join(dict.fromkeys(ch for ch in s if ch not in chars))
        if bad:
            missing.append((s, bad))
    _require(not missing, f'Stock font[{font_idx}] missing glyphs: {missing}')
    return len(chars)


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _verify_stock_menu_sites(im: bzc.Z50StockImage) -> None:
    """Validate all hooked stock bytes & ROM metadata explicitly (safe under python -O)."""
    _require(im.words(ma.TAB_META_ROM + 20, 1)[0] == (ma.TABS << 16) | ma.TABS,
             'Unexpected stock TAB_META row count')
    _require(im.read(ma.STORE_SITE, len(ma.STORE_STOCK)) == ma.STORE_STOCK,
             'Unexpected stock STORE_SITE bytes')
    _require(im.read(ma.RESTORE_SITE, len(ma.RESTORE_STOCK)) == ma.RESTORE_STOCK,
             'Unexpected stock RESTORE_SITE bytes')
    _require(im.read(ma.PAGE_GET, len(PAGE_GET_STOCK)) == PAGE_GET_STOCK,
             'Unexpected stock PAGE_GET bytes')
    _require(im.read(ma.ROUTE_FN, len(ROUTE_STOCK)) == ROUTE_STOCK,
             'Unexpected stock ROUTE_FN bytes')
    _require(im.words(ma.PAGE_TABLE_LITERAL, 1)[0] == ma.PAGE_TABLE_ROM,
             'Unexpected stock PAGE_TABLE_LITERAL')
    stock_pages = struct.unpack('<8H', im.read(ma.PAGE_TABLE_ROM, 16))
    _require(stock_pages[ma.TABS] == 0, f'Expected empty 8th slot in PAGE_TABLE_ROM, got {stock_pages}')
    style_rom = 0x11D0D614 + (ma.STYLE_BASE_RAM + UNICODE_STYLE * 16 - 0xC1800000)
    _require(im.read(style_rom, 4) == bytes.fromhex('0f240264'),
             f'Unexpected stock Unicode style[{UNICODE_STYLE}] bytes')
    _require(im.words(0x10411888, 1)[0] == ma.FONT_TABLE_ROM,
             'Unexpected stock FONT_TABLE_ROM reference @ 0x10411888')
    setup_p_rom = 0x11D0D614 + (SETUP_PAGE_OBJ - 0xC1800000)
    setup_meta_rom = 0x11D0D614 + (im.words(setup_p_rom + 40, 1)[0] - 0xC1800000)
    setup_layout_rom = im.words(setup_meta_rom + 8, 1)[0]
    _require((im.words(setup_layout_rom + 28, 1)[0] >> 16) == TITLE_WIDGET_ID,
             'Unexpected stock SETUP_PAGE title widget ID')


def _n(addr: int) -> str:
    return f'{constant("r12", addr | 1)}blx r12;'


def add_menu_min(plan, info: dict) -> dict:
    """Attach the minimal v1 8th-tab Simplified Chinese (Route 1) menu to an assembled Z50 card plan."""
    im = plan.image
    _verify_stock_menu_sites(im)
    all_ui_strings = [TITLE_STR, MARK_STR, EMPTY_STR] + [lbl for lbl, _, _ in ROW_SPECS] + [
        v for _, vals, _ in ROW_SPECS for v in vals
    ]
    font2_glyph_count = _verify_font_glyphs(im, all_ui_strings, HANS_FONT)

    stamp_addr = int(info['date_stamp']['mode_word'], 16)
    rn_addr = int(info['red_night']['mode_word'], 16)
    rn_applied_addr = int(info['red_night']['applied_word'], 16)
    rn_apply_fn = int(info['red_night']['apply_fn'], 16)
    star_addr = int(info['starlight']['mode_word'], 16)
    grain_addr = int(info['film_grain']['mode_word'], 16)
    soft_addr = int(info['soft_focus']['mode_word'], 16)
    lut_mode_addr = int(info['photo_lut']['lut_mode_word'], 16)
    lut_ptr_addr = int(info['photo_lut']['lut_ptr_word'], 16)
    lut_yuv_ptr_addr = int(info['photo_lut']['lut_yuv_ptr_word'], 16)
    lut_keepalive_cb = int(info['photo_lut']['lut_keepalive_cb'], 16)
    lut_expand_addr = int(info['photo_lut']['lut_expand_addr'], 16)
    Z50_MS_CLOCK = 0xC18FFFF0

    # --- 1. Persistent state cells & UTF-16LE string table ---
    last_tab_cell = plan.alloc(bytes(4))           # u16: 1 if last exited on 8th tab
    cfg_loaded_cell = plan.alloc(bytes(4))         # u32: 0=untried/missing at boot, 1=loaded or edited, 2=retried once on MENU open (missing)
    save_ok_cell = plan.alloc(struct.pack('<I', 1))# u32: result of most recent save_cfg (1=ok, 0=fail)
    cfg_dirty_cell = plan.alloc(bytes(4))          # u32: 1 if last save_cfg failed and should retry on EV_MENU_BACK
    lut_buf_cell = plan.alloc(bytes(4))            # u32: cached single 14,747 B WL3L pool buffer (reused across slots 1..8)
    lut_yuv_buf_cell = plan.alloc(bytes(4))        # u32: cached single 131,072 B 32^3 delta-YUV pool buffer (reused!)
    lut_busy_cell = plan.alloc(bytes(4))           # u32: non-blocking ldrex/strex guard around load_lut_slot
    lut_retry_cell = plan.alloc(bytes(8))          # [0]=attempts_left (max 5), [4]=next_try_ms (wrap-safe)
    lut_slot_cell = plan.alloc(bytes(4))           # u32: slot being loaded (re-checked vs lut_mode_addr before publish)
    cfg_path_ptr = plan.alloc(CFG_PATH)
    lut_legacy_ptr = plan.alloc(LUT_LEGACY_PATH)
    lut_slot_ptrs = [plan.alloc(p) for p in LUT_SLOT_PATHS]
    lut_slot_ptrs_tbl = plan.alloc(struct.pack(f'<{LUT_SLOT_COUNT}I', *lut_slot_ptrs))
    title_str_ptr = plan.alloc(_utf16_z(TITLE_STR))
    mark_str_ptr = plan.alloc(_utf16_z(MARK_STR))
    empty_str_ptr = plan.alloc(_utf16_z(EMPTY_STR))
    row_labels = [plan.alloc(_utf16_z(lbl)) for lbl, _, _ in ROW_SPECS]
    row_values = [
        [plan.alloc(_utf16_z(v)) for v in vals]
        for _, vals, _ in ROW_SPECS
    ]
    # Pack value pointer tables (exact length max+1; format_row clamps index <= mode_max_tbl[row])
    val_ptrs = [
        plan.alloc(struct.pack(f'<{len(vlist)}I', *vlist))
        for vlist in row_values
    ]
    label_ptrs_tbl = plan.alloc(struct.pack(f'<{ROW_COUNT}I', *row_labels))
    val_tbl_ptrs = plan.alloc(struct.pack(f'<{ROW_COUNT}I', *val_ptrs))
    mode_addrs_tbl = plan.alloc(struct.pack(
        f'<{ROW_COUNT}I', stamp_addr, rn_addr, star_addr, grain_addr, soft_addr, lut_mode_addr
    ))
    mode_max_tbl = plan.alloc(struct.pack('<8B', 2, 3, 3, 3, 3, LUT_SLOT_COUNT, 0, 0))  # inclusive max per row
    label_slot_tbl = plan.alloc(struct.pack(f'<{ROW_COUNT}H2x', *LABEL_SLOTS))
    value_slot_tbl = plan.alloc(struct.pack(f'<{ROW_COUNT}H2x', *VALUE_SLOTS))
    picker_lbl_slot_tbl = plan.alloc(struct.pack(f'<{PICKER_VIS_MAX}H', *PICKER_LABEL_SLOTS))
    picker_mrk_slot_tbl = plan.alloc(struct.pack(f'<{PICKER_VIS_MAX}H', *PICKER_MARK_SLOTS))
    picker_cids_tbl = plan.alloc(struct.pack(f'<{PICKER_MAX_CHOICES}I', *PICKER_CONTROL_IDS))
    picker_state = plan.alloc(bytes(16))  # [0]=row, [4]=count, [8]=current, [12]=last_scroll
    picker_active_cell = plan.alloc(bytes(4))  # 1 while PICKER_PAGE is open (guards root_cb0_wrap)

    # Optional RAM snapshot of last refreshed row text pointers (for debugging & Unicorn inspection)
    render_state = plan.alloc(bytes(16))  # [last_row, last_label_ptr, last_val_ptr, last_val_idx]

    # --- 2. Build custom ROOT_PAGE (0x3B0) object, callbacks, geometry, layout, native 0x1209 controls, meta ---
    setup_p_rom = 0x11D0D614 + (SETUP_PAGE_OBJ - 0xC1800000)
    setup_cb_rom = im.words(setup_p_rom + 16, 1)[0]
    setup_cb0 = im.words(setup_cb_rom, 1)[0]
    setup_meta_rom = 0x11D0D614 + (im.words(setup_p_rom + 40, 1)[0] - 0xC1800000)
    setup_layout_rom = im.words(setup_meta_rom + 8, 1)[0]
    root_cb_bytes = bytearray(im.read(setup_cb_rom, 20))
    root_cb = plan.alloc(bytes(root_cb_bytes))
    root_layout_bytes = bytearray(im.read(setup_layout_rom, 32))
    struct.pack_into('<I', root_layout_bytes, 0, TITLE_SLOT)
    # 0x1041b9d8 loops over 32-byte layout records until word[1] == 0.
    root_layout = plan.alloc(bytes(root_layout_bytes) + bytes(32))
    root_boxes = plan.alloc(struct.pack(
        f'<{ROW_COUNT * 4}h',
        *[v for i in range(ROW_COUNT) for v in (72, 62 + i * 52, 702, 110 + i * 52)],
    ))
    root_labels_g = plan.alloc(struct.pack(
        f'<{ROW_COUNT * 4}h',
        *[v for i in range(ROW_COUNT) for v in (78, 66 + i * 52, 460, 106 + i * 52)],
    ))
    root_values_g = plan.alloc(struct.pack(
        f'<{ROW_COUNT * 4}h',
        *[v for i in range(ROW_COUNT) for v in (470, 62 + i * 52, 702, 110 + i * 52)],
    ))
    root_geom = plan.alloc(struct.pack('<4I', ROW_COUNT, root_boxes, root_labels_g, root_values_g))
    root_ctrls = bytearray()
    for i, cid in enumerate(ROW_CONTROL_IDS):
        root_ctrls.extend(struct.pack('<7I', LABEL_SLOTS[i], 0xFFFF, 0xFFFF, 0, ROW_CTRL_FLAGS, VALUE_SLOTS[i], cid))
    root_ctrls_addr = plan.alloc(bytes(root_ctrls))
    # Minimal row event table (terminated by 0x307) so stock ROUTE_FN can move cursor & MENU-back safely
    row_ev_entries = (
        (EV_MENU_BACK, EV_FN_BACK, 0, 1),
        (EV_UP, EV_FN_UP, 0, STAY_DEST),
        (EV_DOWN, EV_FN_DOWN, 0, STAY_DEST),
        (EV_DIAL_PREV, EV_FN_UP, EV_PRED_DIAL, STAY_DEST),
        (EV_DIAL_NEXT, EV_FN_DOWN, EV_PRED_DIAL, STAY_DEST),
        (EV_LEFT, EV_FN_BACK, 0, BACK_DEST),
        (EV_RIGHT, EV_FN_NOP, 0, STAY_DEST),
        (EV_OK, EV_FN_NOP, 0, STAY_DEST),
        (EV_SUB_OK, EV_FN_NOP, 0, STAY_DEST),
        (EV_TOUCH_UP, EV_FN_NOP, 0, STAY_DEST),
        (SETUP_TAB_TERMINATOR, 0, 0, STAY_DEST),
    )
    root_ev_tbl = plan.alloc(struct.pack(f'<{len(row_ev_entries) * 4}I',
                                         *[w for entry in row_ev_entries for w in entry]))
    root_dispatch = plan.alloc(struct.pack(f'<{ROW_COUNT}I', *([root_ev_tbl] * ROW_COUNT)))
    root_meta = plan.alloc(struct.pack(
        '<7I', 0x1002, root_geom, root_layout, root_ctrls_addr, root_dispatch, (ROW_COUNT << 16) | ROW_COUNT, 0
    ))
    root_page_obj = plan.alloc(struct.pack(
        '<11I', (ROOT_PAGE << 16) | 2, ma.TAB_BAR_RAM, 0, 0, root_cb, 0, 0, 0, 0, 0, root_meta
    ))

    # --- 2b. Build shared Z30-style PICKER_PAGE (0x3B1) object, callbacks, dynamic geom/meta ---
    picker_cb_bytes = bytearray(im.read(setup_cb_rom, 20))
    picker_cb = plan.alloc(bytes(picker_cb_bytes))
    picker_layout_bytes = bytearray(im.read(setup_layout_rom, 32))
    struct.pack_into('<I', picker_layout_bytes, 0, PICKER_TITLE_SLOT)
    # 0x1041b9d8 loops over 32-byte layout records until word[1] == 0.
    picker_layout = plan.alloc(bytes(picker_layout_bytes) + bytes(32))
    picker_boxes = plan.alloc(struct.pack(
        f'<{PICKER_VIS_MAX * 4}h',
        *[v for i in range(PICKER_VIS_MAX) for v in (72, 62 + i * 52, 702, 110 + i * 52)],
    ))
    picker_labels_g = plan.alloc(struct.pack(
        f'<{PICKER_VIS_MAX * 4}h',
        *[v for i in range(PICKER_VIS_MAX) for v in (78, 66 + i * 52, 600, 106 + i * 52)],
    ))
    picker_marks_g = plan.alloc(struct.pack(
        f'<{PICKER_VIS_MAX * 4}h',
        *[v for i in range(PICKER_VIS_MAX) for v in (620, 62 + i * 52, 702, 110 + i * 52)],
    ))
    picker_geom_tpl = plan.alloc(struct.pack('<4I', PICKER_VIS_MAX, picker_boxes, picker_labels_g, picker_marks_g))
    picker_geom_copy = plan.alloc(bytes(16))
    picker_ctrls = bytearray()
    for i, cid in enumerate(PICKER_CONTROL_IDS):
        si = i & (PICKER_VIS_MAX - 1)
        picker_ctrls.extend(struct.pack('<7I', PICKER_LABEL_SLOTS[si], 0xFFFF, 0xFFFF, 0, PICKER_CTRL_FLAGS, PICKER_MARK_SLOTS[si], cid))
    picker_ctrls_addr = plan.alloc(bytes(picker_ctrls))
    picker_dispatch = plan.alloc(struct.pack(f'<{PICKER_MAX_CHOICES}I', *([root_ev_tbl] * PICKER_MAX_CHOICES)))
    picker_meta_tpl = plan.alloc(struct.pack(
        '<7I', 0x1002, picker_geom_tpl, picker_layout, picker_ctrls_addr, picker_dispatch,
        (PICKER_VIS_MAX << 16) | PICKER_MAX_CHOICES, 0
    ))
    picker_meta_copy = plan.alloc(bytes(28))
    picker_page_obj = plan.alloc(struct.pack(
        '<11I', (PICKER_PAGE << 16) | 2, root_page_obj, 0, 0, picker_cb, 0, 0, 0, 0, 0, picker_meta_copy
    ))

    # Reserve code stubs (NO ROW_RENDER hook — root_cb[0] & picker_cb[0] bind widgets to UTF-16 kind 3!)
    load_lut_slot = plan.alloc(bytes(768))
    lut_keepalive = plan.alloc(bytes(128))
    load_cfg = plan.alloc(bytes(384))
    save_cfg = plan.alloc(bytes(320))
    put_u16 = plan.alloc(bytes(64))
    bind_widget = plan.alloc(bytes(80))
    bind_root_widgets = plan.alloc(bytes(192))
    root_cb0_wrap = plan.alloc(bytes(80))
    picker_refresh = plan.alloc(bytes(352))
    picker_bind_widgets = plan.alloc(bytes(224))
    picker_cb0_wrap = plan.alloc(bytes(64))
    picker_open = plan.alloc(bytes(384))
    picker_close = plan.alloc(bytes(144))
    set_row_value = plan.alloc(bytes(256))
    refresh_row = plan.alloc(bytes(128))
    refresh_all = plan.alloc(bytes(128))
    cycle_row = plan.alloc(bytes(160))
    format_row = plan.alloc(bytes(112))
    open_root = plan.alloc(bytes(208))
    page_get_stub = plan.alloc(bytes(80))
    route_stub = plan.alloc(bytes(640))
    store_clamp = plan.alloc(bytes(64))
    restore_after = plan.alloc(bytes(208))
    restore_wrap = plan.alloc(bytes(48))
    # Patch ROOT_PAGE cb[0] & PICKER_PAGE cb[0] (stock 0x1041C4B2/0x1041C480/0x1041C35C).
    struct.pack_into('<I', root_cb_bytes, 0, root_cb0_wrap | 1)
    plan.put(root_cb, bytes(root_cb_bytes))
    struct.pack_into('<I', picker_cb_bytes, 0, picker_cb0_wrap | 1)
    plan.put(picker_cb, bytes(picker_cb_bytes))

    # --- 3b. load_lut_slot(r0=slot 0..8) -> r0 = 1 if loaded, 0 if off/missing/invalid/OOM ---
    # Reuses ONE 14,747 B WL3L buffer (lut_buf_cell) and ONE 131,072 B 32^3 delta-YUV buffer
    # (lut_yuv_buf_cell), adopting any legacy LUT.BIN buffers loaded by base init[0].
    # Slot 1 falls back to legacy A:\Z50\LUT.BIN if LUT01.BIN is absent.
    # AAPCS: push {r4-r7, lr} (20 B) + sub sp, #68 = 88 B (8-byte aligned).
    # Non-blocking ldrex/strex lock (lut_busy_cell) prevents concurrent races between
    # boot init, pri_tick_slot retry, and menu cycle_row.
    plan.put(load_lut_slot, assemble(f'''
        push {{r4-r7, lr}}; sub sp, #68;
        mov r7, r0;
        {constant("r4", lut_busy_cell)}
        ldrex r5, [r4]; cmp r5, #0; bne ll_busy_clrex;
        movs r5, #1; strex r6, r5, [r4]; cmp r6, #0; bne ll_busy;
        dmb ish;
        {constant("r4", lut_slot_cell)} str r7, [r4];
        {constant("r4", lut_buf_cell)} ldr r5, [r4];
        cmp r5, #0; bne ll_buf_ok;
        {constant("r0", lut_ptr_addr)} ldr r0, [r0]; cmp r0, #0; beq ll_buf_ok;
        subs r5, r0, #8; str r5, [r4];
        ll_buf_ok:
        {constant("r4", lut_yuv_buf_cell)} ldr r5, [r4];
        cmp r5, #0; bne ll_yuv_ok;
        {constant("r0", lut_yuv_ptr_addr)} ldr r0, [r0]; cmp r0, #0; beq ll_yuv_ok;
        str r0, [r4];
        ll_yuv_ok:
        cmp r7, #0; beq ll_off;
        cmp r7, #{LUT_SLOT_COUNT}; bhi ll_off;
        subs r1, r7, #1;
        {constant("r2", lut_slot_ptrs_tbl)} ldr r6, [r2, r1, lsl #2];
        mov r0, sp; movs r1, #48; {_n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; mov r1, r6; {_n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {_n(Z50_OPEN)}
        {constant("r1", Z50_FS_OK)} cmp r0, r1; beq ll_open_ok;
        ldr r0, [sp, #8]; cmp r0, #0; blt ll_try_leg;
        mov r0, sp; {_n(Z50_CLOSE)}
        ll_try_leg:
        cmp r7, #1; bne ll_off;
        mov r0, sp; movs r1, #48; {_n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; {constant("r1", lut_legacy_ptr)} {_n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {_n(Z50_OPEN)}
        {constant("r1", Z50_FS_OK)} cmp r0, r1; beq ll_open_ok;
        ldr r0, [sp, #8]; cmp r0, #0; blt ll_off;
        mov r0, sp; {_n(Z50_CLOSE)} b ll_off;
        ll_open_ok:
        {constant("r4", lut_buf_cell)} ldr r5, [r4];
        cmp r5, #0; bne ll_rd_init;
        {constant("r0", WL3L_FILE_BYTES)} movs r1, #0; {_n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq ll_close_off;
        mov r5, r0; str r5, [r4];
        ll_rd_init:
        movs r6, #0;
        ll_rd:
        mov r0, sp; adds r1, r5, r6;
        {constant("r2", WL3L_FILE_BYTES)} cmp r6, r2; bhs ll_hdr; subs r2, r2, r6;
        add r3, sp, #48; movs r7, #0; str r7, [r3];
        {_n(Z50_READ)} {constant("r1", Z50_FS_OK)} cmp r0, r1; bne ll_close_off;
        ldr r0, [sp, #48]; cmp r0, #0; beq ll_close_off;
        adds r6, r6, r0; b ll_rd;
        ll_hdr:
        mov r0, sp; {_n(Z50_CLOSE)}
        ldr r0, [r5, #0]; {constant("r1", WL3L_MAGIC)} cmp r0, r1; bne ll_off;
        ldrh r0, [r5, #4]; cmp r0, #17; bne ll_off;
        {constant("r4", lut_yuv_buf_cell)} ldr r6, [r4];
        cmp r6, #0; bne ll_exp;
        {constant("r0", LUT_YUV32_BYTES)} movs r1, #0; {_n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq ll_off;
        mov r6, r0; str r6, [r4];
        ll_exp:
        // Unpublish lut_yuv_ptr before re-expanding in-place so jpeg_encode never sees a half-built table.
        {constant("r1", lut_yuv_ptr_addr)} movs r0, #0; str r0, [r1];
        dmb ish;
        adds r0, r5, #8; mov r1, r6;
        {constant("r12", lut_expand_addr | 1)} blx r12;
        cmp r0, #1; bne ll_off;
        // Re-check lut_mode_addr right before publishing so a concurrent mode change cannot be overwritten.
        {constant("r1", lut_slot_cell)} ldr r0, [r1];
        {constant("r1", lut_mode_addr)} ldr r2, [r1];
        cmp r0, r2; bne ll_stale;
        dmb ish;
        adds r0, r5, #8; {constant("r1", lut_ptr_addr)} str r0, [r1];
        {constant("r1", lut_yuv_ptr_addr)} str r6, [r1];
        movs r0, #1; b ll_ret;
        ll_stale:
        movs r0, #0; b ll_ret;
        ll_close_off:
        mov r0, sp; {_n(Z50_CLOSE)}
        ll_off:
        {constant("r1", lut_ptr_addr)} movs r0, #0; str r0, [r1];
        {constant("r1", lut_yuv_ptr_addr)} str r0, [r1];
        ll_ret:
        dmb ish;
        {constant("r4", lut_busy_cell)} movs r5, #0; str r5, [r4];
        add sp, #68; pop {{r4-r7, pc}};
        ll_busy_clrex:
        clrex;
        ll_busy:
        movs r0, #0; add sp, #68; pop {{r4-r7, pc}};
    ''', load_lut_slot, 768))

    # --- 3c. lut_keepalive(): called from pri_tick_slot (LV overlay context) ---
    # Zero-cost fast path once loaded (or when lut_mode == 0). If boot load_cfg() set
    # lut_mode != 0 but load_lut_slot() failed transiently (e.g. early boot FS/pool timing),
    # retries at most 5 times spaced 1000 ms apart (~5 s boot window; slow SD card may
    # briefly pause one LV frame during retry). Wrap-safe ms_clock check.
    # AAPCS: push {r4-r6, lr} = 16 B (8-byte aligned).
    plan.put(lut_keepalive, assemble(f'''
        push {{r4-r6, lr}};
        {constant("r4", lut_mode_addr)} ldr r5, [r4];
        cmp r5, #1; blo lk_ret;
        cmp r5, #{LUT_SLOT_COUNT}; bhi lk_ret;
        {constant("r4", lut_yuv_ptr_addr)} ldr r0, [r4];
        cmp r0, #0; bne lk_ret;
        {constant("r4", lut_retry_cell)} ldr r6, [r4, #0];
        cmp r6, #0; beq lk_ret;
        {constant("r0", Z50_MS_CLOCK)} ldr r1, [r0];
        ldr r2, [r4, #4];
        subs r3, r1, r2; cmp r3, #0; blt lk_ret;
        subs r6, r6, #1; str r6, [r4, #0];
        addw r1, r1, #1000; str r1, [r4, #4];
        mov r0, r5;
        {constant("r12", load_lut_slot | 1)} blx r12;
        cmp r0, #1; bne lk_ret;
        {constant("r4", lut_retry_cell)} movs r0, #0; str r0, [r4, #0];
        lk_ret:
        pop {{r4-r6, pc}};
    ''', lut_keepalive, 128))
    plan.put(lut_keepalive_cb, struct.pack('<I', lut_keepalive | 1))

    # --- 4. Assemble WL.CFG load/save (WLC2, 12 B) ---
    # load_cfg() -> r0 = 1 (never blocks boot even if file missing or corrupt)
    # AAPCS: push {r4-r6, lr} (16 B) + sub sp, #72 = 88 B (8-byte aligned).
    plan.put(load_cfg, assemble(f'''
        push {{r4-r6, lr}}; sub sp, #72;
        mov r0, sp; movs r1, #48; {_n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; {constant("r1", cfg_path_ptr)} {_n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {_n(Z50_OPEN)}
        {constant("r1", Z50_FS_OK)} cmp r0, r1; beq lc_open_ok;
        ldr r0, [sp, #8]; cmp r0, #0; blt lc_done;
        mov r0, sp; {_n(Z50_CLOSE)} b lc_done;
        lc_open_ok:
        movs r0, #0; str r0, [sp, #48]; str r0, [sp, #52]; str r0, [sp, #56]; str r0, [sp, #60];
        mov r0, sp; add r1, sp, #52; movs r2, #{CFG_SIZE}; add r3, sp, #48; {_n(Z50_READ)}
        mov r4, r0; mov r0, sp; {_n(Z50_CLOSE)}
        {constant("r1", Z50_FS_OK)} cmp r4, r1; bne lc_done;
        ldr r0, [sp, #48]; cmp r0, #{CFG_SIZE}; bne lc_done;
        ldr r0, [sp, #52]; {constant("r1", CFG_MAGIC)} cmp r0, r1; bne lc_done;
        ldrb r0, [sp, #56]; cmp r0, #2; bhi lc_r1; {constant("r4", stamp_addr)} str r0, [r4];
        lc_r1: ldrb r0, [sp, #57]; cmp r0, #3; bhi lc_r2;
        {constant("r4", rn_addr)} str r0, [r4];
        {constant("r4", rn_applied_addr)} movs r1, #0; str r1, [r4];
        cmp r0, #0; beq lc_r2;
        {constant("r12", rn_apply_fn | 1)} blx r12;
        {constant("r4", rn_applied_addr)} str r0, [r4];
        lc_r2: ldrb r0, [sp, #58]; cmp r0, #3; bhi lc_r3; {constant("r4", star_addr)} str r0, [r4];
        lc_r3: ldrb r0, [sp, #59]; cmp r0, #3; bhi lc_r4; {constant("r4", grain_addr)} str r0, [r4];
        lc_r4: ldrb r0, [sp, #60]; cmp r0, #3; bhi lc_r5; {constant("r4", soft_addr)} str r0, [r4];
        lc_r5: ldrb r0, [sp, #61]; cmp r0, #{LUT_SLOT_COUNT}; bhi lc_mark;
        {constant("r4", lut_mode_addr)} str r0, [r4];
        mov r5, r0;
        {constant("r12", load_lut_slot | 1)} blx r12;
        {constant("r4", lut_retry_cell)}
        cmp r5, #0; beq lc_lut_ok;
        cmp r0, #1; beq lc_lut_ok;
        movs r0, #5; str r0, [r4, #0]; movs r0, #0; str r0, [r4, #4]; b lc_mark;
        lc_lut_ok: movs r0, #0; str r0, [r4, #0]; str r0, [r4, #4];
        lc_mark: {constant("r4", cfg_loaded_cell)} movs r0, #1; str r0, [r4];
        lc_done: movs r0, #1; add sp, #72; pop {{r4-r6, pc}};
    ''', load_cfg, 384))

    # save_cfg() -> r0 = 1 on success, 0 on failure
    # AAPCS: push {r4-r6, lr} (16 B) + sub sp, #72 = 88 B (8-byte aligned).
    plan.put(save_cfg, assemble(f'''
        push {{r4-r6, lr}}; sub sp, #72;
        {constant("r0", CFG_MAGIC)} str r0, [sp, #52];
        {constant("r4", stamp_addr)} ldr r0, [r4]; strb r0, [sp, #56];
        {constant("r4", rn_addr)} ldr r0, [r4]; strb r0, [sp, #57];
        {constant("r4", star_addr)} ldr r0, [r4]; strb r0, [sp, #58];
        {constant("r4", grain_addr)} ldr r0, [r4]; strb r0, [sp, #59];
        {constant("r4", soft_addr)} ldr r0, [r4]; strb r0, [sp, #60];
        {constant("r4", lut_mode_addr)} ldr r0, [r4]; strb r0, [sp, #61];
        movs r0, #0; strh r0, [sp, #62];
        mov r0, sp; movs r1, #48; {_n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; {constant("r1", cfg_path_ptr)} {_n(Z50_SET_PATH)}
        mov r0, sp; {constant("r1", Z50_FS_CREATE)} movs r2, #0; {_n(Z50_OPEN)}
        {constant("r1", Z50_FS_OK)} cmp r0, r1; bne sc_fail;
        movs r0, #0; str r0, [sp, #48];
        ldr r0, [sp, #8]; add r1, sp, #52; movs r2, #{CFG_SIZE}; add r3, sp, #48; {_n(Z50_FD_WRITE)}
        mov r4, r0; mov r0, sp; {_n(Z50_CLOSE)}
        mov r5, r0;
        cmp r4, #0; blt sc_zero;
        {constant("r1", Z50_FS_OK)} cmp r5, r1; bne sc_zero;
        ldr r0, [sp, #48]; cmp r0, #{CFG_SIZE}; bne sc_zero;
        movs r0, #1; b sc_ret;
        sc_fail: ldr r0, [sp, #8]; cmp r0, #0; blt sc_zero; {_n(Z50_FD_CLOSE)}
        sc_zero: movs r0, #0;
        sc_ret: add sp, #72; pop {{r4-r6, pc}};
    ''', save_cfg, 320))

    # --- 5. Row helpers: cycle_row, format_row, refresh_row, refresh_all ---
    # format_row(r0=row) -> r0=label_cstr, r1=value_cstr, r2=cur_val (0 if out of range)
    plan.put(format_row, assemble(f'''
        push {{r4-r5, lr}};
        cmp r0, #{ROW_COUNT}; bhs fr_bad;
        mov r4, r0;
        {constant("r2", mode_addrs_tbl)} ldr r2, [r2, r4, lsl #2]; ldr r2, [r2];
        {constant("r3", mode_max_tbl)} ldrb r3, [r3, r4];
        cmp r2, r3; bls fr_ok; movs r2, #0;
        fr_ok:
        {constant("r3", label_ptrs_tbl)} ldr r0, [r3, r4, lsl #2];
        {constant("r3", val_tbl_ptrs)} ldr r3, [r3, r4, lsl #2];
        ldr r1, [r3, r2, lsl #2];
        pop {{r4-r5, pc}};
        fr_bad: movs r0, #0; movs r1, #0; movs r2, #0; pop {{r4-r5, pc}};
    ''', format_row, 112))

    # put_u16(r0=utf16_ptr, r1=slot_id): guarded write via TEXT_UTF16_FN(style 0x75),
    # then override runtime style byte 0 (0xC201EF28) to font[2] (zh-Hans, 847 glyphs).
    # AAPCS: push {r4, lr} = 8 B aligned.
    plan.put(put_u16, assemble(f'''
        push {{r4, lr}};
        {constant("r2", TEXT_SLOTS_RAM)}
        add.w r3, r1, r1, lsl #1;
        add.w r2, r2, r3, lsl #2;
        ldr r2, [r2, #4];
        cmp r2, #0; beq pu_done;
        movs r2, #{UNICODE_STYLE};
        {constant("r12", ma.TEXT_UTF16_FN | 1)} blx r12;
        {constant("r2", RUNTIME_UNICODE_STYLE)} movs r3, #{HANS_FONT}; strb r3, [r2];
        pu_done: pop {{r4, pc}};
    ''', put_u16, 64))

    # bind_widget(r0=widget, r1=slot_id): transition widget to UTF-16 kind 3 via kind 0 first
    # (stock 0x10461C2A forbids direct 1/2 -> 3 transition). Safe no-op if NULL or already bound.
    # AAPCS: push {r4-r6, lr} = 16 B aligned.
    plan.put(bind_widget, assemble(f'''
        push {{r4-r6, lr}};
        movs r4, r0; beq bw_done;
        mov r5, r1;
        ldr r2, [r4, #12]; cmp r2, #3; bne bw_set;
        ldr r2, [r4, #8]; cmp r2, r5; beq bw_done;
        bw_set:
        mov r0, r4; movs r1, #0; movs r2, #0;
        {constant("r12", ma.WIDGET_BIND | 1)} blx r12;
        mov r0, r4; mov r1, r5; movs r2, #3;
        {constant("r12", ma.WIDGET_BIND | 1)} blx r12;
        bw_done: pop {{r4-r6, pc}};
    ''', bind_widget, 80))

    # bind_root_widgets(r0=root_page_obj): bind title (0x944), labels (layer 1), values (0x10414924).
    # Guards page->obj_c, page->widgets, and both widget array pointers against NULL.
    # AAPCS: push {r4-r6, lr} = 16 B aligned.
    plan.put(bind_root_widgets, assemble(f'''
        push {{r4-r6, lr}};
        movs r4, r0; beq br_done;
        ldr r1, [r4, #12]; cmp r1, #0; beq br_rows;
        {constant("r0", TITLE_WIDGET_ID)}
        {constant("r12", ma.WIDGET_FIND | 1)} blx r12;
        {constant("r1", TITLE_SLOT)}
        {constant("r12", bind_widget | 1)} blx r12;
        br_rows:
        ldr r5, [r4, #36]; cmp r5, #0; beq br_done;
        ldr r0, [r5, #8]; cmp r0, #0; beq br_vals;
        movs r6, #0;
        br_lloop:
        cmp r6, #{ROW_COUNT}; bhs br_vals;
        mov r0, r5; movs r1, #1; mov r2, r6;
        {constant("r12", ma.WIDGET_LAYER_GET | 1)} blx r12;
        {constant("r1", label_slot_tbl)} ldrh r1, [r1, r6, lsl #1];
        {constant("r12", bind_widget | 1)} blx r12;
        adds r6, r6, #1; b br_lloop;
        br_vals:
        ldr r0, [r5, #12]; cmp r0, #0; beq br_done;
        movs r6, #0;
        br_vloop:
        cmp r6, #{ROW_COUNT}; bhs br_done;
        mov r0, r5; mov r1, r6; movs r2, #0;
        {constant("r12", ma.WIDGET_VALUE_GET | 1)} blx r12;
        {constant("r1", value_slot_tbl)} ldrh r1, [r1, r6, lsl #1];
        {constant("r12", bind_widget | 1)} blx r12;
        adds r6, r6, #1; b br_vloop;
        br_done: pop {{r4-r6, pc}};
    ''', bind_root_widgets, 192))

    # root_cb0_wrap(r0=page_obj): calls copied stock setup_cb[0], preserves its return r0,
    # then refreshes UTF-16 slots (re-applying font[2]) and binds ROOT_PAGE widgets.
    # Skips refresh/bind while PICKER_PAGE is active because PAGE_SHOW_REDRAW @ 0x1041C992
    # calls parent (root_page_obj) cb[0] right after picker_cb0_wrap, which would overwrite
    # TITLE_SLOT (280) back to root title.
    # AAPCS: push {r4-r6, lr} = 16 B aligned.
    plan.put(root_cb0_wrap, assemble(f'''
        push {{r4-r6, lr}};
        mov r4, r0;
        {constant("r12", setup_cb0 | 1)} blx r12;
        mov r5, r0;
        {constant("r0", root_page_obj)} cmp r4, r0; bne rc_done;
        {constant("r0", picker_active_cell)} ldr r0, [r0]; cmp r0, #0; bne rc_done;
        {constant("r12", refresh_all | 1)} blx r12;
        mov r0, r4; {constant("r12", bind_root_widgets | 1)} blx r12;
        rc_done: mov r0, r5; pop {{r4-r6, pc}};
    ''', root_cb0_wrap, 80))

    # refresh_row(r0=row) -> writes row's UTF-16 label & current value into native text slots (281..290)
    plan.put(refresh_row, assemble(f'''
        push {{r4-r6, lr}};
        mov r4, r0;
        {constant("r12", format_row | 1)} blx r12;
        cmp r0, #0; beq rf_done;
        {constant("r5", render_state)}
        str r4, [r5, #0]; str r0, [r5, #4]; str r1, [r5, #8]; str r2, [r5, #12];
        mov r6, r1;
        {constant("r1", label_slot_tbl)} ldrh r1, [r1, r4, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        mov r0, r6;
        {constant("r1", value_slot_tbl)} ldrh r1, [r1, r4, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        rf_done: pop {{r4-r6, pc}};
    ''', refresh_row, 128))

    # refresh_all() -> writes title slot 280 + all 5 rows' UTF-16 label/value slots
    # Guarded by TEXT_SLOTS_RAM[TITLE_SLOT].ptr != 0 so early calls never deref NULL.
    plan.put(refresh_all, assemble(f'''
        push {{r4, lr}};
        {constant("r0", TEXT_SLOTS_RAM)} ldr.w r0, [r0, #{TITLE_SLOT * 12 + 4}];
        cmp r0, #0; beq ra_end;
        {constant("r0", title_str_ptr)} {constant("r1", TITLE_SLOT)}
        {constant("r12", put_u16 | 1)} blx r12;
        movs r4, #0;
        ra_loop:
        cmp r4, #{ROW_COUNT}; bhs ra_end;
        mov r0, r4; {constant("r12", refresh_row | 1)} blx r12;
        adds r4, r4, #1; b ra_loop;
        ra_end: pop {{r4, pc}};
    ''', refresh_all, 128))

    # set_row_value(r0=row, r1=new_val) -> writes live mode word (clamped 0..max),
    # applies red-night / photo-lut side effects, marks cfg_loaded=1, refreshes root row, persists WL.CFG.
    # AAPCS: push {r4-r7, lr} = 20 B -> add sub sp, #4 = 24 B (8-byte aligned).
    plan.put(set_row_value, assemble(f'''
        push {{r4-r7, lr}}; sub sp, #4;
        cmp r0, #{ROW_COUNT}; bhs sv_bad;
        mov r7, r0;
        {constant("r2", mode_max_tbl)} ldrb r3, [r2, r7];
        cmp r1, r3; it hi; movhi r1, #0;
        mov r4, r1;
        {constant("r2", mode_addrs_tbl)} ldr r6, [r2, r7, lsl #2];
        str r4, [r6];
        cmp r7, #1; bne sv_no_rn;
        {constant("r2", rn_applied_addr)} movs r1, #0; str r1, [r2];
        mov r0, r4;
        {constant("r12", rn_apply_fn | 1)} blx r12;
        {constant("r2", rn_applied_addr)} str r0, [r2];
        sv_no_rn:
        cmp r7, #{LUT_ROW_IDX}; bne sv_no_lut;
        mov r0, r4;
        {constant("r12", load_lut_slot | 1)} blx r12;
        {constant("r2", lut_retry_cell)}
        cmp r4, #0; beq sv_lut_clr;
        cmp r0, #1; beq sv_lut_clr;
        movs r0, #5; str r0, [r2, #0]; movs r0, #0; str r0, [r2, #4]; b sv_no_lut;
        sv_lut_clr: movs r0, #0; str r0, [r2, #0]; str r0, [r2, #4];
        sv_no_lut:
        {constant("r2", cfg_loaded_cell)} movs r0, #1; str r0, [r2];
        mov r0, r7; {constant("r12", refresh_row | 1)} blx r12;
        {constant("r12", save_cfg | 1)} blx r12;
        {constant("r2", save_ok_cell)} str r0, [r2];
        rsb r0, r0, #1; {constant("r2", cfg_dirty_cell)} str r0, [r2];
        mov r0, r4; add sp, #4; pop {{r4-r7, pc}};
        sv_bad: movs r0, #0; add sp, #4; pop {{r4-r7, pc}};
    ''', set_row_value, 256))

    # cycle_row(r0=row, r1=delta): wraps mod (max+1) and delegates to set_row_value.
    # AAPCS: push {r4-r6, lr} = 16 B (8-byte aligned).
    plan.put(cycle_row, assemble(f'''
        push {{r4-r6, lr}};
        cmp r0, #{ROW_COUNT}; bhs cr_bad;
        mov r4, r0; mov r5, r1;
        {constant("r2", mode_addrs_tbl)} ldr r6, [r2, r4, lsl #2];
        {constant("r2", mode_max_tbl)} ldrb r3, [r2, r4]; adds r3, r3, #1;
        ldr r0, [r6];
        adds r0, r0, r5;
        cr_neg: cmp r0, #0; bge cr_hi; adds r0, r0, r3; b cr_neg;
        cr_hi: cmp r0, r3; blt cr_go; subs r0, r0, r3; b cr_hi;
        cr_go: mov r1, r0; mov r0, r4;
        {constant("r12", set_row_value | 1)} blx r12;
        pop {{r4-r6, pc}};
        cr_bad: movs r0, #0; pop {{r4-r6, pc}};
    ''', cycle_row, 160))

    # --- 5b. Z30-style shared choice picker helpers ---
    # picker_refresh(): writes title slot 263 + visible 8 label/mark slots (264..279) with '*' on current.
    # AAPCS: push {r4-r11, lr} = 36 B -> sub sp, #4 = 40 B (8-byte aligned).
    plan.put(picker_refresh, assemble(f'''
        push {{r4-r11, lr}}; sub sp, #4;
        {constant("r0", TEXT_SLOTS_RAM)} ldr.w r0, [r0, #{PICKER_TITLE_SLOT * 12 + 4}];
        cmp r0, #0; beq pr_done;
        {constant("r4", picker_state)}
        ldr r5, [r4, #0]; cmp r5, #{ROW_COUNT}; bhs pr_done;
        ldr r6, [r4, #4];
        ldr r7, [r4, #8];
        {constant("r0", label_ptrs_tbl)} ldr r0, [r0, r5, lsl #2];
        {constant("r1", PICKER_TITLE_SLOT)}
        {constant("r12", put_u16 | 1)} blx r12;
        {constant("r0", label_ptrs_tbl)} ldr r0, [r0, r5, lsl #2];
        {constant("r1", TITLE_SLOT)}
        {constant("r12", put_u16 | 1)} blx r12;
        {constant("r0", val_tbl_ptrs)} ldr r8, [r0, r5, lsl #2];
        {constant("r0", picker_page_obj)} ldrh r9, [r0, #0x18];
        str r9, [r4, #12];
        movs r10, #0;
        pr_loop:
        cmp r10, #{PICKER_VIS_MAX}; bhs pr_done;
        add r11, r9, r10;
        cmp r11, r6; bhs pr_empty;
        ldr r0, [r8, r11, lsl #2];
        {constant("r1", picker_lbl_slot_tbl)} ldrh r1, [r1, r10, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        {constant("r0", empty_str_ptr)}
        cmp r11, r7; bne pr_mrk;
        {constant("r0", mark_str_ptr)}
        pr_mrk:
        {constant("r1", picker_mrk_slot_tbl)} ldrh r1, [r1, r10, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        adds r10, r10, #1; b pr_loop;
        pr_empty:
        {constant("r0", empty_str_ptr)}
        {constant("r1", picker_lbl_slot_tbl)} ldrh r1, [r1, r10, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        {constant("r0", empty_str_ptr)}
        {constant("r1", picker_mrk_slot_tbl)} ldrh r1, [r1, r10, lsl #1];
        {constant("r12", put_u16 | 1)} blx r12;
        adds r10, r10, #1; b pr_loop;
        pr_done: add sp, #4; pop {{r4-r11, pc}};
    ''', picker_refresh, 352))

    # picker_bind_widgets(r0=picker_page_obj): bind title + visible labels/marks (min(count,8)) to UTF-16 kind 3 via kind 0.
    # AAPCS: push {r4-r7, lr} = 20 B -> sub sp, #4 = 24 B (8-byte aligned).
    plan.put(picker_bind_widgets, assemble(f'''
        push {{r4-r7, lr}}; sub sp, #4;
        movs r4, r0; beq pb_done;
        {constant("r0", picker_state)} ldr r7, [r0, #4];
        cmp r7, #{PICKER_VIS_MAX}; it hi; movhi r7, #{PICKER_VIS_MAX};
        ldr r1, [r4, #12]; cmp r1, #0; beq pb_rows;
        {constant("r0", TITLE_WIDGET_ID)}
        {constant("r12", ma.WIDGET_FIND | 1)} blx r12;
        {constant("r1", PICKER_TITLE_SLOT)}
        {constant("r12", bind_widget | 1)} blx r12;
        pb_rows:
        ldr r5, [r4, #36]; cmp r5, #0; beq pb_done;
        ldr r0, [r5, #8]; cmp r0, #0; beq pb_vals;
        movs r6, #0;
        pb_lloop:
        cmp r6, r7; bhs pb_vals;
        mov r0, r5; movs r1, #1; mov r2, r6;
        {constant("r12", ma.WIDGET_LAYER_GET | 1)} blx r12;
        {constant("r1", picker_lbl_slot_tbl)} ldrh r1, [r1, r6, lsl #1];
        {constant("r12", bind_widget | 1)} blx r12;
        adds r6, r6, #1; b pb_lloop;
        pb_vals:
        ldr r0, [r5, #12]; cmp r0, #0; beq pb_done;
        movs r6, #0;
        pb_vloop:
        cmp r6, r7; bhs pb_done;
        mov r0, r5; mov r1, r6; movs r2, #0;
        {constant("r12", ma.WIDGET_VALUE_GET | 1)} blx r12;
        {constant("r1", picker_mrk_slot_tbl)} ldrh r1, [r1, r6, lsl #1];
        {constant("r12", bind_widget | 1)} blx r12;
        adds r6, r6, #1; b pb_vloop;
        pb_done: add sp, #4; pop {{r4-r7, pc}};
    ''', picker_bind_widgets, 224))

    # picker_cb0_wrap(r0=page_obj): calls setup_cb0, preserves r0, refreshes picker slots & binds widgets.
    plan.put(picker_cb0_wrap, assemble(f'''
        push {{r4-r6, lr}};
        mov r4, r0;
        {constant("r12", setup_cb0 | 1)} blx r12;
        mov r5, r0;
        {constant("r0", picker_page_obj)} cmp r4, r0; bne pc_done;
        {constant("r12", picker_refresh | 1)} blx r12;
        mov r0, r4; {constant("r12", picker_bind_widgets | 1)} blx r12;
        pc_done: mov r0, r5; pop {{r4-r6, pc}};
    ''', picker_cb0_wrap, 64))

    # picker_open(r0=row): initializes dynamic meta/geom copy for row's option count,
    # opens picker on the screen holding current choice, refreshes slots, redraws & focuses current.
    # AAPCS: push {r4-r8, lr} = 24 B (8-byte aligned).
    plan.put(picker_open, assemble(f'''
        push {{r4-r8, lr}};
        cmp r0, #{ROW_COUNT}; bhs po_done;
        mov r4, r0;
        {constant("r1", mode_max_tbl)} ldrb r5, [r1, r4]; adds r5, r5, #1;
        {constant("r1", mode_addrs_tbl)} ldr r1, [r1, r4, lsl #2]; ldr r6, [r1];
        cmp r6, r5; it hs; movhs r6, #0;
        // Copy 28 B meta template -> picker_meta_copy, 16 B geom template -> picker_geom_copy
        {constant("r1", picker_meta_tpl)} {constant("r2", picker_meta_copy)} movs r3, #0;
        po_m: ldr r0, [r1, r3]; str r0, [r2, r3]; adds r3, #4; cmp r3, #28; blo po_m;
        {constant("r1", picker_geom_tpl)} {constant("r7", picker_geom_copy)} movs r3, #0;
        po_g: ldr r0, [r1, r3]; str r0, [r7, r3]; adds r3, #4; cmp r3, #16; blo po_g;
        str r7, [r2, #4];
        mov r0, r5; cmp r0, #{PICKER_VIS_MAX}; it hi; movhi r0, #{PICKER_VIS_MAX};
        str r0, [r7, #0];
        orr r0, r5, r0, lsl #16; str r0, [r2, #20];
        // Position scroll/screen cursor on current choice
        {constant("r8", picker_page_obj)}
        bic r1, r6, #{PICKER_VIS_MAX - 1};
        strh r1, [r8, #0x18];
        subs r0, r6, r1; strh r0, [r8, #0x16];
        {constant("r0", picker_state)}
        str r4, [r0, #0]; str r5, [r0, #4]; str r6, [r0, #8]; str r1, [r0, #12];
        {constant("r0", picker_active_cell)} movs r1, #1; str r1, [r0];
        {constant("r12", picker_refresh | 1)} blx r12;
        mov r0, r8; {constant("r12", picker_bind_widgets | 1)} blx r12;
        movs r0, #2; {constant("r1", PICKER_PAGE)} {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        mov r0, r8; {constant("r12", picker_bind_widgets | 1)} blx r12;
        mov r0, r8; {constant("r1", picker_cids_tbl)} ldr r1, [r1, r6, lsl #2];
        {constant("r12", CTRL_FOCUS_DRAW | 1)} blx r12;
        po_done: pop {{r4-r8, pc}};
    ''', picker_open, 384))

    # picker_close(): clears picker_active_cell, restores ROOT_PAGE title, refreshes parent row,
    # redraws TAB_BAR + ROOT_PAGE & restores focus.
    # AAPCS: push {r4-r6, lr} = 16 B (8-byte aligned).
    plan.put(picker_close, assemble(f'''
        push {{r4-r6, lr}};
        {constant("r0", picker_active_cell)} movs r1, #0; str r1, [r0];
        {constant("r0", picker_state)} ldr r4, [r0, #0];
        cmp r4, #{ROW_COUNT}; it hs; movhs r4, #0;
        {constant("r0", title_str_ptr)} {constant("r1", TITLE_SLOT)}
        {constant("r12", put_u16 | 1)} blx r12;
        mov r0, r4; {constant("r12", refresh_row | 1)} blx r12;
        movs r0, #2; movs r1, #{ma.TAB_BAR_PAGE_INDEX}; {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        movs r0, #2; {constant("r1", ROOT_PAGE)} {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        {constant("r5", root_page_obj)}
        ldr r0, [r5, #40]; ldr r0, [r0, #12];
        movs r1, #28; mla r0, r4, r1, r0; ldr r1, [r0, #24];
        mov r0, r5;
        {constant("r12", CTRL_FOCUS_DRAW | 1)} blx r12;
        pop {{r4-r6, pc}};
    ''', picker_close, 144))

    # --- 6. Root open handler & hooks on PAGE_GET, STORE_SITE, RESTORE_SITE, ROUTE_FN ---
    plan.put(open_root, assemble(f'''
        push {{r4, lr}};
        {constant("r4", picker_active_cell)} movs r0, #0; str r0, [r4];
        {constant("r4", cfg_loaded_cell)} ldr r0, [r4]; cmp r0, #0; bne or_ref;
        {constant("r12", load_cfg | 1)} blx r12;
        ldr r0, [r4]; cmp r0, #0; bne or_ref;
        movs r0, #2; str r0, [r4];
        or_ref:
        {constant("r12", refresh_all | 1)} blx r12;
        {constant("r4", root_page_obj)} movs r2, #0; strh r2, [r4, #0x16]; strh r2, [r4, #0x18];
        movs r0, #2; {constant("r1", ROOT_PAGE)} {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        mov r0, r4; {constant("r1", ROW_CONTROL_IDS[0])} {constant("r12", CTRL_FOCUS_DRAW | 1)} blx r12;
        movs r0, #0; pop {{r4, pc}};
    ''', open_root, 208))

    plan.put(page_get_stub, assemble(f'''
        cmp r0, #2; bne pg_stock;
        {constant("r2", ROOT_PAGE)} cmp r1, r2; bne pg_chk_pk;
        {constant("r0", root_page_obj)} bx lr;
        pg_chk_pk:
        {constant("r2", PICKER_PAGE)} cmp r1, r2; bne pg_stock;
        {constant("r0", picker_page_obj)} bx lr;
        pg_stock:
        cmp r0, #7; mov r2, r0; mov.w r0, #0; bhs pg_bhs;
        ldr.w pc, ={PAGE_GET_RESUME | 1};
        pg_bhs:
        ldr.w pc, ={PAGE_GET_BHS | 1};
    ''', page_get_stub, 80))

    # ROUTE_FN hook (0x10384326): Z30 / Nikon native interaction logic.
    #   - On ROOT_PAGE (0x3B0):
    #     * OK (0x24F/0x263/0x270) or Right (0x24A): opens shared PICKER_PAGE for current row.
    #     * EV_MENU_BACK (0x242): retries save_cfg() if cfg_dirty_cell=1, then passes to stock.
    #     * Up/Down/Left/Dials: pass transparently to stock.
    #   - On PICKER_PAGE (0x3B1):
    #     * OK (0x24F/0x263/0x270): commits chosen option via set_row_value(), saves WL.CFG,
    #       returns to ROOT_PAGE on the same row.
    #     * Left (0x249) / EV_MENU_BACK (0x242): cancels without changing & returns to ROOT_PAGE.
    #     * Up/Down/Dials: wraps 0..count-1, updates scroll/screen cursor, refreshes slots on page flip.
    # All other pages and events pass transparently to stock ROUTE_FN.
    # AAPCS: push {r0-r6, lr} = 32 B (8-byte aligned).
    plan.put(route_stub, assemble(f'''
        push {{r0-r6, lr}};
        {constant("r2", picker_page_obj)} cmp r0, r2; beq rt_picker;
        {constant("r2", root_page_obj)} cmp r0, r2; bne rt_stock;
        mov r4, r0;
        ldr r3, [sp, #4];
        {constant("r2", EV_MENU_BACK)} cmp r3, r2; beq rt_back;
        {constant("r2", EV_LEFT)} cmp r3, r2; beq rt_to_tab;
        {constant("r2", EV_RIGHT)} cmp r3, r2; beq rt_open_pk;
        {constant("r2", EV_OK)} cmp r3, r2; beq rt_open_pk;
        {constant("r2", EV_SUB_OK)} cmp r3, r2; beq rt_open_pk;
        {constant("r2", EV_OK_BTN)} cmp r3, r2; beq rt_open_pk;
        b rt_stock;
        rt_to_tab:
        movs r0, #2; movs r1, #{ma.TAB_BAR_PAGE_INDEX}; {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        {constant("r0", ma.TAB_BAR_RAM)} {constant("r1", ROOT_CONTROL_ID)}
        {constant("r12", CTRL_FOCUS_DRAW | 1)} blx r12;
        add sp, #4; pop {{r1-r6, lr}};
        {constant("r0", BACK_DEST)} bx lr;
        rt_open_pk:
        ldrh r0, [r4, #0x16]; ldrh r2, [r4, #0x18]; add r0, r0, r2;
        cmp r0, #{ROW_COUNT}; bhs rt_ret;
        {constant("r12", picker_open | 1)} blx r12;
        add sp, #4; pop {{r1-r6, lr}};
        {constant("r0", PICKER_PAGE)} bx lr;
        rt_back:
        {constant("r2", cfg_dirty_cell)} ldr r0, [r2]; cmp r0, #0; beq rt_stock;
        {constant("r12", save_cfg | 1)} blx r12;
        {constant("r2", save_ok_cell)} str r0, [r2];
        rsb r0, r0, #1; {constant("r2", cfg_dirty_cell)} str r0, [r2];
        b rt_stock;

        rt_picker:
        mov r4, r0;
        ldr r3, [sp, #4];
        {constant("r2", EV_MENU_BACK)} cmp r3, r2; beq pk_cancel;
        {constant("r2", EV_LEFT)} cmp r3, r2; beq pk_cancel;
        {constant("r2", EV_OK)} cmp r3, r2; beq pk_ok;
        {constant("r2", EV_SUB_OK)} cmp r3, r2; beq pk_ok;
        {constant("r2", EV_OK_BTN)} cmp r3, r2; beq pk_ok;
        {constant("r2", EV_UP)} cmp r3, r2; beq pk_up;
        {constant("r2", EV_DIAL_PREV)} cmp r3, r2; beq pk_up;
        {constant("r2", EV_DOWN)} cmp r3, r2; beq pk_down;
        {constant("r2", EV_DIAL_NEXT)} cmp r3, r2; beq pk_down;
        b rt_ret;
        pk_cancel:
        {constant("r12", picker_close | 1)} blx r12;
        add sp, #4; pop {{r1-r6, lr}};
        {constant("r0", ROOT_PAGE)} bx lr;
        pk_ok:
        ldrh r1, [r4, #0x16]; ldrh r2, [r4, #0x18]; add r1, r1, r2;
        {constant("r0", picker_state)} ldr r0, [r0, #0];
        {constant("r12", set_row_value | 1)} blx r12;
        {constant("r12", picker_close | 1)} blx r12;
        add sp, #4; pop {{r1-r6, lr}};
        {constant("r0", ROOT_PAGE)} bx lr;
        pk_up: movs r5, #0; subs r5, #1; b pk_move;
        pk_down: movs r5, #1;
        pk_move:
        {constant("r2", picker_state)} ldr r6, [r2, #4]; cmp r6, #0; beq rt_ret;
        ldrh r0, [r4, #0x16]; ldrh r1, [r4, #0x18]; add r0, r0, r1;
        add r0, r0, r5;
        cmp r0, #0; it lt; addlt r0, r0, r6;
        cmp r0, r6; it ge; subge r0, r0, r6;
        mov r5, r0;
        bic r1, r5, #{PICKER_VIS_MAX - 1};
        strh r1, [r4, #0x18];
        subs r0, r5, r1; strh r0, [r4, #0x16];
        ldr r0, [r2, #12]; cmp r0, r1; beq pk_draw;
        {constant("r12", picker_refresh | 1)} blx r12;
        mov r0, r4; {constant("r12", picker_bind_widgets | 1)} blx r12;
        pk_draw:
        movs r0, #2; {constant("r1", PICKER_PAGE)} {constant("r12", PAGE_SHOW_REDRAW | 1)} blx r12;
        mov r0, r4; {constant("r12", picker_bind_widgets | 1)} blx r12;
        mov r0, r4; {constant("r1", picker_cids_tbl)} ldr r1, [r1, r5, lsl #2];
        {constant("r12", CTRL_FOCUS_DRAW | 1)} blx r12;
        rt_ret:
        add sp, #4; pop {{r1-r6, lr}};
        {constant("r0", STAY_DEST)} bx lr;
        rt_stock:
        pop {{r0-r6, lr}};
        push.w {{r4-r8, sb, sl, lr}}; movs r5, r0; mov r6, r1; movw sb, #{STAY_DEST};
        ldr.w pc, ={ROUTE_RESUME | 1};
    ''', route_stub, 640))

    plan.put(store_clamp, assemble(f'''
        ldrh r1, [r0, #0x18]; ldrh r0, [r0, #0x16]; add r1, r0;
        {constant("r2", last_tab_cell)} movs r3, #0; cmp r1, #{ma.TABS}; it hs; movhs r3, #1; strh r3, [r2];
        cmp r1, #{ma.TABS}; blo sc_go; movs r1, #{ma.SETUP_TAB};
        sc_go: movw r0, #{ma.LAST_TAB_PROPERTY};
        ldr.w pc, ={ma.STORE_RESUME | 1};
    ''', store_clamp, 64))

    # On MENU open (RESTORE_SITE):
    #   1. Retry load_cfg() once if cfg_loaded == 0 (never overwrites live in-session edits;
    #      marks cfg_loaded=2 if still missing so subsequent MENU opens skip SD I/O).
    #   2. Pre-populate native text slots 280..290 so tab 7 is never blank on first highlight.
    #   3. Restore tab 7 cursor if last exited on tab 7.
    plan.put(restore_after, assemble(f'''
        {constant("r4", picker_active_cell)} movs r0, #0; str r0, [r4];
        {constant("r4", cfg_loaded_cell)} ldr r0, [r4]; cmp r0, #0; bne ra_ui;
        {constant("r12", load_cfg | 1)} blx r12;
        ldr r0, [r4]; cmp r0, #0; bne ra_ui;
        movs r0, #2; str r0, [r4];
        ra_ui:
        {constant("r12", refresh_all | 1)} blx r12;
        {constant("r4", last_tab_cell)} ldrh r0, [r4]; cmp r0, #0; beq ra_done;
        movs r0, #2; movs r1, #{ma.TAB_BAR_PAGE_INDEX}; {constant("r12", ma.PAGE_GET | 1)} blx r12;
        cmp r0, #0; beq ra_done;
        movs r1, #0; strh r1, [r0, #24]; movs r1, #{ma.TABS}; strh r1, [r0, #22];
        movs r0, #2; {constant("r1", ROOT_PAGE)} {constant("r12", ma.PAGE_GET | 1)} blx r12;
        cmp r0, #0; beq ra_done;
        movs r1, #0; strh r1, [r0, #24]; strh r1, [r0, #22];
        ra_done: pop {{r4, pc}};
    ''', restore_after, 208))

    plan.put(restore_wrap, assemble(f'''
        push {{r4, lr}}; {constant("r3", restore_after | 1)} mov lr, r3;
        movs r1, #1; movs r0, #2; push {{r4, lr}}; {constant("r12", ma.PAGE_GET | 1)} blx r12;
        {constant("r12", ma.RESTORE_RESUME | 1)} bx r12;
    ''', restore_wrap, 48))

    # --- 7. Build 8-tab RAM metadata (tables first, row count last) ---
    stock_controls = im.read(ma.TAB_META_CONTROLS_ROM, ma.TABS * 28)
    ours = bytearray(stock_controls[ma.SETUP_TAB * 28:(ma.SETUP_TAB + 1) * 28])
    struct.pack_into('<3I', ours, 0, TAB_ICON, 0xFFFF, 0xFFFF)
    struct.pack_into('<I', ours, 20, SPARE_ICON_SET)
    struct.pack_into('<I', ours, 24, ROOT_CONTROL_ID)
    new_controls = plan.alloc(stock_controls + bytes(ours))

    rects = [
        plan.alloc(struct.pack('<32h', *[
            v for i in range(8) for v in (0, i * ma.TAB_ROW, 64, (i + 1) * ma.TAB_ROW)
        ]))
        for _ in ('boxes', 'values')
    ]
    label_rects = plan.alloc(struct.pack('<32h', *([-1] * 32)))
    new_geometry = plan.alloc(struct.pack('<4I', 8, rects[0], label_rects, rects[1]))

    # Copy Setup tab's 99-entry event table (ending at ev == 0x307) and redirect its 4 open events
    ev_words = []
    redirected = []
    for n in range(200):
        ev, fn, pred, dest = im.words(ma.SETUP_TAB_EVENTS_ROM + n * 16, 4)
        if dest == SETUP_PAGE:
            redirected.append(ev)
            fn, pred, dest = open_root | 1, 0, STAY_DEST
        ev_words.extend((ev, fn, pred, dest))
        if ev == SETUP_TAB_TERMINATOR:
            break
    else:
        raise ValueError('Missing Z50 SETUP_TAB event-map terminator (0x307)')
    _require(sorted(redirected) == list(ma.SETUP_TAB_OPEN_EVENTS),
             f'Unexpected SETUP_TAB redirected events: {[hex(x) for x in sorted(redirected)]}')
    events_addr = plan.alloc(struct.pack(f'<{len(ev_words)}I', *ev_words))
    new_dispatch = plan.alloc(
        struct.pack(f'<{ma.TABS}I', *im.words(ma.TAB_META_DISPATCH_ROM, ma.TABS))
        + struct.pack('<I', events_addr)
    )

    stock_pages = struct.unpack('<8H', im.read(ma.PAGE_TABLE_ROM, 16))
    new_pages = plan.alloc(struct.pack('<8H', *stock_pages[:ma.TABS], ROOT_PAGE))

    # --- 8. Register all edits ---
    plan.edit(ma.PAGE_TABLE_LITERAL, struct.pack('<I', new_pages),
              'menu-min: page table with 8th tab', expected=struct.pack('<I', ma.PAGE_TABLE_ROM))
    for addr, val, desc in (
        (ma.TAB_META_RAM + 4, new_geometry, 'menu-min: 8-tab geometry'),
        (ma.TAB_META_RAM + 12, new_controls, 'menu-min: 8-tab controls'),
        (ma.TAB_META_RAM + 16, new_dispatch, 'menu-min: 8-tab dispatch'),
        (ma.TAB_META_RAM + 20, (8 << 16) | 8, 'menu-min: 8-tab row count'),
    ):
        plan.edit(addr, struct.pack('<I', val), desc)
    plan.edit(ma.STORE_SITE, jump(ma.STORE_SITE, store_clamp, len(ma.STORE_STOCK)),
              'menu-min: last-tab store clamp', expected=ma.STORE_STOCK)
    plan.edit(ma.RESTORE_SITE, jump(ma.RESTORE_SITE, restore_wrap, len(ma.RESTORE_STOCK)),
              'menu-min: reopen on 8th tab', expected=ma.RESTORE_STOCK)
    plan.edit(ma.PAGE_GET, jump(ma.PAGE_GET, page_get_stub, len(PAGE_GET_STOCK)),
              'menu-min: serve custom root page', expected=PAGE_GET_STOCK)
    plan.edit(ma.ROUTE_FN, jump(ma.ROUTE_FN, route_stub, len(ROUTE_STOCK)),
              'menu-min: root page key route hook', expected=ROUTE_STOCK)

    # Run load_cfg AFTER the base INIT (so WL.CFG overrides .ON defaults when present)
    plan.init_offsets = list(getattr(plan, 'init_offsets', ())) + [load_cfg - plan.tail_base]

    menu_info = dict(
        version='min-v1-zh-hans',
        tab_index=ma.TABS,
        tab_bar_ram=hex(ma.TAB_BAR_RAM),
        tab_meta_ram=hex(ma.TAB_META_RAM),
        control_id=hex(ROOT_CONTROL_ID),
        icon_set=SPARE_ICON_SET,
        row_height=ma.TAB_ROW,
        root_page=ROOT_PAGE,
        picker_page=PICKER_PAGE,
        picker_page_obj=hex(picker_page_obj),
        picker_state=hex(picker_state),
        root_page_obj=hex(root_page_obj),
        root_cb=hex(root_cb),
        root_dispatch=hex(root_dispatch),
        root_ev_tbl=hex(root_ev_tbl),
        stay_dest=hex(STAY_DEST),
        back_dest=hex(BACK_DEST),
        redirected_events=[hex(e) for e in sorted(redirected)],
        last_tab_property=hex(ma.LAST_TAB_PROPERTY),
        last_tab_cell=hex(last_tab_cell),
        cfg_loaded_cell=hex(cfg_loaded_cell),
        save_ok_cell=hex(save_ok_cell),
        cfg_dirty_cell=hex(cfg_dirty_cell),
        lut_busy_cell=hex(lut_busy_cell),
        lut_retry_cell=hex(lut_retry_cell),
        render_state=hex(render_state),
        cfg_path='A:\\Z50\\WL.CFG',
        cfg_magic='WLC2',
        cfg_size=CFG_SIZE,
        chinese_font=dict(
            route='route-1-sd-only-stock-font',
            font_index=HANS_FONT,
            font_table_rom=hex(ma.FONT_TABLE_ROM),
            font_glyph_count=font2_glyph_count,
            unicode_style=UNICODE_STYLE,
            runtime_unicode_style=hex(RUNTIME_UNICODE_STYLE),
            title_widget_id=hex(TITLE_WIDGET_ID),
            text_utf16_fn=hex(ma.TEXT_UTF16_FN),
            widget_bind=hex(ma.WIDGET_BIND),
            widget_find=hex(ma.WIDGET_FIND),
            widget_layer_get=hex(ma.WIDGET_LAYER_GET),
            widget_value_get=hex(ma.WIDGET_VALUE_GET),
            setup_cb0=hex(setup_cb0),
        ),
        functions=dict(
            load_lut_slot=hex(load_lut_slot),
            lut_keepalive=hex(lut_keepalive),
            load_cfg=hex(load_cfg),
            save_cfg=hex(save_cfg),
            put_u16=hex(put_u16),
            bind_widget=hex(bind_widget),
            bind_root_widgets=hex(bind_root_widgets),
            root_cb0_wrap=hex(root_cb0_wrap),
            picker_refresh=hex(picker_refresh),
            picker_bind_widgets=hex(picker_bind_widgets),
            picker_cb0_wrap=hex(picker_cb0_wrap),
            picker_open=hex(picker_open),
            picker_close=hex(picker_close),
            set_row_value=hex(set_row_value),
            refresh_row=hex(refresh_row),
            refresh_all=hex(refresh_all),
            cycle_row=hex(cycle_row),
            format_row=hex(format_row),
            open_root=hex(open_root),
            page_get_stub=hex(page_get_stub),
            route_stub=hex(route_stub),
            store_clamp=hex(store_clamp),
            restore_after=hex(restore_after),
            restore_wrap=hex(restore_wrap),
        ),
        text_slots=dict(
            title=TITLE_SLOT,
            labels=list(LABEL_SLOTS),
            values=list(VALUE_SLOTS),
            picker_title=PICKER_TITLE_SLOT,
            picker_labels=list(PICKER_LABEL_SLOTS),
            picker_marks=list(PICKER_MARK_SLOTS),
            flags=hex(ROW_CTRL_FLAGS),
        ),
        redraw_helpers=dict(
            page_show_redraw=hex(PAGE_SHOW_REDRAW),
            page_history_back=hex(PAGE_HISTORY_BACK),
            ctrl_focus_draw=hex(CTRL_FOCUS_DRAW),
            ui_post_draw=hex(UI_POST_DRAW),
        ),
        rows=[lbl for lbl, _, _ in ROW_SPECS],
        mode_addrs=[hex(stamp_addr), hex(rn_addr), hex(star_addr), hex(grain_addr), hex(soft_addr), hex(lut_mode_addr)],
        lut_ptr_word=hex(lut_ptr_addr),
        lut_yuv_ptr_word=hex(lut_yuv_ptr_addr),
        lut_expand_addr=hex(lut_expand_addr),
        lut_buf_cell=hex(lut_buf_cell),
        lut_yuv_buf_cell=hex(lut_yuv_buf_cell),
        new_geometry=hex(new_geometry),
        new_controls=hex(new_controls),
        new_dispatch=hex(new_dispatch),
        events=hex(events_addr),
        new_pages=hex(new_pages),
    )
    info['menu_min'] = menu_info
    return menu_info


def _assemble_with_menu(image: bzc.Z50StockImage, profile, base: int):
    plan, info = bzc._assemble_z50_features(image, profile, base)
    add_menu_min(plan, info)
    return plan, info


def build_menu_test_patch(out_dir: Path = MENU_OUT_DIR) -> tuple[bytes, dict]:
    """Build standalone experimental menu-enabled WL.PATCH (never touches output/z50_card/)."""
    eg_raw = bzc.Z50_EG_PATH.read_bytes()
    image = bzc.Z50StockImage(eg_raw)
    profile = bzc._z50_complete_loader_profile()
    bzc.validate_loader_cell(image, eg_raw, profile.data['loader_cell'])

    resident_id = zlib.crc32(
        b'WL-Z50-C260-v' + bzc.wl_loader.VERSION.encode('ascii') + struct.pack('<I', bzc.Z50_LOADER_CELL)
    ) & 0xFFFFFFFF

    p0, info = _assemble_with_menu(image, profile, wl_card.LINK_BASE)
    p1, _ = _assemble_with_menu(image, profile, wl_card.CHECK_BASES[0])
    p2, _ = _assemble_with_menu(image, profile, wl_card.CHECK_BASES[1])

    tail0, tail1, tail2 = bytes(p0.tail), bytes(p1.tail), bytes(p2.tail)
    _require(len(tail0) % 4 == 0, f'Tail size {len(tail0)} is not 4-byte aligned')
    tail_relocs = bzc.find_relocs(tail0, [tail1, tail2])

    def _apply_relocs(buf: bytes, rels: list[tuple[int, int]], delta: int) -> bytes:
        out = bytearray(buf)
        for off, kind in rels:
            if kind == wl_card.ABS32:
                struct.pack_into('<I', out, off, (struct.unpack_from('<I', out, off)[0] + delta) & 0xFFFFFFFF)
            else:
                h1, h2 = struct.unpack_from('<HH', out, off)
                val = ((h1 & 0xF) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xFF)
                val = (val + (delta >> 16)) & 0xFFFF
                h1 = (h1 & ~0x040F) | (((val >> 11) & 1) << 10) | ((val >> 12) & 0xF)
                h2 = (h2 & ~0x70FF) | (((val >> 8) & 7) << 12) | (val & 0xFF)
                struct.pack_into('<HH', out, off, h1, h2)
        return bytes(out)

    _require(_apply_relocs(tail0, tail_relocs, wl_card.CHECK_BASES[1] - wl_card.LINK_BASE) == tail2,
             '3-base TAIL relocation check FAILED for menu-min patch!')

    card_edits = []
    for (a0, exp0, r0, nm), (_, _, r1, _), (_, _, r2, _) in zip(p0.edits, p1.edits, p2.edits):
        erels = []
        if r0 != r1:
            for off in range(0, len(r0) - 3, 2):
                if off + 4 <= len(r0):
                    w0 = struct.unpack_from('<I', r0, off)[0]
                    w1 = struct.unpack_from('<I', r1, off)[0]
                    w2 = struct.unpack_from('<I', r2, off)[0]
                    if ((w1 - w0) & 0xFFFFFFFF) == (wl_card.CHECK_BASES[0] - wl_card.LINK_BASE) and \
                       ((w2 - w0) & 0xFFFFFFFF) == (wl_card.CHECK_BASES[1] - wl_card.LINK_BASE):
                        erels.append((off, wl_card.ABS32))
            _require(_apply_relocs(r0, erels, wl_card.CHECK_BASES[1] - wl_card.LINK_BASE) == r2,
                     f'3-base EDIT relocation check FAILED for {nm}')
        card_edits.append(wl_card.CardEdit(address=a0, expected=exp0, replacement=r0, relocs=erels, name=nm))

    def _sec(kind: int, flags: int, payload: bytes) -> bytes:
        _require(len(payload) % 4 == 0, 'Section payload not 4-byte aligned')
        return wl_card.SECTION.pack(kind, flags, len(payload)) + payload

    rel_payload = struct.pack(f'<{len(tail_relocs)}I', *((k << 28) | off for off, k in tail_relocs))
    edits_buf = bytearray(struct.pack('<I', len(card_edits)))
    for ce in card_edits:
        edits_buf.extend(struct.pack('<IHH', ce.address, len(ce.replacement), len(ce.relocs)))
        edits_buf.extend(ce.expected)
        edits_buf.extend(ce.replacement)
        edits_buf.extend(bytes((-2 * len(ce.replacement)) % 4))
        edits_buf.extend(struct.pack(f'<{len(ce.relocs)}I', *((k << 28) | off for off, k in ce.relocs)))
    if len(edits_buf) % 4:
        edits_buf.extend(bytes(4 - (len(edits_buf) % 4)))

    init_offs = list(p0.init_offsets)
    body = (
        _sec(wl_card.TAIL, wl_card.REQUIRED, tail0)
        + _sec(wl_card.RELOCS, wl_card.REQUIRED, rel_payload)
        + _sec(wl_card.EDITS, wl_card.REQUIRED, bytes(edits_buf))
        + _sec(wl_card.INIT, wl_card.REQUIRED, struct.pack(f'<{len(init_offs)}I', *init_offs))
    )
    crc32 = zlib.crc32(body) & 0xFFFFFFFF
    header = wl_card.HEADER.pack(wl_card.MAGIC, wl_card.FORMAT, resident_id, wl_card.LINK_BASE, len(body), crc32)
    blob = header + body

    meta = dict(
        file='Z50/WL.PATCH',
        variant='menu-min-v1-experimental',
        size=len(blob),
        sha256=hashlib.sha256(blob).hexdigest(),
        resident_id=hex(resident_id),
        link_base=hex(wl_card.LINK_BASE),
        tail_size=len(tail0),
        tail_relocs=len(tail_relocs),
        edits_count=len(card_edits),
        init_count=len(init_offs),
        body_crc32=hex(crc32),
        relocation_3base_verified=True,
        features=info,
        edits=[dict(address=hex(ce.address), size=len(ce.replacement), relocs=len(ce.relocs), name=ce.name) for ce in card_edits],
    )

    z50_dir = out_dir / 'Z50'
    z50_dir.mkdir(parents=True, exist_ok=True)
    (z50_dir / 'WL.PATCH').write_bytes(blob)
    (z50_dir / 'WL.PATCH.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
    return blob, meta


def main() -> int:
    print('=== Building EXPERIMENTAL Nikon Z50 C 2.60 Menu-Min v1 WL.PATCH ===')
    blob, meta = build_menu_test_patch()
    print(f'  Z50/WL.PATCH : {len(blob):,} B, tail={meta["tail_size"]} B, relocs={meta["tail_relocs"]}, '
          f'edits={meta["edits_count"]}, init={meta["init_count"]}, crc32={meta["body_crc32"]}')
    print(f'  SHA-256      : {meta["sha256"]}')
    print(f'  Output dir   : {MENU_OUT_DIR / "Z50"}')
    print('  (Default output/z50_card/ and Desktop curated kit were NOT modified.)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
