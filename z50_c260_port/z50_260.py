# SPDX-License-Identifier: MIT
"""Nikon Z50 C 2.60 CameraProfile candidate mapped from Wonder Lantern Z30 C 1.20.

WARNING: RESEARCH / PORTING SCAFFOLD ONLY — DO NOT FLASH TO A CAMERA YET.
Addresses below were recovered and cross-verified against the official unmodified
Z_50_0260.bin (SHA-256: 69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49)
and Z_30_0120.bin (SHA-256: 1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a).

Before building a flashable resident EG163026.BIN:
  1. Pick and verify a guaranteed-unused zeroed RAM word for `loader_cell`.
  2. Verify `ui_service_phase` (0xC1822A0C) cold-boot -> liveview transition (0 -> 1/2).
  3. Adapt `core_api` image-pool lease hooks for Z50 (Z50 inlines mutex lock/unlock
     `0x10172F44`/`0x10172F3E` instead of Z30's `pool_is_empty`/`image_pool_unlock` wrappers).
  4. Verify resident loader in Unicorn (`tests/test_card_loader.py`) and check
     Z50 EG bank flash capacity before writing any SD card updater image.
"""
from __future__ import annotations

import functools
import sys
from pathlib import Path

# Allow importing Wonder Lantern's CameraProfile / Anchor directly when present.
_WL_SRC = Path(__file__).resolve().parent.parent / 'wonder-lantern-z30-main' / 'src'
if str(_WL_SRC) not in sys.path:
    sys.path.insert(0, str(_WL_SRC))

from z30_extensions.platform.profile import Anchor, CameraProfile  # noqa: E402

CONTAINER_SHA256 = '69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49'
CONTAINER_SIZE = 31972272

BASE = 0x10020000
STOCK_SHA256 = '57e834fac8f921c18c99abe0b1469edbaca71cb1957794bb9f138bd223d30fc1'
STOCK_SIZE = 31404090
# Scatter[0] verified at EG offset 0x14000 (identical layout to Z30).
SCATTER = (0x11D0D614, 0xC1800000, 0x101A00, 0x1002006C)
# Verified via L1 MMU table @ 0x10030000 and literal refs @ 0x101AAAEC / 0x101EE5B8:
#   CODE 0x10020000..0x10700000 -> RW DRAM alias 0xCC400000..0xCCB00000 (0x700000 bytes)
#   Main cacheable RAM 0xC1800000..0xC9200000 (24 MiB larger than Z30's 0xC7A00000)
CODE_RANGE = (0x10020000, 0x10700000)
ALIAS = 0xCC400000 - 0x10000000
RAM_RANGE = (0xC1800000, 0xC9200000)

# Verified standalone updater table @ 0x113683F0 / 0x11368550 lists 'EG1630??.BIN'
# alongside 'EX1630??.BIN' and 'Z_50_???.BIN' (same updater model as Z30's EG209020.BIN).
UNVERIFIED_ITEMS = (
    'data.loader_cell (must select and verify an unused zeroed RAM word in scatter[0]/bss)',
    'natives.image_pool_unlock / anchors.pool_is_empty (Z50 inlines lock 0x10172F44 / unlock 0x10172F3E)',
    'data.image_pool_count / data.image_pool_owner_tag / data.image_pool_dram',
    'data.overlay_busy (needs UI/OSD setting-page flag analysis on Z50)',
    'data.osd_target / data.vg_blend / data.vg_blend_src',
    'data.language_hans / data.language_hant (verify enum values for key 0x1400 on Z50)',
    'exports.prop.read_flag_m900 (key 0x11A3 is NOT present in Z50 C 2.60 code)',
    'exports.lv.focal_gate_call (Z50 updater differs from Z30 0x1032AC50)',
    'EG1630 bank flash capacity (Z30 uses 0x2940000; Z50 needs verification before font extension)',
)


