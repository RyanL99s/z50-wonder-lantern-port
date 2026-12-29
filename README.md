# Unofficial Nikon Z50 (C 2.60) Wonder Lantern Port — WIP (Simulation Only)

**English** | [简体中文](README.zh-CN.md)

> **WARNING: UNTESTED ON PHYSICAL NIKON Z50 HARDWARE — BRICK RISK!**
>
> All 16 implemented features pass **84 / 84 offline Unicorn ARMv7 simulation tests**, 3-base relocation checks, CRC-16 checks, and reverse-restore checks, **but this port has NOT been flashed to or tested on a physical Nikon Z50 camera.**
>
> **Do NOT flash this on a primary camera.** This repository is published specifically to request **static code review and hardware safety feedback** from experienced Nikon / Wonder Lantern reverse engineers.
>
> **No Nikon firmware binaries are included.** You must supply your own official `Z_50_0260.bin` (and `Z_30_0120.bin` if running the cross-firmware scanner).
>
> This is an **unofficial community WIP port**, NOT an official Wonder Lantern release. Licensed under the [Wonder Lantern Community License](LICENSE) (free, source-available, no Nikon firmware rights).

---

## Status Summary (16 / 37 Implemented, 84 / 84 Unicorn Tests Passed)

| # | Feature | Control | Status |
| :---: | :--- | :--- | :--- |
| 1 | `bitrate-slowmo-uncap` | Always on (`0x106459CC`, 512/512B match) | Unicorn PASS (all 8 HIGH rows; **4K capped 168/144 Mbps < 180 Mbps** per `n510z/z50-firmware-re`) |
| 2 | `wifi-5ghz` | Always on (`0x112B6D0C` -> RAM copy) | Unicorn PASS (22 valid `US/-1`, 11 Z50 reserved slots intact) |
| 3 | `video-rot` | Always on (`0x102C4EDA` / `0x102C42FA`) | Unicorn PASS (poses 0/1/2/3) |
| 4 | `mtp-fast` | Always on (`0x1053C0DC`) | Unicorn PASS (object/folder/`count_only`) |
| 5 | `grid3x3` | Native `d8` toggle (`0x106627C2..0x1066280E`, 6×u16 `3→2`) | Unicorn PASS (data-only, matches camera-verified `Origami-Forever/nikon-z50-3x3-grid`) |
| 6 | `red-night` | `Z50/REDNIGHT.ON` (`1`/`2`/`3`) | Unicorn PASS (LCD scaled, non-LCD untouched) |
| 7 | `soft-focus` | `Z50/SOFT.ON` (`1`/`2`/`3`) | Unicorn PASS (`jpeg_encode` `0x100A9EBA`) |
| 8 | `photo-lut` | `Z50/LUT.BIN` (`WL3L` 17³ 3D LUT) | Unicorn PASS (NV16 & NV12 true 3D channel-swap) |
| 9 | `film-grain` | `Z50/GRAIN.ON` (`1`/`2`/`3`) | Unicorn PASS (midtone modulated; `Y=0`, `Y=255`, chroma intact) |
| 10 | `date-stamp` | `Z50/STAMP.ON` (`1`/`2`) | Unicorn PASS (`[r4+0x3AC]+0x2538`, invalid year rejected) |
| 11 | `iso-double-click` | `Z50/ISODBL.ON` (`1`) | Unicorn PASS (**photo-only `0x509`**, `UI_STATE == 0`; Z50 `SHOOT_STATE`/`LOCKED` not yet 1-of-1 matched) |
| 12 | `starlight` | `Z50/STAR.ON` (`1`/`2`/`3`) | Unicorn PASS (`0x1010D9C0`, stack-copy `Tv` override only) |
| 13 | `net-priority` | `Z50/NETPR.ON` (`1`/`2`) | Unicorn PASS (15 Wi-Fi/PTP tasks via `td_ref_dsname` `0x10035D3D` + `tk_chg_pri` `0x10035E48`) |
| 14 | `af-priority` | `Z50/AFPRI.ON` (`1`) | Unicorn PASS (`CONTAF` 24→15, `AF_AREA` 18→15 via same T-Kernel SVCs) |
| 15 | `shutter-sound` | `Z50/SHUTTER.ON` (`1`–`6`) + `Z50/SHUTTER.WAV` | Unicorn PASS (canonical 8 kHz mono 16-bit PCM WAV → 48 kHz stereo ×6, `0x1007322C`/`0x100734E6`/`0x10079292`, zero RAM when off; Z30 silent key `0x188C` absent on Z50 so gated by `SHUTTER.ON`) |
| 16 | `track-recover` | `Z50/TRKREC.ON` (`1`) | Unicorn PASS (holds `RECT`/`CENTRE`/`WORK+0x44`/`OUTPUT+0x204/0x208` on weak occlusion jump > box width + prev step @ `0x100C3076`, matcher `0x101066EA`; zero writes when off) |

