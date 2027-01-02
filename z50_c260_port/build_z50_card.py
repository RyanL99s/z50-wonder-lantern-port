# SPDX-License-Identifier: MIT
"""Build Nikon Z50 C 2.60 resident loader (EG163026.BIN) and SD-card patch (Z50/WL.PATCH).

Reuses Wonder Lantern Z30's own WLCP Format 2 packer, Thumb-2 assembler, 3-base
relocator, and resident loader v2.5 -- strictly targeting verified Z50 C 2.60
addresses with zero guessing.

Included verified features in Z50/WL.PATCH:
  1. bitrate-slowmo-uncap  (all 8 HIGH-quality movie bitrate rows @ 0x106459CC)
  2. wifi-5ghz             (22 valid slots -> US/-1; preserves 11 Z50 reserved slots!)
  3. video-rot             (mux_configure 0x102C4EDA + matrix_copy 0x102C42FA)
  4. mtp-fast              (prop_list_object 0x1053C0DC)
  5. grid3x3               (native d8 6-word data-only patch @ 0x106627C2..0x1066280E)
  6. red-night             (LCD RGB gamma hook @ 0x102684F8; A:\\Z50\\REDNIGHT.ON)
  7. soft-focus            (highlight glow on jpeg_encode @ 0x100A9EBA; A:\\Z50\\SOFT.ON)
  8. photo-lut             (17^3 WL3L 3D LUT on jpeg_encode @ 0x100A9EBA; A:\\Z50\\LUT.BIN)
  9. film-grain            (midtone xorshift32 Y grain @ 0x100A9EBA; A:\\Z50\\GRAIN.ON)
 10. date-stamp            (retro orange 'YY MM DD @ info+0x2538; A:\\Z50\\STAMP.ON)
 11. iso-double-click      (double-tap ISO -> Auto ISO 0x509 @ 0x102EFF4E; A:\\Z50\\ISODBL.ON)
 12. starlight             (liveview shutter floor raise @ 0x1010D9C0; A:\\Z50\\STAR.ON)
 13. net-priority          (15 Wi-Fi/PTP tasks priority boost; A:\\Z50\\NETPR.ON)
 14. af-priority           (CONTAF/AF_AREA priority boost; A:\\Z50\\AFPRI.ON)
 15. shutter-sound         (custom 8 kHz mono WAV shutter sound; A:\\Z50\\SHUTTER.ON + SHUTTER.WAV)
 16. track-recover         (hold tracker box on weak occlusion jump @ 0x100C3076; A:\\Z50\\TRKREC.ON)

Output: output/z50_card/{EG163026.BIN, EG163026.json, Z50/WL.PATCH, README_SD_CARD.md}
"""
from __future__ import annotations

import binascii
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WL_SRC = ROOT / 'wonder-lantern-z30-main' / 'src'
if str(WL_SRC) not in sys.path:
    sys.path.insert(0, str(WL_SRC))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from z30_extensions import card as wl_card  # noqa: E402
from z30_extensions.assembly import assemble, constant as c, invoke as n, jump  # noqa: E402
from z30_extensions.features.card import loader as wl_loader  # noqa: E402
from z30_extensions.features.video import bitrate as z30_bitrate, rotation as z30_rot  # noqa: E402
from z30_extensions.features.connect import mtp_fast as z30_mtp  # noqa: E402

import z50_260  # noqa: E402

Z50_BIN = ROOT / 'firmware' / 'Z_50_0260.bin'
Z50_EG_PATH = ROOT / 'firmware' / 'z50_unpacked' / 'eg1630_026000.bi'
OUT_DIR = ROOT / 'output' / 'z50_card'

BASE = z50_260.BASE
SCATTER = z50_260.SCATTER
CODE_LO, CODE_HI = z50_260.CODE_RANGE
ALIAS = z50_260.ALIAS
RAM_LO, RAM_HI = z50_260.RAM_RANGE

# Strictly zero, unreferenced word inside the 216 B linker alignment padding gap
# (0xC1901528..0xC19015FF) between th_brk (0xC1901520..0xC1901527) and bodyvr (0xC1901600..0xC19019FF).
# Verified zero word-aligned references in eg1630_026000.bi; 0x410 B below scatter[11] ZI start (0xC1901A00).
# Note: static absence of references alone does not prove hardware-free; see HOOK_AND_LOADER_CELL_AUDIT.md.
Z50_LOADER_CELL = 0xC19015F0

# Known occupied/zero-filled ranges around scatter[0] tail (from HOOK_AND_LOADER_CELL_AUDIT.md).
# Any candidate cell overlapping these ranges is rejected EVEN IF its initial ROM word is 0x00000000
# and it has zero exact word references (e.g. bodyvr+0x3F0 @ 0xC19019F0).
Z50_KNOWN_OCCUPIED_RANGES = (
    (0xC19014E8, 0xC1901520, 'RTOS globals (0x10037CC4..0x10052078)'),
    (0xC1901520, 0xC1901528, 'th_brk / thai lazy-init handle+flag (0x105508BC)'),
    (0xC1901600, 0xC1901A00, 'bodyvr static buffer (0x1020703C -> 0x1020E03E)'),
    (0xC1901A00, 0xC299156C, 'scatter[11] ZI/BSS zero-filled by boot DMA 0x1002C228'),
)


def _require(cond: bool, msg: str) -> None:
    """Explicit build check that is never stripped by python -O."""
    if not cond:
        raise ValueError(msg)


def validate_loader_cell(image: 'Z50StockImage', eg_raw: bytes, cell: int) -> None:
    """Explicitly reject unsafe loader_cell choices (never disabled by python -O)."""
    if cell % 4 != 0:
        raise ValueError(f'loader_cell {cell:#x} is not 4-byte aligned')
    cell_end = cell + 4
    for lo, hi, owner in Z50_KNOWN_OCCUPIED_RANGES:
        if cell < hi and cell_end > lo:
            raise ValueError(
                f'loader_cell {cell:#x} overlaps known occupied range {lo:#x}..{hi:#x}: {owner}'
            )
    _, dst, ln, _ = SCATTER
    if not (dst <= cell and cell_end <= dst + ln):
        raise ValueError(
            f'loader_cell {cell:#x} is outside scatter[0] range {dst:#x}..{dst + ln:#x}'
        )
    if image.words(cell, 1) != (0,):
        raise ValueError(f'loader_cell {cell:#x} is not initially zero in stock scatter[0]')
    if eg_raw.find(struct.pack('<I', cell)) >= 0:
        raise ValueError(f'loader_cell {cell:#x} has an exact 32-bit reference in stock EG')

# Verified Z50 resident loader v2.5 addresses (from z50_260.py, all verified 1-of-1)
Z50_IMU_SITE = 0x101B0190
Z50_IMU_STOCK = bytes.fromhex('fff781fc0128c7d1')
Z50_UI_PHASE = 0xC1822A0C
Z50_DRAW_TARGET = 0xC180A6B4
Z50_VIEW_KIND = 0xC182C574
Z50_VG_RECT = 0x1045CEB0
Z50_VG_IMAGE = 0x1045D710
Z50_WRAP_ENTRY = 0x1045B68E
Z50_WRAP_ENTRY_STOCK = bytes.fromhex('00b597b0016800914168')
Z50_WRAP_SITE = 0x1045B720
Z50_WRAP_SITE_STOCK = bytes.fromhex('01f0f6ff17b000bd')

Z50_BITRATE_TABLE = 0x106459CC
Z50_WIFI_TABLE = 0x112B6D0C
Z50_WIFI_LITERAL = 0x101DB308
Z50_MEMCPY_ARM = 0x1017306C


class Z50StockImage:
    """Minimal StockImage adapter matching Wonder Lantern's Plan interface for Z50 C 2.60."""

    def __init__(self, data: bytes):
        self.data = bytes(data)
        if len(self.data) != z50_260.STOCK_SIZE or hashlib.sha256(self.data).hexdigest() != z50_260.STOCK_SHA256:
            raise ValueError('Not unmodified Nikon Z50 C 2.60 eg1630_026000.bi')
        if binascii.crc_hqx(self.data, 0) != 0:
            raise ValueError('Z50 EG CRC-16 check failed')
        if self.words(BASE + 0x14000, 4) != SCATTER:
            raise ValueError('Unexpected Z50 scatter table')

    def rom(self, address: int, size: int = 1) -> int:
        src, dst, ln, _ = SCATTER
        if dst <= address < dst + ln:
            if address + size > dst + ln:
                raise ValueError(f'Read crosses scatter[0]: {address:#x}+{size}')
            return src + address - dst
        if BASE <= address and address + size <= BASE + len(self.data) - 2:
            return address
        raise ValueError(f'Address outside Z50 EG: {address:#x}')

    def read(self, address: int, size: int) -> bytes:
        off = self.rom(address, size) - BASE
        return self.data[off:off + size]

    def words(self, address: int, count: int) -> tuple[int, ...]:
        return struct.unpack('<' + 'I' * count, self.read(address, count * 4))


class SimplePlan:
    """Minimal Plan supporting alloc(), put(), edit(), finish() for resident & card builds."""

    def __init__(self, image: Z50StockImage, profile, tail_base: int, card: bool = False):
        self.image = image
        self.source = image.data
        self.profile = profile
        self.tail_base = tail_base
        self.tail = bytearray()
        self.edits: list[tuple[int, bytes, bytes, str]] = []  # (addr, expected, replacement, name)
        self.card = card
        self.features: dict = {}

    @property
    def address(self) -> int:
        return self.tail_base + len(self.tail)

    def align(self, n: int = 4) -> None:
        pad = (-len(self.tail)) % n
        if pad:
            self.tail.extend(bytes(pad))

    def alloc(self, data: bytes, align: int = 4) -> int:
        self.align(align)
        addr = self.address
        self.tail.extend(data)
        self.align(4)
        return addr

    def put(self, addr: int, data: bytes) -> None:
        off = addr - self.tail_base
        if off < 0 or off + len(data) > len(self.tail):
            raise ValueError(f'put out of bounds: {addr:#x} len={len(data)}')
        self.tail[off:off + len(data)] = data

    def edit(self, addr: int, replacement: bytes, name: str, expected: bytes | None = None) -> None:
        if expected is None:
            expected = self.image.read(addr, len(replacement))
        actual = self.image.read(addr, len(expected))
        if actual != expected:
            raise ValueError(f'{name} @ {addr:#x}: expected {expected.hex()} got {actual.hex()}')
        if len(replacement) != len(expected):
            raise ValueError(f'{name} @ {addr:#x}: length mismatch {len(replacement)} != {len(expected)}')
        self.edits.append((addr, expected, replacement, name))

    def finish_eg(self) -> bytes:
        # Append tail right before the 2-byte CRC-16 trailer.
        body = bytearray(self.source[:-2])
        for addr, expected, replacement, name in self.edits:
            off = addr - BASE
            if body[off:off + len(expected)] != expected:
                raise ValueError(f'EG edit overlap/mismatch for {name} @ {addr:#x}')
            body[off:off + len(replacement)] = replacement
        # Pad to 4-byte alignment so tail_base matches
        pad_len = (self.tail_base - BASE) - len(body)
        if pad_len < 0:
            raise ValueError('tail_base overlaps stock EG body')
        body.extend(bytes(pad_len))
        body.extend(self.tail)
        crc = binascii.crc_hqx(body, 0)
        body.extend(struct.pack('>H', crc))
        return bytes(body)


def _patch_loader_paths_z50():
    """Temporarily point loader.py paths from Z30 to Z50 (restored via context manager)."""
    saved = (wl_loader.PATH, wl_loader.PATH_SFN, wl_loader.PATH_PAT, wl_loader.SKIP_PATH, wl_loader.LOG_PATH)
    wl_loader.PATH = b'A:\\Z50\\WL.PATCH\0'
    wl_loader.PATH_SFN = b'A:\\Z50\\WL~1.PAT\0'
    wl_loader.PATH_PAT = b'A:\\Z50\\WL.PAT\0'
    wl_loader.SKIP_PATH = b'A:\\Z50\\WL.SKIP\0'
    wl_loader.LOG_PATH = b'A:\\Z50\\WL.LOG\0'
    return saved


def _restore_loader_paths(saved):
    wl_loader.PATH, wl_loader.PATH_SFN, wl_loader.PATH_PAT, wl_loader.SKIP_PATH, wl_loader.LOG_PATH = saved


def _z50_complete_loader_profile():
    """Create a CameraProfile with verified loader_cell so wl_loader.addresses() succeeds."""
    base_p = z50_260.z50_c260()
    data = dict(base_p.data)
    data['loader_cell'] = Z50_LOADER_CELL
    # Create a new frozen dataclass instance with updated data
    from dataclasses import replace
    return replace(base_p, data=data)


def build_resident_eg(image: Z50StockImage, profile) -> tuple[bytes, dict]:
    """Build minimal resident EG163026.BIN (stock + loader v2.5 only, ~30.0 MiB)."""
    cell = profile.data['loader_cell']
    validate_loader_cell(image, image.data, cell)

    # Place tail right after stock EG body, 16-byte aligned.
    tail_base = BASE + ((len(image.data) - 2 + 15) & ~15)
    plan = SimplePlan(image, profile, tail_base=tail_base, card=False)

    banner = (
        f'Wonder Lantern Z50 - resident card loader v{wl_loader.VERSION} (SIMULATION BUILD)\n'.encode('ascii')
        + b'Ported for Nikon Z50 C 2.60 from WonderLantern/wonder-lantern-z30\n'
        + b'MIT License\0'
    )
    plan.alloc(banner)

    # Pre-compute resident_id deterministically (CRC32 of stock + loader version + cell).
    resident_id = zlib.crc32(
        b'WL-Z50-C260-v' + wl_loader.VERSION.encode('ascii') + struct.pack('<I', cell)
    ) & 0xFFFFFFFF

    saved = _patch_loader_paths_z50()
    try:
        funcs = wl_loader.add(plan, resident_id)
    finally:
        _restore_loader_paths(saved)

    eg_out = plan.finish_eg()
    if binascii.crc_hqx(eg_out, 0) != 0:
        raise ValueError('EG163026.BIN CRC-16 invalid!')

    # Reverse-edit restore check (must reproduce stock EG byte-for-byte!)
    check_buf = bytearray(eg_out[:len(image.data) - 2])
    for addr, expected, replacement, name in plan.edits:
        off = addr - BASE
        if check_buf[off:off + len(replacement)] != replacement:
            raise ValueError(f'Resident edit mismatch: {name}')
        check_buf[off:off + len(expected)] = expected
    if bytes(check_buf) != image.data[:-2]:
        raise ValueError('Resident reverse restore check FAILED!')

    report = {
        'model': 'Nikon Z50',
        'firmware': 'C 2.60',
        'file': 'EG163026.BIN',
        'stock_sha256': z50_260.STOCK_SHA256,
        'stock_size': len(image.data),
        'output_sha256': hashlib.sha256(eg_out).hexdigest(),
        'output_size': len(eg_out),
        'resident_id': hex(resident_id),
        'loader_version': wl_loader.VERSION,
        'loader_cell': hex(Z50_LOADER_CELL),
        'imu_site': hex(Z50_IMU_SITE),
        'paths': dict(patch='A:\\Z50\\WL.PATCH', skip='A:\\Z50\\WL.SKIP', log='A:\\Z50\\WL.LOG'),
        'functions': plan.features['card_loader']['functions'],
        'info': plan.features['card_loader']['info'],
        'edits': [
            dict(address=hex(a), expected=e.hex(), replacement=r.hex(), name=nm)
            for a, e, r, nm in plan.edits
        ],
        'capabilities': dict(
            format=wl_loader.FORMAT,
            sections=list(wl_loader.SECTIONS),
            code_range=[hex(CODE_LO), hex(CODE_HI)],
            ram_range=[hex(RAM_LO), hex(RAM_HI)],
            init_abi=wl_loader.INIT_ABI,
            cjk_fonts_extended=False,
        ),
        'reverse_restore_verified': True,
        'hardware_verified': False,
    }
    return eg_out, report


