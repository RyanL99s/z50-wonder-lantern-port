# Z50 (C 2.60) Image Pool & `pool_teardown` Evidence Report

**Status**: Evidence-only commit for **Issue #5 (P0-1, P0-2)** — no firmware behavior changes.
**Target firmware**: Nikon Z50 C 2.60 (`eg1630_026000.bi`, unmodified stock image).
**Reference upstream**: Nikon Z30 C 1.20 (`wonder-lantern-z30`).
**Safety note**: Unofficial community WIP port; brick risk is **not** 0%.

---

## 1. P0-1: Read-Only Runtime Image-Pool Probe (`POOL.BIN`)

### Test Conditions
- **Evidence level**: **CONFIRMED** (on-camera read-only runtime sampling; **idle state**).
- **Camera state**: Photo live view / idle (no burst, no RAW+JPEG burst, no video recording active).
- **Sampling method**: Read-only stock queries only (`image_pool_inactive @ 0x100E4DB2`, `image_pool_avail @ 0x100E4E78`) across all 100 Z50 pool slots (`0..99` @ `0xC1F1DBE4`, stride `0x68`). Zero pool allocations, zero pool writes, zero changes to `EG163026.BIN`.
- **Raw capture metadata**: `7,260 B`, `magic=0x5030355a` (`b'Z50P'`), `6/6` snapshots (`5,000 ms` nominal interval).
  - Note: `snap 5` (`ms=0, active=0`) was captured during power-off and is excluded from capacity totals.
- **Query size constants**:
  - `64M`: `0x04009000` (64 MiB + 36 KiB, matching Z30 `D2_POOL_BYTES`)
  - `32M`: `0x02000000`
  - `16M`: `0x01000000`
  - `8M`: `0x00800000`

### `pool_type` Semantics (`[pool + 0x20]`, verified via `image_pool_avail @ 0x100E4E78`)
- **`type = 1`**: Variable-size contiguous pool. Returns the number of contiguous free regions that satisfy the requested size `r1`.
- **`type = 0`**: Fixed-size block pool. Ignores `r1` when counting fixed-size pool entries (so `64M/32M/16M/8M` print the same integer, which must **not** be interpreted as 64 MiB capacity).
- Note: `[pool + 0x0C]` is the default/metadata block size (e.g., `4.98 MiB` for `0x00`, `3.30 MiB` for `0x10`), **not** the pool's total DRAM backing size.

### Summary of Active `type = 1` Pools (Snapshots 0–5)

| Snapshot | `ms_clock` | Active pools | `pool 0x00` (`64M/32M/16M/8M`) | `pool 0x10` (`64M/32M/16M/8M`) | `pool 0x4B` (`64M/32M/16M/8M`) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| 0 | 957 | 86 | `11 / 22 / 38 / 77` | `4 / 8 / 16 / 26` | `0 / 0 / 0 / 1` |
| 1 | 9,337 | 86 | `11 / 22 / 38 / 77` | `4 / 8 / 16 / 26` | `0 / 0 / 0 / 1` |
| 2 | 14,657 | 86 | `11 / 22 / 38 / 77` | `4 / 8 / 16 / 26` | `0 / 0 / 0 / 0` |
| 3 | 19,661 | 86 | `11 / 22 / 38 / 77` | `4 / 8 / 16 / 26` | `0 / 0 / 0 / 0` |
| 4 | 28,232 | 86 | `11 / 22 / 38 / 77` | `4 / 8 / 16 / 26` | `0 / 0 / 0 / 0` |
| 5 | 0 | 0 | *(power-off)* | *(power-off)* | *(power-off)* |

### Remaining P0-3 & Size-Alignment Gaps (Explicitly Unverified)
- **4 KiB query mismatch**: The 2027-01-02 idle probe queried **`0x04009000`** (`64 MiB + 36 KiB`), whereas `z50_dltp.D2_POOL_ALLOC_BYTES` allocates **`0x0400A000`** (`64 MiB + 40 KiB`, to cover `D2_PAYLOAD_BYTES + DLTC_BLOCK_BYTES + 2 KiB rings = 0x04009200`). Local `z50_pool_probe.py` has now been updated to query **`0x0400A000`** for the next capture.
- **UNKNOWN / PENDING**: Pool availability under heavy load (continuous burst, RAW+JPEG, high-ISO NR, active video recording) has **not** been sampled on hardware yet.
- Candidate order `(0x10, 0x00)` prefers `pool 0x10` first so `pool 0x00` is only touched if `0x10` cannot satisfy `0x0400A000`. Note: do **not** assume Z50 pool `0x00`/`0x10` purposes match Z30 solely by index (adjacent callers show `0x22/0x21`, `0x50/0x4F` offsets). Load-state `POOL.BIN` capture is required before merging DLTP v5 to `main`.

---

## 1.5. Verified `wrapper` ABI & Busy-Refusal Semantics (`eg1630_026000.bi`)