### Not Yet Packaged (Zero-Guessing Policy)
- **Partially anchored (need remaining offsets or C-payload recompilation)**: `af-jump-confirm` (`SITE=0x10196BC0`, `DECISION=0xC1890318`, `TO_STEPS=0x101B14A5`, `LENS_FACTORS=0xC21A49C0` verified; `AF_MODE` & `HALF_PRESS` pending), `battery-percent` (4/4 draw hooks incl. `CLEAR 0x1045D3F2` + `BatteryCheckService` `0xC23582F0`/`0xC23582F4` located; numeric unit pending live confirmation), `focus-lock` (cmd `0x48` builder `0x1010244C` & `BUFFER 0x100CE68C` + `LensInfo_c` `0x101633CC..0x10163B1E` found; `DIST`/`POS`/`SERIAL` RAM & C-payload rebuild pending), `nef-compression` (1/6 sites verified at `0x101D0210`), `iso-double-click` movie `0xC08` + lock check.
- **Large multi-hook subsystems (need dedicated Ghidra reversing)**: `menu-framework`, `imenu-page2`, `portrait-ui`, `open-gate`, `oversampled-1080p`, `pre-capture`, `live-photo`, `3d-tracking`, `gyro-evr`, `aspect-profiles`, `af-tracker`, `custom-disp`, `photo-zebra`, `skin-soften`, `focal-length`, `af-frame-colour`, `subject-shield`.
- **Confirmed absent on Z50**: `m900` (`movw r0, #0x11a3`: 7 hits on Z30, **0 hits on Z50**).

---

## Specific Questions for Reviewers (Help Wanted!)

1. **Standalone `EG163026.BIN` updater checks (corrected — inside `EG`, not `EX`)**: `ex1630_021000.bi` (`524,290 B`, Cortex-M @ `0x08000000`) has **0** hits for `EG1630`/`BIN`/`CRC`/`Z_50`/`UPDATE`/`FLASH`. The real updater is inside `eg1630_026000.bi` (`0x113683F0`/`0x11368550` table lists `EX1630??.BIN`, `EG1630??.BIN`, `Z_50_???.BIN` with `movs r0, #1; bx lr` handlers at `0x101B7EA2`/`A6`/`AA`). Are there any hidden Gen 2 digest / signature checks elsewhere in the updater flow?
2. **EG Flash physical capacity**: Output `EG163026.BIN` is `31,409,130 B` (`0x1DF43EA`, +5,040 B vs stock `0x1DF303A`, stock fonts retained) — ~47 KiB below `0x1E00000` (30 MiB) and ~2.05 MiB below 32 MiB. Is that safely within Z50's EG flash partition limit?
3. **`loader_cell = 0xC19019F0` (audit caveat — see [HOOK_AND_LOADER_CELL_AUDIT.md](z50_c260_port/HOOK_AND_LOADER_CELL_AUDIT.md))**: `scatter[11]` ZI/BSS zero-fill (`0xC1901A00..0xC299156C`, DMA `0x1002C228` → `0x20070000`) begins `0x10` B **above** `0xC19019F0`, so boot zero-fill does not cover it. However, cross-checking Z30 shows `0xC1901600..0xC19019FF` is actually the `0x400`-byte `bodyvr` buffer (stubbed `0x1020703C` → `0x1020E03E: bx lr`, `0` static callers; Z30 parity `0xC18EC600`, next symbol `+0x408`). Should we move `loader_cell` to `0xC19015F0` (inside the `0xD8`-byte all-zero alignment gap `0xC1901528..0xC19015FF` between `th_brk` and `bodyvr`)? Left at `0xC19019F0` pending review to preserve the reproduced hash.
4. **Hook safety & ABI audit**: Please inspect `z50_c260_port/build_z50_card.py` — especially `starlight` (`0x1010D9C0`), `iso-double-click` (`0x102EFF4E`), `date-stamp` (`0x3AC + 0x2538`), and `net-priority`/`af-priority` (`TD_REF_DSNAME = 0x10035D3D`, `TK_CHG_PRI = 0x10035E48`).
5. **Remaining offsets**: Any known Z50 C 2.60 addresses for battery pack voltage (mV), lens status (`DIST`/`POS`/`SERIAL`), `SHOOT_STATE`/`LOCKED`, or `custom-disp` histogram draw site?