def _assemble_z50_features(image: Z50StockImage, profile, tail_base: int) -> tuple[SimplePlan, dict]:
    """Assemble all verified Z50 C 2.60 Tier 1 features at TAIL_BASE."""
    plan = SimplePlan(image, profile, tail_base=tail_base, card=True)
    info = {}

    # 1. bitrate-slowmo-uncap (HIGH rows @ 0x106459CC, 512/512B identical to Z30!)
    #    Safety cap per n510z/z50-firmware-re: avoid >= 180 Mbps on Z50 hardware!
    Z50_SAFE_BITRATES_MBPS = {
        **z30_bitrate.BITRATES_MBPS,
        '4K 30p HIGH': (168, 144),
        '4K 25p HIGH': (168, 144),
        '4K 24p HIGH': (168, 144),
    }
    changed_br = {}
    for mode, pair in Z50_SAFE_BITRATES_MBPS.items():
        off = z30_bitrate.RECORDS[mode] * z30_bitrate.RECORD + z30_bitrate.RATES
        exp = z30_bitrate.rates(z30_bitrate.STOCK_MBPS[mode])
        rep = z30_bitrate.rates(pair)
        plan.edit(Z50_BITRATE_TABLE + off, rep, f'bitrate:{mode}', exp)
        changed_br[mode] = dict(max_mbps=pair[0], avg_mbps=pair[1])
    info['bitrate_slowmo_uncap'] = dict(
        table=hex(Z50_BITRATE_TABLE), rows=changed_br,
        capped_below_180_mbps=True, slowmo_limit_ported=False,
    )

    # 2. wifi-5ghz (RAM copy preserving Z50's 11 unique reserved slots!)
    raw_wifi = bytearray(image.read(Z50_WIFI_TABLE, 34 * 12))
    valid_slots = tuple(range(1, 11)) + tuple(range(14, 26))
    req = struct.pack('<4si', b'US\0\0', -1)
    for slot in valid_slots:
        off = slot * 12
        _require(raw_wifi[off:off + 8] == struct.pack('<4sI', b'AA\0\0', slot), f'Unexpected Wi-Fi slot {slot}')
        raw_wifi[off:off + 8] = req
    wifi_copy = plan.alloc(bytes(raw_wifi))
    plan.edit(Z50_WIFI_LITERAL, struct.pack('<I', wifi_copy), 'wifi-5ghz:table_ref',
              struct.pack('<I', Z50_WIFI_TABLE))
    info['wifi_5ghz'] = dict(
        stock_table=hex(Z50_WIFI_TABLE), literal=hex(Z50_WIFI_LITERAL),
        ram_copy=hex(wifi_copy), valid_slots=len(valid_slots), reserved_slots_preserved=11,
    )

    # 3. video-rot (mux_configure 0x102C4EDA + matrix_copy 0x102C42FA)
    stock_mat_addr = 0x102C3904
    orient_addr = 0x101AF4CE
    cfg_addr = 0x102C4EDA
    cfg_prefix = bytes.fromhex('2de9f041f8b1f1b10a68')
    cfg_err = 0x102C4F20
    copy_addr = 0x102C42FA
    copy_prefix = bytes.fromhex('aff6f8110ba8aef658ee')
    _require(image.read(stock_mat_addr, 36) == z30_rot.EXPECTED_MATRIX, 'Z50 stock video matrix mismatch')
    matrices = plan.alloc(b''.join(z30_rot.POSE_MATRICES))
    cfg_code = assemble(f'''
        push {{r3-r7,lr}}; mov r4,r0; bl body; mov r6,r0;
        cmp r6,#0; bne done;
        {n(orient_addr)}
        cmp r0,#3; bls known; movs r0,#0;
        known: movs r1,#36; mul r0,r0,r1;
        {c('r1', matrices)} add r1,r0;
        addw r0,r4,#{z30_rot.VIDEO_MATRIX_OFFSET}; movs r2,#36;
        {n(Z50_MEMCPY_ARM, thumb=False)}
        done: mov r0,r6; pop {{r3-r7,pc}};
        body: push {{r4-r8,lr}};
        cbz r0,invalid; cbz r1,invalid; ldr r2,[r1];
        {c('r12', (cfg_addr + len(cfg_prefix)) | 1)} bx r12;
        invalid: {c('r12', cfg_err | 1)} bx r12;
    ''', plan.address, 192)
    cfg_stub = plan.alloc(cfg_code)
    copy_code = assemble(f'''
        cbz r4,stock; addw r1,r4,#{z30_rot.VIDEO_MATRIX_OFFSET}; b copy;
        stock: {c('r1', stock_mat_addr)}
        copy: add r0,sp,#0x2c;
        {n(Z50_MEMCPY_ARM, thumb=False)}
        {c('r12', (copy_addr + len(copy_prefix)) | 1)} bx r12;
    ''', plan.address, 64)
    copy_stub = plan.alloc(copy_code)
    plan.edit(cfg_addr, jump(cfg_addr, cfg_stub, len(cfg_prefix)), 'video-rot:mux_configure', cfg_prefix)
    plan.edit(copy_addr, jump(copy_addr, copy_stub, len(copy_prefix)), 'video-rot:matrix_copy', copy_prefix)
    info['video_rot'] = dict(
        configure=hex(cfg_addr), configure_stub=hex(cfg_stub),
        copy=hex(copy_addr), copy_stub=hex(copy_stub),
        orientation=hex(orient_addr), matrices=hex(matrices),
    )

    # 4. mtp-fast (prop_list_object 0x1053C0DC)
    mtp_builder = 0x1053C0DC
    mtp_prefix = bytes.fromhex('2de9f05f92468346')
    mtp_h2f = 0x1035139A
    mtp_acq = 0x103537B0
    mtp_rel = 0x10353490
    mtp_count_only = 0xC2924858
    displaced = ','.join(str(b) for b in mtp_prefix)
    mtp_code = assemble(f'''
        push {{r3-r7,lr}}; mov r4,r0; mov r5,r1; mov r6,r2; movs r7,#0;
        lsrs r0,r4,#27; cmp r0,#{z30_mtp.FOLDER_KIND}; beq run; cmp r0,#{z30_mtp.VIRTUAL_KIND}; beq run;
        {c('r0', mtp_count_only)} ldr r0,[r0]; cmp r0,#0; bne run;
        mov r0,r4; {n(mtp_h2f)} {n(mtp_acq)} mov r7,r0;
        run: mov r0,r4; mov r1,r5; mov r2,r6; bl body; mov r4,r0;
        cmp r7,#0; beq done; mov r0,r7; {n(mtp_rel)}
        done: mov r0,r4; pop {{r3-r7,pc}};
        body: .byte {displaced}; {c('r12', (mtp_builder + len(mtp_prefix)) | 1)} bx r12;
    ''', plan.address, 128)
    mtp_stub = plan.alloc(mtp_code)
    plan.edit(mtp_builder, jump(mtp_builder, mtp_stub, len(mtp_prefix)), 'mtp-fast:prop_list_object', mtp_prefix)
    info['mtp_fast'] = dict(builder=hex(mtp_builder), stub=hex(mtp_stub), count_only=hex(mtp_count_only))

    # 5. grid3x3 (native d8 3x3 framing grid — camera-verified data-only patch!)
    #    Matches Origami-Forever/nikon-z50-3x3-grid (6 x u16 counters: 03 00 -> 02 00).
    #    Zero drawing hook needed; respects the stock d8 menu switch; reversible when card removed!
    Z50_GRID_COUNT_ADDRS = (0x106627C2, 0x106627CE, 0x106627E2, 0x106627EE, 0x10662802, 0x1066280E)
    for gaddr in Z50_GRID_COUNT_ADDRS:
        plan.edit(gaddr, b'\x02\x00', f'grid3x3:d8_count_{gaddr:#x}', b'\x03\x00')
    #    Keep 0x1045B68E wrapped purely as a lightweight tick caller for lazy net-priority / af-priority.
    prologue = image.read(Z50_WRAP_ENTRY, Z50_WRAP_SITE - Z50_WRAP_ENTRY)  # 146B, identical to Z30!
    grid_entry = plan.address
    grid_body_space = plan.alloc(bytes(len(prologue) + 12))
    # Reserve task-priority state & tick target early (populated in feature #13/#14 below)
    # state words: +0 net_mode (0/1/2), +4 net_last_win, +8 af_mode (0/1), +12 af_applied (0/1)
    pri_state_addr = plan.alloc(struct.pack('<4I', 0, 0xFFFFFFFF, 0, 0))
    pri_tick_slot = plan.alloc(bytes(320))
    # 5b. battery-percent (ported from Z30 features/photo/battery_percent.py)
    # Verified Z50 C 2.60 anchors:
    #   IMAGE = 0x1045D710 (24B exact), RECT = 0x1045CEB0 (32B exact), CLEAR = 0x1045D3F2 (24B exact)
    #   VOLTAGE = 0xC2357E60 (BatteryCheckService.c block 0xC2357E44 + 0x1C, 1-of-1 match to Z30 0xC236CE44)
    Z50_VG_CLEAR = 0x1045D3F2
    Z50_BATT_VOLTAGE = 0xC2357E44 + 0x1C  # 0xC2357E60
    # Explicit build-time byte checks (never stripped by python -O).
    _require(image.read(Z50_VG_IMAGE, 24) == bytes.fromhex('2de9f04fb7b04ff0000abc492022d0f82cb004460da8d046'),
             f'Unexpected Z50_VG_IMAGE bytes @ {Z50_VG_IMAGE:#x}')
    _require(image.read(Z50_VG_RECT, 32) == bytes.fromhex('2de9f041044688b0d4e904761fb117f0ff0f00d1b6b3617e207efff70efe41f2'),
             f'Unexpected Z50_VG_RECT bytes @ {Z50_VG_RECT:#x}')
    _require(image.read(Z50_VG_CLEAR, 24) == bytes.fromhex('f0b589b00446002041f22116042104aa0090019002900390'),
             f'Unexpected Z50_VG_CLEAR bytes @ {Z50_VG_CLEAR:#x}')
    _require(image.words(0x101F8CFC, 1)[0] == 0xC2357E44,
             'Unexpected BatteryCheckService.c block literal @ 0x101F8CFC')
    BATT_VOLT_MIN, BATT_VOLT_MAX = 5000, 9500
    BATT_CURVE = (
        (8480, 100), (8380, 95), (8300, 90), (8240, 85), (8120, 80), (8040, 75), (7980, 70),
        (7900, 65), (7820, 60), (7780, 55), (7760, 50), (7720, 45), (7680, 40), (7660, 35),
        (7620, 30), (7580, 25), (7540, 20), (7500, 15), (7460, 10), (7300, 5), (6620, 0),
    )
    BATT_GLYPHS = (0x7B6F, 0x2C97, 0x73E7, 0x73CF, 0x5BC9, 0x79CF, 0x79EF, 0x7249, 0x7BEF, 0x7BCF, 0x52A5)
    def _batt_runs():
        tbl = []
        for bits in range(8):
            found, k = [], 0
            while k < 3:
                if bits & (4 >> k):
                    ln = 1
                    while k + ln < 3 and bits & (4 >> (k + ln)):
                        ln += 1
                    found.append((k, ln)); k += ln
                else:
                    k += 1
            found += [(0, 0)] * (2 - len(found))
            tbl.append(struct.pack('4B', found[0][0], found[0][1], found[1][0], found[1][1]))
        return b''.join(tbl)
    batt_glyphs_addr = plan.alloc(struct.pack('<11H', *BATT_GLYPHS))
    batt_runs_addr = plan.alloc(_batt_runs())
    batt_curve_addr = plan.alloc(b''.join(struct.pack('<2H', mv, pct) for mv, pct in BATT_CURVE))
    # EMA debounce state: [+0] = filtered_mv_q4 (u32, 0 = uninitialized)
    # Prevents transient live-view / SD-write voltage sag (e.g. 7720 -> 7360 mV)
    # from plunging the displayed percent from 40%+ down to 7% on a single draw.
    batt_state_addr = plan.alloc(bytes(4))
    # batt_draw(r0=img_desc) -> r0=1 if battery icon replaced, 0 to draw stock image.
    # AAPCS: push {r4-r11, lr} (36 B) + sub sp, #12 = 48 B (8-byte aligned).
    batt_draw_code = assemble(f'''
        push {{r4-r11, lr}}; sub sp, #12;
        mov r4, r0;
        ldrh r1, [r4, #0x14]; cmp r1, #60; bne bp_stock;
        ldrh r1, [r4, #0x16]; cmp r1, #32; bne bp_stock;
        ldrsh r6, [r4, #0x18]; ldrsh r7, [r4, #0x1a];
        cmp r6, #80; bhs bp_stock;
        sub r1, r7, #392; cmp r1, #38; bhs bp_stock;
        bl bp_est; cmp r5, #100; bhi bp_stock;
        {c('r8', Z50_VG_CLEAR | 1)} mov.w r10, #0;
        mov r0, r6; mov r1, r7; movs r2, #60; movs r3, #32; bl bp_rect;
        {c('r8', Z50_VG_RECT | 1)}
        {c('r10', 0xFFFFFFFF)} cmp r5, #20; bhi bp_col; {c('r10', 0xE62E2EFF)}
        bp_col:
        mov r9, r10;
        mov.w r10, #0x80; adds r0, r6, #2; adds r1, r7, #4; movs r2, #52; movs r3, #24; bl bp_rect;
        mov r10, r9;
        mov r0, r6; adds r1, r7, #2; movs r2, #56; movs r3, #2; bl bp_rect;
        mov r0, r6; adds r1, r7, #28; movs r2, #56; movs r3, #2; bl bp_rect;
        mov r0, r6; adds r1, r7, #4; movs r2, #2; movs r3, #24; bl bp_rect;
        adds r0, r6, #54; adds r1, r7, #4; movs r2, #2; movs r3, #24; bl bp_rect;
        adds r0, r6, #56; adds r1, r7, #11; movs r2, #4; movs r3, #10; bl bp_rect;
        cmp r5, #100; blo bp_two;
        movs r0, #1; strb r0, [sp]; movs r0, #0; strb r0, [sp, #1]; strb r0, [sp, #2]; movs r1, #3; b bp_pct;
        bp_two:
        movs r0, #10; udiv r1, r5, r0; mls r2, r1, r0, r5; movs r3, #0;
        cmp r1, #0; beq bp_ones; strb r1, [sp]; movs r3, #1;
        bp_ones:
        add r0, sp, r3; strb r2, [r0]; adds r3, #1; mov r1, r3;
        bp_pct:
        add r0, sp, r1; movs r2, #10; strb r2, [r0]; adds r1, #1;
        mov r9, r1;
        movs r0, #12; mul r0, r0, r1; subs r0, #3; lsrs r0, r0, #1; rsb r0, r0, #28; add r11, r6, r0;
        movs r4, #0;
        bp_next:
        cmp r4, r9; bhs bp_done;
        add r1, sp, r4; ldrb r0, [r1];
        {c('r1', batt_glyphs_addr)} ldrh r0, [r1, r0, lsl #1];
        mov r1, r11; bl bp_glyph;
        add.w r11, r11, #12; adds r4, #1; b bp_next;
        bp_done:
        movs r0, #1; add sp, #12; pop {{r4-r11, pc}};
        bp_stock:
        movs r0, #0; add sp, #12; pop {{r4-r11, pc}};

        bp_est:
        {c('r0', Z50_BATT_VOLTAGE)} ldr r0, [r0];
        movw r1, #{BATT_VOLT_MIN}; cmp r0, r1; blo bp_bad;
        movw r1, #{BATT_VOLT_MAX}; cmp r0, r1; bhi bp_bad;
        // EMA 1/16 debounce in Q4 mV: snap immediately on cold boot or upward jump >=600 mV
        // (fresh battery swap). Downward drops (e.g. photo -> video mode switch) always smooth
        // via EMA so heavy load spikes never plunge the displayed percentage.
        {c('r12', batt_state_addr)} ldr r2, [r12];
        lsl r3, r0, #4;
        cmp r2, #0; beq bp_snap;
        subs r1, r3, r2;
        blt bp_ema;
        movw r0, #9600; cmp r1, r0; bhs bp_snap;
        bp_ema:
        asrs r1, r1, #4;
        add r2, r2, r1; str r2, [r12];
        lsrs r0, r2, #4; b bp_map;
        bp_snap:
        str r3, [r12]; lsrs r0, r3, #4;
        bp_map:
        {c('r1', batt_curve_addr)} ldrh r2, [r1]; cmp r0, r2; bhs bp_full;
        movs r3, #1;
        bp_scan:
        add.w r12, r1, r3, lsl #2; ldrh r2, [r12]; cmp r0, r2; bhs bp_fnd;
        adds r3, #1; cmp r3, #{len(BATT_CURVE)}; blo bp_scan;
        movs r5, #0; bx lr;
        bp_fnd:
        ldrh r5, [r12, #2]; ldrh r3, [r12, #-4]; ldrh r12, [r12, #-2];
        subs r0, r0, r2; sub.w r12, r12, r5; mul r0, r0, r12; subs r3, r3, r2; udiv r0, r0, r3; adds r5, r5, r0; bx lr;
        bp_full: movs r5, #100; bx lr;
        bp_bad: movs r5, #101; bx lr;

        bp_rect:
        push {{lr}}; sub sp, #28;
        str r0, [sp];
        mov.w r12, #480; sub.w r12, r12, r1; sub.w r12, r12, r3; str r12, [sp, #4];
        str r2, [sp, #8]; str r3, [sp, #12]; str r10, [sp, #16];
        movs r0, #0; str r0, [sp, #20]; str r0, [sp, #24];
        mov r0, sp; blx r8;
        add sp, #28; pop {{pc}};

        bp_glyph:
        push {{r4-r6, r11, lr}}; sub sp, #4;
        mov r5, r0; mov r11, r1; movs r4, #0;
        bp_row:
        rsb r0, r4, #4; add.w r0, r0, r0, lsl #1; lsr.w r0, r5, r0; and r0, r0, #7;
        {c('r1', batt_runs_addr)} ldr r6, [r1, r0, lsl #2];
        ubfx r2, r6, #8, #8; cmp r2, #0; beq bp_sec;
        ubfx r0, r6, #0, #8; add.w r0, r0, r0, lsl #1; add r0, r11;
        add.w r1, r4, r4, lsl #1; add r1, r7; adds r1, #8;
        add.w r2, r2, r2, lsl #1; movs r3, #3; bl bp_rect;
        bp_sec:
        ubfx r2, r6, #24, #8; cmp r2, #0; beq bp_nr;
        ubfx r0, r6, #16, #8; add.w r0, r0, r0, lsl #1; add r0, r11;
        add.w r1, r4, r4, lsl #1; add r1, r7; adds r1, #8;
        add.w r2, r2, r2, lsl #1; movs r3, #3; bl bp_rect;
        bp_nr:
        adds r4, #1; cmp r4, #5; blo bp_row;
        add sp, #4; pop {{r4-r6, r11, pc}};
    ''', plan.address, 960)
    batt_draw_addr = plan.alloc(batt_draw_code)
    grid_draw_code = assemble(f'''
        push {{r4,r5}};
        mov r4,r0;
        {c('r12', batt_draw_addr | 1)} blx r12;
        cmp r0,#0; bne after_img;
        mov r0,r4;
        {n(Z50_VG_IMAGE)}
        after_img:
        {c('r0', Z50_UI_PHASE)} ldrb r0,[r0]; cmp r0,#1; beq ok_phase; cmp r0,#2; bne done;
        ok_phase:
        {c('r12', pri_tick_slot | 1)} blx r12;
        done: pop {{r4,r5}};
        add sp,#0x5c; pop {{pc}};
    ''', plan.address, 80)
    info['battery_percent'] = dict(
        site=hex(Z50_WRAP_SITE),
        entry=hex(batt_draw_addr | 1),
        voltage_address=hex(Z50_BATT_VOLTAGE),
        battery_block=hex(0xC2357E44),
        voltage_range_mv=[BATT_VOLT_MIN, BATT_VOLT_MAX],
        percent_is_estimate=True,
        half_press_updates=True,
        low_percent=20,
        entries=dict(image=hex(Z50_VG_IMAGE), rect=hex(Z50_VG_RECT), clear=hex(Z50_VG_CLEAR)),
        debounce='ema_1_16_upward_snap_600mv',
        state_address=hex(batt_state_addr),
        always_on=True,
    )
    grid_draw = plan.alloc(grid_draw_code)
    after = grid_entry + len(prologue)
    jlen = 8 if after % 4 == 0 else 10
    plan.put(grid_entry, prologue + jump(after, grid_draw, jlen) + bytes(12 - jlen))
    plan.edit(Z50_WRAP_ENTRY, jump(Z50_WRAP_ENTRY, grid_entry, len(Z50_WRAP_ENTRY_STOCK)),
              'pri_tick:overlay_wrapper', Z50_WRAP_ENTRY_STOCK)
    info['grid3x3'] = dict(
        method='native-d8-data-only (6 x u16: 3 -> 2)',
        addresses=[hex(a) for a in Z50_GRID_COUNT_ADDRS],
        tick_wrapper=hex(Z50_WRAP_ENTRY),
    )

    # 6. red-night (DISP_SET_RGB_GAMMA @ 0x102684F8, COMPUTE_LCD_GAMMA @ 0x1024B030, LCD_MGR @ 0xC1809E48)
    # Dynamic MMIO base = 0x20141000 + [disp_ctx + 4]; OUT_TRG = base + 0x200; TBLCTL = base + 0x510
    # (exact offsets confirmed inside Z50 0x102684FC..0x1026850E; zero hardcoded panel offset!).
    Z50_DISP_GAMMA = 0x102684F8
    Z50_DISP_GAMMA_STOCK = bytes.fromhex('2de9ff4f424a0d46')
    Z50_COMPUTE_LCD_GAMMA = 0x1024B030
    Z50_DISP_OUT_BASE = 0x20141000
    Z50_LCD_MGR = 0xC1809E48
    rn_mode_addr = plan.alloc(struct.pack('<I', 0))     # 0=off, 1=256, 2=140, 3=72
    rn_applied_addr = plan.alloc(struct.pack('<I', 0))  # 0=needs apply (boot/wake/menu change), 1=applied
    rn_scales_addr = plan.alloc(struct.pack('<4I', 0, 256, 140, 72))
    # 0x102684FC is `ldr r2, [pc, #0x108]` (=0x20141000) -> replay non-PC-relatively!
    # AAPCS: push {r0-r8, lr} = 40 B + sub sp #144 = 184 B (8-byte aligned).
    # Stack after sub sp,#144: [sp+144]=saved r0, [sp+148]=saved r1, [sp+152]=saved r2 (r_buf), [sp+184]=caller b_buf.
    rn_wrap_code = assemble(f'''
        push {{r0-r8, lr}};
        {c('r4', Z50_LCD_MGR)} ldr r4, [r4, #0x1c];
        cmp r0, r4; bne rn_pass;
        cmp r2, #0; beq rn_pass;
        cmp r3, #0; beq rn_pass;
        {c('r4', rn_mode_addr)} ldr r5, [r4];
        cmp r5, #1; blo rn_pass;
        cmp r5, #3; bhi rn_pass;
        {c('r0', rn_scales_addr)} ldr r5, [r0, r5, lsl #2];
        sub sp, #144;
        ldr r6, [sp, #152];
        add r1, sp, #8;
        add r2, sp, #76;
        movs r3, #0; movs r7, #0;
        rn_loop:
        ldrh r0, [r6, r3, lsl #1]; mul r0, r0, r5; lsrs r0, r0, #8; strh r0, [r1, r3, lsl #1];
        strh r7, [r2, r3, lsl #1];
        adds r3, #1; cmp r3, #33; blo rn_loop;
        str r2, [sp, #0];
        ldr r0, [sp, #144];
        ldr r1, [sp, #148];
        mov r3, r2;
        add r2, sp, #8;
        bl rn_stock;
        add sp, #144;
        str r0, [sp, #0];
        pop {{r0-r8, pc}};
        rn_pass:
        pop {{r0-r8, lr}};
        rn_stock:
        push.w {{r0-r11, lr}};
        movw r2, #0x1000; movt r2, #0x2014;
        mov r5, r1;
        {c('r12', (Z50_DISP_GAMMA + 8) | 1)} bx r12;
    ''', plan.address, 256)
    rn_stub = plan.alloc(rn_wrap_code)
    # rn_stock entry point for rn_apply (after rn_pass's pop) -> locate via rn_apply calling rn_stock_fn directly!
    rn_stock_code = assemble(f'''
        push.w {{r0-r11, lr}};
        movw r2, #0x1000; movt r2, #0x2014;
        mov r5, r1;
        {c('r12', (Z50_DISP_GAMMA + 8) | 1)} bx r12;
    ''', plan.address, 32)
    rn_stock_fn = plan.alloc(rn_stock_code)
    # rn_apply(r0=mode 0..3) -> r0 = 1 if applied, 0 if LCD off/not ready/error.
    # Recomputes stock gamma via Z50 0x1024B030, scales R & zeroes G/B if mode 1..3, writes inactive
    # bank via rn_stock_fn, and flips TBLCTL ([base+0x510]). AAPCS: push 24 B + sub sp 216 B = 240 B (8B aligned).
    rn_apply_code = assemble(f'''
        push {{r4-r8, lr}};
        sub sp, #216;
        mov r4, r0;
        {c('r0', Z50_LCD_MGR)} ldr r6, [r0, #0x1c];
        cmp r6, #0; beq rna_fail;
        ldr r1, [r6, #4];
        {c('r0', Z50_DISP_OUT_BASE)} add r8, r0, r1;
        ldr.w r1, [r8, #0x200]; tst r1, #1; beq rna_fail;
        add r0, sp, #8; add r1, sp, #76; add r2, sp, #144;
        {c('r12', Z50_COMPUTE_LCD_GAMMA | 1)} blx r12;
        cmp r4, #1; blo rna_wr;
        cmp r4, #3; bhi rna_fail;
        {c('r0', rn_scales_addr)} ldr r5, [r0, r4, lsl #2];
        add r1, sp, #8; add r2, sp, #76; add r3, sp, #144;
        movs r7, #0; movs r0, #0;
        rna_xf:
        ldrh r12, [r1, r7, lsl #1]; mul r12, r12, r5; lsrs r12, r12, #8; strh r12, [r1, r7, lsl #1];
        strh r0, [r2, r7, lsl #1]; strh r0, [r3, r7, lsl #1];
        adds r7, #1; cmp r7, #33; blo rna_xf;
        rna_wr:
        ldr.w r7, [r8, #0x510];
        ubfx r5, r7, #16, #1; eor r5, r5, #1;
        add r0, sp, #144; str r0, [sp, #0];
        mov r0, r6; mov r1, r5; add r2, sp, #8; add r3, sp, #76;
        {c('r12', rn_stock_fn | 1)} blx r12;
        cmp r0, #0; bne rna_fail;
        bic r7, r7, #4; lsl r1, r5, #2; orr r7, r7, r1; orr r7, r7, #2;
        str.w r7, [r8, #0x510]; dsb sy;
        movs r0, #1; add sp, #216; pop {{r4-r8, pc}};
        rna_fail:
        movs r0, #0; add sp, #216; pop {{r4-r8, pc}};
    ''', plan.address, 256)
    rn_apply_fn = plan.alloc(rn_apply_code)
    # rn_keepalive(): called every overlay tick from pri_tick_slot.
    # Clears rn_applied when mode==0 or LCD asleep (OUT_TRG&1==0); re-applies on wake/boot
    # (rn_applied==0) or if TBLCTL bit 1 (gamma EN) was cleared by hardware reset.
    rn_keepalive_code = assemble(f'''
        push {{r4-r6, lr}};
        {c('r4', rn_mode_addr)} ldr r5, [r4];
        {c('r6', rn_applied_addr)}
        cmp r5, #1; blo rnk_clr;
        cmp r5, #3; bhi rnk_clr;
        {c('r0', Z50_LCD_MGR)} ldr r0, [r0, #0x1c];
        cmp r0, #0; beq rnk_clr;
        ldr r1, [r0, #4];
        {c('r0', Z50_DISP_OUT_BASE)} add r0, r0, r1;
        ldr.w r1, [r0, #0x200]; tst r1, #1; beq rnk_clr;
        ldr.w r1, [r0, #0x510]; tst r1, #2; beq rnk_do;
        ldr r1, [r6]; cmp r1, #0; bne rnk_ret;
        rnk_do:
        mov r0, r5;
        {c('r12', rn_apply_fn | 1)} blx r12;
        str r0, [r6];
        rnk_ret: pop {{r4-r6, pc}};
        rnk_clr: movs r0, #0; str r0, [r6]; pop {{r4-r6, pc}};
    ''', plan.address, 128)
    rn_keepalive_fn = plan.alloc(rn_keepalive_code)
    plan.edit(Z50_DISP_GAMMA, jump(Z50_DISP_GAMMA, rn_stub, 8), 'red-night:disp_set_rgb_gamma', Z50_DISP_GAMMA_STOCK)
    info['red_night'] = dict(
        hook=hex(Z50_DISP_GAMMA), stub=hex(rn_stub), lcd_mgr=hex(Z50_LCD_MGR),
        mode_word=hex(rn_mode_addr), applied_word=hex(rn_applied_addr),
        apply_fn=hex(rn_apply_fn), keepalive_fn=hex(rn_keepalive_fn),
        scales=hex(rn_scales_addr), config='A:\\Z50\\REDNIGHT.ON',
    )

    # 7 & 8. soft-focus + photo-lut (17^3 WL3L 3D LUT) chained on jpeg_encode @ 0x100A9EBA
    import z50_parallel
    par_info = z50_parallel.build_par_for(plan)
    par_for_addr = int(par_info['par_for'], 16) & ~1
    # RAM telemetry (zero I/O): [0..15]=lut(calls,last_rc,worker_hits,last_ms), [16..31]=grain(...)
    par_stats_addr = plan.alloc(bytes(32))
    par_info['stats_addr'] = hex(par_stats_addr)
    info['photo_parallel'] = par_info

    Z50_JPEG = 0x100A9EBA
    Z50_JPEG_STOCK = bytes.fromhex('2de9f041012605460021')
    Z50_JPEG_CALLERS = (0x100B95C8, 0x100B971A, 0x100B995C, 0x100B9ACC, 0x100B9C66)
    Z50_CACHE_INV = 0x101DB04C
    Z50_CACHE_CLN = 0x101DB010
    Z50_MEMSET = 0x10173018
    Z50_SET_PATH = 0x102E3642
    Z50_OPEN = 0x102E3646
    Z50_READ = 0x102E37B8
    Z50_CLOSE = 0x102E36D2
    Z50_POOL_ALLOC = 0x10172348
    Z50_FS_OK = 0x04390080

    soft_mode_addr = plan.alloc(struct.pack('<I', 0))   # 0=off, 1..3 glow strength
    lut_mode_addr = plan.alloc(struct.pack('<I', 0))    # 0=off, 1..8 slot (legacy LUT.BIN sets 1)
    lut_ptr_addr = plan.alloc(struct.pack('<I', 0))     # pointer to raw 17^3*3 u8 RGB payload (0=off)
    lut_yuv_ptr_addr = plan.alloc(struct.pack('<I', 0)) # pointer to expanded 32^3*4 B delta-YUV9 table (0=off)
    lut_keepalive_cb = plan.alloc(struct.pack('<I', 0)) # optional menu callback: retry failed boot LUT load
    LUT_YUV32_BYTES = 32 * 32 * 32 * 4                  # 131,072 B (128 KiB; 0.78% of 16 MiB pool[0] General)
    grain_mode_addr = plan.alloc(struct.pack('<I', 0))  # 0=off, 1..3 grain strength
    stamp_mode_addr = plan.alloc(struct.pack('<I', 0))  # 0=off, 1='YY MM DD, 2='YY MM DD HH:MM
    FONT_5X7 = bytes([
        0x0E,0x11,0x13,0x15,0x19,0x11,0x0E,  # 0
        0x04,0x0C,0x04,0x04,0x04,0x04,0x0E,  # 1
        0x0E,0x11,0x01,0x06,0x08,0x10,0x1F,  # 2
        0x1E,0x01,0x01,0x0E,0x01,0x01,0x1E,  # 3
        0x02,0x06,0x0A,0x12,0x1F,0x02,0x02,  # 4
        0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E,  # 5
        0x06,0x08,0x10,0x1E,0x11,0x11,0x0E,  # 6
        0x1F,0x01,0x02,0x04,0x08,0x08,0x08,  # 7
        0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E,  # 8
        0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C,  # 9
        0x04,0x04,0x08,0x00,0x00,0x00,0x00,  # ' (10)
        0x00,0x00,0x00,0x00,0x00,0x00,0x00,  # space (11)
        0x00,0x04,0x04,0x00,0x04,0x04,0x00,  # : (12)
    ])
    font_addr = plan.alloc(FONT_5X7)
    # 4-slot circular (y_buf, w|h<<16, done_ms, active) dedup cache.
    # Real Z50 C 2.60 hardware invokes jpeg_encode twice back-to-back on identical buffers
    # (5568x3712, 1620x1080, 640x424); skipping duplicates within 500 ms cuts total time ~2x
    # and prevents double-applied GRAIN/SOFT/LUT/STAMP.
    jp_dedup_tbl = plan.alloc(bytes(64))
    jp_dedup_idx = plan.alloc(bytes(4))
    jp_busy_cell = plan.alloc(bytes(4))  # non-blocking ldrex/strex guard against concurrent burst jpeg_encode
    Z50_INFO_FIELD = 0x3AC
    Z50_DATE_OFFSET = 0x2538
    Z50_JP_MS_CLOCK = 0xC18FFFF0

    import re as _re
    def _sf_bright_unrolled(mode: int) -> str:
        # Unrolled 8-word bright soft-focus block: reads orig[0..7] at [sp+0..28], writes out at [sp+32..60].
        # Live regs: r11=0xA0A0A0A0, r12=0xA1A1A1A1, lr=0, r8=dirty accumulator (OR'd with r2).
        if mode == 3:
            scale = 'lsrs r1, r2, #1; bic r1, r1, #0x80808080; uhadd8 r2, r2, r1;'
        elif mode == 2:
            scale = 'lsrs r2, r2, #1; bic r2, r2, #0x80808080;'
        else:
            scale = 'lsrs r2, r2, #2; bic r2, r2, #0xC0C0C0C0;'
        out = []
        for i in range(8):
            off = i * 4
            prev_ld = 'ldr r2, [sp, #64 + 56];' if i == 0 else f'ldr r2, [sp, #{off - 4}]; lsrs r2, r2, #24;'
            next_ld = 'ldr r3, [sp, #64 + 92];' if i == 7 else f'ldr r3, [sp, #{off + 4}]; uxtb r3, r3;'
            lbl = f'sf_m{mode}_s{i}'
            out.append(f'''
                ldr r0, [sp, #{off}];
                uqsub8 r1, r0, r11; cbz r1, {lbl};
                {prev_ld}
                {next_ld}
                orr r2, r2, r0, lsl #8;
                lsrs r1, r0, #8; orr r1, r1, r3, lsl #24;
                uhadd8 r2, r2, r1;
                uqsub8 r2, r2, r11; cbz r2, {lbl};
                usub8 r1, r0, r12;
                sel r2, r2, lr;
                {scale}
                uqadd8 r0, r0, r2;
                orrs r8, r8, r2;
                {lbl}:
                str r0, [sp, #{32 + off}];
            ''')
        return '\n'.join(out)

    _sf_grain_unrolled = '\n'.join(
        f'''
        ldr r0, [sp, #{32 + i * 4}];
        eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5;
        and r1, r9, r10; ssub8 r1, r1, r11;
        eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8;
        usub8 r1, r0, r12; sel r2, r2, r0;
        usub8 r1, r3, r0; sel r0, r2, r0;
        str r0, [sp, #{32 + i * 4}];
        '''
        for i in range(8)
    )

    def _nv16_pair_asm(w_idx: int, half: int) -> str:
        ys0, ys1 = (0, 8) if half == 0 else (16, 24)
        yq0, yq1 = ys0 + 3, ys1 + 3
        cq0, cq1 = ys0 + 3, ys0 + 11
        y0_ex = f'uxtb r3, r0;' if ys0 == 0 else f'ubfx r3, r0, #{ys0}, #8;'
        y1_ex = f'ubfx r4, r0, #{ys1}, #8;' if ys1 < 24 else 'lsrs r4, r0, #24;'
        c0_ex = f'uxtb r3, r1;' if ys0 == 0 else f'ubfx r3, r1, #{ys0}, #8;'
        c1_ex = f'ubfx r4, r1, #{ys1}, #8;' if ys1 < 24 else 'lsrs r4, r1, #24;'
        y0_or = 'orr r8, r3, r4, lsl #8;' if half == 0 else 'orr r8, r8, r3, lsl #16; orr r8, r8, r4, lsl #24;'
        c0_or = 'orr r9, r3, r4, lsl #8;' if half == 0 else 'orr r9, r9, r3, lsl #16; orr r9, r9, r4, lsl #24;'
        lb = f'ln16_b_{w_idx}_{half}'
        ls = f'ln16_s_{w_idx}_{half}'
        ld = f'ln16_d_{w_idx}_{half}'
        return f'''
            ubfx r2, r1, #{cq0}, #5; ubfx r3, r1, #{cq1}, #5;
            orr r2, r2, r3, lsl #5;
            cmp r2, lr; beq {lb};
            mov lr, r2; add r12, r11, r2, lsl #7;
            {lb}:
            ubfx r2, r0, #{yq0}, #5; ubfx r3, r0, #{yq1}, #5;
            ldr r5, [r12, r2, lsl #2];
            cmp r2, r3; beq {ls};
            ldr r6, [r12, r3, lsl #2];
            sbfx r7, r5, #0, #9; {y0_ex} adds r3, r3, r7; usat r3, #8, r3;
            sbfx r7, r6, #0, #9; {y1_ex} adds r4, r4, r7; usat r4, #8, r4;
            {y0_or}
            sbfx r7, r5, #9, #9; sbfx r10, r6, #9, #9; add r7, r7, r10; {c0_ex} add r3, r3, r7, asr #1; usat r3, #8, r3;
            sbfx r7, r5, #18, #9; sbfx r10, r6, #18, #9; add r7, r7, r10; {c1_ex} add r4, r4, r7, asr #1; usat r4, #8, r4;
            {c0_or}
            b {ld};
            {ls}:
            sbfx r7, r5, #0, #9; {y0_ex} adds r3, r3, r7; usat r3, #8, r3;
            {y1_ex} adds r4, r4, r7; usat r4, #8, r4;
            {y0_or}
            sbfx r7, r5, #9, #9; {c0_ex} adds r3, r3, r7; usat r3, #8, r3;
            sbfx r7, r5, #18, #9; {c1_ex} adds r4, r4, r7; usat r4, #8, r4;
            {c0_or}
            {ld}:
        '''

    _lut_nv16_unrolled = '\n'.join(
        f'ldr r0, [sp, #{i * 4}]; ldr r1, [sp, #{32 + i * 4}];\n'
        + _nv16_pair_asm(i, 0)
        + _nv16_pair_asm(i, 1)
        + f'str r8, [sp, #{i * 4}]; str r9, [sp, #{32 + i * 4}];'
        for i in range(8)
    )
    _lut_nv16_gr_unrolled = '\n'.join(
        f'''
        ldr r0, [sp, #{i * 4}];
        eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5;
        and r1, r9, r10; ssub8 r1, r1, r11;
        eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8;
        usub8 r1, r0, r12; sel r2, r2, r0;
        usub8 r1, r3, r0; sel r0, r2, r0;
        str r0, [sp, #{i * 4}];
        '''
        for i in range(8)
    )

    jpeg_asm_src = _re.sub(r'//[^\n]*', '', f'''
        push {{r0-r6, lr}};
        mov r5, lr;
        {''.join(c('r1', s + 5) + 'cmp r5, r1; beq jp_hit;' for s in Z50_JPEG_CALLERS)}
        b jp_out;
        jp_hit:
        {c('r0', soft_mode_addr)} ldr r2, [r0];
        {c('r0', lut_yuv_ptr_addr)} ldr r3, [r0];
        {c('r0', grain_mode_addr)} ldr r1, [r0];
        orrs r0, r2, r3; orrs r0, r0, r1;
        {c('r1', stamp_mode_addr)} ldr r1, [r1]; orrs r0, r0, r1;
        beq jp_out;
        ldr r0, [sp];
        cmp r0, #0; beq jp_out;
        ldr r0, [r0];
        cmp r0, #0; beq jp_out;
        // Re-entrancy guard: if another core/task is already inside jp_process, skip cleanly.
        // Uses r5/r6/r1 so r0(desc), r2(soft), r3(lut), r4(ctx) stay untouched!
        {c('r5', jp_busy_cell)}
        ldrex r6, [r5]; cmp r6, #0; bne jp_busy_bail;
        movs r6, #1; strex r1, r6, [r5]; cmp r1, #0; bne jp_out;
        dmb ish;
        mov r1, r4;
        bl jp_process;
        dmb ish;
        {c('r5', jp_busy_cell)} movs r6, #0; str r6, [r5];
        b jp_out;
        jp_busy_bail: clrex;
        jp_out:
        pop {{r0-r6, lr}};
        push.w {{r4-r8, lr}}; movs r6, #1; mov r5, r0; movs r1, #0;
        {c('r12', (Z50_JPEG + 10) | 1)} bx r12;

        // jp_process 120-byte stack frame (push 40 B + sub sp 120 B = 160 B, AAPCS 8-byte aligned):
        //   [sp+0..24]   : y_buf, c_buf, y_stride, c_stride, w, h, fmt
        //   [sp+28..44]  : soft_mode, lut_ptr, info_ptr, grain_mode, stamp_mode
        //   [sp+48..63]  : pass scratch (lut: kw_ptr/y_ptr/c_ptr/rng; stamp: 15B text 'YY MM DD HH:MM)
        //   [sp+64]      : cache_mask (0=stamp-only, 1=Y-only, 3=Y+CbCr)
        //   [sp+68..108] : pass scratch (lut cache/acc/RGBoff/y_end/y_idx; grain b32; stamp ox/oy)
        //   [sp+112]     : dedup_active guard (isolated from ALL pass scratch!)
        //   [sp+116]     : reserved (8-byte alignment pad)
        jp_process:
        push {{r4-r11, r12, lr}};
        sub sp, #120;
        movs r5, #0; str r5, [sp, #112];
        mov r4, r0;
        str r1, [sp, #36];
        ldrb r0, [r4, #0]; cmp r0, #1; beq jp_fmt_ok; cmp r0, #2; bne jp_done;
        jp_fmt_ok:
        str r0, [sp, #24];
        ldrh r0, [r4, #0xa]; cmp r0, #0; beq jp_done; str r0, [sp, #16];
        ldrh r1, [r4, #0xc]; cmp r1, #0; beq jp_done; str r1, [sp, #20];
        ldrh r5, [r4, #2]; cmp r5, r0; blo jp_done; str r5, [sp, #8];
        ldrh r5, [r4, #4]; cmp r5, r0; blo jp_done; str r5, [sp, #12];
        ldr r5, [r4, #0x14]; cmp r5, #0; beq jp_done; str r5, [sp, #0];
        ldr r5, [r4, #0x18]; cmp r5, #0; beq jp_done; str r5, [sp, #4];
        str r2, [sp, #28];
        str r3, [sp, #32];
        {c('r0', grain_mode_addr)} ldr r0, [r0]; str r0, [sp, #40];
        {c('r0', stamp_mode_addr)} ldr r0, [r0]; str r0, [sp, #44];

        // Deduplicate back-to-back calls on the exact same (y_buf, w, h) within 500 ms.
        // Guarded by [sp, #112] = 1 (active) so early exits never pollute the table.
        movs r0, #0; str r0, [sp, #112];
        {c('r0', Z50_JP_MS_CLOCK)} ldr r6, [r0];
        ldr r7, [sp, #0];
        ldr r8, [sp, #16]; ldr r9, [sp, #20]; orr r8, r8, r9, lsl #16;
        {c('r0', jp_dedup_tbl)}
        movs r1, #0;
        jp_dd_chk:
        cmp r1, #4; bhs jp_dd_miss;
        lsls r2, r1, #4; add r2, r0, r2;
        ldr r3, [r2, #12]; cbz r3, jp_dd_next;
        ldr r3, [r2, #0]; cmp r3, r7; bne jp_dd_next;
        ldr r3, [r2, #4]; cmp r3, r8; bne jp_dd_next;
        ldr r3, [r2, #8]; subs r3, r6, r3;
        movw r9, #500; cmp r3, r9; blo jp_done;
        jp_dd_next: adds r1, #1; b jp_dd_chk;
        jp_dd_miss:
        movs r0, #1; str r0, [sp, #112];

        // Plane-selective cache invalidate:
        //   - stamp-only (soft=lut=grain=0): mask=0 (stamp handles its own 7*scale Y+CbCr rows)
        //   - grain/soft without LUT (even if stamp=1!): mask=1 (Y plane only; stamp handles its own CbCr rows!)
        //   - LUT enabled: mask=3 (Y + CbCr planes)
        movs r0, #0; str r0, [sp, #64];
        ldr r0, [sp, #28]; ldr r1, [sp, #32]; orrs r0, r0, r1;
        ldr r1, [sp, #40]; orrs r0, r0, r1;
        cmp r0, #0; beq jp_stamp_pass;
        movs r1, #1;
        ldr r0, [sp, #32];
        cmp r0, #0; beq jp_inv_go;
        movs r1, #3;
        jp_inv_go:
        str r1, [sp, #64];
        {c('r0', Z50_CACHE_INV | 1)} bl jp_cache_rows;

        // --- soft-focus: 32-byte ldmia/stmia burst SIMD (+ optional fused film-grain when LUT==0) ---
        // Exact math for every pixel x in 1..w-2 using original neighbors:
        //   if Y[x] > 160 and ((Y[x-1] + Y[x+1]) >> 1) > 160:
        //     Y[x] = min(255, Y[x] + (((avg - 160) * mode) >> 2))
        // For mode=3: uhadd8(e, (e>>1) & 0x7F7F7F7F) == ((e + (e>>1)) >> 1) == (3*e) >> 2 (exact 0..95).
        // When LUT==0 and grain!=0, fuses grain (QADD8+SSUB8+USUB8+SEL, Y in 16..239) into the
        // exact same single 32-byte burst R/W pass so DRAM (0xF6BAE800) is traversed ONCE instead of twice.
        ldr r8, [sp, #28];
        cmp r8, #0; beq jp_lut_pass;
        str r8, [sp, #84];
        movs r0, #0; movs r1, #0;
        ldr r2, [sp, #32]; cmp r2, #0; bne sf_fuse_set;
        ldr r2, [sp, #40]; cmp r2, #0; beq sf_fuse_set;
        cmp r2, #1; beq sf_gf_m1;
        cmp r2, #2; beq sf_gf_m2;
        {c('r0', 0x1F1F1F1F)} {c('r1', 0x10101010)} b sf_fuse_set;
        sf_gf_m1:
        {c('r0', 0x07070707)} {c('r1', 0x04040404)} b sf_fuse_set;
        sf_gf_m2:
        {c('r0', 0x0F0F0F0F)} {c('r1', 0x08080808)}
        sf_fuse_set:
        str r0, [sp, #76]; str r1, [sp, #80];
        cbz r0, sf_rng_ok;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r0, [r0];
        {c('r1', 0x6D2B79F5)} eors r0, r0, r1; it eq; moveq r0, r1;
        str r0, [sp, #60];
        sf_rng_ok:
        movs r5, #0;
        sf_y:
        ldr r0, [sp, #20]; cmp r5, r0; bhs sf_exit;
        str r5, [sp, #68];
        ldr r0, [sp, #0]; ldr r1, [sp, #8]; mla r6, r5, r1, r0;
        ldr r0, [sp, #16]; add r9, r6, r0; subs r9, #1;
        str r9, [sp, #72];
        // Handle pixel x=0: save original Y[0] in orig_prev; apply grain if fused.
        ldrb r4, [r6, #0]; str r4, [sp, #56];
        ldr r10, [sp, #76]; cmp r10, #0; beq sf_x0_done;
        cmp r4, #16; blo sf_x0_done;
        cmp r4, #239; bhi sf_x0_done;
        ldr r1, [sp, #60];
        eor r1, r1, r1, lsl #13; eor r1, r1, r1, lsr #17; eor r1, r1, r1, lsl #5;
        str r1, [sp, #60];
        ldr r2, [sp, #80];
        and r1, r1, r10; uxtb r1, r1; uxtb r2, r2; subs r1, r1, r2;
        adds r0, r4, r1; usat r0, #8, r0;
        strb r0, [r6, #0];
        sf_x0_done:
        add r6, r6, #1; str r6, [sp, #48];
        ldr r9, [sp, #72];
        // Lead bytes until r6 is 4-byte aligned (and r6 < r9)
        sf_lead:
        ldr r6, [sp, #48]; ldr r9, [sp, #72];
        cmp r6, r9; bhs sf_last_px;
        tst r6, #3; beq sf_b32_init;
        ldrb r0, [r6, #0]; ldrb r3, [r6, #1];
        ldr r2, [sp, #56]; str r0, [sp, #56];
        mov r1, r0;
        cmp r0, #160; bls sf_lead_gr;
        add r2, r2, r3; lsrs r2, r2, #1;
        cmp r2, #160; bls sf_lead_gr;
        ldr r8, [sp, #84];
        subs r2, #160; mul r2, r2, r8; lsrs r2, r2, #2;
        adds r1, r0, r2; usat r1, #8, r1;
        sf_lead_gr:
        ldr r10, [sp, #76]; cmp r10, #0; beq sf_lead_st;
        cmp r1, #16; blo sf_lead_st_go;
        cmp r1, #239; bhi sf_lead_st_go;
        ldr r2, [sp, #60];
        eor r2, r2, r2, lsl #13; eor r2, r2, r2, lsr #17; eor r2, r2, r2, lsl #5;
        str r2, [sp, #60];
        ldr r3, [sp, #80];
        and r2, r2, r10; uxtb r2, r2; uxtb r3, r3; subs r2, r2, r3;
        adds r1, r1, r2; usat r1, #8, r1;
        b sf_lead_st_go;
        sf_lead_st:
        cmp r1, r0; beq sf_lead_nxt;
        sf_lead_st_go:
        strb r1, [r6, #0];
        sf_lead_nxt:
        adds r6, #1; str r6, [sp, #48]; b sf_lead;

        // 32-byte (8-word) burst loop: requires r6 4B-aligned and r6 + 32 <= r9 (&Y[w-1])
        // Register-resident across dark/mid blocks: r9=rng, r10=grain_mask (0=soft-only),
        // r11=grain_bias, lr=0xA0A0A0A0. Unrolled 8-word grain & specialized unrolled bright paths.
        sf_b32_init:
        ldr r9, [sp, #72]; subs r4, r9, #31; str r4, [sp, #52];
        ldr r6, [sp, #48]; cmp r6, r4; bhs sf_tail;
        sub sp, #64;
        ldr r9, [sp, #64 + 60];
        ldr r10, [sp, #64 + 76];
        ldr r11, [sp, #64 + 80];
        mov.w lr, #0xA0A0A0A0;
        sf_b32_loop:
        ldr r6, [sp, #64 + 48];
        pld [r6, #128];
        ldmia r6, {{r0-r7}};
        uqsub8 r8, r0, lr;
        uqsub8 r12, r1, lr; orr r8, r8, r12;
        uqsub8 r12, r2, lr; orr r8, r8, r12;
        uqsub8 r12, r3, lr; orr r8, r8, r12;
        uqsub8 r12, r4, lr; orr r8, r8, r12;
        uqsub8 r12, r5, lr; orr r8, r8, r12;
        uqsub8 r12, r6, lr; orr r8, r8, r12;
        uqsub8 r12, r7, lr; orr r8, r8, r12;
        cmp r8, #0; beq sf_b32_dark;
        // Bright block: spill rng, save orig[0..7], fetch Y[x+32] only if word 7 has >160
        str r9, [sp, #64 + 60];
        stmia sp, {{r0-r7}};
        uqsub8 r8, r7, lr; cmp r8, #0; beq sf_b32_no_nxt;
        ldr r8, [sp, #64 + 48]; ldrb r8, [r8, #32]; str r8, [sp, #64 + 92];
        sf_b32_no_nxt:
        mov.w r11, #0xA0A0A0A0;
        mov.w r12, #0xA1A1A1A1;
        mov.w lr, #0;
        movs r8, #0;
        ldr r4, [sp, #64 + 84];
        cmp r4, #2; blo sf_bw_m1; beq sf_bw_m2;
        {_sf_bright_unrolled(3)}
        b sf_b32_wdone;
        sf_bw_m2:
        {_sf_bright_unrolled(2)}
        b sf_b32_wdone;
        sf_bw_m1:
        {_sf_bright_unrolled(1)}
        sf_b32_wdone:
        // Save new orig_prev = old word 7 top byte (from [sp+28]); restore live regs
        ldr r4, [sp, #28]; lsrs r4, r4, #24; str r4, [sp, #64 + 56];
        ldr r9, [sp, #64 + 60];
        ldr r10, [sp, #64 + 76];
        ldr r11, [sp, #64 + 80];
        mov.w lr, #0xA0A0A0A0;
        cmp r10, #0; bne sf_b32_grain;
        cmp r8, #0; beq sf_b32_adv;
        b sf_b32_wb;

        // Dark block: all 32 bytes <= 160 -> zero soft-focus writes!
        sf_b32_dark:
        lsrs r8, r7, #24; str r8, [sp, #64 + 56];
        cmp r10, #0; beq sf_b32_adv;
        add r8, sp, #32; stmia r8, {{r0-r7}};

        // Apply unrolled fused grain to [sp+32..63] in-place, then burst-write 32 B back.
        sf_b32_grain:
        mov.w r8, #0x80808080;
        mov.w r12, #0x10101010;
        mov.w r3, #0xEFEFEFEF;
        {_sf_grain_unrolled}
        sf_b32_wb:
        add r8, sp, #32; ldmia r8, {{r0-r7}};
        ldr r8, [sp, #64 + 48]; stmia r8, {{r0-r7}};
        sf_b32_adv:
        ldr r6, [sp, #64 + 48]; adds r6, #32; str r6, [sp, #64 + 48];
        ldr r4, [sp, #64 + 52]; cmp r6, r4; blo sf_b32_loop;
        str r9, [sp, #64 + 60];
        add sp, #64;

        // Tail bytes up to r9 (&Y[w-1])
        sf_tail:
        ldr r6, [sp, #48]; ldr r9, [sp, #72];
        cmp r6, r9; bhs sf_last_px;
        ldrb r0, [r6, #0]; ldrb r3, [r6, #1];
        ldr r2, [sp, #56]; str r0, [sp, #56];
        mov r1, r0;
        cmp r0, #160; bls sf_tail_gr;
        add r2, r2, r3; lsrs r2, r2, #1;
        cmp r2, #160; bls sf_tail_gr;
        ldr r8, [sp, #84];
        subs r2, #160; mul r2, r2, r8; lsrs r2, r2, #2;
        adds r1, r0, r2; usat r1, #8, r1;
        sf_tail_gr:
        ldr r10, [sp, #76]; cmp r10, #0; beq sf_tail_st;
        cmp r1, #16; blo sf_tail_st_go;
        cmp r1, #239; bhi sf_tail_st_go;
        ldr r2, [sp, #60];
        eor r2, r2, r2, lsl #13; eor r2, r2, r2, lsr #17; eor r2, r2, r2, lsl #5;
        str r2, [sp, #60];
        ldr r3, [sp, #80];
        and r2, r2, r10; uxtb r2, r2; uxtb r3, r3; subs r2, r2, r3;
        adds r1, r1, r2; usat r1, #8, r1;
        b sf_tail_st_go;
        sf_tail_st:
        cmp r1, r0; beq sf_tail_nxt;
        sf_tail_st_go:
        strb r1, [r6, #0];
        sf_tail_nxt:
        adds r6, #1; str r6, [sp, #48]; b sf_tail;

        // Rightmost pixel x=w-1: grain only if fused (only when w > 1!)
        sf_last_px:
        ldr r10, [sp, #76]; cmp r10, #0; beq sf_next_y;
        ldr r0, [sp, #16]; cmp r0, #2; blo sf_next_y;
        ldr r9, [sp, #72]; ldrb r0, [r9, #0];
        cmp r0, #16; blo sf_next_y;
        cmp r0, #239; bhi sf_next_y;
        ldr r2, [sp, #60];
        eor r2, r2, r2, lsl #13; eor r2, r2, r2, lsr #17; eor r2, r2, r2, lsl #5;
        str r2, [sp, #60];
        ldr r3, [sp, #80];
        and r2, r2, r10; uxtb r2, r2; uxtb r3, r3; subs r2, r2, r3;
        adds r0, r0, r2; usat r0, #8, r0;
        strb r0, [r9, #0];
        sf_next_y:
        ldr r5, [sp, #68]; adds r5, #1; b sf_y;
        sf_exit:
        ldr r0, [sp, #32]; cmp r0, #0; bne jp_lut_pass;
        b jp_stamp_pass;

        // --- photo-lut (+ optional fused SIMD film-grain): dual-core par_for + 32^3 delta-YUV9 + 32B bursts ---
        // Dispatches jp_lut_chunk(arg, start, end, who) over both cores via Z30-ported par_for
        // (16 rows/chunk for NV16, 8 row-pairs/chunk for NV12) on full-size images (h >= 512),
        // or runs single-core on caller for small thumbnails.
        jp_lut_pass:
        ldr r11, [sp, #32];
        cmp r11, #0; beq jp_grain_pass;
        movs r0, #0; movs r1, #0;
        ldr r2, [sp, #40]; cbz r2, lut_gr_set;
        cmp r2, #1; beq lut_gf_m1;
        cmp r2, #2; beq lut_gf_m2;
        {c('r0', 0x1F1F1F1F)} {c('r1', 0x10101010)} b lut_gr_set;
        lut_gf_m1:
        {c('r0', 0x07070707)} {c('r1', 0x04040404)} b lut_gr_set;
        lut_gf_m2:
        {c('r0', 0x0F0F0F0F)} {c('r1', 0x08080808)}
        lut_gr_set:
        mov r6, r0; mov r7, r1;
        movs r8, #0;
        cbz r6, lut_rng_ok;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r8, [r0];
        {c('r1', 0x6D2B79F5)} eors r8, r8, r1; it eq; moveq r8, r1;
        lut_rng_ok:
        // Build 44-byte arg descriptor in fresh 48 B sub-frame (never overlaps cache_mask [64] / dedup [112]!).
        sub sp, #48;
        ldr r0, [sp, #48 + 0]; str r0, [sp, #0];
        ldr r0, [sp, #48 + 4]; str r0, [sp, #4];
        ldr r0, [sp, #48 + 8]; str r0, [sp, #8];
        ldr r0, [sp, #48 + 12]; str r0, [sp, #12];
        ldr r0, [sp, #48 + 16]; str r0, [sp, #16];
        ldr r0, [sp, #48 + 20]; str r0, [sp, #20];
        ldr r0, [sp, #48 + 24]; str r0, [sp, #24];
        str r11, [sp, #28];
        str r6, [sp, #32];
        str r7, [sp, #36];
        str r8, [sp, #40];
        // count/step: NV16 -> (h, 32); NV12 -> ((h+1)>>1, 16)
        ldr r2, [sp, #20];
        movs r3, #32;
        ldr r0, [sp, #24]; cmp r0, #2; bne lut_disp_chk;
        adds r2, r2, #1; lsrs r2, r2, #1;
        movs r3, #16;
        lut_disp_chk:
        ldr r0, [sp, #20]; cmp r0, #512; blo lut_disp_1c;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r0, [r0]; str r0, [sp, #44];
        adr.w r0, jp_lut_chunk; adds r0, #1;
        mov r1, sp;
        {c('r12', par_for_addr | 1)} blx r12;
        mov r6, r0;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r1, [r0]; ldr r0, [sp, #44]; subs r1, r1, r0;
        {c('r2', par_stats_addr)}
        ldr r0, [r2, #0]; adds r0, #1; str r0, [r2, #0];
        str r6, [r2, #4];
        movw r0, #0xFFFF; tst r6, r0; it ne; ldrne r0, [r2, #8]; it ne; addne r0, #1; it ne; strne r0, [r2, #8];
        str r1, [r2, #12];
        b lut_disp_done;
        lut_disp_1c:
        mov r0, sp; movs r1, #0; movs r3, #0;
        bl jp_lut_chunk;
        lut_disp_done:
        add sp, #48;
        b jp_stamp_pass;

        // Re-entrant chunk worker: jp_lut_chunk(r0=arg, r1=start, r2=end, r3=who)
        // AAPCS: push {{r4-r11, r12, lr}} (40 B) + sub sp, #120 (120 B) = 160 B (8-byte aligned).
        // Stack slots: [0..24]=y_buf..fmt, [48]=grain_mask, [52]=y_ptr, [56]=c_ptr, [60]=rng,
        //   [68]=grain_bias, [72]=y_end, [76]=y_idx, [80]=y1_ptr (NV12), [84]=burst_end, [104]=end_row.
        jp_lut_chunk:
        push {{r4-r11, r12, lr}};
        sub sp, #120;
        mov r4, r0; mov r5, r1; mov r6, r2;
        ldr r0, [r4, #0]; str r0, [sp, #0];
        ldr r0, [r4, #4]; str r0, [sp, #4];
        ldr r0, [r4, #8]; str r0, [sp, #8];
        ldr r0, [r4, #12]; str r0, [sp, #12];
        ldr r0, [r4, #16]; str r0, [sp, #16];
        ldr r7, [r4, #20]; str r7, [sp, #20];
        ldr r8, [r4, #24]; str r8, [sp, #24];
        ldr r11, [r4, #28];
        ldr r0, [r4, #32]; str r0, [sp, #48];
        ldr r1, [r4, #36]; str r1, [sp, #68];
        // Per-chunk deterministic grain seed (thread-safe across both cores!)
        cbz r0, jlc_seed_ok;
        ldr r0, [r4, #40];
        movw r1, #0x79B1; movt r1, #0x9E37;
        mul r1, r1, r5; eors r0, r0, r1;
        it eq; moveq r0, #1;
        str r0, [sp, #60];
        jlc_seed_ok:
        cmp r8, #2; beq jlc_nv12_init;
        cmp r6, r7; it hi; movhi r6, r7;
        str r5, [sp, #76]; str r6, [sp, #104];
        b lut_nv16_row;
        jlc_nv12_init:
        lsls r5, r5, #1; lsls r6, r6, #1;
        cmp r6, r7; it hi; movhi r6, r7;
        str r5, [sp, #76]; str r6, [sp, #104];
        b lut_nv12_row;

        // NV16 (fmt=1): row-pointer stepping + 32-byte ldmia/stmia burst + PLD prefetch.
        lut_nv16_row:
        ldr r5, [sp, #76];
        ldr r0, [sp, #104]; cmp r5, r0; bhs jlc_done;
        ldr r0, [sp, #0]; ldr r1, [sp, #8]; mla r6, r5, r1, r0;
        str r6, [sp, #52];
        ldr r0, [sp, #16]; add r0, r6, r0; str r0, [sp, #72];
        ldr r0, [sp, #4]; ldr r1, [sp, #12]; mla r7, r5, r1, r0;
        str r7, [sp, #56];
        lut_nv16_lead:
        ldr r6, [sp, #52]; ldr r7, [sp, #56]; ldr r3, [sp, #72];
        adds r0, r6, #2; cmp r0, r3; bhi lut_nv16_tail;
        orr r0, r6, r7; tst r0, #3; beq lut_nv16_b32_init;
        bl lut_nv16_pair;
        b lut_nv16_lead;
        lut_nv16_b32_init:
        subs r4, r3, #31; str r4, [sp, #84];
        cmp r6, r4; bhs lut_nv16_tail;
        sub sp, #64;
        mvn lr, #0;
        lut_nv16_b32_loop:
        ldr r6, [sp, #64 + 52]; pld [r6, #128]; ldmia r6, {{r0-r7}}; stmia sp, {{r0-r7}};
        ldr r7, [sp, #64 + 56]; pld [r7, #128]; ldmia r7, {{r0-r7}}; add r8, sp, #32; stmia r8, {{r0-r7}};
        {_lut_nv16_unrolled}
        // Optional fused SIMD grain on [sp+0..31] (all cached in stack, 0 DRAM!)
        ldr r10, [sp, #64 + 48]; cmp r10, #0; beq lut_nv16_wb;
        str r11, [sp, #64 + 32]; str r12, [sp, #64 + 88]; str lr, [sp, #64 + 92];
        ldr r9, [sp, #64 + 60]; ldr r11, [sp, #64 + 68];
        {c('r8', 0x80808080)} {c('r12', 0x10101010)} {c('r3', 0xEFEFEFEF)}
        {_lut_nv16_gr_unrolled}
        str r9, [sp, #64 + 60];
        ldr r11, [sp, #64 + 32]; ldr r12, [sp, #64 + 88]; ldr lr, [sp, #64 + 92];
        lut_nv16_wb:
        ldmia sp, {{r0-r7}}; ldr r8, [sp, #64 + 52]; stmia r8!, {{r0-r7}}; str r8, [sp, #64 + 52];
        add r9, sp, #32; ldmia r9, {{r0-r7}}; ldr r9, [sp, #64 + 56]; stmia r9!, {{r0-r7}}; str r9, [sp, #64 + 56];
        ldr r4, [sp, #64 + 84]; cmp r8, r4; blo lut_nv16_b32_loop;
        add sp, #64;
        lut_nv16_tail:
        ldr r6, [sp, #52]; ldr r3, [sp, #72];
        adds r0, r6, #2; cmp r0, r3; bhi lut_nv16_odd1;
        bl lut_nv16_pair;
        b lut_nv16_tail;
        lut_nv16_odd1:
        cmp r6, r3; bhs lut_nv16_next_y;
        ldr r7, [sp, #56];
        ldrb r0, [r6, #0]; ldrb r2, [r7, #0]; ldrb r3, [r7, #1];
        ubfx r1, r2, #3, #5; ubfx r4, r3, #3, #5;
        orr r1, r1, r4, lsl #5; add r1, r11, r1, lsl #7;
        lsrs r4, r0, #3; ldr r4, [r1, r4, lsl #2];
        sbfx r5, r4, #0, #9; adds r0, r0, r5; usat r0, #8, r0;
        sbfx r5, r4, #9, #9; adds r2, r2, r5; usat r2, #8, r2;
        sbfx r5, r4, #18, #9; adds r3, r3, r5; usat r3, #8, r3;
        bl lut_grain_scalar;
        strb r0, [r6, #0]; strb r2, [r7, #0]; strb r3, [r7, #1];
        lut_nv16_next_y:
        ldr r5, [sp, #76]; adds r5, #1; str r5, [sp, #76]; b lut_nv16_row;

        // Scalar helper for 1 NV16 pair (2 px); reads/advances [sp+52]=y_ptr, [sp+56]=c_ptr; preserves r11.
        lut_nv16_pair:
        push {{r4-r9, lr}};
        ldr r6, [sp, #28 + 52]; ldr r7, [sp, #28 + 56];
        ldrb r0, [r6, #0]; ldrb r1, [r6, #1];
        ldrb r2, [r7, #0]; ldrb r3, [r7, #1];
        ubfx r4, r2, #3, #5; ubfx r5, r3, #3, #5;
        orr r4, r4, r5, lsl #5; add r4, r11, r4, lsl #7;
        lsrs r5, r0, #3; ldr r8, [r4, r5, lsl #2];
        lsrs r5, r1, #3; ldr r9, [r4, r5, lsl #2];
        sbfx r5, r8, #0, #9; adds r0, r0, r5; usat r0, #8, r0;
        sbfx r5, r9, #0, #9; adds r1, r1, r5; usat r1, #8, r1;
        sbfx r4, r8, #9, #9; sbfx r5, r9, #9, #9; add r4, r4, r5; add r2, r2, r4, asr #1; usat r2, #8, r2;
        sbfx r4, r8, #18, #9; sbfx r5, r9, #18, #9; add r4, r4, r5; add r3, r3, r4, asr #1; usat r3, #8, r3;
        strb r2, [r7, #0]; strb r3, [r7, #1];
        ldr r4, [sp, #28 + 48]; cbz r4, lnp_st;
        // Apply scalar grain to r0 then r1 using stack slots offset +28
        cmp r0, #16; blo lnp_g1; cmp r0, #239; bhi lnp_g1;
        ldr r5, [sp, #28 + 60];
        eor r5, r5, r5, lsl #13; eor r5, r5, r5, lsr #17; eor r5, r5, r5, lsl #5;
        str r5, [sp, #28 + 60];
        ldr r8, [sp, #28 + 68];
        and r5, r5, r4; uxtb r5, r5; uxtb r8, r8; subs r5, r5, r8;
        adds r0, r0, r5; usat r0, #8, r0;
        lnp_g1:
        cmp r1, #16; blo lnp_st; cmp r1, #239; bhi lnp_st;
        ldr r5, [sp, #28 + 60];
        eor r5, r5, r5, lsl #13; eor r5, r5, r5, lsr #17; eor r5, r5, r5, lsl #5;
        str r5, [sp, #28 + 60];
        ldr r8, [sp, #28 + 68];
        and r5, r5, r4; uxtb r5, r5; uxtb r8, r8; subs r5, r5, r8;
        adds r1, r1, r5; usat r1, #8, r1;
        lnp_st:
        strb r0, [r6, #0]; strb r1, [r6, #1];
        adds r6, #2; str r6, [sp, #28 + 52];
        adds r7, #2; str r7, [sp, #28 + 56];
        pop {{r4-r9, pc}};

        // Scalar grain on single byte r0 (called directly from jp_lut_pass frame)
        lut_grain_scalar:
        ldr r4, [sp, #48]; cbz r4, lgs_ret;
        cmp r0, #16; blo lgs_ret; cmp r0, #239; bhi lgs_ret;
        ldr r5, [sp, #60];
        eor r5, r5, r5, lsl #13; eor r5, r5, r5, lsr #17; eor r5, r5, r5, lsl #5;
        str r5, [sp, #60];
        ldr r1, [sp, #68];
        and r5, r5, r4; uxtb r5, r5; uxtb r1, r1; subs r5, r5, r1;
        adds r0, r0, r5; usat r0, #8, r0;
        lgs_ret: bx lr;

        // NV12 (fmt=2): 2 rows per step + 32-byte ldmia/stmia burst + PLD prefetch.
        lut_nv12_row:
        ldr r5, [sp, #76];
        ldr r0, [sp, #104]; cmp r5, r0; bhs jlc_done;
        ldr r0, [sp, #0]; ldr r1, [sp, #8]; mla r6, r5, r1, r0;
        str r6, [sp, #52];
        ldr r2, [sp, #16]; add r2, r6, r2; str r2, [sp, #72];
        adds r3, r5, #1; ldr r0, [sp, #20]; cmp r3, r0; blo lut_nv12_has_r1;
        movs r1, #0; b lut_nv12_set_r1;
        lut_nv12_has_r1: add r1, r6, r1;
        lut_nv12_set_r1: str r1, [sp, #80];
        lsrs r1, r5, #1;
        ldr r0, [sp, #4]; ldr r2, [sp, #12]; mla r7, r1, r2, r0;
        str r7, [sp, #56];
        // If odd last row (y1_ptr == 0), reuse NV16 single-row scalar path directly!
        ldr r0, [sp, #80]; cmp r0, #0; beq lut_nv12_odd_row;
        lut_nv12_lead:
        ldr r6, [sp, #52]; ldr r7, [sp, #56]; ldr r8, [sp, #80]; ldr r3, [sp, #72];
        adds r0, r6, #2; cmp r0, r3; bhi lut_nv12_tail;
        orr r0, r6, r7; orr r0, r0, r8; tst r0, #3; beq lut_nv12_b32_init;
        bl lut_nv12_block;
        b lut_nv12_lead;
        lut_nv12_b32_init:
        subs r4, r3, #31; str r4, [sp, #84];
        cmp r6, r4; bhs lut_nv12_tail;
        sub sp, #96;
        lut_nv12_b32_loop:
        ldr r6, [sp, #96 + 52]; pld [r6, #128]; ldmia r6, {{r0-r7}}; stmia sp, {{r0-r7}};
        ldr r6, [sp, #96 + 80]; pld [r6, #128]; ldmia r6, {{r0-r7}}; add r8, sp, #32; stmia r8, {{r0-r7}};
        ldr r7, [sp, #96 + 56]; pld [r7, #128]; ldmia r7, {{r0-r7}}; add r8, sp, #64; stmia r8, {{r0-r7}};
        str r11, [sp, #96 + 32];
        movs r10, #0;
        lut_nv12_bw:
        str r10, [sp, #96 + 88];
        ldr r11, [sp, #96 + 32];
        ldr r0, [sp, r10];
        add r8, sp, #32; ldr r1, [r8, r10];
        add r8, sp, #64; ldr r2, [r8, r10];
        // Store Y0->[96+92], Y1->[96+96], C->[96+100]; build Y0_out/Y1_out/C_out in [104..108]? Even cleaner: save 2-half pairs!
        str r0, [sp, #96 + 92]; str r1, [sp, #96 + 96]; str r2, [sp, #96 + 100];
        movs r9, #0;
        lut_nv12_bh:
        ldr r0, [sp, #96 + 92]; ldr r1, [sp, #96 + 96]; ldr r2, [sp, #96 + 100];
        lsl r3, r9, #4; lsrs r0, r0, r3; lsrs r1, r1, r3; lsrs r2, r2, r3;
        ubfx r3, r2, #3, #5; ubfx r4, r2, #11, #5;
        orr r3, r3, r4, lsl #5; add r3, r11, r3, lsl #7;
        // Bit-exact all-4-same-Y fast path: 1 table load + 0 chroma averaging!
        ubfx r4, r0, #3, #5; ubfx r5, r0, #11, #5;
        ubfx r6, r1, #3, #5; ubfx r7, r1, #11, #5;
        eor r8, r4, r5; eor r12, r4, r6; orr r8, r8, r12;
        eor r12, r4, r7; orr r8, r8, r12;
        cmp r8, #0; beq lut_nv12_all_same;
        ldr r4, [r3, r4, lsl #2];
        ldr r5, [r3, r5, lsl #2];
        ldr r6, [r3, r6, lsl #2];
        ldr r7, [r3, r7, lsl #2];
        // Update 4 Y bytes
        uxtb r8, r0; sbfx r12, r4, #0, #9; adds r8, r8, r12; usat r8, #8, r8;
        ubfx r0, r0, #8, #8; sbfx r12, r5, #0, #9; adds r0, r0, r12; usat r0, #8, r0;
        orr r0, r8, r0, lsl #8;
        uxtb r8, r1; sbfx r12, r6, #0, #9; adds r8, r8, r12; usat r8, #8, r8;
        ubfx r1, r1, #8, #8; sbfx r12, r7, #0, #9; adds r1, r1, r12; usat r1, #8, r1;
        orr r1, r8, r1, lsl #8;
        // Average dCb and dCr over all 4 pixels
        sbfx r8, r4, #9, #9; sbfx r12, r5, #9, #9; add r8, r8, r12;
        sbfx r12, r6, #9, #9; add r8, r8, r12; sbfx r12, r7, #9, #9; add r8, r8, r12;
        uxtb r3, r2; add r3, r3, r8, asr #2; usat r3, #8, r3;
        sbfx r8, r4, #18, #9; sbfx r12, r5, #18, #9; add r8, r8, r12;
        sbfx r12, r6, #18, #9; add r8, r8, r12; sbfx r12, r7, #18, #9; add r8, r8, r12;
        ubfx r2, r2, #8, #8; add r2, r2, r8, asr #2; usat r2, #8, r2;
        orr r2, r3, r2, lsl #8;
        b lut_nv12_st_h;
        lut_nv12_all_same:
        ldr r4, [r3, r4, lsl #2];
        sbfx r12, r4, #0, #9;
        uxtb r8, r0; adds r8, r8, r12; usat r8, #8, r8;
        ubfx r0, r0, #8, #8; adds r0, r0, r12; usat r0, #8, r0;
        orr r0, r8, r0, lsl #8;
        uxtb r8, r1; adds r8, r8, r12; usat r8, #8, r8;
        ubfx r1, r1, #8, #8; adds r1, r1, r12; usat r1, #8, r1;
        orr r1, r8, r1, lsl #8;
        sbfx r12, r4, #9, #9; uxtb r3, r2; adds r3, r3, r12; usat r3, #8, r3;
        sbfx r12, r4, #18, #9; ubfx r2, r2, #8, #8; adds r2, r2, r12; usat r2, #8, r2;
        orr r2, r3, r2, lsl #8;
        lut_nv12_st_h:
        // Store halfwords back into stack word!
        ldr r10, [sp, #96 + 88]; add r10, r10, r9, lsl #1;
        strh r0, [sp, r10];
        add r8, sp, #32; strh r1, [r8, r10];
        add r8, sp, #64; strh r2, [r8, r10];
        adds r9, #1; cmp r9, #2; blo lut_nv12_bh;
        ldr r10, [sp, #96 + 88]; adds r10, #4; cmp r10, #32; blo lut_nv12_bw;
        ldr r11, [sp, #96 + 32];
        // Optional fused SIMD grain on Y0 ([sp+0..31]) and Y1 ([sp+32..63])
        ldr r10, [sp, #96 + 48]; cmp r10, #0; beq lut_nv12_wb;
        ldr r9, [sp, #96 + 60]; ldr r11, [sp, #96 + 68];
        {c('r8', 0x80808080)} {c('r12', 0x10101010)} {c('r3', 0xEFEFEFEF)}
        movs r5, #0;
        lut_nv12_gr:
        ldr r0, [sp, r5];
        eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5;
        and r1, r9, r10; ssub8 r1, r1, r11;
        eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8;
        usub8 r1, r0, r12; sel r2, r2, r0;
        usub8 r1, r3, r0; sel r0, r2, r0;
        str r0, [sp, r5];
        adds r5, #4; cmp r5, #64; blo lut_nv12_gr;
        str r9, [sp, #96 + 60];
        ldr r11, [sp, #96 + 32];
        lut_nv12_wb:
        ldmia sp, {{r0-r7}}; ldr r8, [sp, #96 + 52]; stmia r8!, {{r0-r7}}; str r8, [sp, #96 + 52];
        add r9, sp, #32; ldmia r9, {{r0-r7}}; ldr r9, [sp, #96 + 80]; stmia r9!, {{r0-r7}}; str r9, [sp, #96 + 80];
        add r9, sp, #64; ldmia r9, {{r0-r7}}; ldr r9, [sp, #96 + 56]; stmia r9!, {{r0-r7}}; str r9, [sp, #96 + 56];
        ldr r4, [sp, #96 + 84]; cmp r8, r4; blo lut_nv12_b32_loop;
        add sp, #96;
        lut_nv12_tail:
        ldr r6, [sp, #52]; ldr r3, [sp, #72];
        adds r0, r6, #2; cmp r0, r3; bhi lut_nv12_odd1;
        bl lut_nv12_block;
        b lut_nv12_tail;
        lut_nv12_odd1:
        cmp r6, r3; bhs lut_nv12_next_y;
        // 1x2 column at right edge (divide dCb/dCr by 2)
        ldr r7, [sp, #56]; ldr r8, [sp, #80];
        ldrb r0, [r6, #0]; ldrb r1, [r8, #0];
        ldrb r2, [r7, #0]; ldrb r3, [r7, #1];
        ubfx r4, r2, #3, #5; ubfx r5, r3, #3, #5;
        orr r4, r4, r5, lsl #5; add r4, r11, r4, lsl #7;
        lsrs r5, r0, #3; ldr r9, [r4, r5, lsl #2];
        lsrs r5, r1, #3; ldr r10, [r4, r5, lsl #2];
        sbfx r5, r9, #0, #9; adds r0, r0, r5; usat r0, #8, r0;
        sbfx r5, r10, #0, #9; adds r1, r1, r5; usat r1, #8, r1;
        sbfx r4, r9, #9, #9; sbfx r5, r10, #9, #9; add r4, r4, r5; add r2, r2, r4, asr #1; usat r2, #8, r2;
        sbfx r4, r9, #18, #9; sbfx r5, r10, #18, #9; add r4, r4, r5; add r3, r3, r4, asr #1; usat r3, #8, r3;
        strb r2, [r7, #0]; strb r3, [r7, #1];
        mov r9, r1; bl lut_grain_scalar; strb r0, [r6, #0];
        mov r0, r9; bl lut_grain_scalar; ldr r8, [sp, #80]; strb r0, [r8, #0];
        b lut_nv12_next_y;
        lut_nv12_odd_row:
        ldr r6, [sp, #52]; ldr r3, [sp, #72];
        adds r0, r6, #2; cmp r0, r3; bhi lut_nv12_or1;
        bl lut_nv16_pair;
        b lut_nv12_odd_row;
        lut_nv12_or1:
        cmp r6, r3; bhs lut_nv12_next_y;
        ldr r7, [sp, #56];
        ldrb r0, [r6, #0]; ldrb r2, [r7, #0]; ldrb r3, [r7, #1];
        ubfx r1, r2, #3, #5; ubfx r4, r3, #3, #5;
        orr r1, r1, r4, lsl #5; add r1, r11, r1, lsl #7;
        lsrs r4, r0, #3; ldr r4, [r1, r4, lsl #2];
        sbfx r5, r4, #0, #9; adds r0, r0, r5; usat r0, #8, r0;
        sbfx r5, r4, #9, #9; adds r2, r2, r5; usat r2, #8, r2;
        sbfx r5, r4, #18, #9; adds r3, r3, r5; usat r3, #8, r3;
        bl lut_grain_scalar;
        strb r0, [r6, #0]; strb r2, [r7, #0]; strb r3, [r7, #1];
        lut_nv12_next_y:
        ldr r5, [sp, #76]; adds r5, #2; str r5, [sp, #76]; b lut_nv12_row;

        // Scalar helper for 1 NV12 2x2 block; advances [sp+52], [sp+80], [sp+56]; preserves r11.
        lut_nv12_block:
        push {{r4-r10, lr}};
        sub sp, #16;
        ldr r6, [sp, #48 + 52]; ldr r7, [sp, #48 + 56]; ldr r8, [sp, #48 + 80];
        ldrb r0, [r7, #0]; ldrb r1, [r7, #1];
        ubfx r2, r0, #3, #5; ubfx r3, r1, #3, #5;
        orr r2, r2, r3, lsl #5; add r2, r11, r2, lsl #7;
        ldrb r4, [r6, #0]; lsrs r3, r4, #3; ldr r9, [r2, r3, lsl #2]; sbfx r3, r9, #0, #9; adds r4, r4, r3; usat r4, #8, r4; str r4, [sp, #0];
        ldrb r4, [r6, #1]; lsrs r3, r4, #3; ldr r10, [r2, r3, lsl #2]; sbfx r3, r10, #0, #9; adds r4, r4, r3; usat r4, #8, r4; str r4, [sp, #4];
        ldrb r4, [r8, #0]; lsrs r3, r4, #3; ldr r5, [r2, r3, lsl #2]; sbfx r3, r5, #0, #9; adds r4, r4, r3; usat r4, #8, r4; str r4, [sp, #8];
        ldrb r4, [r8, #1]; lsrs r3, r4, #3; ldr r12, [r2, r3, lsl #2]; sbfx r3, r12, #0, #9; adds r4, r4, r3; usat r4, #8, r4; str r4, [sp, #12];
        sbfx r2, r9, #9, #9; sbfx r3, r10, #9, #9; add r2, r2, r3;
        sbfx r3, r5, #9, #9; add r2, r2, r3; sbfx r3, r12, #9, #9; add r2, r2, r3;
        add r0, r0, r2, asr #2; usat r0, #8, r0;
        sbfx r2, r9, #18, #9; sbfx r3, r10, #18, #9; add r2, r2, r3;
        sbfx r3, r5, #18, #9; add r2, r2, r3; sbfx r3, r12, #18, #9; add r2, r2, r3;
        add r1, r1, r2, asr #2; usat r1, #8, r1;
        strb r0, [r7, #0]; strb r1, [r7, #1];
        ldr r4, [sp, #48 + 48];
        movs r9, #0;
        lnb_wr:
        ldr r0, [sp, r9];
        cbz r4, lnb_st;
        cmp r0, #16; blo lnb_st; cmp r0, #239; bhi lnb_st;
        ldr r5, [sp, #48 + 60];
        eor r5, r5, r5, lsl #13; eor r5, r5, r5, lsr #17; eor r5, r5, r5, lsl #5;
        str r5, [sp, #48 + 60];
        ldr r3, [sp, #48 + 68];
        and r5, r5, r4; uxtb r5, r5; uxtb r3, r3; subs r5, r5, r3;
        adds r0, r0, r5; usat r0, #8, r0;
        lnb_st:
        cmp r9, #8; bhs lnb_r1;
        lsrs r1, r9, #2; strb r0, [r6, r1]; b lnb_nxt;
        lnb_r1:
        subs r1, r9, #8; lsrs r1, r1, #2; strb r0, [r8, r1];
        lnb_nxt:
        adds r9, #4; cmp r9, #16; blo lnb_wr;
        adds r6, #2; str r6, [sp, #48 + 52];
        adds r8, #2; str r8, [sp, #48 + 80];
        adds r7, #2; str r7, [sp, #48 + 56];
        add sp, #16;
        pop {{r4-r10, pc}};

        jlc_done:
        add sp, #120;
        pop {{r4-r11, r12, pc}};

        // --- film-grain: dual-core par_for + branchless 4-pixel ARMv7 SIMD (32 B bursts + PLD #128) ---
        // Zero mul, zero LUT ldrh, zero inner branches. Protects Y < 16 (incl. 0) and Y > 239 (incl. 255).
        // Ranges: mode 1 -> [-4,+3], mode 2 -> [-8,+7], mode 3 -> [-16,+15].
        jp_grain_pass:
        ldr r0, [sp, #40];
        cmp r0, #0; beq jp_stamp_pass;
        cmp r0, #1; beq gr_m1;
        cmp r0, #2; beq gr_m2;
        {c('r6', 0x1F1F1F1F)} {c('r7', 0x10101010)} b gr_m_ok;
        gr_m1:
        {c('r6', 0x07070707)} {c('r7', 0x04040404)} b gr_m_ok;
        gr_m2:
        {c('r6', 0x0F0F0F0F)} {c('r7', 0x08080808)}
        gr_m_ok:
        {c('r0', Z50_JP_MS_CLOCK)} ldr r8, [r0];
        {c('r1', 0x6D2B79F5)} eors r8, r8, r1; it eq; moveq r8, r1;
        sub sp, #32;
        ldr r0, [sp, #32 + 0]; str r0, [sp, #0];
        ldr r0, [sp, #32 + 8]; str r0, [sp, #4];
        ldr r0, [sp, #32 + 16]; str r0, [sp, #8];
        ldr r2, [sp, #32 + 20]; str r2, [sp, #12];
        str r6, [sp, #16];
        str r7, [sp, #20];
        str r8, [sp, #24];
        cmp r2, #512; blo gr_disp_1c;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r0, [r0]; str r0, [sp, #28];
        adr.w r0, jp_grain_chunk; adds r0, #1;
        mov r1, sp; movs r3, #32;
        {c('r12', par_for_addr | 1)} blx r12;
        mov r6, r0;
        {c('r0', Z50_JP_MS_CLOCK)} ldr r1, [r0]; ldr r0, [sp, #28]; subs r1, r1, r0;
        {c('r2', par_stats_addr + 16)}
        ldr r0, [r2, #0]; adds r0, #1; str r0, [r2, #0];
        str r6, [r2, #4];
        movw r0, #0xFFFF; tst r6, r0; it ne; ldrne r0, [r2, #8]; it ne; addne r0, #1; it ne; strne r0, [r2, #8];
        str r1, [r2, #12];
        b gr_disp_done;
        gr_disp_1c:
        mov r0, sp; movs r1, #0; movs r3, #0;
        bl jp_grain_chunk;
        gr_disp_done:
        add sp, #32;
        b jp_stamp_pass;

        // Re-entrant chunk worker: jp_grain_chunk(r0=arg, r1=start, r2=end, r3=who)
        // AAPCS: push {{r4-r11, lr}} (36 B) + sub sp, #20 (20 B) = 56 B (8-byte aligned).
        jp_grain_chunk:
        push {{r4-r11, lr}};
        sub sp, #20;
        mov r4, r0; mov r5, r1;
        ldr r6, [r4, #12]; cmp r2, r6; it hi; movhi r2, r6; str r2, [sp, #0];
        ldr r0, [r4, #0]; str r0, [sp, #4];
        ldr r0, [r4, #4]; str r0, [sp, #8];
        ldr r0, [r4, #8]; str r0, [sp, #12];
        ldr r10, [r4, #16]; ldr r11, [r4, #20];
        ldr r9, [r4, #24];
        movw r1, #0x79B1; movt r1, #0x9E37;
        mul r1, r1, r5; eors r9, r9, r1; it eq; moveq r9, r1;
        {c('r8', 0x80808080)}
        {c('r12', 0x10101010)}
        {c('r3', 0xEFEFEFEF)}
        gr_y:
        ldr r0, [sp, #0]; cmp r5, r0; bhs gr_done;
        ldr r0, [sp, #4]; ldr r1, [sp, #8]; mla r6, r5, r1, r0;
        ldr r0, [sp, #12]; add r7, r6, r0;
        gr_lead:
        cmp r6, r7; bhs gr_next_y;
        tst r6, #3; beq gr_w4_init;
        ldrb r0, [r6];
        cmp r0, #16; blo gr_lead_st;
        cmp r0, #239; bhi gr_lead_st;
        eor r9, r9, r9, lsl #13;
        eor r9, r9, r9, lsr #17;
        eor r9, r9, r9, lsl #5;
        and r1, r9, r10; uxtb r1, r1; uxtb r2, r11; subs r1, r1, r2;
        adds r0, r0, r1; usat r0, #8, r0;
        gr_lead_st:
        strb r0, [r6], #1; b gr_lead;
        gr_w4_init:
        subs r4, r7, r6; cmp r4, #32; blo gr_w1_init;
        sub sp, #48;
        str r5, [sp, #32 + 0]; str r7, [sp, #32 + 4];
        sub r4, r7, #31; str r4, [sp, #32 + 8];
        str r6, [sp, #32 + 12];
        gr_b32:
        ldr r6, [sp, #32 + 12];
        pld [r6, #128];
        ldmia r6, {{r0-r7}};
        stmia sp, {{r0-r7}};
        {c('r3', 0xEFEFEFEF)}
        ldr r0, [sp, #0]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #0];
        ldr r0, [sp, #4]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #4];
        ldr r0, [sp, #8]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #8];
        ldr r0, [sp, #12]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #12];
        ldr r0, [sp, #16]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #16];
        ldr r0, [sp, #20]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #20];
        ldr r0, [sp, #24]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #24];
        ldr r0, [sp, #28]; eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5; and r1, r9, r10; ssub8 r1, r1, r11; eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8; usub8 r1, r0, r12; sel r2, r2, r0; usub8 r1, r3, r0; sel r0, r2, r0; str r0, [sp, #28];
        ldmia sp, {{r0-r7}};
        ldr r12, [sp, #32 + 12];
        stmia r12!, {{r0-r7}};
        str r12, [sp, #32 + 12];
        ldr r4, [sp, #32 + 8];
        cmp r12, r4;
        {c('r12', 0x10101010)}
        blo gr_b32;
        ldr r6, [sp, #32 + 12];
        ldr r5, [sp, #32 + 0]; ldr r7, [sp, #32 + 4];
        add sp, #48;
        {c('r3', 0xEFEFEFEF)}
        gr_w1_init:
        bic r4, r7, #3;
        gr_w4:
        cmp r6, r4; bhs gr_tail;
        ldr r0, [r6];
        eor r9, r9, r9, lsl #13; eor r9, r9, r9, lsr #17; eor r9, r9, r9, lsl #5;
        and r1, r9, r10; ssub8 r1, r1, r11;
        eor r2, r0, r8; qadd8 r2, r2, r1; eor r2, r2, r8;
        usub8 r1, r0, r12; sel r2, r2, r0;
        usub8 r1, r3, r0; sel r0, r2, r0;
        str r0, [r6], #4;
        b gr_w4;
        gr_tail:
        cmp r6, r7; bhs gr_next_y;
        ldrb r0, [r6];
        cmp r0, #16; blo gr_tail_st;
        cmp r0, #239; bhi gr_tail_st;
        eor r9, r9, r9, lsl #13;
        eor r9, r9, r9, lsr #17;
        eor r9, r9, r9, lsl #5;
        and r1, r9, r10; uxtb r1, r1; uxtb r2, r11; subs r1, r1, r2;
        adds r0, r0, r1; usat r0, #8, r0;
        gr_tail_st:
        strb r0, [r6], #1; b gr_tail;
        gr_next_y: adds r5, #1; b gr_y;
        gr_done:
        add sp, #20;
        pop {{r4-r11, pc}};

        jp_stamp_pass:
        ldr r8, [sp, #44];
        cmp r8, #0; beq jp_clean;
        ldr r0, [sp, #36]; cmp r0, #0; beq jp_st_skip;
        ldr.w r5, [r0, #{Z50_INFO_FIELD}]; cmp r5, #0; beq jp_st_skip;
        movw r0, #{Z50_DATE_OFFSET}; adds r5, r5, r0;
        ldrh r0, [r5, #0]; subw r0, r0, #2000; cmp r0, #99; bhi jp_st_skip;
        ldrb r1, [r5, #2]; subs r1, #1; cmp r1, #11; bhi jp_st_skip;
        ldrb r1, [r5, #3]; subs r1, #1; cmp r1, #30; bhi jp_st_skip;
        cmp r8, #2; bne st_fmt_go;
        ldrb r1, [r5, #4]; cmp r1, #23; bhi jp_st_skip;
        ldrb r1, [r5, #5]; cmp r1, #59; bhi jp_st_skip;
        st_fmt_go:
        add r7, sp, #48;
        movs r1, #10; strb r1, [r7], #1;
        bl st_two;
        movs r1, #11; strb r1, [r7], #1;
        ldrb r0, [r5, #2]; bl st_two;
        movs r1, #11; strb r1, [r7], #1;
        ldrb r0, [r5, #3]; bl st_two;
        cmp r8, #2; bne st_len_ok;
        movs r1, #11; strb r1, [r7], #1;
        ldrb r0, [r5, #4]; bl st_two;
        movs r1, #12; strb r1, [r7], #1;
        ldrb r0, [r5, #5]; bl st_two;
        st_len_ok:
        add r0, sp, #48; subs r9, r7, r0;
        ldr r0, [sp, #16]; movw r1, #320; udiv r10, r0, r1;
        cmp r10, #1; bhs st_sc_lo_ok; movs r10, #1;
        st_sc_lo_ok: cmp r10, #6; bls st_sc_ok; movs r10, #6;
        st_sc_ok:
        movs r0, #6; mul r0, r9, r0; mul r0, r0, r10;
        movs r1, #7; mul r1, r10, r1;
        ldr r2, [sp, #16]; subs r2, r2, r0; subs r2, r2, r10; cmp r2, #0; blt jp_st_skip;
        ldr r3, [sp, #20]; subs r3, r3, r1; subs r3, r3, r10; cmp r3, #0; blt jp_st_skip;
        bic r2, r2, #1; bic r3, r3, #1;
        str r2, [sp, #88]; str r3, [sp, #92];
        b st_cache_prep;
        jp_st_skip:
        ldr r0, [sp, #64]; cmp r0, #0; bne jp_clean;
        str r0, [sp, #112]; b jp_done;
        st_cache_prep:
        // Stamp cache invalidate:
        //   mask=0 (stamp-only): inv Y + CbCr stamp rows (7*scale)
        //   mask=1 (stamp + grain/soft, no LUT): inv CbCr stamp rows ONLY (Y already invalidated!)
        //   mask=3 (LUT enabled): Y + CbCr already invalidated
        ldr r0, [sp, #64];
        cmp r0, #3; beq st_draw_init;
        mov r1, r0;
        {c('r0', Z50_CACHE_INV | 1)} mov r2, r3; movs r3, #7; mul r3, r3, r10;
        cmp r1, #0; bne st_inv_c;
        bl jp_cache_band; b st_draw_init;
        st_inv_c: bl jp_cache_band_c;
        st_draw_init:
        {c('r11', font_addr)}
        movs r4, #0;
        st_gl:
        cmp r4, r9; bhs st_done;
        add r0, sp, #48; ldrb r0, [r0, r4];
        movs r1, #7; mul r0, r0, r1; add r0, r11, r0; str r0, [sp, #76];
        movs r5, #0;
        st_row:
        cmp r5, #7; bhs st_next_gl;
        ldr r0, [sp, #76]; ldrb r1, [r0, r5]; str r1, [sp, #80];
        movs r6, #0;
        st_col:
        cmp r6, #5; bhs st_next_row;
        ldr r1, [sp, #80]; rsb r2, r6, #4; lsrs r1, r1, r2; tst r1, #1; beq st_next_col;
        push {{r4-r9, r11}};
        movs r0, #6; mul r4, r4, r0; adds r4, r4, r6; mul r4, r4, r10;
        ldr r0, [sp, #28 + 88]; adds r4, r4, r0;
        mul r5, r5, r10;
        ldr r0, [sp, #28 + 92]; adds r5, r5, r0;
        movs r7, #0;
        st_sy: cmp r7, r10; bhs st_blk_done;
        add r8, r5, r7;
        ldr r0, [sp, #28 + 0]; ldr r1, [sp, #28 + 8]; mla r9, r8, r1, r0;
        ldr r0, [sp, #28 + 24]; mov r1, r8; cmp r0, #2; bne st_cy_ok; lsrs r1, r8, #1;
        st_cy_ok:
        ldr r0, [sp, #28 + 4]; ldr r2, [sp, #28 + 12]; mla r11, r1, r2, r0;
        movs r6, #0;
        st_sx: cmp r6, r10; bhs st_sy_next;
        add r0, r4, r6;
        movs r1, #186; strb r1, [r9, r0];
        bic r1, r0, #1; movs r2, #70; strb r2, [r11, r1]; adds r1, #1; movs r2, #194; strb r2, [r11, r1];
        adds r6, #1; b st_sx;
        st_sy_next: adds r7, #1; b st_sy;
        st_blk_done:
        pop {{r4-r9, r11}};
        st_next_col: adds r6, #1; b st_col;
        st_next_row: adds r5, #1; b st_row;
        st_next_gl: adds r4, #1; b st_gl;
        st_done:
        // Stamp cache clean:
        //   mask=0 (stamp-only): clean Y + CbCr stamp rows and skip full-frame jp_clean
        //   mask=1 (stamp + grain/soft, no LUT): clean CbCr stamp rows, then fall through to Y-only jp_clean
        //   mask=3 (LUT enabled): fall through to full-frame jp_clean
        ldr r0, [sp, #64];
        cmp r0, #3; beq jp_clean;
        mov r1, r0;
        {c('r0', Z50_CACHE_CLN | 1)} ldr r2, [sp, #92]; movs r3, #7; mul r3, r3, r10;
        cmp r1, #0; bne st_cln_c;
        bl jp_cache_band; b jp_done;
        st_cln_c: bl jp_cache_band_c; b jp_clean;

        st_two:
        movs r1, #10; udiv r2, r0, r1; mls r0, r2, r1, r0;
        strb r2, [r7], #1; strb r0, [r7], #1; bx lr;

        jp_clean:
        ldr r1, [sp, #64]; cmp r1, #0; beq jp_done;
        {c('r0', Z50_CACHE_CLN | 1)} bl jp_cache_rows;
        jp_done:
        ldr r0, [sp, #112]; cmp r0, #1; bne jp_ret;
        {c('r3', jp_dedup_idx)} ldr r4, [r3]; and r4, r4, #3; adds r5, r4, #1; str r5, [r3];
        {c('r5', jp_dedup_tbl)} lsls r4, r4, #4; add r4, r5, r4;
        ldr r5, [sp, #0]; str r5, [r4, #0];
        ldr r5, [sp, #16]; ldr r6, [sp, #20]; orr r5, r5, r6, lsl #16; str r5, [r4, #4];
        {c('r1', Z50_JP_MS_CLOCK)} ldr r1, [r1]; str r1, [r4, #8];
        movs r5, #1; str r5, [r4, #12];
        jp_ret:
        add sp, #120;
        pop {{r4-r11, r12, pc}};

        // r0 = cache fn, r1 = plane mask (bit0=Y, bit1=CbCr)
        // Fast path: when stride == width (contiguous), chunk in 0x44000 B (< 0x45000 syscall threshold!)
        // Cuts 20.7 MP Y-plane calls from 3,712 -> 75 (49.5x fewer dsb sy barriers)!
        jp_cache_rows:
        push {{r4-r8, lr}};
        mov r4, r0; mov r8, r1;
        tst r8, #1; beq jcr_c_init;
        ldr r0, [sp, #24 + 0];
        ldr r1, [sp, #24 + 8];
        ldr r2, [sp, #24 + 16];
        ldr r6, [sp, #24 + 20];
        cmp r1, r2; bne jcr_y_rows;
        mul r6, r2, r6;
        mov r5, r0;
        jcr_y_chk:
        cmp r6, #0; beq jcr_c_init;
        movw r1, #0x4000; movt r1, #0x0004;
        cmp r6, r1; bls jcr_y_last; b jcr_y_go;
        jcr_y_last: mov r1, r6;
        jcr_y_go:
        push {{r1, r2}};
        mov r0, r5; blx r4;
        pop {{r1, r2}};
        adds r5, r5, r1; subs r6, r6, r1; b jcr_y_chk;
        jcr_y_rows:
        movs r5, #0;
        jcr_y: cmp r5, r6; bhs jcr_c_init;
        ldr r0, [sp, #24 + 0]; ldr r1, [sp, #24 + 8]; mla r0, r5, r1, r0;
        ldr r1, [sp, #24 + 16]; blx r4;
        adds r5, #1; b jcr_y;
        jcr_c_init:
        tst r8, #2; beq jcr_done;
        ldr r6, [sp, #24 + 20];
        ldr r0, [sp, #24 + 24]; cmp r0, #2; bne jcr_c_chk_prep; adds r6, r6, #1; lsrs r6, r6, #1;
        jcr_c_chk_prep:
        ldr r1, [sp, #24 + 12];
        ldr r2, [sp, #24 + 16];
        cmp r1, r2; bne jcr_c_rows;
        ldr r5, [sp, #24 + 4];
        mul r6, r2, r6;
        jcr_c_chk:
        cmp r6, #0; beq jcr_done;
        movw r1, #0x4000; movt r1, #0x0004;
        cmp r6, r1; bls jcr_c_last; b jcr_c_go;
        jcr_c_last: mov r1, r6;
        jcr_c_go:
        push {{r1, r2}};
        mov r0, r5; blx r4;
        pop {{r1, r2}};
        adds r5, r5, r1; subs r6, r6, r1; b jcr_c_chk;
        jcr_c_rows:
        movs r5, #0;
        jcr_c: cmp r5, r6; bhs jcr_done;
        ldr r0, [sp, #24 + 4]; ldr r1, [sp, #24 + 12]; mla r0, r5, r1, r0;
        ldr r1, [sp, #24 + 16]; blx r4;
        adds r5, #1; b jcr_c;
        jcr_done: pop {{r4-r8, pc}};

        // r0 = cache fn, r2 = y0, r3 = row count (stamp-only: Y + CbCr rows)
        jp_cache_band:
        push {{r4-r8, lr}};
        mov r4, r0; mov r5, r2; add r6, r2, r3;
        ldr r0, [sp, #24 + 20]; cmp r6, r0; bls jcb_y; mov r6, r0;
        jcb_y: cmp r5, r6; bhs jcb_c_init;
        ldr r0, [sp, #24 + 0]; ldr r1, [sp, #24 + 8]; mla r0, r5, r1, r0;
        ldr r1, [sp, #24 + 16]; blx r4;
        adds r5, #1; b jcb_y;
        jcb_c_init:
        mov r5, r2; mov r7, r6;
        ldr r0, [sp, #24 + 24]; cmp r0, #2; bne jcb_c;
        lsrs r5, r5, #1; adds r7, r7, #1; lsrs r7, r7, #1;
        jcb_c: cmp r5, r7; bhs jcb_done;
        ldr r0, [sp, #24 + 4]; ldr r1, [sp, #24 + 12]; mla r0, r5, r1, r0;
        ldr r1, [sp, #24 + 16]; blx r4;
        adds r5, #1; b jcb_c;
        jcb_done: pop {{r4-r8, pc}};

        // r0 = cache fn, r2 = y0, r3 = row count (stamp + grain/soft: CbCr rows ONLY!)
        jp_cache_band_c:
        push {{r4-r8, lr}};
        mov r4, r0; mov r5, r2; add r7, r2, r3;
        ldr r0, [sp, #24 + 20]; cmp r7, r0; bls jcbc_fmt; mov r7, r0;
        jcbc_fmt:
        ldr r0, [sp, #24 + 24]; cmp r0, #2; bne jcbc_loop;
        lsrs r5, r5, #1; adds r7, r7, #1; lsrs r7, r7, #1;
        jcbc_loop: cmp r5, r7; bhs jcbc_done;
        ldr r0, [sp, #24 + 4]; ldr r1, [sp, #24 + 12]; mla r0, r5, r1, r0;
        ldr r1, [sp, #24 + 16]; blx r4;
        adds r5, #1; b jcbc_loop;
        jcbc_done: pop {{r4-r8, pc}};
    ''')
    jpeg_pipe_code = assemble(jpeg_asm_src, plan.address, 12288)
    jpeg_stub = plan.alloc(jpeg_pipe_code)
    plan.edit(Z50_JPEG, jump(Z50_JPEG, jpeg_stub, 10), 'photo-lut+soft-focus+grain+stamp:jpeg_encode', Z50_JPEG_STOCK)

    # Standalone pre-expander: lut_expand_yuv32(r0=wl3l_17x17x17_rgb, r1=yuv32_delta9_out) -> r0=1 (0 if NULL).
    # Expands 17^3 WL3L RGB table ONCE (on boot or menu slot switch, ~5 ms) into 32^3 packed 9-bit
    # signed (dY, dCb, dCr) entries (131,072 B, sequential writes), eliminating tetrahedral math from capture!
    # AAPCS: push {r4-r11, lr} (36 B) + sub sp, #28 = 64 B (8-byte aligned).
    lut_expand_src = _re.sub(r'//[^\n]*', '', '''
        push {r4-r11, lr};
        sub sp, #28;
        cmp r0, #0; beq lx_fail;
        cmp r1, #0; beq lx_fail;
        mov r11, r0;
        str r1, [sp, #0];
        movs r4, #0;
        lx_cr:
        str r4, [sp, #4];
        lsls r0, r4, #3; adds r0, #4; subs r12, r0, #128;
        movw r1, #359; mul r1, r12, r1; asrs r1, r1, #8; str r1, [sp, #16];
        movs r5, #0;
        lx_cb:
        str r5, [sp, #8];
        ldr r4, [sp, #4]; lsls r0, r4, #3; adds r0, #4; subs r12, r0, #128;
        lsls r0, r5, #3; adds r0, #4; subs r10, r0, #128;
        movs r2, #88; mul r2, r10, r2; movs r3, #183; mla r2, r12, r3, r2; asrs r2, r2, #8; str r2, [sp, #20];
        movw r3, #454; mul r3, r10, r3; asrs r3, r3, #8; str r3, [sp, #24];
        movs r6, #0;
        lx_y:
        str r6, [sp, #12];
        lsls r0, r6, #3; adds r0, #4;
        ldr r1, [sp, #16]; ldr r2, [sp, #20]; ldr r3, [sp, #24];
        adds r1, r0, r1; usat r1, #8, r1;
        subs r2, r0, r2; usat r2, #8, r2;
        adds r3, r0, r3; usat r3, #8, r3;
        lsrs r4, r1, #4; and r5, r1, #15;
        lsrs r6, r2, #4; and r7, r2, #15;
        lsrs r8, r3, #4; and r9, r3, #15;
        movs r0, #3; mla r10, r4, r0, r11;
        movs r0, #51; mla r10, r6, r0, r10;
        movw r0, #867; mla r10, r8, r0, r10;
        cmp r5, r7; blo lx_g_gt_r;
        cmp r7, r9; blo lx_rge_g_blt;
        adds r4, r10, #3; adds r6, r10, #54;
        rsb r0, r5, #16; subs r1, r5, r7; subs r2, r7, r9; mov r3, r9; b lx_tetra;
        lx_rge_g_blt:
        cmp r5, r9; blo lx_b_r_g;
        adds r4, r10, #3; addw r6, r10, #870;
        rsb r0, r5, #16; subs r1, r5, r9; subs r2, r9, r7; mov r3, r7; b lx_tetra;
        lx_b_r_g:
        addw r4, r10, #867; addw r6, r10, #870;
        rsb r0, r9, #16; subs r1, r9, r5; subs r2, r5, r7; mov r3, r7; b lx_tetra;
        lx_g_gt_r:
        cmp r5, r9; blo lx_ggt_blt;
        adds r4, r10, #51; adds r6, r10, #54;
        rsb r0, r7, #16; subs r1, r7, r5; subs r2, r5, r9; mov r3, r9; b lx_tetra;
        lx_ggt_blt:
        cmp r7, r9; blo lx_b_g_r;
        adds r4, r10, #51; addw r6, r10, #918;
        rsb r0, r7, #16; subs r1, r7, r9; subs r2, r9, r5; mov r3, r5; b lx_tetra;
        lx_b_g_r:
        addw r4, r10, #867; addw r6, r10, #918;
        rsb r0, r9, #16; subs r1, r9, r7; subs r2, r7, r5; mov r3, r5;
        lx_tetra:
        addw r8, r10, #921;
        ldrb r5, [r10, #0]; ldrb r12, [r4, #0]; mul r5, r5, r0; mla r5, r12, r1, r5;
        ldrb r12, [r6, #0]; mla r5, r12, r2, r5; ldrb r12, [r8, #0]; mla r5, r12, r3, r5; lsrs r5, r5, #4;
        ldrb r7, [r10, #1]; ldrb r12, [r4, #1]; mul r7, r7, r0; mla r7, r12, r1, r7;
        ldrb r12, [r6, #1]; mla r7, r12, r2, r7; ldrb r12, [r8, #1]; mla r7, r12, r3, r7; lsrs r7, r7, #4;
        ldrb r9, [r10, #2]; ldrb r12, [r4, #2]; mul r9, r9, r0; mla r9, r12, r1, r9;
        ldrb r12, [r6, #2]; mla r9, r12, r2, r9; ldrb r12, [r8, #2]; mla r9, r12, r3, r9; lsrs r9, r9, #4;
        movs r3, #77; mul r0, r5, r3; movs r3, #150; mla r0, r7, r3, r0; movs r3, #29; mla r0, r9, r3, r0;
        lsrs r0, r0, #8; usat r0, #8, r0;
        lsls r1, r9, #7; movs r3, #43; mls r1, r5, r3, r1; movs r3, #85; mls r1, r7, r3, r1;
        asrs r1, r1, #8; adds r1, #128; usat r1, #8, r1;
        lsls r2, r5, #7; movs r3, #107; mls r2, r7, r3, r2; movs r3, #21; mls r2, r9, r3, r2;
        asrs r2, r2, #8; adds r2, #128; usat r2, #8, r2;
        ldr r6, [sp, #12]; lsls r3, r6, #3; adds r3, #4; subs r0, r0, r3;
        ldr r5, [sp, #8]; lsls r3, r5, #3; adds r3, #4; subs r1, r1, r3;
        ldr r4, [sp, #4]; lsls r3, r4, #3; adds r3, #4; subs r2, r2, r3;
        ubfx r0, r0, #0, #9;
        ubfx r1, r1, #0, #9; orr r0, r0, r1, lsl #9;
        ubfx r2, r2, #0, #9; orr r0, r0, r2, lsl #18;
        ldr r3, [sp, #0]; str r0, [r3], #4; str r3, [sp, #0];
        adds r6, #1; cmp r6, #32; blo lx_y;
        adds r5, #1; cmp r5, #32; blo lx_cb;
        adds r4, #1; cmp r4, #32; blo lx_cr;
        movs r0, #1; add sp, #28; pop {r4-r11, pc};
        lx_fail:
        movs r0, #0; add sp, #28; pop {r4-r11, pc};
    ''')
    lut_expand_addr = plan.alloc(assemble(lut_expand_src, plan.address, 1024))

    # 11. iso-double-click (Auto ISO toggle on double-press of ISO button @ DEQUEUE 0x102EFF4E)
    #     Scoped strictly to verified Photo Auto ISO (0x509) on shooting screen (UI_STATE == 0).
    #     Z50 SHOOT_STATE/LOCKED were not matched 1-of-1, so movie Auto ISO (0xC08) & lock check are deferred.
    Z50_DEQUEUE = 0x102EFF4E
    Z50_DEQUEUE_STOCK = bytes.fromhex('70b504468548203082f63aff')
    Z50_DEQUEUE_R0 = 0xC2012284
    Z50_DEQUEUE_LOCK = 0x10172DCE
    Z50_DEQUEUE_RETURN = 0x102EFF5A
    Z50_ISO_MASK = 0x20000000
    Z50_SW_DOWN, Z50_SW_CHANGED = 0x18, 0x20
    Z50_DIALS = (0x54, 0x58, 0x5C, 0x60)
    Z50_TAP_MS, Z50_PAIR_MS = 300, 450
    Z50_MS_CLOCK = 0xC18FFFF0
    Z50_UI_STATE = 0xC182C574
    Z50_GET_SETTING = 0x1041E0F4
    Z50_SET_SETTING = 0x1041E100
    Z50_PHOTO_AUTO_ISO = 0x509

    # state words: +0 mode (0/1), +4 phase (0/1), +8 press_ms, +12 last_down
    isodbl_state_addr = plan.alloc(struct.pack('<4I', 0, 0, 0, 0))
    isodbl_asm_src = _re.sub(r'//[^\n]*', '', f'''
        push {{r4, lr}};
        mov r4, r0;
        bl isodbl_stock;
        cbnz r4, isodbl_out;
        cbz r0, isodbl_out;
        push {{r0, r1}};
        bl isodbl_gesture;
        pop {{r0, r1}};
        isodbl_out:
        pop {{r4, pc}};

        isodbl_stock:
        push {{r4, r5, r6, lr}};
        mov r4, r0;
        {c('r0', Z50_DEQUEUE_R0)} adds r0, #0x20;
        {n(Z50_DEQUEUE_LOCK)}
        {c('r12', Z50_DEQUEUE_RETURN | 1)} bx r12;

        isodbl_gesture:
        push {{r4-r8, lr}};
        mov r4, r0;
        {c('r5', isodbl_state_addr)}
        ldr r0, [r5, #0]; cmp r0, #0; beq ig_done;
        ldr r0, [r4, #0]; cmp r0, #1; beq ig_done;
        {c('r0', Z50_MS_CLOCK)} ldr r6, [r0];
        ldr r7, [r4, #{Z50_SW_DOWN}]; and r7, r7, #{Z50_ISO_MASK};
        ldr r8, [r5, #12]; str r7, [r5, #12];
        ldr r0, [r4, #{Z50_DIALS[0]}]; ldr r1, [r4, #{Z50_DIALS[1]}]; orrs r0, r1;
        ldr r1, [r4, #{Z50_DIALS[2]}]; orrs r0, r1;
        ldr r1, [r4, #{Z50_DIALS[3]}]; orrs r0, r1;
        ldr r1, [r4, #{Z50_SW_CHANGED}]; bic r2, r1, #{Z50_ISO_MASK}; orrs r0, r2;
        bne ig_cancel;
        cmp r7, #0; beq ig_up;
        cmp r8, #0; beq ig_press;
        tst r1, #{Z50_ISO_MASK}; beq ig_done;
        ig_press:
        ldr r0, [r5, #4]; cmp r0, #1; bne ig_first;
        ldr r0, [r5, #8]; subs r0, r6, r0; cmp r0, #{Z50_PAIR_MS}; bhi ig_first;
        movs r0, #0; str r0, [r5, #4];
        {c('r0', Z50_UI_STATE)} ldrb r0, [r0]; cmp r0, #0; bne ig_done;
        movw r0, #{Z50_PHOTO_AUTO_ISO}; {n(Z50_GET_SETTING)}
        cmp r0, #1; beq ig_set0; movs r1, #1; b ig_set;
        ig_set0: movs r1, #0;
        ig_set:
        movw r0, #{Z50_PHOTO_AUTO_ISO}; {n(Z50_SET_SETTING)}
        b ig_done;
        ig_first:
        movs r0, #1; str r0, [r5, #4]; str r6, [r5, #8]; b ig_done;
        ig_up:
        cmp r8, #0; beq ig_done;
        ldr r0, [r5, #4]; cmp r0, #1; bne ig_done;
        ldr r0, [r5, #8]; subs r0, r6, r0; cmp r0, #{Z50_TAP_MS}; bls ig_done;
        ig_cancel:
        movs r0, #0; str r0, [r5, #4];
        ig_done:
        pop {{r4-r8, pc}};
    ''')
    isodbl_stub = plan.alloc(assemble(isodbl_asm_src, plan.address, 512))
    plan.edit(Z50_DEQUEUE, jump(Z50_DEQUEUE, isodbl_stub, 12), 'iso-double-click:switch_dequeue', Z50_DEQUEUE_STOCK)

    # 12. starlight (Photo LV long-shutter timing @ 0x1010D9C0, caller 0x100BE793)
    #     Verified exact 1-of-1 match to Z30 0x10117C30; only replaces Tv in a stack copy.
    Z50_STAR_SITE = 0x1010D9C0
    Z50_STAR_STOCK = bytes.fromhex('7cb50546e849e84c')
    Z50_STAR_RESUME = Z50_STAR_SITE + 8
    Z50_STAR_CALLER = 0x100BE793
    Z50_STAR_REQUEST = 0xC18FAE0C
    Z50_STAR_MESSAGE = 0xC237F424
    Z50_STAR_TV = (0, 750, 576, 384)  # OFF, 1/15 s, 1/8 s, 1/4 s
    star_mode_addr = plan.alloc(struct.pack('<I', 0))
    star_tv_addr = plan.alloc(struct.pack('<4H', *Z50_STAR_TV))
    star_asm_src = _re.sub(r'//[^\n]*', '', f'''
        push {{r0-r6, lr}};
        mov r4, r0;
        {c('r1', Z50_STAR_CALLER)} cmp lr, r1; bne sl_stock;
        {c('r0', star_mode_addr)} ldr r0, [r0]; subs r0, #1; cmp r0, #2; bhi sl_stock;
        adds r5, r0, #1;
        {c('r1', Z50_STAR_REQUEST)} ldrb r0, [r1]; cmp r0, #9; bne sl_stock;
        {c('r1', Z50_UI_PHASE)} ldrb r0, [r1]; subs r0, #1; cmp r0, #1; bhi sl_stock;
        {c('r1', Z50_VIEW_KIND)} ldrb r0, [r1]; cmp r0, #0; beq sl_view_ok; cmp r0, #7; bne sl_stock;
        sl_view_ok:
        {c('r1', Z50_STAR_MESSAGE)} cmp r1, r4; bne sl_stock;
        {c('r1', star_tv_addr)} ldrh r5, [r1, r5, lsl #1];
        sub sp, #64;
        movs r1, #0;
        sl_cp:
        ldr r2, [r4, r1]; str r2, [sp, r1]; adds r1, #4; cmp r1, #60; blo sl_cp;
        ldrb r0, [sp, #0x24]; cmp r0, #4; beq sl_rate_ok; cmp r0, #2; bne sl_reject;
        sl_rate_ok:
        ldrb r0, [sp, #0x38]; cmp r0, #0; bne sl_reject;
        ldr r0, [sp, #8]; cmp r0, #192; bne sl_reject;
        ldr r0, [sp, #12]; cmp r0, r5; ble sl_reject; cmp r0, #2496; bhi sl_reject;
        str r5, [sp, #12];
        mov r0, sp;
        bl sl_replay;
        add sp, #68;
        pop {{r1-r6, pc}};
        sl_reject:
        add sp, #64;
        sl_stock:
        pop {{r0-r6, lr}};
        sl_replay:
        push {{r2-r6, lr}};
        mov r5, r0;
        {c('r1', Z50_STAR_REQUEST)}
        mov r4, r1;
        {c('r12', Z50_STAR_RESUME | 1)} bx r12;
    ''')
    star_stub = plan.alloc(assemble(star_asm_src, plan.address, 256))
    plan.edit(Z50_STAR_SITE, jump(Z50_STAR_SITE, star_stub, 8), 'starlight:lv_timing', Z50_STAR_STOCK)

    # 13 & 14. net-priority (15 Wi-Fi/PTP tasks) + af-priority (CONTAF/AF_AREA)
    #          Both verified 1-of-1 in Z50 RTOS table (0x11E0B540, 279 entries) and use exact Z50 T-Kernel SVCs:
    #          TD_REF_DSNAME = 0x10035D3D (Thumb veneer -> svc #9 0x802E0300)
    #          TK_CHG_PRI    = 0x10035E48 (ARM stub -> svc #6 0x80090200)
    Z50_TD_REF_DSNAME = 0x10035D3D
    Z50_TK_CHG_PRI = 0x10035E48
    Z50_NET_TASKS = [
        (b'PTPSIC',   26, 25), (b'PTPPOS',   26, 25), (b'PTPPIP',   26, 25),
        (b'PTPCMAIN', 26, 25), (b'WDCWIFI',  26, 25), (b'PCW_SEND', 26, 25),
        (b'PTPCBRG',  28, 27), (b'PTPCMSG',  28, 27), (b'NETAMAIN', 28, 27),
        (b'LSWIFI',   28, 27), (b'LSPTP',    28, 27), (b'LSMAIN',   28, 27),
        (b'PCW_MAIN', 28, 27), (b'PCW_EVT',  28, 27), (b'PTPCCYC',  30, 29),
    ]
    Z50_AF_TASKS = [
        (b'CONTAF',  15, 15), (b'AF_AREA', 15, 15),
    ]
    def _pack_tasks(rows):
        out = bytearray()
        for nm, p1, p2 in rows:
            out.extend(nm.ljust(8, b'\0')[:8])
            out.extend(bytes((p1, p2, 0, 0)))
        return bytes(out)
    net_tbl_addr = plan.alloc(_pack_tasks(Z50_NET_TASKS))
    af_tbl_addr = plan.alloc(_pack_tasks(Z50_AF_TASKS))
    # Populate pri_tick_slot (called from grid3x3 overlay wrapper + directly testable in Unicorn)
    pri_tick_src = _re.sub(r'//[^\n]*', '', f'''
        push {{r0-r12, lr}};
        {c('r12', rn_keepalive_fn | 1)} blx r12;
        {c('r0', lut_keepalive_cb)} ldr r12, [r0];
        cmp r12, #0; beq pt_after_lut;
        blx r12;
        pt_after_lut:
        {c('r4', pri_state_addr)}
        ldr r0, [r4, #0]; ldr r1, [r4, #8]; orrs r0, r1; beq pt_done;
        {c('r0', Z50_MS_CLOCK)} ldr r5, [r0];
        // AF priority (apply once when ms >= 3000)
        ldr r0, [r4, #8]; cmp r0, #1; bne pt_net;
        ldr r0, [r4, #12]; cmp r0, #0; bne pt_net;
        {c('r0', 3000)} cmp r5, r0; blo pt_net;
        movs r0, #1; str r0, [r4, #12];
        {c('r0', af_tbl_addr)} movs r1, #{len(Z50_AF_TASKS)}; movs r2, #0; bl pt_apply_tbl;
        // Network priority (apply once per 2.048 s window when ms >= 10000)
        pt_net:
        ldr r6, [r4, #0]; cmp r6, #1; blo pt_done; cmp r6, #2; bhi pt_done;
        {c('r0', 10000)} cmp r5, r0; blo pt_done;
        lsrs r7, r5, #11;
        ldr r0, [r4, #4]; cmp r0, r7; beq pt_done;
        str r7, [r4, #4];
        {c('r0', net_tbl_addr)} movs r1, #{len(Z50_NET_TASKS)}; subs r2, r6, #1; bl pt_apply_tbl;
        pt_done:
        pop {{r0-r12, pc}};

        // r0 = table, r1 = count, r2 = pri_idx (0 or 1)
        pt_apply_tbl:
        push {{r4-r12, lr}};
        sub sp, #16;
        mov r8, r0; mov r9, r1; mov r10, r2;
        movs r4, #1;
        pat_tid:
        cmp r4, #512; bhi pat_end;
        {c('r5', 0x01000000)} orrs r5, r4;
        movs r0, #1; mov r1, r5; mov r2, sp;
        {c('r12', Z50_TD_REF_DSNAME)} blx r12;
        cmp r0, #0; bne pat_next_tid;
        movs r6, #0;
        pat_row:
        cmp r6, r9; bhs pat_next_tid;
        movs r0, #12; mla r7, r6, r0, r8;
        movs r3, #0;
        pat_cmp:
        ldrb r0, [sp, r3]; ldrb r1, [r7, r3]; cmp r0, r1; bne pat_next_row;
        cmp r0, #0; beq pat_match;
        adds r3, #1; cmp r3, #8; blo pat_cmp;
        pat_match:
        adds r0, r7, #8; ldrb r1, [r0, r10]; mov r0, r5;
        {c('r12', Z50_TK_CHG_PRI)} blx r12;
        b pat_next_tid;
        pat_next_row:
        adds r6, #1; b pat_row;
        pat_next_tid:
        adds r4, #1; b pat_tid;
        pat_end:
        add sp, #16;
        pop {{r4-r12, pc}};
    ''')
    plan.put(pri_tick_slot, assemble(pri_tick_src, pri_tick_slot, 320))

    rn_path = plan.alloc(b'A:\\Z50\\REDNIGHT.ON\0')
    sf_path = plan.alloc(b'A:\\Z50\\SOFT.ON\0')
    gr_path = plan.alloc(b'A:\\Z50\\GRAIN.ON\0')
    st_path = plan.alloc(b'A:\\Z50\\STAMP.ON\0')
    id_path = plan.alloc(b'A:\\Z50\\ISODBL.ON\0')
    sl_path = plan.alloc(b'A:\\Z50\\STAR.ON\0')
    np_path = plan.alloc(b'A:\\Z50\\NETPR.ON\0')
    ap_path = plan.alloc(b'A:\\Z50\\AFPRI.ON\0')
    ss_on_path = plan.alloc(b'A:\\Z50\\SHUTTER.ON\0')
    ss_wav_path = plan.alloc(b'A:\\Z50\\SHUTTER.WAV\0')
    tr_path = plan.alloc(b'A:\\Z50\\TRKREC.ON\0')
    lut_path = plan.alloc(b'A:\\Z50\\LUT.BIN\0')

    # 15. shutter-sound (canonical 8 kHz mono 16-bit PCM WAV -> 48 kHz stereo PCM with volume gain)
    #     All Z50 C 2.60 addresses verified by disassembly against eg1630_026000.bi:
    Z50_POOL_FREE = 0x1017235A
    Z50_CACHE_CLN_INV = 0x101DB080
    Z50_FD_CLOSE = 0x1029247E
    Z50_AUDIO_STATE = 0xC21ADD38
    Z50_AUDIO_BUSY_BYTE = 0xC18903B0
    Z50_AUDIO_CFG = 0x10072C34
    Z50_PCM_PLAY = 0x10072DEA
    Z50_AUDIO_SEND_CMD = 0x100A9C74
    Z50_AUDIO_CB = 0x101C85C1
    Z50_AUDIO_STOP = 0x101C87E4
    Z50_EV_AUDIO_START = 0x0418001E
    Z50_EV_AUDIO_DONE = 0x04180022
    Z50_EV_SHOT = 0x04190004
    Z50_SS_CFG_SITE = 0x1007322C
    Z50_SS_CFG_STOCK = bytes.fromhex('98f81c208df80090')
    Z50_SS_CFG_MATCH_RET = 0x10073259
    Z50_SS_CFG_STOCK_RET = 0x10073235
    Z50_SS_DATA_FN = 0x100734E6
    Z50_SS_DATA_STOCK = bytes.fromhex('70b5134c0646144d86b0')
    Z50_SS_DATA_RET = 0x100734F1
    Z50_SS_SHOT_SITE = 0x10079292
    Z50_SS_SHOT_STOCK = bytes.fromhex('6a6d002accd0cf4869469047')
    Z50_SS_SHOT_RET = 0x10079233
    SS_WAV_MAX_BYTES = 17324
    SS_WAV_MAX_DATA = 17280
    SS_WAV_BUF_SIZE = 17344
    # Nibble gain in quarters matching Z30 VOLUME_LEVELS = (100, 150, 200, 25, 50, 75)
    SS_VOL_QUARTERS = (4 << 0) | (6 << 4) | (8 << 8) | (1 << 12) | (2 << 16) | (3 << 20)
    # ss_state layout (32 bytes):
    #   +0 enabled, +4 volume_code (0..5), +8 busy (0..4), +12 pending,
    #   +16 result (0..7), +20 pcm_len, +24 pcm_ptr, +28 reserved
    ss_state_addr = plan.alloc(bytes(32))
    ss_base = plan.address
    ss_validate_addr = ss_base + 0x00
    ss_convert_addr = ss_base + 0x04
    ss_load_addr = ss_base + 0x08
    ss_trigger_addr = ss_base + 0x0C
    ss_complete_addr = ss_base + 0x10
    ss_cfg_addr = ss_base + 0x14
    ss_data_addr = ss_base + 0x18
    ss_shot_addr = ss_base + 0x1C

    def _ss_guard(else_lbl: str) -> str:
        return (
            f"{c('r1', Z50_AUDIO_STATE)} ldrb r2, [r1, #28]; cmp r2, #18; bne {else_lbl}; "
            f"ldr r2, [r1, #32]; {c('r3', ss_complete_addr | 1)} cmp r2, r3; bne {else_lbl}; "
            f"{c('r1', ss_state_addr)} ldr r2, [r1, #0]; cmp r2, #1; bne {else_lbl}; "
            f"ldr r2, [r1, #20]; cmp r2, #0; beq {else_lbl}; "
            f"ldr r3, [r1, #24]; cmp r3, #0; beq {else_lbl}; "
        )

    ss_asm_src = _re.sub(r'//[^\n]*', '', f'''
        b.w ss_validate;
        b.w ss_convert;
        b.w ss_load;
        b.w ss_trigger;
        b.w ss_complete;
        b.w ss_cfg;
        b.w ss_data;
        b.w ss_shot;

        // ss_cas(r0=ptr, r1=expected, r2=desired) -> r0=1 if swapped else 0
        ss_cas:
        dmb ish;
        ss_cas_retry:
        ldrex r3, [r0];
        cmp r3, r1;
        bne ss_cas_fail;
        strex r3, r2, [r0];
        cmp r3, #0;
        bne ss_cas_retry;
        dmb ish;
        movs r0, #1;
        bx lr;
        ss_cas_fail:
        clrex;
        movs r0, #0;
        bx lr;

        // ss_validate(r0=wav_ptr, r1=size) -> r0=data_size (0 if invalid)
        ss_validate:
        push {{r4, lr}};
        cmp r1, #46; blo ss_val_bad;
        {c('r2', SS_WAV_MAX_BYTES)} cmp r1, r2; bhi ss_val_bad;
        ldr r2, [r0]; {c('r3', 0x46464952)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #4]; adds r2, #8; cmp r2, r1; bne ss_val_bad;
        ldr r2, [r0, #8]; {c('r3', 0x45564157)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #12]; {c('r3', 0x20746D66)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #16]; cmp r2, #16; bne ss_val_bad;
        ldr r2, [r0, #20]; {c('r3', 0x00010001)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #24]; {c('r3', 8000)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #28]; {c('r3', 16000)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #32]; {c('r3', 0x00100002)} cmp r2, r3; bne ss_val_bad;
        ldr r2, [r0, #36]; {c('r3', 0x61746164)} cmp r2, r3; bne ss_val_bad;
        ldr r4, [r0, #40]; cmp r4, #0; beq ss_val_bad;
        tst r4, #1; bne ss_val_bad;
        {c('r2', SS_WAV_MAX_DATA)} cmp r4, r2; bhi ss_val_bad;
        add r2, r4, #44; cmp r2, r1; bne ss_val_bad;
        mov r0, r4; pop {{r4, pc}};
        ss_val_bad:
        movs r0, #0; pop {{r4, pc}};

        // ss_convert(r0=src_pcm, r1=dst_pcm, r2=data_bytes, r3=vol_quarters) -> r0=out_bytes
        ss_convert:
        push {{r4-r11, lr}};
        mov r4, r0; mov r5, r1; lsrs r6, r2, #1;
        add r11, r2, r2, lsl #1; lsls r11, r11, #2;
        movs r10, #6;
        ss_conv_outer:
        ldrsh r7, [r4]; mov r8, r7; cmp r6, #1; beq ss_conv_last;
        ldrsh r8, [r4, #2];
        ss_conv_last:
        sub r8, r8, r7; mul r7, r7, r10; movs r9, #0;
        ss_conv_inner:
        mla r0, r8, r9, r7; sdiv r0, r0, r10; mul r0, r0, r3; asrs r0, r0, #2;
        ssat r0, #16, r0;
        strh r0, [r5], #2; strh r0, [r5], #2;
        adds r9, #1; cmp r9, #6; bne ss_conv_inner;
        adds r4, #2; subs r6, #1; bne ss_conv_outer;
        mov r0, r11; pop {{r4-r11, pc}};

        // ss_load() -> r0=1 on success (allocates temp WAV buf, validates, allocates exact PCM buf, frees WAV buf)
        ss_load:
        push {{r4-r10, lr}};
        sub sp, #64;
        {c('r4', ss_state_addr)}
        add r0, r4, #8; movs r1, #0; movs r2, #1; bl ss_cas;
        cmp r0, #1; bne ss_ld_busy;
        movs r0, #0; str r0, [r4, #20]; str r0, [r4, #24];
        {c('r0', SS_WAV_BUF_SIZE)} movs r1, #0; {n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq ss_ld_oom;
        mov r7, r0;
        mov r0, sp; movs r1, #48; {n(Z50_MEMSET)}
        mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; {c('r1', ss_wav_path)} {n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {n(Z50_OPEN)}
        {c('r1', Z50_FS_OK)} cmp r0, r1; bne ss_ld_open_fail;
        ldr r8, [sp, #8];
        mov r0, r7; {c('r1', SS_WAV_BUF_SIZE)} {n(Z50_CACHE_CLN_INV)}
        movs r5, #0;
        ss_ld_loop:
        {c('r2', SS_WAV_MAX_BYTES + 1)} subs r2, r2, r5; beq ss_ld_read_end;
        movs r0, #0; str r0, [sp, #48];
        mov r0, sp; adds r1, r7, r5; add r3, sp, #48; {n(Z50_READ)}
        mov r6, r0;
        {c('r1', Z50_FS_OK)} cmp r6, r1; bne ss_ld_read_end;
        ldr r0, [sp, #48]; cmp r0, #0; beq ss_ld_read_end;
        adds r5, r5, r0; b ss_ld_loop;
        ss_ld_read_end:
        mov r0, sp; {n(Z50_CLOSE)}
        {c('r1', Z50_FS_OK)} cmp r0, r1; beq ss_ld_closed;
        mov r0, r8; {n(Z50_FD_CLOSE)}
        cmp r0, #0; bne ss_ld_close_fail;
        ss_ld_closed:
        {c('r1', Z50_FS_OK)} cmp r6, r1; bne ss_ld_read_fail;
        mov r0, r7; {c('r1', SS_WAV_BUF_SIZE)} {n(Z50_CACHE_CLN_INV)}
        mov r0, r7; mov r1, r5; bl ss_validate;
        cmp r0, #0; beq ss_ld_invalid;
        mov r9, r0;
        add r0, r9, r9, lsl #1; lsls r0, r0, #2; mov r10, r0;
        movs r1, #0; {n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq ss_ld_oom_free;
        mov r6, r0;
        ldr r3, [r4, #4]; cmp r3, #5; bls ss_ld_vol_ok; movs r3, #0;
        ss_ld_vol_ok:
        lsls r3, r3, #2; {c('r1', SS_VOL_QUARTERS)} lsr r3, r1, r3; and r3, r3, #15;
        adds r0, r7, #44; mov r1, r6; mov r2, r9; bl ss_convert;
        mov r9, r0;
        mov r0, r6; mov r1, r9; {n(Z50_CACHE_CLN)}
        mov r0, r7; {n(Z50_POOL_FREE)}
        str r9, [r4, #20]; str r6, [r4, #24];
        movs r0, #0; str r0, [r4, #16];
        dmb ish; str r0, [r4, #8];
        movs r0, #1; b ss_ld_done;
        ss_ld_open_fail:
        ldr r8, [sp, #8]; cmp r8, #0; blt ss_ld_missing;
        mov r0, sp; {n(Z50_CLOSE)}
        ss_ld_missing:
        mov r0, r7; {n(Z50_POOL_FREE)}
        movs r5, #1; b ss_ld_unlock;
        ss_ld_read_fail:
        mov r0, r7; {n(Z50_POOL_FREE)}
        movs r5, #2; b ss_ld_unlock;
        ss_ld_invalid:
        mov r0, r7; {n(Z50_POOL_FREE)}
        movs r5, #3; b ss_ld_unlock;
        ss_ld_close_fail:
        mov r0, r7; {n(Z50_POOL_FREE)}
        movs r5, #4; b ss_ld_unlock;
        ss_ld_oom_free:
        mov r0, r7; {n(Z50_POOL_FREE)}
        ss_ld_oom:
        movs r5, #6;
        ss_ld_unlock:
        str r5, [r4, #16];
        movs r0, #0; dmb ish; str r0, [r4, #8];
        movs r0, #0; b ss_ld_done;
        ss_ld_busy:
        movs r0, #5; str r0, [r4, #16];
        movs r0, #0;
        ss_ld_done:
        add sp, #64; pop {{r4-r10, pc}};

        // ss_start(r0=ss_state) -> r0=1 if enqueued else 0
        ss_start:
        push {{r4-r8, lr}};
        mov r4, r0;
        movs r0, #12; movs r1, #0; {n(Z50_POOL_ALLOC)} mov r5, r0; cmp r5, #0; beq ss_st_fail;
        movs r0, #36; movs r1, #0; {n(Z50_POOL_ALLOC)} mov r6, r0; cmp r6, #0; beq ss_st_free_job;
        mov r0, r6; movs r1, #36; {n(Z50_MEMSET)}
        movs r0, #1; str r0, [r6]; str r0, [r6, #24];
        movs r0, #31; strb r0, [r6, #4];
        movs r0, #18; strb r0, [r6, #28];
        {c('r0', ss_complete_addr | 1)} str r0, [r6, #32];
        str r6, [r5];
        {c('r0', Z50_AUDIO_CB)} str r0, [r5, #4];
        movs r0, #0; str r0, [r5, #8];
        {c('r0', Z50_EV_AUDIO_START)} mov r1, r5; {n(Z50_AUDIO_SEND_CMD)}
        cmp r0, #0; beq ss_st_free_rec;
        movs r0, #0; str r0, [r4, #16];
        movs r0, #1; pop {{r4-r8, pc}};
        ss_st_free_rec:
        mov r0, r6; {n(Z50_POOL_FREE)}
        ss_st_free_job:
        mov r0, r5; {n(Z50_POOL_FREE)}
        ss_st_fail:
        movs r0, #6; str r0, [r4, #16];
        movs r0, #0; str r0, [r4, #12]; dmb ish; str r0, [r4, #8];
        pop {{r4-r8, pc}};

        // ss_stop(r0=ss_state)
        ss_stop:
        push {{r4, lr}};
        mov r4, r0;
        add r0, r4, #8; movs r1, #3; movs r2, #4; bl ss_cas;
        cmp r0, #1; bne ss_sp_done;
        {n(Z50_AUDIO_STOP)}
        cmp r0, #0; bne ss_sp_done;
        movs r0, #3; dmb ish; str r0, [r4, #8];
        movs r0, #0;
        ss_sp_done:
        pop {{r4, pc}};

        // ss_trigger() -> r0=1 if triggered/queued else 0
        ss_trigger:
        push {{r4-r6, lr}};
        {c('r4', ss_state_addr)}
        ldr r0, [r4, #0]; cmp r0, #1; bne ss_tr_no;
        ldr r0, [r4, #20]; cmp r0, #0; beq ss_tr_no;
        ldr r0, [r4, #24]; cmp r0, #0; beq ss_tr_no;
        ldr r0, [r4, #8]; cmp r0, #1; beq ss_tr_no;
        cmp r0, #0; bne ss_tr_pend;
        {c('r0', Z50_AUDIO_BUSY_BYTE)} ldrb r0, [r0]; cmp r0, #0; bne ss_tr_no;
        add r0, r4, #8; movs r1, #0; movs r2, #2; bl ss_cas;
        cmp r0, #1; bne ss_tr_no;
        mov r0, r4; bl ss_start;
        pop {{r4-r6, pc}};
        ss_tr_pend:
        cmp r0, #4; bhi ss_tr_no;
        movs r0, #1; str r0, [r4, #12];
        mov r0, r4; bl ss_stop;
        pop {{r4-r6, pc}};
        ss_tr_no:
        movs r0, #0; pop {{r4-r6, pc}};

        // ss_complete(r0=event, r1=result_struct) -> r0=1
        ss_complete:
        push {{r4-r6, lr}};
        mov r5, r0; mov r6, r1;
        {c('r4', ss_state_addr)}
        {c('r0', Z50_EV_AUDIO_DONE)} cmp r5, r0; beq ss_cp_started;
        adds r0, #1; cmp r5, r0; bne ss_cp_done;
        ldr r0, [r6, #4]; cmp r0, #0; bne ss_cp_failed;
        ldr r0, [r4, #12]; cmp r0, #1; bne ss_cp_idle;
        ldr r0, [r4, #0]; cmp r0, #1; bne ss_cp_idle;
        movs r0, #0; str r0, [r4, #12];
        movs r0, #2; str r0, [r4, #8];
        mov r0, r4; bl ss_start; b ss_cp_done;
        ss_cp_failed:
        movs r0, #7; str r0, [r4, #16];
        ss_cp_idle:
        movs r0, #0; str r0, [r4, #12]; dmb ish; str r0, [r4, #8]; b ss_cp_done;
        ss_cp_started:
        ldr r0, [r6, #4]; cmp r0, #0; bne ss_cp_done;
        movs r0, #3; dmb ish; str r0, [r4, #8];
        ldr r0, [r4, #12]; cmp r0, #1; bne ss_cp_done;
        mov r0, r4; bl ss_stop;
        ss_cp_done:
        movs r0, #1; pop {{r4-r6, pc}};

        // ss_cfg inline hook @ 0x1007322C (8 bytes: ldrb.w r2,[r8,#0x1c]; strb.w r9,[sp])
        // Caller expects r0 = return value of Z50_AUDIO_CFG(sp, r6) at 0x10073258; r4..r9 intact.
        ss_cfg:
        push {{r1-r5, lr}};
        {_ss_guard('ss_cfg_stock')}
        {c('r3', 0x01010502)} str r3, [sp, #24];
        str r2, [sp, #28];
        movs r3, #0; str r3, [sp, #32];
        add r0, sp, #24;
        mov r1, r6;
        {n(Z50_AUDIO_CFG)}
        pop {{r1-r5, lr}};
        .balign 4;
        ldr.w pc, [pc, #0];
        .word {Z50_SS_CFG_MATCH_RET};
        ss_cfg_stock:
        pop {{r1-r5, lr}};
        ldrb.w r2, [r8, #0x1c];
        strb.w r9, [sp];
        .balign 4;
        ldr.w pc, [pc, #0];
        .word {Z50_SS_CFG_STOCK_RET};

        // ss_data function hook @ 0x100734E6 (10 bytes)
        ss_data:
        push {{r0-r4, lr}};
        sub sp, #24;
        {_ss_guard('ss_data_stock')}
        str r3, [sp, #0];
        str r2, [sp, #4];
        movs r1, #1; str r1, [sp, #8];
        movs r1, #0; str r1, [sp, #12]; str r1, [sp, #16]; str r1, [sp, #20];
        ldr r1, [sp, #24];
        mov r0, sp;
        {n(Z50_PCM_PLAY)}
        add sp, #28;
        pop {{r1-r4, pc}};
        ss_data_stock:
        add sp, #24;
        pop {{r0-r4, lr}};
        push {{r4-r6, lr}};
        {c('r4', Z50_AUDIO_STATE)}
        mov r6, r0;
        {c('r5', Z50_AUDIO_BUSY_BYTE)}
        sub sp, #0x18;
        .balign 4;
        ldr.w pc, [pc, #0];
        .word {Z50_SS_DATA_RET};

        // ss_shot hook @ 0x10079292 (12 bytes)
        ss_shot:
        ldr r2, [r5, #0x54];
        cmp r2, #0;
        beq ss_shot_exit;
        {c('r0', Z50_EV_SHOT)}
        mov r1, sp;
        blx r2;
        push {{r0-r3, r12, lr}};
        mrs r0, apsr;
        push {{r0, r1}};
        bl ss_trigger;
        pop {{r0, r1}};
        msr apsr_nzcvq, r0;
        pop {{r0-r3, r12, lr}};
        ss_shot_exit:
        .balign 4;
        ldr.w pc, [pc, #0];
        .word {Z50_SS_SHOT_RET};
    ''')
    ss_code = assemble(ss_asm_src, ss_base, 2048)
    ss_alloc_addr = plan.alloc(ss_code)
    _require(ss_alloc_addr == ss_base, f'shutter-sound base mismatch: {ss_alloc_addr:#x} != {ss_base:#x}')
    plan.edit(Z50_SS_CFG_SITE, jump(Z50_SS_CFG_SITE, ss_cfg_addr, len(Z50_SS_CFG_STOCK)),
              'shutter-sound:cfg_site', Z50_SS_CFG_STOCK)
    plan.edit(Z50_SS_DATA_FN, jump(Z50_SS_DATA_FN, ss_data_addr, len(Z50_SS_DATA_STOCK)),
              'shutter-sound:data_fn', Z50_SS_DATA_STOCK)
    plan.edit(Z50_SS_SHOT_SITE, jump(Z50_SS_SHOT_SITE, ss_shot_addr, len(Z50_SS_SHOT_STOCK)),
              'shutter-sound:shot_hook', Z50_SS_SHOT_STOCK)

    # 16. track-recover (hold stock object tracker on weak occlusion jumps @ 0x100C3076)
    #     Every Z50 C 2.60 address verified 1-of-1 against eg1630_026000.bi:
    #       SITE=0x100C3076 (12B), MATCHER=0x101066EA (sole caller 0x100C3084), RESUME=0x100C3088
    #       WORK=0xC238C1B0 (+0x44 pos, +0x2A4 session @ 0x100C2DFE/E16)
    #       STATUS=0xC18FA618 (8/8 refs), INIT=0xC18FA668 (matcher+0x1E), CENTRE=0xC18FA658 (3/3 refs)
    #       OUTPUT=0xC18FA688 (1/1 ref @ 0x1018A8F0; +0x204/+0x208 @ matcher+0x5EA=0x10106CD4)
    #       WEAK=0xC18FA708 (2/2 refs @ 0x10106F56, 0x101A96D8), RECT=0xC2956ECC (5/5 refs)
    Z50_TR_SITE = 0x100C3076
    Z50_TR_STOCK = bytes.fromhex('a0f11003cde900101a1f1431')
    Z50_TR_MATCHER = 0x101066EA
    Z50_TR_RESUME = 0x100C3088
    Z50_TR_WORK = 0xC238C1B0
    Z50_TR_STATUS = 0xC18FA618
    Z50_TR_INIT = 0xC18FA668
    Z50_TR_CENTRE = 0xC18FA658
    Z50_TR_OUTPUT = 0xC18FA688
    Z50_TR_WEAK = 0xC18FA708
    Z50_TR_RECT = 0xC2956ECC
    # Exact Z30 struct state layout (68 bytes):
    #   +0x00 on, +0x04 fd, +0x08 unused, +0x0C valid, +0x10 tick, +0x14 session,
    #   +0x18 step, +0x1C..+0x2B last.rect[4], +0x2C..+0x33 last.centre[2],
    #   +0x34 last.position, +0x38 held, +0x3C holds, +0x40 found
    tr_state_addr = plan.alloc(bytes(68))
    tr_asm_src = _re.sub(r'//[^\n]*', '', f'''
        sub.w r3, r0, #0x10;
        strd r1, r0, [sp];
        subs r2, r3, #4;
        adds r1, #0x14;
        subs r0, #0x30;
        {c('r6', Z50_TR_INIT)} ldrb r6, [r6];
        {n(Z50_TR_MATCHER)}
        push {{r0, r1}};
        {c('r1', tr_state_addr)} ldr r2, [r1, #0];
        cmp r2, #1; bne tr_skip;
        mov r2, r0;
        mov r0, r1;
        cmp r6, #1; bne tr_not_new;
        movs r1, #1; b tr_call_rec;
        tr_not_new:
        movs r1, #0;
        tr_call_rec:
        bl tr_recover;
        tr_skip:
        pop {{r0, r1}};
        {c('r12', Z50_TR_RESUME | 1)} bx r12;

        // tr_recover(r0=state, r1=started, r2=result) — matches Z30 track_recover.c
        tr_recover:
        push {{r4-r11, lr}};
        sub sp, #28;
        mov r4, r0; mov r5, r1; mov r6, r2;
        {c('r0', Z50_MS_CLOCK)} ldr r7, [r0];
        {c('r0', Z50_TR_WORK + 0x2A4)} ldr r8, [r0];
        {c('r0', Z50_TR_WEAK)} ldrh r9, [r0];
        {c('r0', Z50_TR_STATUS)} ldrb r10, [r0];
        {c('r0', Z50_TR_RECT)}
        ldr r1, [r0, #0]; str r1, [sp, #0];
        ldr r1, [r0, #4]; str r1, [sp, #4];
        ldr r1, [r0, #8]; str r1, [sp, #8];
        ldr r1, [r0, #12]; str r1, [sp, #12];
        {c('r0', Z50_TR_CENTRE)}
        ldr r1, [r0, #0]; str r1, [sp, #16];
        ldr r1, [r0, #4]; str r1, [sp, #20];
        {c('r0', Z50_TR_WORK + 0x44)} ldr r1, [r0]; str r1, [sp, #24];
        {c('r0', Z50_VIEW_KIND)} ldrb r11, [r0];

        cmp r5, #0; bne tr_reset;
        cmp r6, #0; bne tr_reset;
        cmp r10, #1; bhi tr_reset;
        cmp r8, #0; beq tr_reset;
        cmp r11, #0; bne tr_reset;
        ldr r0, [r4, #0x14]; cmp r8, r0; bne tr_reset;
        ldr r0, [r4, #0x10]; subs r0, r7, r0; cmp r0, #250; bls tr_upd_hdr;
        tr_reset:
        movs r0, #0; str r0, [r4, #0x0C]; str r0, [r4, #0x38];
        tr_upd_hdr:
        str r7, [r4, #0x10]; str r8, [r4, #0x14];

        cmp r6, #0; bne tr_ret;
        cmp r8, #0; beq tr_ret;
        cmp r11, #0; bne tr_ret;
        cmp r10, #0; bne tr_ret;

        movs r11, #0;
        ldr r0, [r4, #0x0C]; cmp r0, #0; beq tr_step_done;
        ldr r0, [sp, #16]; ldr r1, [r4, #0x2C];
        cmp r0, r1; bgt tr_dx_gt; subs r2, r1, r0; b tr_dx_ok;
        tr_dx_gt: subs r2, r0, r1;
        tr_dx_ok:
        ldr r0, [sp, #20]; ldr r1, [r4, #0x30];
        cmp r0, r1; bgt tr_dy_gt; subs r3, r1, r0; b tr_dy_ok;
        tr_dy_gt: subs r3, r0, r1;
        tr_dy_ok:
        cmp r2, r3; bgt tr_use_dx; mov r11, r3; b tr_step_done;
        tr_use_dx: mov r11, r2;
        tr_step_done:

        cmp r9, #0; beq tr_accept;
        ldr r0, [r4, #0x0C]; cmp r0, #0; beq tr_accept;
        ldr r0, [sp, #8]; ldr r1, [r4, #0x24]; cmp r0, r1; bne tr_accept;
        ldr r0, [sp, #12]; ldr r1, [r4, #0x28]; cmp r0, r1; bne tr_accept;
        ldr r2, [r4, #0x38]; cmp r2, #0; bne tr_do_hold;
        ldr r0, [sp, #8]; ldr r1, [r4, #0x18]; adds r0, r0, r1;
        cmp r11, r0; ble tr_accept;
        tr_do_hold:
        {c('r0', Z50_TR_RECT)}
        ldr r1, [r4, #0x1C]; str r1, [r0, #0];
        ldr r1, [r4, #0x20]; str r1, [r0, #4];
        ldr r1, [r4, #0x24]; str r1, [r0, #8];
        ldr r1, [r4, #0x28]; str r1, [r0, #12];
        {c('r0', Z50_TR_CENTRE)}
        ldr r1, [r4, #0x2C]; str r1, [r0, #0];
        ldr r2, [r4, #0x30]; str r2, [r0, #4];
        {c('r0', Z50_TR_WORK + 0x44)} ldr r3, [r4, #0x34]; str r3, [r0];
        {c('r0', Z50_TR_OUTPUT)} ldr r0, [r0]; cmp r0, #0; beq tr_no_out;
        str.w r1, [r0, #0x204];
        str.w r2, [r0, #0x208];
        tr_no_out:
        ldr r0, [r4, #0x38]; cmp r0, #0; bne tr_already_held;
        ldr r0, [r4, #0x3C]; adds r0, #1; str r0, [r4, #0x3C];
        tr_already_held:
        movs r0, #1; str r0, [r4, #0x38];
        b tr_ret;

        tr_accept:
        ldr r0, [r4, #0x38];
        cmp r0, #0; beq tr_calc_step;
        movs r1, #0; b tr_set_step;
        tr_calc_step:
        mov r1, r11; cmp r1, #6; ble tr_set_step; movs r1, #6;
        tr_set_step:
        str r1, [r4, #0x18];
        cmp r9, #0; bne tr_save_last;
        cmp r0, #0; beq tr_clr_held;
        ldr r2, [r4, #0x40]; adds r2, #1; str r2, [r4, #0x40];
        tr_clr_held:
        movs r2, #0; str r2, [r4, #0x38];
        movs r2, #1; str r2, [r4, #0x0C];
        tr_save_last:
        ldr r1, [sp, #0]; str r1, [r4, #0x1C];
        ldr r1, [sp, #4]; str r1, [r4, #0x20];
        ldr r1, [sp, #8]; str r1, [r4, #0x24];
        ldr r1, [sp, #12]; str r1, [r4, #0x28];
        ldr r1, [sp, #16]; str r1, [r4, #0x2C];
        ldr r1, [sp, #20]; str r1, [r4, #0x30];
        ldr r1, [sp, #24]; str r1, [r4, #0x34];
        tr_ret:
        add sp, #28;
        pop {{r4-r11, pc}};
    ''')
    tr_stub_code = assemble(tr_asm_src, plan.address, 768)
    tr_stub_addr = plan.alloc(tr_stub_code)
    plan.edit(Z50_TR_SITE, jump(Z50_TR_SITE, tr_stub_addr, len(Z50_TR_STOCK)),
              'track-recover:tracker_step', Z50_TR_STOCK)

    WL3L_MAGIC = 0x4C334C57
    WL3L_FILE_BYTES = 8 + 17 * 17 * 17 * 3
    init_asm_src = _re.sub(r'//[^\n]*', '', f'''
        push {{r4-r7, lr}};
        sub sp, #68;
        {c('r0', rn_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo rn_off; cmp r0, #3; bhi rn_off; b rn_set;
        rn_off: movs r0, #0;
        rn_set: {c('r1', rn_mode_addr)} str r0, [r1];

        {c('r0', sf_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo sf_off; cmp r0, #3; bhi sf_off; b sf_set;
        sf_off: movs r0, #0;
        sf_set: {c('r1', soft_mode_addr)} str r0, [r1];

        {c('r0', gr_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo gr_off; cmp r0, #3; bhi gr_off; b gr_set;
        gr_off: movs r0, #0;
        gr_set: {c('r1', grain_mode_addr)} str r0, [r1];

        {c('r0', st_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo st_off; cmp r0, #2; bhi st_off; b st_set;
        st_off: movs r0, #0;
        st_set: {c('r1', stamp_mode_addr)} str r0, [r1];

        {c('r0', id_path)} bl read_1byte;
        cmp r0, #49; bne id_off; movs r0, #1; b id_set;
        id_off: movs r0, #0;
        id_set: {c('r1', isodbl_state_addr)} str r0, [r1];

        {c('r0', sl_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo sl_off; cmp r0, #3; bhi sl_off; b sl_set;
        sl_off: movs r0, #0;
        sl_set: {c('r1', star_mode_addr)} str r0, [r1];

        {c('r0', np_path)} bl read_1byte;
        subs r0, r0, #48; cmp r0, #1; blo np_off; cmp r0, #2; bhi np_off; b np_set;
        np_off: movs r0, #0;
        np_set: {c('r1', pri_state_addr)} str r0, [r1];

        {c('r0', ap_path)} bl read_1byte;
        cmp r0, #49; bne ap_off; movs r0, #1; b ap_set;
        ap_off: movs r0, #0;
        ap_set: {c('r1', pri_state_addr)} str r0, [r1, #8];

        {c('r0', ss_on_path)} bl read_1byte;
        subs r0, r0, #49; cmp r0, #5; bhi ss_init_off;
        {c('r1', ss_state_addr)} str r0, [r1, #4];
        {c('r12', ss_load_addr | 1)} blx r12;
        cmp r0, #1; bne ss_init_off;
        {c('r1', ss_state_addr)} movs r0, #1; str r0, [r1, #0]; b ss_init_done;
        ss_init_off:
        {c('r1', ss_state_addr)} movs r0, #0; str r0, [r1, #0];
        ss_init_done:

        {c('r0', tr_path)} bl read_1byte;
        cmp r0, #49; bne tr_init_off; movs r0, #1; b tr_init_set;
        tr_init_off: movs r0, #0;
        tr_init_set: {c('r1', tr_state_addr)} str r0, [r1, #0];

        mov r0, sp; movs r1, #48; {n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; {c('r1', lut_path)} {n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {n(Z50_OPEN)}
        {c('r1', Z50_FS_OK)} cmp r0, r1; beq lut_open_ok;
        ldr r0, [sp, #8]; cmp r0, #0; blt init_ok;
        mov r0, sp; {n(Z50_CLOSE)} b init_ok;
        lut_open_ok:
        {c('r0', WL3L_FILE_BYTES)} movs r1, #0; {n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq lut_close;
        mov r4, r0; movs r5, #0;
        lut_rd:
        mov r0, sp; adds r1, r4, r5; {c('r2', WL3L_FILE_BYTES)} cmp r5, r2; bhs lut_hdr; subs r2, r2, r5;
        add r3, sp, #48; movs r6, #0; str r6, [r3];
        {n(Z50_READ)} {c('r1', Z50_FS_OK)} cmp r0, r1; bne lut_free_close;
        ldr r0, [sp, #48]; cmp r0, #0; beq lut_free_close;
        adds r5, r5, r0; b lut_rd;
        lut_hdr:
        ldr r0, [r4, #0]; {c('r1', WL3L_MAGIC)} cmp r0, r1; bne lut_free_close;
        ldrh r0, [r4, #4]; cmp r0, #17; bne lut_free_close;
        {c('r0', LUT_YUV32_BYTES)} movs r1, #0; {n(Z50_POOL_ALLOC)}
        cmp r0, #0; beq lut_free_close;
        mov r6, r0;
        adds r0, r4, #8; mov r1, r6; {c('r12', lut_expand_addr | 1)} blx r12;
        cmp r0, #1; bne lut_free_both;
        adds r0, r4, #8; {c('r1', lut_ptr_addr)} str r0, [r1];
        {c('r1', lut_yuv_ptr_addr)} str r6, [r1];
        movs r0, #1; {c('r1', lut_mode_addr)} str r0, [r1];
        b lut_close;
        lut_free_both:
        mov r0, r6; {n(Z50_POOL_FREE)}
        lut_free_close:
        mov r0, r4; {n(Z50_POOL_FREE)}
        lut_close:
        mov r0, sp; {n(Z50_CLOSE)}
        init_ok:
        movs r0, #1;
        add sp, #68;
        pop {{r4-r7, pc}};

        read_1byte:
        push {{r4, lr}};
        sub sp, #64;
        mov r4, r0;
        mov r0, sp; movs r1, #48; {n(Z50_MEMSET)} mvn r0, #0; str r0, [sp, #8];
        mov r0, sp; mov r1, r4; {n(Z50_SET_PATH)}
        mov r0, sp; movs r1, #0; movs r2, #0; {n(Z50_OPEN)}
        {c('r1', Z50_FS_OK)} cmp r0, r1; beq r1b_open_ok;
        ldr r0, [sp, #8]; cmp r0, #0; blt r1b_fail;
        b r1b_close_fail;
        r1b_open_ok:
        movs r0, #0; str r0, [sp, #48]; str r0, [sp, #52];
        mov r0, sp; add r1, sp, #52; movs r2, #1; add r3, sp, #48; {n(Z50_READ)}
        {c('r1', Z50_FS_OK)} cmp r0, r1; bne r1b_close_fail;
        mov r0, sp; {n(Z50_CLOSE)}
        ldr r0, [sp, #48]; cmp r0, #1; bne r1b_fail;
        ldrb r0, [sp, #52]; add sp, #64; pop {{r4, pc}};
        r1b_close_fail: mov r0, sp; {n(Z50_CLOSE)}
        r1b_fail: movs r0, #0; add sp, #64; pop {{r4, pc}};
    ''')
    init_fn = plan.alloc(assemble(init_asm_src, plan.address, 1536))
    plan.init_offsets = [init_fn - plan.tail_base]

    info['soft_focus'] = dict(hook=hex(Z50_JPEG), mode_word=hex(soft_mode_addr), config='A:\\Z50\\SOFT.ON')
    info['photo_lut'] = dict(
        hook=hex(Z50_JPEG), callers=[hex(x) for x in Z50_JPEG_CALLERS],
        lut_mode_word=hex(lut_mode_addr),
        lut_ptr_word=hex(lut_ptr_addr),
        lut_yuv_ptr_word=hex(lut_yuv_ptr_addr),
        lut_keepalive_cb=hex(lut_keepalive_cb),
        lut_expand_addr=hex(lut_expand_addr),
        lut_yuv_bytes=LUT_YUV32_BYTES,
        par_for=par_info['par_for'],
        format='WL3L v1 (17x17x17 u8 RGB, 14,747 B) -> 32^3 packed 9-bit delta-YUV (131,072 B, dual-core par_for)',
        config='A:\\Z50\\LUT.BIN',
    )
    info['film_grain'] = dict(hook=hex(Z50_JPEG), mode_word=hex(grain_mode_addr), config='A:\\Z50\\GRAIN.ON')
    info['date_stamp'] = dict(
        hook=hex(Z50_JPEG), mode_word=hex(stamp_mode_addr),
        info_field=hex(Z50_INFO_FIELD), date_offset=hex(Z50_DATE_OFFSET),
        config='A:\\Z50\\STAMP.ON',
    )
    info['iso_double_click'] = dict(
        hook=hex(Z50_DEQUEUE), state_addr=hex(isodbl_state_addr),
        setting_id=hex(Z50_PHOTO_AUTO_ISO), scope='photo-only (UI_STATE == 0)',
        tap_ms=Z50_TAP_MS, pair_ms=Z50_PAIR_MS,
        config='A:\\Z50\\ISODBL.ON',
    )
    info['starlight'] = dict(
        hook=hex(Z50_STAR_SITE), caller=hex(Z50_STAR_CALLER),
        request=hex(Z50_STAR_REQUEST), message=hex(Z50_STAR_MESSAGE),
        mode_word=hex(star_mode_addr), tv192=list(Z50_STAR_TV),
        config='A:\\Z50\\STAR.ON',
    )
    info['net_priority'] = dict(
        state_addr=hex(pri_state_addr), tick_addr=hex(pri_tick_slot),
        td_ref_dsname=hex(Z50_TD_REF_DSNAME), tk_chg_pri=hex(Z50_TK_CHG_PRI),
        tasks=len(Z50_NET_TASKS), config='A:\\Z50\\NETPR.ON',
    )
    info['af_priority'] = dict(
        state_addr=hex(pri_state_addr), tick_addr=hex(pri_tick_slot),
        tasks=[t[0].decode() for t in Z50_AF_TASKS],
        config='A:\\Z50\\AFPRI.ON',
    )
    info['shutter_sound'] = dict(
        cfg_site=hex(Z50_SS_CFG_SITE), data_fn=hex(Z50_SS_DATA_FN), shot_hook=hex(Z50_SS_SHOT_SITE),
        audio_state=hex(Z50_AUDIO_STATE), audio_busy_byte=hex(Z50_AUDIO_BUSY_BYTE),
        audio_cfg=hex(Z50_AUDIO_CFG), pcm_play=hex(Z50_PCM_PLAY),
        audio_send_cmd=hex(Z50_AUDIO_SEND_CMD), audio_cb=hex(Z50_AUDIO_CB),
        audio_stop=hex(Z50_AUDIO_STOP), state_addr=hex(ss_state_addr),
        core_base=hex(ss_base), core_size=len(ss_code),
        entry_offsets=dict(validate='0x0', convert='0x4', load='0x8', trigger='0xc',
                           complete='0x10', cfg='0x14', data='0x18', shot='0x1c'),
        format='canonical 44B WAV header, 8 kHz mono 16-bit LE PCM (46..17,324 B, <=1.08s)',
        volume_codes='1=100%, 2=150%, 3=200%, 4=25%, 5=50%, 6=75%',
        config='A:\\Z50\\SHUTTER.ON + A:\\Z50\\SHUTTER.WAV',
        note='Gated explicitly by SHUTTER.ON (Z30 silent key 0x188C absent on Z50); recommend silent mode ON.',
    )
    info['track_recover'] = dict(
        hook=hex(Z50_TR_SITE), stub=hex(tr_stub_addr), stub_size=len(tr_stub_code),
        matcher=hex(Z50_TR_MATCHER), resume=hex(Z50_TR_RESUME),
        work=hex(Z50_TR_WORK), status=hex(Z50_TR_STATUS), init=hex(Z50_TR_INIT),
        centre=hex(Z50_TR_CENTRE), output=hex(Z50_TR_OUTPUT), weak=hex(Z50_TR_WEAK),
        rect=hex(Z50_TR_RECT), view=hex(Z50_VIEW_KIND), ms_clock=hex(Z50_MS_CLOCK),
        state_addr=hex(tr_state_addr), config='A:\\Z50\\TRKREC.ON',
    )
    info['init'] = dict(offset=hex(init_fn - plan.tail_base), address=hex(init_fn))

    return plan, info


