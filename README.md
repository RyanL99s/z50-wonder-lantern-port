# Unofficial Nikon Z50 (C 2.60) Wonder Lantern Port — WIP (Initial Hardware Verified)

**English** | [简体中文](README.zh-CN.md)

> **WARNING: EARLY WIP — BRICK RISK STILL EXISTS!**
>
> `EG163026.BIN` (`31,409,130 B`, `loader_cell=0xC19015F0`, `Z50_FS_OK=0x04390080`) has been **flashed and booted on ONE physical Nikon Z50 (C 2.60)** (`S=0F` safe mode and `S=01` patch load). Pass 5 `jpeg_encode` optimization (`GRAIN.ON=3 + STAMP.ON=1`: `5,352 ms → 739 ms`, **7.24×**) and the native `0x1209` 8th-tab menu (`0ab13223`) have been tested on hardware; the latest `review` fixes (dedup guard `[sp,#112]`, AAPCS 8-byte stack alignment, clock-mixed grain seed, blank-tab & reboot `WL.CFG` reload fixes, `LUT.BIN` free-on-error, odd NV12 chroma fix) are **offline-verified only and awaiting hardware retest**. **Hardware testing is still early and limited to a single unit — brick risk is NOT 0%.**
>
> **Do NOT flash this on a primary camera.** Static code review and additional hardware safety feedback from experienced Nikon / Wonder Lantern reverse engineers are still welcome.
>
> **No Nikon firmware binaries are included.** You must supply your own official `Z_50_0260.bin` (and `Z_30_0120.bin` if running the cross-firmware scanner).
>
> This is an **unofficial community WIP port**, NOT an official Wonder Lantern release. Licensed under the [Wonder Lantern Community License](LICENSE) (free, source-available, no Nikon firmware rights).

---

## Status Summary (16 / 37 Packaged + Experimental zh-Hans 8th-Tab Menu, 112 / 112 Card + 43 / 43 Menu Unicorn Tests)

“Packaged” does not mean hardware-verified. Eight features passed on one camera (`bitrate-slowmo-uncap`, `video-rot`, `grid3x3`, `red-night`, `soft-focus` up to ~34% highlights, `film-grain` Pass 5, `date-stamp` mode 1, `starlight` mode 2); others are partial, did not trigger, or are not yet tested on hardware.

