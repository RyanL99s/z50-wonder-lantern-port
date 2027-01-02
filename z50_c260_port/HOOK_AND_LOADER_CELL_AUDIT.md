# Nikon Z50 (C 2.60) `loader_cell` & Hook Audit

> **Status: Real-hardware smoke-tested on a physical Nikon Z50 (C 2.60) — core loader (`S=0F` / `S=01`) and selected features verified, NOT brick-risk-free.**
>
> Created in response to `@RealCaCl2`'s review questions on [WonderLantern/wonder-lantern-z30#154](https://github.com/WonderLantern/wonder-lantern-z30/issues/154#issuecomment-8154849555).
> All values below were extracted directly from unmodified official `eg1630_026000.bi` (`SHA-256: 57e834fac8f921c18c99abe0b1469edbaca71cb1957794bb9f138bd223d30fc1`), `EG163026.json`, and `Z50/WL.PATCH`.

---

## 1. `loader_cell` (`0xC19019F0` → `0xC19015F0`) — Scatter, Zero-Fill, and Later-Owner Audit

### 1.1 Scatter table (`0x10034000`, 18 descriptors)

Standard Thumb-2 copy/zero helpers:
- `0x1002006C`: `__scatterload_copy` (copies `len` bytes from `src` to `dst`)
- `0x10020088`: `__scatterload_zeroinit` (zeroes `len` bytes at `dst`)

Only the entries touching or adjacent to `0xC1800000..0xC29E1000` are shown below:

| Index | Kind | `dst` range | `len` | `src` | Covers old `0xC19019F0` / new `0xC19015F0`? |
| :---: | :---: | :--- | :--- | :--- | :---: |
| `scatter[0]` | `COPY` | `0xC1800000..0xC1901A00` | `0x101A00` | `0x11D0D614` | **Yes** (both initially `0x00000000`) |
| `scatter[11]` | `ZERO` | `0xC1901A00..0xC299156C` | `0x108FB6C` | `0x11E0F040` | **No** (`0x10` B above old `0xC19019F0`; `0x410` B above new `0xC19015F0`) |
| `scatter[1]` | `COPY` | `0xC29E0000..0xC29E0E4C` | `0xE4C` | `0x11E0F040` | No |
| `scatter[2]` | `COPY` | `0xC9200000..0xC9203178` | `0x3178` | `0x11E0FEC0` | No |
| `scatter[12]` | `ZERO` | `0xC9203178..0xC95C9000` | `0x3C5E88` | `0x11E13038` | No |

All remaining entries (`scatter[3..10]`, `scatter[13..17]`) target `0x04008FE0`, `0x80000000..0xBFFA1600`, and `0xCCB00000..0xFF8EB400`.

### 1.2 Boot DMA zero-fill (`0x1002BE5C` → `0x1002C228`)

Boot code at `0x1002BE5C..0x1002BE64` calls `0x1002C228(r0=0xC1901A00, r1=0x108FB6C)` (literals at `0x1002C004` and `0x1002C008`), programming the hardware block at `0x20070000` with base `r0 = 0xC1901A00` and length rounded up to `0x4000` units (`(r1 + 0x3FFF) >> 14`). It does **not** touch addresses below `0xC1901A00`.

### 1.3 Reference & ownership map of `0xC19014DC..0xC1901A00`

A full scan of `eg1630_026000.bi` for:
- All aligned 32-bit words in `[0xC1901400, 0xC1902000]` (79 hits total; **0** hits in `0xC1901601..0xC19019FF`),
- All Thumb-2 `MOVT #0xC190` in `0x10020000..0x10700000` (**0** hits with `lo >= 0x1000` or unknown),
- All ARM `MOVT #0xC190` in `0x10020000..0x10700000` (**0** hits),

establishes the exact layout of the tail of `scatter[0]`:

