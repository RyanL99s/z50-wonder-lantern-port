# 非官方 Nikon Z50 (C 2.60) Wonder Lantern 移植 — WIP（仅离线仿真通过）

[English](README.md) | **简体中文**

> **⚠️ 严重警告：尚未在任何实体尼康 Z50 真机上测试，存在变砖风险！**
>
> 当前已实现的 **16 项功能**均通过 **84 / 84 项 Unicorn ARMv7 离线仿真**、3 基址重定位校验、CRC-16 校验及反向还原校验，**但尚未在实体 Nikon Z50 机身上刷写或验证**。
>
> **请勿在唯一主力机上刷入！** 本仓库仅用于向熟悉尼康固件逆向 / Wonder Lantern 架构的开发者征求**静态代码审阅与硬件安全评估**。
>
> **本仓库不包含任何尼康原厂固件或二进制补丁**。使用者必须自行从尼康官网获取官方 `Z_50_0260.bin`（及可选 `Z_30_0120.bin`）并在本地构建。
>
> 本项目为**非官方社区 WIP 衍生移植**，并非 Wonder Lantern 官方发布。遵循 [Wonder Lantern Community License](LICENSE)（免费、开源、不含尼康固件权利）。

---

## 一、工作方式（功能层 SD 卡加载、拔卡即还原）

沿用 Wonder Lantern Z30 的常驻加载器 v2.5 架构：
- **常驻 `EG163026.BIN`**：仅在原厂固件末尾增加 **`+5,040 B`** 加载器底座（保留原厂字库，`31,409,130 B` / `0x1DF43EA`，CRC-16 OK），不含任何功能补丁。
- **`Z50/WL.PATCH`**：全部 16 项功能代码放在 SD 卡中（WLCP Format 2，`8,216 B`，`tail=7,276 B`，`relocs=53`，`edits=27`，**0 汇编警告**，含 `usat` 无分支饱和裁剪 + 单遍融合 `LUT+颗粒` + 修复 NV16 奇数列双重套色 + 4K 码率安全限制 `<180 Mbps` + 原生 `d8` 6 字节九宫格 + 自定义电子快门音 + `track-recover` 遮挡防跳），每次开机仅加载进 **RAM** 运行，**不写回 Flash**。
- **拔卡 / 安全模式还原**：拔掉 SD 卡，或放入空文件 `Z50/WL.SKIP`，重启即恢复原厂逻辑；内置 CRC (`S=07`)、`resident_id` (`S=05`)、原厂字节比对 (`S=09`) 三道保护，异常时零写入退出。
- **说明**：尼康 Z30 / Z50 目前没有已知的“完全零刷机纯 SD 卡冷启动（autoboot）”入口，因此必须先刷一次 5 KB 常驻加载器底座；**全部变砖风险也集中在首次刷入 `EG163026.BIN` 这一步**。

---

## 二、当前状态总览（16 / 37 已实现，84 / 84 Unicorn 仿真通过）