| # | Feature | Control | Status |
| :---: | :--- | :--- | :--- |
| 1 | `bitrate-slowmo-uncap` | Always on (`0x106459CC`, 512/512B match) | **HW PASS** (`DSC_1495.MOV` 4K 29.97p: `143,417 kbps` video / `144,886 kbps` total; capped `< 180 Mbps`) |
| 2 | `wifi-5ghz` | Always on (`0x112B6D0C` -> RAM copy) | **HW Partial** (connects; phone shows Wi-Fi 3 / 2.4 GHz — upstream only edits country request table; 34 slots = slot 0 null + 22 valid + 11 reserved) |
| 3 | `video-rot` | Always on (`0x102C4EDA` / `0x102C42FA`) | **HW PASS** (portrait video auto-orients portrait on PC) |
| 4 | `mtp-fast` | Always on (`0x1053C0DC`) | Unicorn PASS (not yet HW tested) |
| 5 | `grid3x3` | Native `d8` toggle (`0x106627C2..0x1066280E`, 6×u16 `3→2`) | **HW PASS** (native `d8` shows 3×3 grid) |
| 6 | `red-night` | `Z50/REDNIGHT.ON` (`1`/`2`/`3`) | **HW PASS (`2`, `2f07a97c`)**: pure dim red (`[sp,#152]`) + `rn_apply`/`rn_keepalive` **auto-restore on BOTH power-on and sleep/wake** (brief normal flash before first tick, no menu entry needed) |
| 7 | `soft-focus` | `Z50/SOFT.ON` (`1`/`2`/`3`) | **HW PASS (`62bbc235`, 1 camera up to `33.7%` highlights)**: unrolled register-resident 32 B burst + fused `film-grain` (`DSC_1559` `31.4%` bright `2 s`; `DSC_1563..1565` 3-shot burst `135.6 MB` zero freeze, `~2–3 s/shot` SD-write cadence; `>50%` full-sky scene not yet tested) |
| 8 | `photo-lut` | `Z50/LUT.BIN` or menu Row 5 (`LUT01..08.BIN`, `WL3L` 17³) | **HW Partial (`25928f89`/`2f07a97c`)**: `128 KiB` `32³` packed 9-bit delta-YUV + 32 B bursts + unrolled fast paths (`NV16` smooth `15.82 insns/px`, `lut_R=0.50`); **slot-switch color changes & cache coherency PASS, single shots save in `~3 s` (`DSC_1568..1587`, incl. B&W `uniqY=256`); known limit: `LUT + grain=3` burst can show playback then black-screen briefly (self-recovers after waiting or on restart, no battery pull needed; photos saved) — single-shot recommended when combining with grain**; also odd-width `c_stride == w` `odd1` path writes 1 byte past row end (`known-limit`, real Z50 frames are even-width) |
| 9 | `film-grain` | `Z50/GRAIN.ON` (`1`/`2`/`3`) | **HW PASS** (`GRAIN.ON=3 + STAMP.ON=1`: `739 ms`, **7.24×**; `ms_clock` PRNG seed confirmed distinct on HW: `DSC_1588` vs `DSC_1589` residual corr = **`-0.0179`**) |
| 10 | `date-stamp` | `Z50/STAMP.ON` (`1`/`2`) | **HW PASS (`1` & `2`)** (orange `'YY MM DD` & `'YY MM DD HH:MM` confirmed on HW, no double-stamp) |
| 11 | `iso-double-click` | `Z50/ISODBL.ON` (`1`) | **HW Did Not Trigger** (`(1, 0x20000000)` key mask unverified on Z50) |
| 12 | `starlight` | `Z50/STAR.ON` (`1`/`2`/`3`) | **HW PASS** (`2` = 1/8s: noticeably brighter, smooth & stable) |
| 13 | `net-priority` | `Z50/NETPR.ON` (`1`/`2`) | Unicorn PASS (not yet HW tested) |
| 14 | `af-priority` | `Z50/AFPRI.ON` (`1`) | Unicorn PASS (not yet HW tested) |
| 15 | `shutter-sound` | `Z50/SHUTTER.ON` (`1`–`6`) + `Z50/SHUTTER.WAV` | Unicorn PASS (not yet HW tested; Z30 silent key `0x188C` absent on Z50) |
| 16 | `track-recover` | `Z50/TRKREC.ON` (`1`) | Unicorn PASS (not yet HW tested) |
| + | `menu-min` (experimental) | `z50_menu_min.py` (`output/z50_card_menu_test/`, 6 rows, Simplified Chinese Route 1, `WLC2` 12 B `WL.CFG`) | **HW PASS (6-row UX + text-bleed recheck PASS)**: zh-Hans displays, wake-red auto-restores, physical `OK` (`key=0x1B -> 0x270`) saves `WL.CFG` without cycling, **6-row Setup & Playback text-bleed recheck PASS** (maintainer confirmed `2027-01-01`), LUT slot-switch color changes PASS (`load_lut_slot` now clears `lut_yuv_ptr` + `dmb ish` around in-place re-expand) |