| Address range | Size | Owner / evidence | Z30 C 1.20 parity |
| :--- | :--- | :--- | :--- |
| `0xC19014DC` | 1 B | Last non-zero byte in `scatter[0]` (`0x02`) | — |
| `0xC19014E8..0xC190151F` | `0x38` B | RTOS globals (`0x10037CC4..0x10052078`; last is single-word flag `0xC190151C` @ `0x10052078`) | `0xC18EC5C4..0xC18EC5CF` |
| `0xC1901520..0xC1901527` | `0x08` B | `th_brk` / `thai` lazy-init handle + flag (`0x105508BC`, only `[r7+0]` and `[r7+4]` accessed) | `0xC18EC5D0` |
| `0xC1901528..0xC19015FF` | **`0xD8` B (216 B)** | **All-zero, 0 references — pure linker alignment padding to `0x100`** | `0xC18EC5D8..0xC18EC5FF` (`0x28` B) |
| **`0xC1901600..0xC19019FF`** | **`0x400` B (1,024 B)** | **`bodyvr` static buffer**: passed by `0x1020703C` (`ldr r0, =0xC1901600; movs r1, #0xa; b.w 0x1020E03E`, where `0x1020E03E` is `bx lr`; `0x1020703C` has **0** BL/B.W/pointer callers) | `0xC18EC600` (`0x10272BC0` → `0x10272DC2: bx lr`; next symbol `0xC18ECA08`, delta **`+0x408`**) |
| `0xC1901A00..` | — | Start of `scatter[11]` ZI/BSS (zeroed by DMA `0x1002C228`) | `0xC18F8280` |

### 1.4 Decision applied: migrated to `0xC19015F0` + explicit guardrails (2026-12-29 / 2026-12-30)

- **Not zero-filled after init** by `scatter[11]` or `0x1002C228`.
- **However, `0xC19019F0` IS factually at `bodyvr + 0x3F0`** (the last 16 bytes of a linker-allocated `0x400`-byte `bodyvr` buffer), **NOT** anonymous tail padding. Even though `0x1020703C` has `0` static callers and tail-calls `bx lr` (`0x1020E03E`) in stock Z50 C 2.60, absence of an exact pointer to `0xC19019F0` cannot rule out writes through the `bodyvr` base (`0xC1901600`).
- **Migrated `Z50_LOADER_CELL` → `0xC19015F0`** (inside the `0xD8`-byte all-zero alignment gap `0xC1901528..0xC19015FF`, strictly outside both `th_brk` and `bodyvr` and `0x410` B below `scatter[11]`; `0` static references in stock `eg1630_026000.bi`). **Caveat**: static absence of references alone does not verify the gap free on hardware under every workload.
- **Explicit build validation (`validate_loader_cell`, never `assert`)**: `build_z50_card.py` now checks `Z50_LOADER_CELL` against `Z50_KNOWN_OCCUPIED_RANGES` (`RTOS globals`, `th_brk`, `bodyvr`, `scatter[11] ZI/BSS`), alignment, `scatter[0]` bounds, initial zero word, and exact references via explicit `ValueError` (so checks stay active under `python -O`), rejecting `0xC19019F0` and `0xC1901524` even though their initial word is `0` with `0` exact references. `check_repro.py` also enforces explicit `ValueError` checks plus `resident_id` pairing between `EG163026.json` and `WL.PATCH.json`.
- **Also fixed `Z50_FS_OK`**: changed from Z30's `0x04370080` (`0` hits in Z50) to Z50 C 2.60's **`0x04390080`** (`130` hits; verified via `open=0x102E3646`, `read=0x102E37B8`, `close=0x102E36D2`, `[0x102E3830]-9`).
- **Real-hardware note**: Physical Nikon Z50 (C 2.60) accepted `EG163026.BIN` (`31,409,130 B`, SHA-256 `22901258...`, `resident_id=0x5e0aec7f`) and booted cleanly to `S=0F` (`WL.SKIP`) and `S=01` (`WL.PATCH`, `B=C2BD0000`, `T=00001C70`, `E=0000001B`). One transient `S=07` (zero writes) occurred on the first Stage 2 boot and cleared on reboot without modifying `WL.PATCH`.
- **Verification (at `19a8a19a` baseline)**: **`94 / 94` Unicorn ARMv7 tests PASS under `python -O`** (including `validate_loader_cell` negative tests and bidirectional `S=05` mismatch rejection between `0x5e0aec7f` and `0x5710151b`). Current `review` suite is **`106 / 106` card + `39 / 39` menu** (see §1.5).