| # | 功能 | 控制方式 | 仿真状态 |
| :---: | :--- | :--- | :--- |
| 1 | 高码率录像 (`bitrate-slowmo-uncap`) | 常开（表 `0x106459CC`，512/512B 一致） | PASS（**4K 安全限制 168/144 Mbps < 180 Mbps**，遵照 `n510z/z50-firmware-re`） |
| 2 | Wi-Fi 5 GHz (`wifi-5ghz`) | 常开（表 `0x112B6D0C` → RAM 副本） | PASS（22 有效槽 `US/-1`，11 个 Z50 保留槽原样保留） |
| 3 | 视频自动方向 (`video-rot`) | 常开（`0x102C4EDA` / `0x102C42FA`） | PASS（0° / 90° / 270° / 180° 四种姿态） |
| 4 | MTP 加速 (`mtp-fast`) | 常开（`0x1053C0DC`） | PASS（普通句柄/文件夹/`count_only`） |
| 5 | 九宫格 3×3 (`grid3x3`) | 原生 `d8` 开关（6 字节 `0x106627C2..0x1066280E`） | PASS（`3→2`，零绘制钩子，对齐 `Origami-Forever/nikon-z50-3x3-grid` 实机方案） |
| 6 | 星空红光 (`red-night`) | `Z50/REDNIGHT.ON`（`1`/`2`/`3`） | PASS（仅缩放 LCD 通道 R 并归零 G/B） |
| 7 | 柔焦 (`soft-focus`) | `Z50/SOFT.ON`（`1`/`2`/`3`） | PASS（挂 `jpeg_encode` `0x100A9EBA`） |
| 8 | 真 3D LUT 直出 JPEG (`photo-lut`) | `Z50/LUT.BIN`（`WL3L` 17³） | PASS（NV16 与 NV12 均通过真 3D 通道互换测试） |
| 9 | 胶片颗粒 (`film-grain`) | `Z50/GRAIN.ON`（`1`/`2`/`3`） | PASS（中间调双向调制，`Y=0`/`Y=255`/色度不变） |
| 10 | 日期水印 (`date-stamp`) | `Z50/STAMP.ON`（`1`/`2`） | PASS（`[r4+0x3AC]+0x2538`，非法年份 1999 拒绝） |
| 11 | 双击 ISO 切换自动 ISO (`iso-double-click`) | `Z50/ISODBL.ON`（`1`） | PASS（**仅限照片 `0x509` 且 `UI_STATE==0`**；`SHOOT_STATE`/`LOCKED` 待确认） |
| 12 | 星光视图 (`starlight`) | `Z50/STAR.ON`（`1`/`2`/`3`） | PASS（`0x1010D9C0`，仅栈副本替换 `Tv`） |
| 13 | 网络任务优先级 (`net-priority`) | `Z50/NETPR.ON`（`1`/`2`） | PASS（15 个 Wi-Fi/PTP 任务，T-Kernel `0x10035D3D`/`0x10035E48`） |
| 14 | AF 优先级 (`af-priority`) | `Z50/AFPRI.ON`（`1`） | PASS（`CONTAF` 24→15，`AF_AREA` 18→15） |
| 15 | 自定义快门声音 (`shutter-sound`) | `Z50/SHUTTER.ON`（`1`–`6`）+ `Z50/SHUTTER.WAV` | PASS（标准 8 kHz 单声道 16 位 PCM WAV → 48 kHz 立体声 ×6，支持 6 档音量，关闭时零额外 RAM；Z30 静音键 `0x188C` 在 Z50 不存在，故由 `SHUTTER.ON` 显式门控，建议搭配静音拍摄） |
| 16 | 跟踪找回 / 遮挡防跳 (`track-recover`) | `Z50/TRKREC.ON`（`1`） | PASS（挂 `0x100C3076`，`matcher=0x101066EA`；弱匹配单帧骤跳时回滚 `RECT`/`CENTRE`/`WORK+0x44`/`OUTPUT+0x204/0x208`；关闭时零写入） |

### 暂未打包的功能（坚持零猜地址原则）
- **已找到部分核心锚点，待补单位/数据或重编译 C 载荷**：`af-jump-confirm`（`SITE=0x10196BC0`、`DECISION=0xC1890318`、`TO_STEPS=0x101B14A5`、`LENS_FACTORS=0xC21A49C0` 已确认，待补 `AF_MODE` 与 `HALF_PRESS`）、`battery-percent`（4/4 绘制钩子含 `CLEAR 0x1045D3F2` + `BatteryCheckService` `0xC23582F0`/`0xC23582F4` 已定位，待真机确认电压单位）、`focus-lock`（命令 `0x48` 构建器 `0x1010244C`、`BUFFER 0x100CE68C` 与 `LensInfo_c` `0x101633CC..0x10163B1E` 已定位，待补 `DIST`/`POS`/`SERIAL` 并重编译 C 载荷）、`nef-compression`（仅 1/6 命中 `0x101D0210`）、`iso-double-click` 录像子项 `0xC08` 与锁检查。
- **大型多钩子专属系统（待逐项 Ghidra 逆向）**：`menu-framework`、`imenu-page2`、`portrait-ui`、`open-gate`、`oversampled-1080p`、`pre-capture`、`live-photo`、`3d-tracking`、`gyro-evr`、`aspect-profiles`、`af-tracker`、`custom-disp`、`photo-zebra`、`skin-soften`、`focal-length`、`af-frame-colour`、`subject-shield`。
- **原厂差异确认无法直接移植**：`m900`（`movw r0, #0x11a3` 在 Z30 出现 7 次，在 Z50 出现 **0 次**）。

