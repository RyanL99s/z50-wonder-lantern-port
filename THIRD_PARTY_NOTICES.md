# Third-Party Notices & Copyright Disclaimer

This repository contains **original porting scripts, analysis notes, and Unicorn simulation tests only**. It does **not** contain or distribute any Nikon firmware binaries, decrypted modules, stock ROM tables, fonts, or binary patches extracted from Nikon cameras.

Users must supply their own legally obtained official firmware (`Z_50_0260.bin` and, for feature scanning, `Z_30_0120.bin`) from Nikon's official support site and build locally.

## Upstream Projects Referenced

- **Wonder Lantern Z30** (`https://github.com/WonderLantern/wonder-lantern-z30`)
  - Resident loader v2.5, `CameraProfile`, WLCP Format 2 (`WL.PATCH`) format, Core API conventions, and Z30 feature reference implementations.
  - Portions licensed under `LicenseRef-Wonder-Lantern-Community` (see [LICENSE](LICENSE)) and MIT License; copyright © 2026 Wonder Lantern contributors.
  - **This repository is an unofficial, independent community WIP port and is NOT an official Wonder Lantern release.**
- **Fenestra** (`https://github.com/WonderLantern/Fenestra`)
  - Referenced Issue #22 (`[Device Support] Nikon Z50 (1630, FW C 2.60)`).
- **open-camera-firmware** (`https://github.com/iampaulc/open-camera-firmware`)
  - Used for container decryption and CRC-16 verification during local analysis.
- **nikon-z50-firmware-tools** (`https://github.com/ocf-archive/nikon-z50-firmware-tools`)
  - Referenced Ghidra 12.2 decompilation index for cross-checking Z50 C 2.60 structures.
- **z50-firmware-re** (`https://github.com/n510z/z50-firmware-re`)
  - Referenced for camera-verified Z50 C 2.60 bare-EG CRC-16 acceptance, appended-bytes + hook validation, and the `<180 Mbps` bitrate safety recommendation.
- **nikon-z50-3x3-grid** (`https://github.com/Origami-Forever/nikon-z50-3x3-grid`)
  - Referenced for the camera-verified 6-byte native `d8` 3×3 framing-grid counters (`0x106627C2..0x1066280E`).

## Trademarks & Firmware

Nikon and Z 50 / Z 30 are trademarks of Nikon Corporation. This project is not affiliated with, endorsed by, or sponsored by Nikon Corporation. All reverse engineering is for interoperability and research.