def find_relocs(base_bytes: bytes, check_bases: list[bytes]) -> list[tuple[int, int]]:
    """Discover ABS32 and MOVT relocations by comparing 3 independent 64 KiB-aligned builds."""
    b0 = base_bytes
    b1, b2 = check_bases
    _require(len(b0) == len(b1) == len(b2), 'Tail size changed across link bases!')
    d1 = wl_card.CHECK_BASES[0] - wl_card.LINK_BASE
    d2 = wl_card.CHECK_BASES[1] - wl_card.LINK_BASE
    relocs = []
    i = 0
    while i < len(b0):
        if b0[i:i + 2] != b1[i:i + 2]:
            # Check ABS32 at i (or starting at i - 2 when low 16 bits are unchanged because of 64 KiB alignment!)
            for cand in (i, i - 2):
                if cand >= 0 and cand % 2 == 0 and cand + 4 <= len(b0):
                    w0 = struct.unpack_from('<I', b0, cand)[0]
                    w1 = struct.unpack_from('<I', b1, cand)[0]
                    w2 = struct.unpack_from('<I', b2, cand)[0]
                    if ((w1 - w0) & 0xFFFFFFFF) == d1 and ((w2 - w0) & 0xFFFFFFFF) == d2:
                        if (cand, wl_card.ABS32) not in relocs:
                            relocs.append((cand, wl_card.ABS32))
                        i = cand + 4
                        break
            else:
                # Check Thumb-2 MOVT starting at i (4 bytes, halfword aligned)
                if i % 2 == 0 and i + 4 <= len(b0):
                    def _decode_movt(buf, off):
                        hw1, hw2 = struct.unpack_from('<HH', buf, off)
                        if (hw1 & 0xFBF0) != 0xF2C0:
                            return None
                        return ((hw1 & 0xF) << 12) | (((hw1 >> 10) & 1) << 11) | (((hw2 >> 12) & 7) << 8) | (hw2 & 0xFF)
                    m0, m1, m2 = _decode_movt(b0, i), _decode_movt(b1, i), _decode_movt(b2, i)
                    if m0 is not None and m1 is not None and m2 is not None:
                        if ((m1 - m0) & 0xFFFF) == (d1 >> 16) and ((m2 - m0) & 0xFFFF) == (d2 >> 16):
                            relocs.append((i, wl_card.MOVT))
                            i += 4
                            continue
                raise ValueError(f'Unrecognized base-dependent bytes at tail+{i:#x}: {b0[i:i+4].hex()} vs {b1[i:i+4].hex()}')
            continue
        i += 2
    return relocs