---

## 三、已完成静态安全审计发现（欢迎开发者复核）

1. **`ex1630_021000.bi` 不是固件更新器**：该文件（`524,290 B`，Cortex-M 向量表位于 `0x08000000`）中对 `EG1630`、`BIN`、`CRC`、`Z_50`、`UPDATE`、`FLASH` 均为 **0 命中**，是副/电源 MCU 固件。真正的更新器位于 **`EG` (`eg1630_026000.bi`) 内部**：分发表 `0x113683F0` / `0x11368550` 明确列出 `EX1630??.BIN`、`EG1630??.BIN`、`Z_50_???.BIN`，校验回调 `0x101B7EA2` / `0x101B7EA6` / `0x101B7EAA` 均为 `movs r0, #1; bx lr`。
2. **`loader_cell = 0xC19019F0`（深审发现重要边界 — 详见 [HOOK_AND_LOADER_CELL_AUDIT.md](z50_c260_port/HOOK_AND_LOADER_CELL_AUDIT.md)）**：
   - `scatter[11]` ZI/BSS 清零区间（`0xC1901A00..0xC299156C`，启动 DMA `0x1002C228` → `0x20070000`）从 `0xC1901A00` 开始，**不覆盖** `0xC19019F0`（低 `0x10` B）。
   - **但交叉比对 Z30 证实**：`0xC1901600..0xC19019FF` 实际上是 `0x400` 字节的 **`bodyvr` 静态缓冲区**（Z50 `0x1020703C` → `0x1020E03E: bx lr`，0 静态调用者；Z30 对应 `0xC18EC600`，下一个符号 `+0x408`）。因此 `0xC19019F0` 严格来说位于 `bodyvr + 0x3F0`，并非纯尾部填充。
   - 更好的候选位置是 `0xC19015F0`（位于 `th_brk` `0xC1901520..0xC1901527` 与 `bodyvr` `0xC1901600` 之间 `0xD8` B 全零对齐空白区，0 引用）。为保持 `@Ryzonyx` 已复现的哈希不变，目前暂未移动，待社区审阅确认。
3. **IMU 触发钩子（`0x101B0190`）与 Z30 同构**：Z50 `fff781fc 0128 c7d1` vs Z30 `0x1021C360` `fff76afc 0128 c7d1`。
4. **容量边界**：输出 `EG163026.BIN` 为 `31,409,130 B`（`0x1DF43EA`），距 `0x1E00000`（30 MiB）仍有约 **47 KiB** 余量，距 32 MiB 仍有约 **2.05 MiB** 余量。

### 仍请审阅者重点帮忙核查的问题
1. `EG` 更新器刷写流程中，在 `movs r0, #1; bx lr` 回调之外是否还有隐藏签名/Gen 2 摘要校验？
2. Z50 物理 EG Flash 分区真实上限是否确定高于 `0x1DF43EA`？
3. `0xC19019F0` 在运行期（Wi-Fi / 录像 / 连拍高负载）是否可能被任何动态指针越界覆盖？
4. `z50_c260_port/build_z50_card.py` 中的关键钩子（`starlight`、`iso-double-click`、`date-stamp`、T-Kernel `0x10035D3D` / `0x10035E48`）是否存在 ABI 或竞态隐患？
5. 如有人已掌握 Z50 C 2.60 的电池包电压 mV RAM、镜头状态（`DIST`/`POS`/`SERIAL`）、`SHOOT_STATE`/`LOCKED` 或直方图绘制入口地址，欢迎补充！

---

## 生态互补与救砖参考