def _z50_c260_exports() -> dict:
    """Verified portable-mod exports matching Z30 C 1.20 semantics."""
    return {
        # Main cacheable RAM bounds
        'mem.ram_lo': RAM_RANGE[0],
        'mem.ram_hi': RAM_RANGE[1],
        # ARM-mode memcpy (exact 32B match with Z30 0x10199CF0)
        'libc.memcpy_arm': 0x1017306C,
        # Property flag getter (exact prologue match; NOTE: key 0x11A3 for m900 is ABSENT in Z50!)
        'prop.read_flag': Anchor('prop.read_flag', 0x100C487C, bytes.fromhex('38b50c4600212160')),
        # MTP GetObjectPropList per-object builder & helpers (verified 1-of-1 matches)
        'mtp.prop_list_object': Anchor('mtp.prop_list_object', 0x1053C0DC, bytes.fromhex('2de9f05f92468346')),
        'mtp.handle_to_file': 0x1035139A | 1,
        'mtp.record_acquire': 0x103537B0 | 1,
        'mtp.record_release': 0x10353490 | 1,
        'mtp.count_only': 0xC29247DC + 0x7C,
        # Wi-Fi 34-record country table literal (table base @ 0x112B6D0C)
        'wifi.country_table_ref': Anchor('wifi.country_table_ref', 0x101DB308, bytes.fromhex('0c6d2b11')),
        # Video rotation (exact prologue match on mux_configure; identical stock matrix)
        'video.orientation': 0x101AF4CE | 1,
        'video.mux_configure': Anchor('video.mux_configure', 0x102C4EDA, bytes.fromhex('2de9f041f8b1f1b10a68')),
        'video.mux_configure_error': 0x102C4F20 | 1,
        'video.matrix_copy': Anchor('video.matrix_copy', 0x102C42FA, bytes.fromhex('aff6f8110ba8aef658ee')),
        'video.stock_matrix': 0x102C3904,
    }


# Verified hooks specifically for 9-grid (3x3 framing grid) and photo/liveview LUT porting.
FEATURE_HOOKS = dict(
    grid3x3=dict(
        overlay_bus_site=0x1045B720,    # bl vg_image (exact instruction match to Z30 0x103BC4D0)
        overlay_bus_stock='01f0f6ff17b000bd',
        vg_rect=0x1045CEB0,             # exact 32B match to Z30 0x1047743C
        vg_image=0x1045D710,            # exact 24B match to Z30 0x10477C9C
        vg_geti=0x104E1F1C,             # exact 32B match to Z30 0x1050A47C
        vg_seti=0x104E1EA6,             # exact 32B match to Z30 0x1050A406
        draw_target=0xC180A6B4,         # candidate (verify osd_target on device/QEMU)
        view_kind=0xC182C574,           # candidate
    ),
    photo_lut=dict(
        native_custompc_dir=0x101E9448, # b'B:\\NIKON\\CUSTOMPC\\' (.NP3 supported natively!)
        native_piccon_str=0x101E943C,   # b'PICCON'
        native_np3_str=0x101E8F90,      # b'NP3\x00'
        jpeg_encode=0x100A9EBA,         # exact 10B prologue match to Z30 0x10096EE6
        jpeg_encode_calls=(0x100B95C8, 0x100B971A, 0x100B995C, 0x100B9ACC, 0x100B9C66),
        cache_clean=0x101DB010,
        cache_invalidate=0x101DB04C,
        cache_clean_invalidate=0x101DB080,
        retouch_enqueue=0x101F03E4,     # 49 callers (Z30: 0x1020182C, 70 callers)
        isp_table_upload=0x1011385C,    # exact 32B match to Z30 0x1011E734 (writes 0x2038xxxx)
        isp_apply_params=0x100E19F2,    # 9 callers (Z30: 0x100C93B6, 9 callers)
        ipu_lut_unit31=0x1018D4AE,      # exact 32B match to Z30 0x1019F5CE (MMIO 0x20100A40)
    ),
    # Verified highlights from scan_all_features.py (137/253 unique 1-of-1 hits across 37 features):
    bitrate_slowmo=dict(
        bitrate_table=0x106459CC,       # 512/512 bytes identical to Z30 0x10713154; DIRECTLY writable (<0x10700000)!
        bitrate_table_ref=0x10354408,
    ),
    open_gate=dict(
        tile_list=0x100F7C5A,
        encode=0x10293602,              # exact 32B match to Z30 0x102C9B84
        mux=0x102C4EE4,                 # exact 32B match to Z30 0x102EF40C
        level=0x102AA8FA,               # exact 32B match to Z30 0x102DFC46
    ),
    red_night=dict(
        disp_set_rgb_gamma=0x102684F8,  # exact 32B match to Z30 0x1028A05C
    ),
    iso_double_click=dict(
        dequeue=0x102EFF4E,
        dequeue_return=0x10172DCE,
        setting_access=0x1041E0F4,
    ),
    battery_percent=dict(
        draw_site=0x1045B720,
        vg_image=0x1045D710,
        vg_rect=0x1045CEB0,
        vg_clear=0x1045D3F2,            # exact 24B match to Z30 0x1047797E
    ),
    focus_lock=dict(
        draw_site=0x1045B720,
        vg_image=0x1045D710,
        lens_builder=0x1010244C,
    ),
    menu_framework=dict(
        tab_dispatch=0x1041468A,        # cmp r0, #7; mov r2, r0; mov.w r0, #0; bhs
    ),
    tracking3d=dict(
        enter_tracking_mode=0x10410858,
        get_setting=0x1041E0F4,
    ),
)