### Recent Critical Fixes (2026-12-29 – 2026-12-31)
- **`jp_process` dedup guard clobber (`review` #2)**: Expanded frame `sub sp, #112` → `sub sp, #120` (160 B total with 40 B push, 8-byte aligned) and moved the dedup-active guard from `[sp,#60]` (overwritten by LUT PRNG and 15 B `STAMP=2` text) to **`[sp,#112]`**; added LUT+grain and `STAMP=2` dedup regression tests.
- **AAPCS 8-byte stack alignment (`review` #2)**: Fixed misaligned `push`/`sub sp` sites in `build_z50_card.py` (`jpeg_asm_src`, `jp_process`, `jp_cache_rows`, `jp_cache_band`, `jp_cache_band_c`, `pri_tick`, `pt_apply_tbl`, `ss_cfg`) and `z50_menu_min.py` (`load_cfg`, `save_cfg`, `cycle_row`, `route_stub`).
- **Grain seed, `LUT.BIN` leak, odd NV12, `STAMP=2` bounds & `-O` checks**: Mixed `Z50_JP_MS_CLOCK` (`0xC18FFFF0`) into grain PRNG seeds; freed `14,747 B` buffer on invalid/short `LUT.BIN` (`lut_rd` uses `cmp/bhs`); validated hour (`0..23`) and minute (`0..59`) in `STAMP=2` before indexing `FONT_5X7`; fixed odd-dimension NV12 chroma averaging (`has_x1 + has_y1`); replaced all 8 remaining `assert`s in `build_z50_card.py` with explicit `_require()` (`ValueError`); added `.cube` `DOMAIN_MIN`/`DOMAIN_MAX` normalization in `cube_to_z50_lut.py`; closed leftover handles on `Z50_OPEN` failure; fixed `Z50Sim._fd_write` mock ABI (`*r3`).
- **Earlier baseline fixes (2026-12-29)**: `Z50_FS_OK = 0x04390080` (`130` hits vs Z30's `0x04370080`), `Z50_LOADER_CELL = 0xC19015F0` (`0xD8` B alignment gap between `th_brk` and `bodyvr`), `jpeg_encode @ 0x100A9EBA` `[r0]` dereference (`desc**`).
- **`menu-framework` & experimental 8th-tab menu (Simplified Chinese, Route 1)**: Mapped in [z50_menu_anchors.py](z50_c260_port/z50_menu_anchors.py) / [MENU_FRAMEWORK_Z50_ANCHORS.md](z50_c260_port/MENU_FRAMEWORK_Z50_ANCHORS.md); implemented in [z50_menu_min.py](z50_c260_port/z50_menu_min.py) (removed broken `ROW_RENDER` hook; keeps `0x1209` so value widgets are created; writes UTF-16LE via `TEXT_UTF16_FN` `0x104136B4` style `0x75` + runtime `font[2]` override @ `0xC201EF28` with build-time `hif` glyph/length checks; wraps `root_cb[0]` to refresh slots and bind title `0x944` / labels / values to kind `3` via `WIDGET_BIND` `0x10412E3E` `0→3`; adds `TEXT_SLOTS_RAM` NULL guards, deferred `cfg_loaded` `0→1/2` retry, and `EV_MENU_BACK` `save_cfg` dirty retry; always zh-Hans without `0x1400` language detection yet).

### Not Yet Packaged (Zero-Guessing Policy)
- **Partially anchored (need remaining offsets or C-payload recompilation)**: `af-jump-confirm` (`SITE=0x10196BC0`, `DECISION=0xC1890318`, `TO_STEPS=0x101B14A5`, `LENS_FACTORS=0xC21A49C0` verified; `AF_MODE` & `HALF_PRESS` pending), `battery-percent` (4/4 draw hooks incl. `CLEAR 0x1045D3F2` + `BatteryCheckService` `0xC23582F0`/`0xC23582F4` located; numeric unit pending live confirmation), `focus-lock` (cmd `0x48` builder `0x1010244C` & `BUFFER 0x100CE68C` + `LensInfo_c` `0x101633CC..0x10163B1E` found; `DIST`/`POS`/`SERIAL` RAM & C-payload rebuild pending), `nef-compression` (1/6 sites verified at `0x101D0210`), `iso-double-click` movie `0xC08` + lock check.
- **Large multi-hook subsystems (need dedicated Ghidra reversing)**: `imenu-page2`, `portrait-ui`, `open-gate`, `oversampled-1080p`, `pre-capture`, `live-photo`, `3d-tracking`, `gyro-evr`, `aspect-profiles`, `af-tracker`, `custom-disp`, `photo-zebra`, `skin-soften`, `focal-length`, `af-frame-colour`, `subject-shield`.
- **Confirmed absent on Z50**: `m900` (`movw r0, #0x11a3`: 7 hits on Z30, **0 hits on Z50**).

---

## Specific Questions for Reviewers (Help Wanted!)

1. **Standalone `EG163026.BIN` updater checks (corrected — inside `EG`, not `EX`)**: `ex1630_021000.bi` (`524,290 B`, Cortex-M @ `0x08000000`) has **0** hits for `EG1630`/`BIN`/`CRC`/`Z_50`/`UPDATE`/`FLASH`. The real updater is inside `eg1630_026000.bi` (`0x11368550`, 16 B stride: `EX1630??.BIN` → `0x101B7EA7`, `EG1630??.BIN` → `0x101B7EA3`, `Z_50_???.BIN` → `0x0`, `_TPT01??.BIN` → `0x101B7EAB`; each non-null handler is `movs r0, #1; bx lr`). Are there any hidden Gen 2 digest / signature checks elsewhere in the updater flow?
2. **EG Flash physical capacity headroom**: Output `EG163026.BIN` is `31,409,130 B` (`0x1DF43EA`, +5,040 B vs stock `0x1DF303A`, stock fonts retained) — ~47 KiB below `0x1E00000` (30 MiB) and ~2.05 MiB below 32 MiB. One physical Z50 accepted and booted `0x1DF43EA`, but what is the true EG flash partition ceiling?
3. **`loader_cell` migrated `0xC19019F0` → `0xC19015F0` (see [HOOK_AND_LOADER_CELL_AUDIT.md](z50_c260_port/HOOK_AND_LOADER_CELL_AUDIT.md))**: Moved out of `bodyvr + 0x3F0` into the `0xD8`-byte all-zero alignment gap `0xC1901528..0xC19015FF` between `th_brk` and `bodyvr` (`0` static references, `0x410` B below `scatter[11]` ZI start `0xC1901A00`). Booted cleanly on hardware (`S=0F` / `S=01`).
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
| `EG163026.BIN` (`31,409,130 B`, `loader_cell=0xC19015F0`, `Z50_FS_OK=0x04390080`, `resident_id=0x5e0aec7f`) | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Local `check_repro.py` + **1× physical Z50 C 2.60 (`S=0F` / `S=01`)** *(previous `0xC19019F0`/`0x04370080` build `e1d34164...` pinned in audit doc, reproduced on `Fenestra#22`)* |
| `Z50/WL.PATCH` (`20,472 B`, `tail=19,436 B`, `relocs=77`, `edits=27`, `init=1`, `body_crc32=0x388fac5e`, `resident_id=0x5e0aec7f`) | `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc` | Local `check_repro.py` (**116/116** card + **5/5** dual-core `par_for` Unicorn under `python -O`; includes `battery-percent` @ `0x1045B720` / `0xC2357E60` with build-time byte checks — voltage estimate ~±10% mid-curve, updates/displays after half-press AF sampling) |
| Experimental menu `Z50/WL.PATCH` (`31,300 B`, `tail=29,004 B`, `relocs=334`, `edits=36`, `init=2`, `body_crc32=0xf345cb7e`, zh-Hans Route 1, 6 rows + Z30-style shared `PICKER_PAGE` `0x3B1` + `PICKER_CTRL_FLAGS=0x3009` + `ICON_SETS[7]`) | `b4ea60b4105f9fa1237d7352b18f62c57b76ba73b7edfaa307cde5bf30b664ae` | Local `check_repro.py` + `test_z50_menu_unicorn.py` (**51/51** Unicorn; `picker_bind_widgets` bounded to `min(count,8)`, `rt_open_pk` bounds-checked, 32 B zero layout terminators on `root_layout`/`picker_layout`, `picker_active_cell` guards `root_cb0_wrap` against `PAGE_SHOW_REDRAW @ 0x1041C992` clobbering `TITLE_SLOT 280`, `263..279` & `0x12D4..0x12DC` 0 hits in 28 B menu control structs). **HW verified**: `PICKER_PAGE` return restores `TAB_BAR`, `ROOT_PAGE` `Left` returns to `TAB_BAR`, `ICON_SETS[7]` dark native icon, `battery-percent` after half-press AF, `8:夜景` page 2 rendering (`0x3009`), Cancel/OK/MENU exit/Setup+Playback+Shooting text-bleed check. **HW pending**: subpage top title showing row label instead of `微光插件` (fixed by layout terminator + `picker_active_cell` guard) |
| Core natives (`memcpy`, `bzero`, `memcpy_arm`, `cache_*`) | `0x10172FB4`, `0x10173018`, `0x1017306C`, `0x101DB010/4C/80` | Exact match with `n510z/z50-firmware-re` `symbols.json` |
| T-Kernel SVCs (`tk_chg_pri`, `td_ref_dsname`) | `0x10035E48` (`0x80090200`), `0x10035D3C` (`0x802E0300`) | Exact match with `n510z/z50-firmware-re` `z50-svc.json` |
| Physical SAPP read-only probe (`0` NOR writes) | Boot 128K `0x0FD0999D`, 256K `0x7EAD26AD`, MAIN `0x8921510D` (`12.47 s`) | Physical Z50 C 2.60 (64 GB exFAT SDXC works natively; trailing 2B CRC-16 left `0xFFFF` in NOR) |

---

## Local Build & Unicorn Simulation Reproduction

> **CI scope:** GitHub Actions (`main` + `review`) runs Python syntax checks, source-hygiene checks, and the `.cube` converter self-test. The Unicorn suites (`116/116` card + `51/51` menu + `5/5` dual-core `par_for`) and the firmware build require locally supplied official firmware and are **not** run in CI; those results are local verification, reproducible via the steps below. Note that `check_repro.py` prints `[WARN]` and skips the upstream-pin and experimental menu-hash checks if those local directories/outputs are absent.

Prerequisites: Python 3.11+ (`pip install -r requirements.txt`), plus a sibling checkout of `wonder-lantern-z30-main` and your own unpacked official firmwares:
- `Z_50_0260.bin` (SHA-256: `69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49`) → `firmware/z50_unpacked/eg1630_026000.bi`
- `Z_30_0120.bin` (SHA-256: `1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a`) → `firmware/z30_unpacked/eg2090_0120a0.bi`

```powershell
# 1. Verify CameraProfile anchors (0 byte/hash/anchor errors)
python z50_c260_port/verify_z50_profile.py

# 2. Build local EG163026.BIN + Z50/WL.PATCH (also safe under python -O)
python -O z50_c260_port/build_z50_card.py

# 3. Verify exact reproducible hashes, hygiene, and safety invariants (<180 Mbps, native d8 grid)
python z50_c260_port/check_repro.py

# 4. Run all 116 card + 51 menu + 5 dual-core par_for Unicorn ARMv7 end-to-end simulation tests
python -O z50_c260_port/test_z50_card_unicorn.py
python -O z50_c260_port/z50_menu_min.py
python -O z50_c260_port/test_z50_menu_unicorn.py
python -O z50_c260_port/test_z50_parallel_unicorn.py

# 5. Optional: test / convert any Adobe .cube 3D LUT to 17x17x17 WL3L format (Z50/LUT.BIN)
python z50_c260_port/cube_to_z50_lut.py --self-test
python z50_c260_port/cube_to_z50_lut.py your_look.cube output/z50_card/Z50/LUT.BIN
```

---

## 中文简要说明

- **状态**：已修复 `Z50_FS_OK=0x04390080`、`loader_cell=0xC19015F0`、`jpeg_encode [r0]` 解引用、去重守卫 `[sp,#60]→[sp,#112]`、`STAMP=2` 时/分越界校验、全量 AAPCS 8 字节栈对齐、`red-night` `[sp,#184]→[sp,#152]` 及开机/休眠唤醒自动恢复、`photo-lut` 预展开 `32³` delta-YUV9 + 32 B 突发 + `par_for` 双核并行（`step=32`、`PLD #128`，含独立 `film-grain` 双核化与 `par_stats` 遥测）及 `lut_keepalive` 自动重试；新增 `battery-percent`（`0x1045B720` / `0xC2357E60`，已加构建字节校验与 4 项 Unicorn 测试；电压估算值中段误差约 ±10%，半按快门采样后显示/更新）；实验性第 8 标签菜单已升级为 Z30 同款共享选择子页 `PICKER_PAGE (0x3B1)` + `PICKER_CTRL_FLAGS=0x3009` + `ICON_SETS[7]`，本地通过 **`116/116` 主补丁 + `51/51` 菜单 + `5/5` 双核 `par_for` Unicorn（`python -O`）**。**真机已测**：二级返回恢复左栏、根页左键退回标签栏、`ICON_SETS[7]` 深色原厂图标、电量半按显示、`8:夜景` 翻页渲染（`0x3009`）、取消/提交/MENU 退出与 Setup/回放/拍摄无串字；**待补真机测**：子页顶部标题显示对应行名（已补 `root_layout`/`picker_layout` 32 B 终止符与 `picker_active_cell` 防止 `0x1041C992` 父页回调覆盖 `TITLE_SLOT 280`）。**仍属早期 WIP，不能保证 0% 变砖风险。**
- **版权说明**：本仓库**不包含任何尼康原厂固件或二进制补丁**，请使用从尼康官网自行获取的 `Z_50_0260.bin` 在本地构建。
- **后续计划**：进一步优化 `photo-lut`（压低 `3–4 s` 出图延迟）、真机复测 `red-night` `[sp,#152]` 与 `STAMP=2`，并继续排查 `ISODBL.ON` 键掩码。