- **Evidence level**: **CONFIRMED** (direct disassembly of stock `image_pool_alloc`, `image_pool_free`, `image_pool_check_locked`, and 4 stock callers).
- **`wrapper + 4 -> desc { base, bytes }`**:
  - `image_pool_free @ 0x100E4E16`: `ldr r0, [r0, #4]; cbz r0, ret_1` (validates `wrapper->desc != NULL`).
  - 4 of 75 stock `BL 0x100E4DCC` (`image_pool_alloc`) callers (`0x10121132`, `0x10121196`, `0x10121260`, `0x101212DC`): all dereference `desc = [wrapper, #4]`, then `base = [desc, #0]`.
- **`pool_teardown` busy-refusal return value `0`**:
  - `image_pool_check_locked @ 0x100E4EE2` calls `image_pool_avail(pool_idx, 0)` and, for `type == 1`, compares `avail == [pool + 0x18]`.
  - When a lease is still held (`avail != [pool + 0x18]`), it returns `0`, causing `pool_teardown @ 0x100E4F1E` to branch to `0x100E4F6E` and refuse deactivation without tearing down the pool.

---

## 2. P0-2: `pool_teardown @ 0x100E4F1E` Identity Evidence

- **Evidence level**: **CONFIRMED** (static control-flow + full caller-cluster match against Z30 C 1.20 `pool_teardown @ 0x100CC710`).

### Control-Flow Equivalence

| Step | Z50 C 2.60 (`0x100E4F1E`) | Z30 C 1.20 (`0x100CC710`) |
| :--- | :--- | :--- |
| Prologue | `push.w {r4,r5,r6,r7,r8,lr}` (`2de9f04106460124`) | `push {r4,r5,r6,lr}` |
| Save arg / default ret | `r6 = pool_idx`, `r4 = 1` | `r6 = pool_idx`, `r4 = 1` |
| Lock mutex | inline lock `0x10172F44` | helper `0x100CC890` |
| Inactive check | `bl 0x100E4DB2` (`image_pool_inactive`) | `bl 0x100CC4F2` (`image_pool_inactive`) |
| Empty/usage check | `bl 0x100E4EE2` (`image_pool_check_locked`) | `bl 0x100CC6B6` (`image_pool_check_locked`) |
| Deactivate pool | `bl 0x10190800`; `str #1, [r7, #0x64]` | `bl 0x10126C64`; `str.w #1, [r5, #0xf6c]` |
| Unlock mutex | inline unlock `0x10172F3E` | helper `0x100CC878` |
| Return | `r0 = r4`, `b 0x100E4E12` (epilogue) | `r0 = r4`, `pop {r4,r5,r6,pc}` |

### Caller-Cluster Equivalence (Exact 18-to-18 `BL` Callers)

Both binaries have **exactly 18 `BL` callers** in the corresponding pool-lifecycle cluster:

- **Z50 C 2.60 (`0x100E4F1E`) — 18 callers**:
  `0x10124806`, `0x101249A2`, `0x10124B98`, `0x10124D30`, `0x10124F56`, `0x10125176`,
  `0x10125520`, `0x10125702`, `0x1012585C`, `0x101259D2`, `0x10125BCE`, `0x10125D06`,
  `0x10125F8E`, `0x101264C2`, `0x101267BA`, `0x101269D4`, `0x10126BC4`, `0x101272D0`.
- **Z30 C 1.20 (`0x100CC710`) — 18 callers**:
  `0x1014402E`, `0x101441BA`, `0x101443A0`, `0x10144528`, `0x1014471A`, `0x10144906`,
  `0x10144CA4`, `0x10144E52`, `0x10144F8C`, `0x10145108`, `0x101452F4`, `0x10145418`,
  `0x10145690`, `0x10145B54`, `0x10145E9E`, `0x101460A6`, `0x10146294`, `0x10146994`.

Representative paired caller contexts (pool index check → `bl pool_teardown` → branch on return):
- Z50 `0x101249A2` (`r0 = 0x12`) ↔ Z30 `0x101441BA` (`r0 = 0x12`)
- Z50 `0x10124B98` (`r4 = 0x22` when `r5 > 6`) ↔ Z30 `0x101443A0` (`r4 = 0x21` when `r5 > 6`)
- Z50 `0x10124D30` (`r0 = 0x14`) ↔ *(corresponding Z30 slot)*
- Z50 `0x101272D0` (`r4 = 0x50` when `[r0,#0xc] != 0`) ↔ Z30 `0x10146994` (`r4 = 0x4f` when `[r0,#0xc] != 0`)

---

## 3. Return & Hook Safety Requirements (for Batch 1C)
- Parameter: `r0 = pool_idx` (`0..99`).
- Return: `r0 = 1` when already inactive or successfully deactivated; `0` when deactivation fails/blocked.
- Teardown hook **must not** unconditionally free the 64 MiB lease while `jpeg_encode` holds the table; it must use `ldrex/strex` busy tracking with a `deferred_release` flag completed at `jpeg_encode` exit (Issue #5 P1-4).