@functools.lru_cache(maxsize=None)
def z50_c260() -> CameraProfile:
    """Partial CameraProfile for Nikon Z50 C 2.60 (all verified fields populated)."""
    return CameraProfile(
        key='z50-c2.60',
        model='Nikon Z50',
        firmware='C 2.60',
        container_sha256=CONTAINER_SHA256,
        stock_sha256=STOCK_SHA256,
        stock_size=STOCK_SIZE,
        base=BASE,
        scatter=SCATTER,
        scatter_table=BASE + 0x14000,
        code=CODE_RANGE,
        alias=ALIAS,
        ram=RAM_RANGE,
        card_dir='Z50',
        resident_name='EG163026.BIN',
        natives=dict(
            # --- Layer 0: Resident loader (ALL 15 VERIFIED 1-of-1) ---
            memset=0x10173018,
            memcpy=0x10172FB4,
            set_path=0x102E3642,
            open=0x102E3646,
            read=0x102E37B8,
            close=0x102E36D2,
            fd_close=0x1029247E,
            fd_write=0x102924FA,
            pool_alloc=0x10172348,
            pool_free=0x1017235A,
            # ARM-mode SMP IPI: byte-for-byte identical code & offsets to Z30!
            ipi_lock=0x10051978,
            ipi_unlock=0x100519A0,
            ipi_call=0x100519B0,
            ipi_wait_done=0x10051A54,
            accel_read=0x101AFA96,
            # --- Layer 1: Core API / services (verified) ---
            cache_clean=0x101DB010,
            cache_clean_invalidate=0x101DB080,
            image_pool_inactive=0x100E4DB2,
            image_pool_alloc=0x100E4DCC,
            image_pool_free=0x100E4E16,
            image_pool_avail=0x100E4E78,
            image_pool_inner=0x100E50D0,
            image_pool_check_locked=0x100E4EE2,
            # NOTE: image_pool_unlock is NOT a separate helper in Z50 (uses 0x10172F3E mutex unlock).
            vg_rect=0x1045CEB0,
            vg_image=0x1045D710,
            vg_geti=0x104E1F1C,
            vg_seti=0x104E1EA6,
            ptp_respond=0x1041998A,
            file_delete=0x102E3804,
            file_rename=0x102E388E,
            setting_read=0x1041E0F4,
        ),
        data=dict(
            # loader_cell is intentionally OMITTED until verified unused in RAM/emulation.
            ui_service_phase=0xC1822A0C,    # candidate from exact getter/setter match; verify 0->1/2 at runtime
            smp_registry=0xC29913E0,        # verified from IPI literal pool @ 0x10051BA8
            cpu_count=0xC18FFF94,           # verified across all 8 matching refs vs Z30
            ipi_slot=0xC2974EAC,            # verified from 0x10051BDC (+4) and 0x1005280C (-0x40C)
            ipi_handler=0x100527A8,         # byte-for-byte identical ARM handler & ptr @ 0x10051BD8
            imu_success=0x101B0198,         # verified from imu_tick disassembly
            imu_failure=0x101B0128,         # verified from imu_tick disassembly
            fs_success=0x04390080,          # verified in Z50 C 2.60 (130 refs; 0x102E3830-9 & 0x102E3484; Z30 was 0x04370080!)
            fs_create=0x301,                # same EXPEED 6 FS create flags (verify in Unicorn/HW)
            language_key=0x1400,            # confirmed present in Z50 (4 movw r0,#0x1400 sites)
            jpeg_encode_calls=(0x100B95C8, 0x100B971A, 0x100B995C, 0x100B9ACC, 0x100B9C66),
            ms_clock=0xC18FFFF0,            # candidate from literal @ 0x1004C004 (verify tick rate)
            view_kind=0xC182C574,           # candidate from exact lookup function @ 0x103123B2
            draw_target=0xC180A6B4,         # candidate from exact store @ 0x1045BDBC
        ),
        anchors=(
            Anchor('imu_tick', 0x101B0190, bytes.fromhex('fff781fc0128c7d1')),
            Anchor('pool_teardown', 0x100E4F1E, bytes.fromhex('2de9f04106460124')),
            Anchor('jpeg_encode', 0x100A9EBA, bytes.fromhex('2de9f041012605460021')),
            # pool_is_empty wrapper is intentionally omitted (Z50 inlines mutex lock around check_locked).
        ),
        exports=_z50_c260_exports(),
    )