### 1.5 Pinned Revision & Paired Artifact History (`resident_id` includes `loader_cell`)

Because `resident_id = crc32(b'WL-Z50-C260-v2.5' + u32le(loader_cell))`, `EG163026.BIN` and `Z50/WL.PATCH` **must always be generated and paired together**. Mismatched pairs are rejected in both directions with `S=05` and zero memory writes.

| Pinned commit | `loader_cell` | `Z50_FS_OK` | `resident_id` | `EG163026.BIN` (`31,409,130 B`) SHA-256 | `Z50/WL.PATCH` size & SHA-256 | Notes |
| :--- | :---: | :---: | :---: | :--- | :--- | :--- |
| `377dc424` | `0xC19019F0` | `0x04370080` | `0x5710151b` | `e1d34164c84c958812ea186de626e7d07df4de08b18aeca68f5454c00f0811b4` | `7,504 B` / `ec90b11949eeb8623737c167ec784eadbaa6129f378dc5ac265657623a850c77` | Reproduced on `Fenestra#22`; **do not flash** (`FS_OK` bug + `bodyvr+0x3F0`) |
| `bf19d68d` | `0xC19019F0` | `0x04370080` | `0x5710151b` | `e1d34164c84c958812ea186de626e7d07df4de08b18aeca68f5454c00f0811b4` | `8,216 B` / `c19d94cfd6d8a2454bac4d7e03038914847582ab1db453bd2ada417ea61f192d` | Added `track-recover` (#16); **do not flash** (`FS_OK` bug + `bodyvr+0x3F0`) |
| `0d131992`/`19a8a19a` (`main` baseline) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | `8,220 B` / `6d103d8286780d89615f77791080d4e20b2ac6aae1a67228d258e7337654a7ed` | Fixed `FS_OK`, migrated cell, fixed `jpeg_encode [r0]`; 1× Z50 C 2.60 `S=0F`/`S=01` (`94/94` Unicorn) |
| `d8a67326` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `11,528 B` / `23586e99bea2eabcb7d90a08f4cbe71e205b540924beed5379702663a56d2c5b`; Menu `17,312 B` / `531a1e3f225e29ab518153c06baa62dceb7d7d2cf64733f19120dbe15478a941` | Pass 5 + `[sp,#112]` dedup guard + AAPCS 8B align + ms_clock grain seed + `LUT.BIN` free + odd NV12 + menu P1 (`105/105` + `34/34` Unicorn) |
| `5b6b935a` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `11,552 B` / `15ec6b3b963f48b14928012b1867685c75b090f524b62b9f2a9087fa7c991c48`; Menu `17,336 B` / `66eada5b4594005adf6e28b7661696864e6a282f3e342b6b6c397a551384a762` | Adds `STAMP=2` hour/min bounds check + `lut_rd` `cmp/bhs` guard (`106/106` + `34/34` Unicorn) |
| `7742a487`/`bb64f957` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `11,552 B` / `15ec6b3b963f48b14928012b1867685c75b090f524b62b9f2a9087fa7c991c48`; Menu `17,800 B` / `324f3f83de4113a9626ee98ffda98d13d8d572635a49a18d6cea489ca899ff5b` | Menu Route 1 zh-Hans (HW showed Chinese; **found `SOFT=3` bright stall, `OK` UX, wake-red `.ON` conflict**) |
| `72c2f63c` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `11,760 B` / `8ea45c5cc576d869a0e3c91d75365aa3bfdcbb21f35b13e62e5bb25fc4ac7d68`; Menu `18,052 B` / `1037c46a5a16c2217ac2fcb87ec51b2bbd2cb024deab067b3496c64c6fc0242f` | Symmetric SIMD `soft-focus`, `red-night` AAPCS, `OK` save-without-cycle, `root_cb0` `r0`, `verify_z50_profile` container fail, upstream pins (`107/107` + `39/39` Unicorn) |
| `333f6923` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `11,756 B` / `6d2fe70ebad66195c9c1f228c32e41a67c17187303dccd9245c3739de8f39af8`; Menu `18,048 B` / `d102b7739a89c9d47e0fcb927fae786daf4287b6f779c74654d90101a56ce746` | `save_cfg` `Z50_FD_WRITE`/`Z50_CLOSE` checks, stamp-only invalid early-exit dedup guard clear, `cube_to_z50_lut` `-O` self-test (HW: wake-red gone; OK=`0x270` still cycled, `SOFT=3+GRAIN=3` took `4–6 s`) |
| `88811969` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `12,380 B` / `b60ba8243ad57428d1b527b8caab10a315c6eafd0d9fefe67edd1fe813815f2a`; Menu `18,672 B` / `737b9ff84b926831fcd48477632ed566b329bf74e6b4fccdfa1013cafe31ccd3` | Physical OK `0x270 -> rt_save` (HW PASS); 32 B burst `soft-focus` + fused `film-grain` (HW indoor `>160=1.4–3.1%`: solo `0–2 s`, fused `2 s` / `3–4 s` burst) |
| `0d4d0ac3` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `14,056 B` / `520c6cec07077e38978fe55602ed23ad86a592e2e107bb453f91542694ea51a8`; Menu `20,348 B` / `62bbc235264a530f023b127b3724e20aa0af102e81fb71eb68050402dc75a18f` | Unrolled register-resident 32 B `sf_b32_grain` + `sf_bw_m{1,2,3}` (4096 px: `1.12`/`7.25`/`5.00`/`10.74` insns/px; `108/108` + `40/40` Unicorn; **HW PASS** up to `33.7%` highlights: `DSC_1559` `2 s`, `DSC_1563..1565` 3-shot burst `135.6 MB` zero freeze, `~2–3 s/shot` SD-write cadence; CI `53119360867` success) |
| `5f04b54d` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `14,076 B` / `db6fcf4e2ef5ef374f471d9b6191795c09d114a5268b04dcb43a1b5244502035`; Menu `21,440 B` / `e546fb6ee09ee117a44fc5fc5b9a0dd977370286e89253f27330535176cc10c9` | Added Row 5 `色彩滤镜` (`photo-lut` 8-slot `LUT01..08.BIN`, single reusable `14,747 B` buffer, legacy `LUT.BIN` slot-1 fallback, `WLC2[9]`, `108/108` + `43/43` Unicorn; CI `53121558010` success) |
| `539baa12` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `14,076 B` / `94b4f2abcc9cc84777d93c6bd7491674802ce1534c314c3595214be88039df3c`; Menu `21,440 B` / `e1f22f70f9f02ada626eefc64c5c50a8b07afec4b7d734a338bf964867a125d2` | Fixed `rn_wrap_code` `[sp,#184]->[sp,#152]`, Setup/Playback text-bleed **PASS** (`#8278329677`); **HW FAIL on Row 5 LUT** (`jp_lut_pass` ran `128–129.5 insns/px` + 1 B uncached DRAM + 12 random `ldrb` reads/px → hang/black-screen reset, no saved photo) |
| `3ed266de`/`5f073e0e` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `14,264 B` / `8b2b217eae0a50a852cf2ad2b10be53a3d611ff4e4b636601efa628b12643496`; Menu `21,880 B` / `c91d2ed98a287f36e8c652ecbdcc3ba51417d31dddc2420c3729c430c844bac4` | Pre-expanded `32³` delta-YUV9 (`131,072 B`) + 32 B burst `jp_lut_pass`; **HW partial (`DSC_1568..1574`, 7 pairs incl. B&W `uniqY=256`): saves with color, no reset, `~3–4 s` to playback**; CI `53123595349`/`53124315518` success |
| `25928f89` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `17,548 B` / `d0aae896c1d776989150ac3c932e21c67045db0fa0914797255de400295859f2`; Menu `25,164 B` / `f71f690938fd10e904ae413cccb3da937ec88bd7cb673cb009a80de02e0a204b` | Bit-exact unrolled NV16/NV12; **HW**: `red-night` pure dim red PASS (but lost on power-on/wake until menu), `STAMP=2` PASS, grain seed corr `-0.0179` PASS, `SOFT=3` bright PASS; `photo-lut` slightly faster (~3 s), `6:黑白` slower, `2:正片+噪点=3` burst still freezes |
| `2f07a97c`/`05982e92` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `17,968 B` / `541698bb392a86607647cc2e398857879661883046f4b0c73a72087f71403948`; Menu `25,608 B` / `7db9c190d045ce5f5b83ac6fce980809f6baa923dd818190e187472945f6b163` | Added `rn_apply`/`rn_keepalive` + `jp_busy` CAS guard; `112/112` + `43/43` Unicorn PASS; **HW**: `red-night` pure dim red + **power-on & sleep/wake auto-restore PASS**; **6-row Setup/Playback text-bleed recheck PASS**; **LUT slot-switch color change PASS**; `LUT+grain=3` burst briefly black-screens (recovers after wait/restart, photos saved) |
| `0ac35a50`/`aa0d13a6` (previous `main`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `17,968 B` / `541698bb392a86607647cc2e398857879661883046f4b0c73a72087f71403948`; Menu `25,612 B` / `b937561d07f717c1f5c46caa988afd8f7d425c09c9745cecd37b6a2ec3279bb1` | `load_lut_slot` unpublishes `lut_yuv_ptr` + `dmb ish` before/after in-place re-expand; merged to `main` (CI `53132925909` success, Issue #2 closed) |
| `ec6add21`/`f69b4b38` (superseded `feat/lut-dual-core`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `19,448 B` / `4809905ef2c159244e3bf13f1df355e44d2695a58b8b98d1cc34e9acaa26098d`; Menu `27,092 B` / `71efc4df38071cc0b9aebe8a9b5fd67f9ec75b1ab37fd0f768573628d62761b7` | Ported Z30 `par_for` dual-core worker (`z50_parallel.py`), `step=32` / `PLD #128`, dual-core `film-grain`; **HW subjective speed-up** (no long black-screen restart in tested burst; formal A/B ms & 10-shot burst still pending; **found cold-boot LUT no-effect bug**) |
| `90115ada`/`47d7ec95` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `19,520 B` / `66c9be5584c98fc4930e052f18d49d64e4347a4ac280f62037e50632f84336e2`; Menu `27,472 B` / `914d83ab10e4c41cda94dd8c436d3d81362949ec89c195d5d59650ce27a8173c` | Added `lut_keepalive` (`pri_tick_slot`, max 5 retries @ 1000 ms) + `lut_busy_cell` CAS guard; `112/112` + `47/47` Unicorn PASS; CI `53136977344` success; **HW PASS** (cold-boot applies `2:正片` without entering menu) |
| `b02a8374` (`main`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `19,688 B` / `bcaa7f391ebd55d2d837bf3235163b13b9deae96da4e116e5621fbd318b4e987`; Menu `27,656 B` / `e185b880d5c58dc9e4f179d2e005a4746cf09f1e1a2d309a5ffd119f9fd77ef3` | Issue #3 evidence pack merged to `main` (CI `53138911152` success, Issue #3 closed, `feat/lut-dual-core` deleted) |
| `d21d6c69` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `19,688 B` / `bcaa7f391ebd55d2d837bf3235163b13b9deae96da4e116e5621fbd318b4e987`; Menu `30,040 B` / `b2000e6b34a0003718e198c62a8788e13f860b021b75f082ea9e6964d9d1980a` | Ported Z30 `picker.py`-style shared `PICKER_PAGE` (`0x3B1`, slots `263..279`, `*` mark, 9-option LUT scrolling); `49/49` menu Unicorn PASS |
| `066f4194`/`dac0c6c0`/`7b9ceba1`/`9c3f1bdb`/`637fefad` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `20,472 B` / `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc`; Menu `30,968 B` / `e5553cbb9ecd784025880cff4af6b7a11734eb8f381fceff068c6094ea8c4094` | Added `battery-percent` (`0x1045B720`, `0xC2357E60` `BatteryCheckService.c+0x1C`); fixed `ROUTE_FN` return (`PICKER_PAGE`/`ROOT_PAGE`), `picker_close` `TAB_BAR` redraw, `ROOT_PAGE` `EV_LEFT -> BACK_DEST`, and `SPARE_ICON_SET 8 -> 7`. **HW verified 4 items**: `PICKER_PAGE` close restores `TAB_BAR`, `ROOT_PAGE` `Left` returns to `TAB_BAR`, `ICON_SETS[7]` dark native 6-state icon, `battery-percent` shows after half-press AF |
| `e05cfc5d` (superseded `review`, Issue #4 fixes) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `20,472 B` / `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc`; Menu `31,004 B` / `92614a898b7ae38f9a5c2132ba51a5b00be0b82d87135a7ddbe15bcde33daa9f` | Added `_require` byte checks for `Z50_VG_IMAGE`/`RECT`/`CLEAR` & `0xC2357E44` @ `0x101F8CFC`, `percent_is_estimate=True`, 4 `battery-percent` Unicorn tests (`116/116`), `picker_bind_widgets` bounded to `min(count,8)`, `rt_open_pk` bounds check, `picker_close` `TAB_BAR->ROOT` order assertion (`50/50`), and ROM scan proving slots `263..279` & CIDs `0x12D4..0x12DC` have **0 hits** in 28 B menu control structs |
| `93358024` (superseded `review`) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `20,472 B` / `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc`; Menu `31,116 B` / `08c9b9eb4b2cb09416a898845e93bf639f923cbad4a42ccfbcc46df30d74bd03` | Set `PICKER_CTRL_FLAGS = 0x3009` (native UTF-16 `kind=3`, bit 13=1, bit 9=0; Z50 `0x1041B76E` & Z30 `framework.py:658`). **HW PASS**: `8:夜景` page 2 renders cleanly; Cancel/OK/MENU exit/Setup+Playback+Shooting text-bleed PASS. Only subpage top title still showed `微光插件` |
| `bf01cc7a` (`main` / `review`, layout term + title guard) | `0xC19015F0` | `0x04390080` | `0x5e0aec7f` | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | Default `20,472 B` / `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc`; Menu `31,300 B` / `b4ea60b4105f9fa1237d7352b18f62c57b76ba73b7edfaa307cde5bf30b664ae` | Appended 32 B zero terminators to `root_layout` & `picker_layout` (required by `0x1041B9D8` loop); added `picker_active_cell` so `root_cb0_wrap` skips `refresh_all()`/`bind_root_widgets()` when `PAGE_SHOW_REDRAW @ 0x1041C992` invokes parent `cb[0]` during `PICKER_PAGE` draw; cleared on `picker_close`/`open_root`/`restore_after` (`51/51` Unicorn, CI `53243510783` success). **HW PASS**: subpage top title displays row label (`色彩滤镜` etc.) and restores `微光插件` on root |

### Dual-Core `par_for` Evidence Grading (Issue #3)

- **CONFIRMED (Z50 `eg1630_026000.bi` disassembly / HW verified)**:
  - `MS_CLOCK = 0xC18FFFF0` (HW verified monotonic ms clock)
  - `RTOS_SLEEP = 0x10036090` (`tk_dly_tsk`, SVC `0x80520100` @ `0x10036094`)
  - `ZERO_FILL = 0x10173018` (`bzero`, 32 B `stmhs` loop)
  - `TASK_BUILD = 0x10172C6A` (reads `config+0`=core, `+4`=priority, `+8`=stack)
  - `TASK_START = 0x10172E5A` (`mov r1,r0; b.w 0x10172D14` -> `tk_sta_tsk` SVC `0x80030200`)
  - `EVENT_CREATE = 0x101730F4` (32 B exact 1-of-1 match to Z30)
  - `EVENT_POST = 0x10172E60` (`adds r0,#0x20; b.w 0x10173180` -> `tk_set_flg` SVC `0x802e0200`)
  - `DISPATCH = 0x10172E14` (event `+0x20`, wait pattern `+0x30`=48, callback `+0x2c`=44, `blx r1`)
- **Z30-INHERITED (corroborated by Z50 static task table; HW core-probe still pending)**:
  - `WORKER_CORE = 2` (second core bitmask, same as Z30 HW probe)
  - `WORKER_PRIORITY = 29` (Z50 static task table @ `eg+0x1deb55c..0x1ded300`: `CAP*` 8, `BE_LV`/`PIPELV` 10, `AFSVC` 12, `IMPJPGEN`/`LVENC`/`PDAF` 16, `AF_AREA` 18, `MOVFS_*` 20, `STG*`/`LVEND` 22, `CONTAF` 24, `GUISRV`/`BATTSVC` 26, `CARDPS0/1`/`FILESRV`/`FILESVP` 28 < **`WL-PARW` (29)** < `EYEDEV`/`WTMAIN` 30, `PTPCMAIN`/`WDC*` 32, `CARDSRV`/`TEMPMON` 34)
  - Return convention `0=OK` for `TASK_BUILD`/`TASK_START`
- **Upstream Intentional Design (faithful Z30 `parallel.py` port)**:
  - `PAR_TIMEOUT_MS = 2000` sets bit31 (`0x80000000`) and continues waiting on `BUSY` so the caller never reuses/frees buffers while the worker may still write them.
  - `BUSY` fallback and `NEXT=0xFFFFFFFF` parking match upstream Z30.
- **`lut_keepalive` Known Limits**:
  - Runs in `pri_tick_slot` (LV overlay context); slow SD card may briefly pause one LV frame during retry.
  - Max 5 retries × 1000 ms ≈ ~5 s boot window.
  - `lut_slot_cell` re-checked vs `lut_mode_addr` before publishing `lut_ptr`/`lut_yuv_ptr` to avoid stale-slot overwrite.

---

## 2. Hook Safety Table — Expected Original Bytes & Resume Points

Every entry below matches unmodified `eg1630_026000.bi` byte-for-byte (`build_z50_card.py` fails immediately if any byte differs). All Thumb return addresses carry the `| 1` interworking bit when branched via `bx`/`ldr pc`.

### 2.1 Resident loader edit (`EG163026.BIN`, 1 code edit + CRC-16 footer)

| Name | Address | Len | Expected original bytes | Displaced instructions | Stub / Replacement | Resume / exit points |
| :--- | :--- | :---: | :--- | :--- | :--- | :--- |
| `card-loader IMU trigger` | `0x101B0190` | 8 B | `fff781fc0128c7d1` | `bl #0x101afa96; cmp r0, #1; bne #0x101b0128` | `ldr.w pc, [pc, #0]; .word 0x11E13539` (`stub \| 1`) | Match: `0x101B0198`; Fail: `0x101B0128` |

*(Plus the old stock CRC-16 placeholder at `0x11E13038` is zeroed `93c5 -> 0000`, and a new CRC-16 is appended at EOF `0x11E143E8`.)*

### 2.2 SD-card code hooks (default `Z50/WL.PATCH`, 12 code hooks, `LINK_BASE = 0x20000000`; experimental menu `WL.PATCH` adds 4 hooks: `STORE_SITE`, `RESTORE_SITE`, `PAGE_GET`, `ROUTE_FN` — 36 edits total)

| Name | Address | Len | Expected original bytes | Displaced instructions | Resume / exit points |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `video-rot:mux_configure` | `0x102C4EDA` | 10 B | `2de9f041f8b1f1b10a68` | `push.w {r4-r8, lr}; cbz r0, #0x102c4f20; cbz r1, #0x102c4f20; ldr r2, [r1]` | `0x102C4EE5` (T) / err `0x102C4F21` (T) |
| `video-rot:matrix_copy` | `0x102C42FA` | 10 B | `aff6f8110ba8aef658ee` | `subw r1, pc, #0x9f8; add r0, sp, #0x2c; blx #0x10172fb4` | `0x102C4305` (T) |
| `mtp-fast:prop_list_object` | `0x1053C0DC` | 8 B | `2de9f05f92468346` | `push.w {r4-r8, sb, sl, fp, ip, lr}; mov sl, r2; mov fp, r0` | `0x1053C0E5` (T) |
| `pri_tick:overlay_wrapper` | `0x1045B68E` | 10 B | `00b597b0016800914168` | `push {lr}; sub sp, #0x5c; ldr r1, [r0]; str r1, [sp]; ldr r1, [r0, #4]` | Replays 146 B `0x1045B68E..0x1045B71F`, calls `vg_image` (`0x1045D710`), `pri_tick`, then `add sp, #0x5c; pop {pc}` |
| `red-night:disp_set_rgb_gamma` | `0x102684F8` | 8 B | `2de9ff4f424a0d46` | `push.w {r0-r11, lr}; ldr r2, [pc, #0x108] (=0x20141000); mov r5, r1` | `0x10268501` (T) |
| `jpeg_encode` (`photo-lut` + `soft-focus` + `film-grain` + `date-stamp`) | `0x100A9EBA` | 10 B | `2de9f041012605460021` | `push.w {r4-r8, lr}; movs r6, #1; mov r5, r0; movs r1, #0` | `0x100A9EC5` (T); **fixed 2026-12-29**: `r0` is `desc**`, added `ldr r0, [r0]; cmp r0, #0; beq jp_out;` |
| `iso-double-click:switch_dequeue` | `0x102EFF4E` | 12 B | `70b504468548203082f63aff` | `push {r4-r6, lr}; mov r4, r0; ldr r0, [pc, #0x214] (=0xC2012284); adds r0, #0x20; bl #0x10172dce` | `0x102EFF5B` (T) |
| `starlight:lv_timing` | `0x1010D9C0` | 8 B | `7cb50546e849e84c` | `push {r2-r6, lr}; mov r5, r0; ldr r1, [pc, #0x3a0] (=0xC18FAE0C); ldr r4, [pc, #0x3a0] (=0xC18FAE0C)` | `0x1010D9C9` (T) |
| `shutter-sound:cfg_site` | `0x1007322C` | 8 B | `98f81c208df80090` | `ldrb.w r2, [r8, #0x1c]; strb.w sb, [sp]` | Match: `0x10073259` (T); Fallback: `0x10073235` (T) |
| `shutter-sound:data_fn` | `0x100734E6` | 10 B | `70b5134c0646144d86b0` | `push {r4-r6, lr}; ldr r4, [pc, #0x4c]; mov r6, r0; ldr r5, [pc, #0x50]; sub sp, #0x18` | `0x100734F1` (T) |
| `shutter-sound:shot_hook` | `0x10079292` | 12 B | `6a6d002accd0cf4869469047` | `ldr r2, [r5, #0x54]; cmp r2, #0; beq #0x10079232; ldr r0, [pc, #0x33c]; mov r1, sp; blx r2` | `0x10079233` (T) |
| `track-recover:tracker_step` | `0x100C3076` | 12 B | `a0f11003cde900101a1f1431` | `sub.w r3, r0, #0x10; strd r1, r0, [sp]; subs r2, r3, #4; adds r1, #0x14` | Calls `0x101066EA` (`matcher`), then `0x100C3089` (T) |

*(All 15 remaining edits in `Z50/WL.PATCH` are data/literal edits: 8 bitrate HIGH rows @ `0x106459E0..0x10645B68`, 1 Wi-Fi table pointer @ `0x101DB308`, and 6 `u16` `d8` grid counters `03 00 -> 02 00` @ `0x106627C2..0x1066280E`.)*

---

## 3. Correction Note on `photo-lut` Odd-Column Finding

Per `@RealCaCl2`'s check on `WonderLantern/wonder-lantern-z30` commit `ea74c72`, Z30's own reference model (`tests/test_photo_lut_kernels.py#L83-L101`) reads original `Cb/Cr` for all pixels in a pair/quad before averaging shared chroma and passes all `13/13` kernel tests byte-for-byte. The odd-column double-grading bug occurred only in our earlier Z50 port draft and has already been fixed in `build_z50_card.py` (deferred write for NV16 odd columns and 2×2 accumulation for NV12).