- **`n510z/z50-sd-mods`**（作者已在实体 Z50 C 2.60 真机验证）：已实现 Open Gate（`3840×2560 25p` / `3216×2160 30p`）、17 个照片/视频硬件 ISP LUT、10 个自定义菜单槽、10 个 NKA 应用。本仓库专注于与之**互补的 Wonder Lantern 特色功能**（`wifi-5ghz`、`video-rot`、`mtp-fast`、`bitrate-slowmo-uncap`、`red-night`、`soft-focus`、`film-grain`、`date-stamp`、`iso-double-click`、`starlight`、`net-priority`、`af-priority`、`shutter-sound`，及原生 `d8` 6 字节九宫格）。
- **`n510z/z50-sapp`**（恢复研究）：记录了 Z50 的 SAPP 维修 SD 引导口（**务必先按住 `回放 ▶ + MENU + OK`，再插电池**；组合键已在正常 Z50 证实可触发，但针对真变砖机身的 NOR 恢复脚本尚未实装/实测，恢复不保证成功）。

---

## 跨机器可复现校验与外部交叉印证

| 产物 / 符号 | 校验值 | 验证来源 |
| :--- | :--- | :--- |
| `EG163026.BIN`（`31,409,130 B`） | `e1d34164c84c958812ea186de626e7d07df4de08b18aeca68f5454c00f0811b4` | 本机（Py 3.14）+ `@Ryzonyx`（Py 3.12，`Fenestra#22`）**逐字节一致** |
| `Z50/WL.PATCH`（`8,216 B`） | `c19d94cfd6d8a2454bac4d7e03038914847582ab1db453bd2ada417ea61f192d` | 本机 `check_repro.py`（84/84 Unicorn，0 警告） |
| 核心原生函数（`memcpy`/`bzero`/`memcpy_arm`/`cache_*`） | `0x10172FB4` / `0x10173018` / `0x1017306C` / `0x101DB010/4C/80` | 与 `n510z/z50-firmware-re` `symbols.json` **完全一致** |
| T-Kernel SVC（`tk_chg_pri`/`td_ref_dsname`） | `0x10035E48`（`0x80090200`）/ `0x10035D3C`（`0x802E0300`） | 与 `n510z/z50-firmware-re` `z50-svc.json` **完全一致** |
| 实体机只读 SAPP 探针（0 NOR 写入） | Boot 128K `0x0FD0999D` / 256K `0x7EAD26AD` / MAIN `0x8921510D`（`12.47 s`） | 实体 Z50 C 2.60（64 GB exFAT 原生可用；NOR 末尾 2B CRC-16 留 `0xFFFF`） |

---

## 四、本地构建与 Unicorn 仿真复现

环境依赖：Python 3.11+（`pip install -r requirements.txt`），同级目录放置 `wonder-lantern-z30-main` 与自行解包的官方固件：
- `Z_50_0260.bin`（SHA-256：`69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49`）→ `firmware/z50_unpacked/eg1630_026000.bi`
- `Z_30_0120.bin`（SHA-256：`1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a`）→ `firmware/z30_unpacked/eg2090_0120a0.bi`

```powershell
# 1. 校验 CameraProfile 锚点（0 错误）
python z50_c260_port/verify_z50_profile.py

# 2. 本地构建 EG163026.BIN 与 Z50/WL.PATCH（3 基址重定位 + CRC-16 + 反向还原校验）
python z50_c260_port/build_z50_card.py

# 3. 校验可复现哈希、仓库卫生与安全不变量（<180 Mbps、原生 d8 九宫格等）
python z50_c260_port/check_repro.py

# 4. 执行全部 84 项 Unicorn ARMv7 端到端仿真测试
python z50_c260_port/test_z50_card_unicorn.py

# 5. 可选：自检并转换任意 Adobe .cube 3D LUT 为 17x17x17 WL3L（Z50/LUT.BIN）
python z50_c260_port/cube_to_z50_lut.py --self-test
python z50_c260_port/cube_to_z50_lut.py your_look.cube output/z50_card/Z50/LUT.BIN
```