def build_card_patch(image: Z50StockImage, profile, resident_id: int) -> tuple[bytes, dict]:
    """Build WLCP Format 2 Z50/WL.PATCH with 3-base relocation proof."""
    p0, info = _assemble_z50_features(image, profile, wl_card.LINK_BASE)
    p1, _ = _assemble_z50_features(image, profile, wl_card.CHECK_BASES[0])
    p2, _ = _assemble_z50_features(image, profile, wl_card.CHECK_BASES[1])

    tail0 = bytes(p0.tail)
    tail1 = bytes(p1.tail)
    tail2 = bytes(p2.tail)
    _require(len(tail0) % 4 == 0, f'Tail size {len(tail0)} is not 4-byte aligned')
    tail_relocs = find_relocs(tail0, [tail1, tail2])

    # Prove relocation reproduces p2 byte-for-byte!
    def _apply_relocs(buf: bytes, rels: list[tuple[int, int]], delta: int) -> bytes:
        out = bytearray(buf)
        for off, kind in rels:
            if kind == wl_card.ABS32:
                w = (struct.unpack_from('<I', out, off)[0] + delta) & 0xFFFFFFFF
                struct.pack_into('<I', out, off, w)
            else:
                h1, h2 = struct.unpack_from('<HH', out, off)
                val = ((h1 & 0xF) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xFF)
                val = (val + (delta >> 16)) & 0xFFFF
                h1 = (h1 & ~0x040F) | (((val >> 11) & 1) << 10) | ((val >> 12) & 0xF)
                h2 = (h2 & ~0x70FF) | (((val >> 8) & 7) << 12) | (val & 0xFF)
                struct.pack_into('<HH', out, off, h1, h2)
        return bytes(out)

    _require(_apply_relocs(tail0, tail_relocs, wl_card.CHECK_BASES[1] - wl_card.LINK_BASE) == tail2,
             '3-base TAIL relocation check FAILED!')

    # Collect edits & per-edit relocations
    card_edits = []
    for (a0, exp0, r0, nm), (_, _, r1, _), (_, _, r2, _) in zip(p0.edits, p1.edits, p2.edits):
        erels = []
        if r0 != r1:
            # Find aligned 4B slots inside replacement (only ABS32 expected in jumps/literals)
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

    # Pack WLCP Format 2 body (TAIL, RELOCS, EDITS)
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

    body = (
        _sec(wl_card.TAIL, wl_card.REQUIRED, tail0)
        + _sec(wl_card.RELOCS, wl_card.REQUIRED, rel_payload)
        + _sec(wl_card.EDITS, wl_card.REQUIRED, bytes(edits_buf))
    )
    init_offs = list(getattr(p0, 'init_offsets', ()))
    if init_offs:
        body += _sec(wl_card.INIT, wl_card.REQUIRED, struct.pack(f'<{len(init_offs)}I', *init_offs))
    crc32 = zlib.crc32(body) & 0xFFFFFFFF
    header = wl_card.HEADER.pack(wl_card.MAGIC, wl_card.FORMAT, resident_id, wl_card.LINK_BASE, len(body), crc32)
    blob = header + body

    meta = dict(
        file='Z50/WL.PATCH',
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
    return blob, meta


def main() -> int:
    print('=== Building Nikon Z50 C 2.60 SD-Card Kit ===')
    eg_raw = Z50_EG_PATH.read_bytes()
    image = Z50StockImage(eg_raw)
    profile = _z50_complete_loader_profile()

    # Safety check: explicit build errors (not assert, which disappears under python -O).
    validate_loader_cell(image, eg_raw, profile.data['loader_cell'])

    eg_out, res_report = build_resident_eg(image, profile)
    rid = int(res_report['resident_id'], 16)
    patch_blob, patch_meta = build_card_patch(image, profile, rid)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / 'Z50').mkdir(parents=True, exist_ok=True)
    (OUT_DIR / 'EG163026.BIN').write_bytes(eg_out)
    (OUT_DIR / 'EG163026.json').write_text(json.dumps(res_report, indent=2), encoding='utf-8')
    (OUT_DIR / 'Z50' / 'WL.PATCH').write_bytes(patch_blob)
    (OUT_DIR / 'Z50' / 'WL.PATCH.json').write_text(json.dumps(patch_meta, indent=2), encoding='utf-8')

    print(f'  EG163026.BIN   : {len(eg_out):,} bytes (+{len(eg_out)-len(eg_raw):,} vs stock), CRC-16 OK, sha256={res_report["output_sha256"][:16]}...')
    print(f'  resident_id    : {res_report["resident_id"]}')
    print(f'  Z50/WL.PATCH   : {len(patch_blob):,} bytes, tail={patch_meta["tail_size"]}B, relocs={patch_meta["tail_relocs"]}, edits={patch_meta["edits_count"]}, 3-base verified!')
    print(f'  Included       : {", ".join(patch_meta["features"].keys())}')
    print(f'  Output dir     : {OUT_DIR}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