---

## Related Z50 C 2.60 Ecosystem & Recovery Reference

- **`n510z/z50-sd-mods`** (camera-verified on Z50 C 2.60): Open Gate `3840×2560 25p` / `3216×2160 30p`, 17 photo & video hardware/ISP LUTs, 10 custom SD menu slots, and 10 NKA apps. Our port focuses on the **complementary Wonder Lantern features** not listed there (`wifi-5ghz`, `video-rot`, `mtp-fast`, `bitrate-slowmo-uncap`, `red-night`, `soft-focus`, `film-grain`, `date-stamp`, `iso-double-click`, `starlight`, `net-priority`, `af-priority`, `shutter-sound`, plus native `d8` 6-byte `grid3x3`).
- **`n510z/z50-sapp`** (recovery research): Documents Z50's SAPP service SD-boot gate (**hold Playback + MENU + OK *before* inserting the battery**; gate confirmed on a healthy Z50, NOR rescuer script not yet implemented/tested on a real brick).

---

## Cross-Machine Reproducibility & External Verification

| Artifact / Symbol | Verified Value | Verified By |
| :--- | :--- | :--- |
| `EG163026.BIN` (`31,409,130 B`) | `e1d34164c84c958812ea186de626e7d07df4de08b18aeca68f5454c00f0811b4` | Local (Py 3.14) + `@Ryzonyx` (Py 3.12, `Fenestra#22`) |
| `Z50/WL.PATCH` (`8,216 B`) | `c19d94cfd6d8a2454bac4d7e03038914847582ab1db453bd2ada417ea61f192d` | Local (`check_repro.py`, 84/84 Unicorn, 0 warnings) |
| Core natives (`memcpy`, `bzero`, `memcpy_arm`, `cache_*`) | `0x10172FB4`, `0x10173018`, `0x1017306C`, `0x101DB010/4C/80` | Exact match with `n510z/z50-firmware-re` `symbols.json` |
| T-Kernel SVCs (`tk_chg_pri`, `td_ref_dsname`) | `0x10035E48` (`0x80090200`), `0x10035D3C` (`0x802E0300`) | Exact match with `n510z/z50-firmware-re` `z50-svc.json` |
| Physical SAPP read-only probe (`0` NOR writes) | Boot 128K `0x0FD0999D`, 256K `0x7EAD26AD`, MAIN `0x8921510D` (`12.47 s`) | Physical Z50 C 2.60 (64 GB exFAT SDXC works natively; trailing 2B CRC-16 left `0xFFFF` in NOR) |

---

## Local Build & Unicorn Simulation Reproduction

Prerequisites: Python 3.11+ (`pip install -r requirements.txt`), plus a sibling checkout of `wonder-lantern-z30-main` and your own unpacked official firmwares:
- `Z_50_0260.bin` (SHA-256: `69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49`) → `firmware/z50_unpacked/eg1630_026000.bi`
- `Z_30_0120.bin` (SHA-256: `1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a`) → `firmware/z30_unpacked/eg2090_0120a0.bi`

```powershell
# 1. Verify CameraProfile anchors (0 byte/hash/anchor errors)
python z50_c260_port/verify_z50_profile.py

# 2. Build local EG163026.BIN + Z50/WL.PATCH (3-base relocation proof + CRC-16 + reverse-restore)
python z50_c260_port/build_z50_card.py

# 3. Verify exact reproducible hashes, hygiene, and safety invariants (<180 Mbps, native d8 grid)
python z50_c260_port/check_repro.py

# 4. Run all 84 Unicorn ARMv7 end-to-end simulation tests
python z50_c260_port/test_z50_card_unicorn.py

# 5. Optional: test / convert any Adobe .cube 3D LUT to 17x17x17 WL3L format (Z50/LUT.BIN)
python z50_c260_port/cube_to_z50_lut.py --self-test
python z50_c260_port/cube_to_z50_lut.py your_look.cube output/z50_card/Z50/LUT.BIN
```

---

## 中文简要说明

- **状态**：16 项功能已移植并通过 **84/84 Unicorn ARMv7 离线仿真**，**未经任何 Z50 真机验证，存在变砖风险**。
- **版权说明**：本仓库**不包含任何尼康原厂固件或二进制补丁**，请使用从尼康官网自行获取的 `Z_50_0260.bin` 在本地构建。
- **征集目标**：优先请熟悉 Z50 / Wonder Lantern 的开发者帮忙**静态审查**上述 5 个关键安全问题，确认无误后再考虑使用备用机按「`WL.SKIP` 底座 → 纯 `WL.PATCH` → 逐个 `.ON`」顺序验证。
