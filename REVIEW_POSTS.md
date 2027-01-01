# GitHub Review Requests (Archived Drafts)

> **Archived 2026-12-30 — do not repost as-is.** These drafts were written on 2026-12-27, before any hardware testing (14 features, 49/49 Unicorn, old `loader_cell=0xC19019F0`), and have already been posted (see [wonder-lantern-z30#154](https://github.com/WonderLantern/wonder-lantern-z30/issues/154)). Current `review` status: 16/37 features + experimental zh-Hans 8th-tab menu (Route 1, 6 rows), `112/112` card + `43/43` menu Unicorn PASS, single-unit HW verified (`EG163026.BIN` + Pass 5 `GRAIN+STAMP=1` 739 ms + `SOFT=3` burst + `red-night` pure dim red & boot/wake auto-restore + `STAMP=2` + grain seed + 6-row Setup/Playback text-bleed recheck + LUT slot-switch); `LUT+grain=3` burst briefly black-screens (recovers after wait/restart, photos saved; single-shot recommended) — see [README.md](README.md). Kept for the record only.
> Do **not** attach `EG163026.BIN`, `WL.PATCH`, or any Nikon firmware binaries to any issue/discussion.

---

## 1. For `WonderLantern/Fenestra` — Issue #22 (`[Device Support] Nikon Z50 (1630, FW C 2.60)`)

```markdown
Hi everyone — sharing an **unofficial, source-only WIP port** of Wonder Lantern Z30 (C 1.20) to **Nikon Z50 (1630, FW C 2.60)** and asking for **static review before any hardware testing**:

Repo: `https://github.com/RyanL99s/z50-wonder-lantern-port`

### Current status (UNTESTED on physical Z50 hardware — Unicorn only!)
- No Nikon firmware binaries are included; users build locally from their own official `Z_50_0260.bin` (SHA-256 `69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49`).
- Resident loader v2.5 + WLCP Format 2 (`Z50/WL.PATCH`, 5,692 B, 3-base relocation proof + `wl_card.parse()` OK).
- `EG163026.BIN` grows +5,040 B vs stock (`31,409,130 B`, stock fonts kept, CRC-16 OK).
- **14 features implemented, 49 / 49 Unicorn ARMv7 simulation tests passing**:
  `bitrate-slowmo-uncap`, `wifi-5ghz` (11 Z50 reserved slots preserved), `video-rot`, `mtp-fast`, `grid3x3`, `red-night`, `soft-focus`, `photo-lut` (17³ `WL3L` NV16 & NV12), `film-grain`, `date-stamp`, `iso-double-click` (photo-only `0x509`), `starlight`, `net-priority` (15 tasks), `af-priority` (`CONTAF`, `AF_AREA`).
- Confirmed absent: `m900` (`movw r0, #0x11a3` has 0 hits on Z50 vs 7 on Z30).

### Could reviewers double-check these 5 safety points?
1. **`ex1630_021000.bi` updater checks**: Updater table (`0x113683F0`/`0x11368550`) lists `EG1630??.BIN` with handler `0x101B7EA2` (`movs r0, #1; bx lr`). Are there any hidden Gen 2 digest / signature checks when flashing standalone `EG163026.BIN`?
2. **EG Flash partition cap**: Is `31,409,130 B` (+5,040 B over stock) safely within Z50's EG flash partition?
3. **`loader_cell = 0xC19019F0`**: Zero & statically unreferenced at end of `scatter[0]` — any chance it's touched dynamically at runtime?
4. **Hook safety in `build_z50_card.py`**: Especially `starlight` (`0x1010D9C0`), `iso-double-click` (`0x102EFF4E`), `date-stamp` (`0x3AC + 0x2538`), and T-Kernel SVCs (`TD_REF_DSNAME = 0x10035D3D`, `TK_CHG_PRI = 0x10035E48`).
5. **Remaining Z50 offsets** if anyone already has them: battery pack voltage (mV), lens status (`DIST`/`POS`/`SERIAL`), `SHOOT_STATE`/`LOCKED`, and `custom-disp` histogram draw site.

Thanks! Not asking anyone to flash a primary body — purely looking for static eyes & sanity checks first.
```

---

## 2. For `WonderLantern/wonder-lantern-z30` — Issues (note: Discussions are disabled on that repo)

**Title:** `[Unofficial Community WIP] Source-only Nikon Z50 (C 2.60) port — looking for loader/hook safety review (simulation only)`

```markdown
Hi Wonder Lantern maintainers & contributors — first, huge thanks for the clean loader v2.5 and `CameraProfile` architecture!

I put together an **unofficial, source-only community WIP port** targeting **Nikon Z50 (C 2.60)** under the Wonder Lantern Community License (no Nikon firmware binaries included, strictly labeled unofficial & untested on hardware):

Repo: `https://github.com/RyanL99s/z50-wonder-lantern-port`

### Summary
- Resident loader v2.5 adapted via verified Z50 `CameraProfile` (`z50_260.py`, 0 anchor errors).
- 14 features packaged into `Z50/WL.PATCH` (WLCP Format 2, 3-base relocation proof, `wl_card.parse()` OK) + **49 / 49 Unicorn ARMv7 simulation tests passing** (including real Thumb-2 execution of every hook, NV12 chroma-double-grade bug caught & fixed, and `film-grain` `Y=255` edge case caught & fixed).
- Also includes a zero-hardcoded-address `grid3x3` mod draft (`z50_c260_port/mods/grid3x3/grid3x3.c`) and a `.cube` → 17³ `WL3L` converter (`cube_to_z50_lut.py`).

### Main review requests
1. Does `loader_cell = 0xC19019F0` and the `ex1630_021000.bi` standalone `EG1630??.BIN` flashing assumption look sound compared to Z30?
2. Any subtle pitfalls in our `build_z50_card.py` hooks (e.g. `starlight`, `iso-double-click`, `net-priority`/`af-priority` calling `0x10035D3D` / `0x10035E48`)?
3. Would you like any feedback/findings shared back in Fenestra Issue #22?

Thank you for any review notes!
```
