# Nikon Z50 (C 2.60) ← Wonder Lantern Z30 (C 1.20) 移植分析与验证报告

> **当前状态（2026-12-31）：16 / 37 项功能 + 实验性第 8 标签菜单已打包，本地 `106 / 106` 主补丁 + `34 / 34` 菜单 Unicorn PASS。`EG163026.BIN` 已在 1 台实体 Nikon Z50 (C 2.60) 上刷入启动，Pass 5 `GRAIN.ON=3 + STAMP.ON=1` 实测 `5,352 ms → 739 ms`（7.24x），原生 `0x1209` 第 8 标签菜单（`0ab13223`）已真机验可进可调；最新 `review` 修复（去重守卫 `[sp,#112]`、`STAMP=2` 时/分越界校验、AAPCS 栈对齐、动态 `grain` 种子、菜单首次空白与重启 `WL.CFG` 刷新、`LUT.BIN` 错误释放、奇数 NV12 色度等）待上机复测。仍属早期 WIP，变砖风险不为 0，请勿刷主力机。最新状态以根目录 [README.md](../README.md) / [README.zh-CN.md](../README.zh-CN.md) 为准。**
>
> 本报告按时间顺序记录移植过程：第 1–5 节为初期分析（当时尚未生成刷机固件），第 6 节起为后续更新；早期章节中的状态描述已被后续章节取代，保留作审计记录，冲突时以后文与 README 为准。

## 1. 已获取并校验的官方固件

| 项目 | Nikon Z50 C 2.60 | Nikon Z30 C 1.20 |
| :--- | :--- | :--- |
| 外层文件 | `Z_50_0260.bin` (31,972,272 B) | `Z_30_0120.bin` (34,496,798 B) |
| 外层 SHA-256 | `69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49` | `1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a` |
| 主模块 | `eg1630_026000.bi` (31,404,090 B) | `eg2090_0120a0.bi` (33,939,514 B) |
| 主模块 SHA-256 | `57e834fac8f921c18c99abe0b1469edbaca71cb1957794bb9f138bd223d30fc1` | `8a99ced2d8220729ba067587b0624bf30c81757abc5d728768134b1c7fd457fa` |
| 模块 CRC-16 | 全部通过 (`ex1630_021000.bi`, `_tpt01_0091.bin`, `eg1630_026000.bi`, 包校验 `0x233D`) | 全部通过 |

## 2. 重大利好发现

1. **无需破解 Gen 2 `K8` 签名密钥**：
   - Z50 固件更新器表（`0x113683F0`、`0x11368550`）中同时列出了 `EX1630??.BIN`、**`EG1630??.BIN`** 与 `Z_50_???.BIN`，且处理回调与 Z30 相同（`movs r0, #1; bx lr`）。
   - 这意味着和 Z30 的 `EG209020.BIN` 一样，Z50 理论上也支持以**独立 EG 模块**的形式升级，而不必重新计算外层 `Z_50_???.BIN` 的 Gen 2 `SHA-1(plaintext || K8)`。
2. **内存映射与 DRAM 可写别名几乎完全一致**：
   - `BASE = 0x10020000`
   - `CODE = 0x10020000..0x10700000`，RW DRAM 别名偏移均为 `0xCC400000 - 0x10000000`（已由 `0x10030000` 处的 L1 MMU 页表和代码字面量 `0x101AAAEC`、`0x101EE5B8` 双重印证）
   - Scatter 表同样位于偏移 `0x14000`：`src=0x11D0D614, dst=0xC1800000, len=0x101A00, next=0x1002006C`
   - **主缓存 RAM**：Z50 为 `0xC1800000..0xC9200000`（122 MiB，比 Z30 的 `0xC7A00000` 大 24 MiB）
3. **Layer 0 常驻加载器的 15 个原生函数全部 1-of-1 精确匹配**：
   - 其中 **SMP IPI 4 个 ARM 函数**（`0x10051978`、`0x100519A0`、`0x100519B0`、`0x10051A54`）与 `ipi_handler`（`0x100527A8`）**与 Z30 逐字节完全相同**。
   - `smp_registry = 0xC29913E0`、`cpu_count = 0xC18FFF94`（8 处引用全部一一对应）、`ipi_slot = 0xC2974EAC`（已由 `0x10051BDC` 与 `0x1005280C` 双重验证）。
   - `imu_tick = 0x101B0190`（`accel_read = 0x101AFA96`、`imu_success = 0x101B0198`、`imu_failure = 0x101B0128`），原厂字节 `fff781fc0128c7d1`。
   - `memset`/`memcpy`/`set_path`/`open`/`read`/`close`/`fd_close`/`fd_write`/`pool_alloc`/`pool_free` 全部唯一命中。
4. **3 个可移植 Mod 功能在 Z50 上已具备完整挂点基础**：
   - **Wi-Fi 5GHz 国家表 (`wifi_5ghz`)**：Z50 国家表位于 `0x112B6D0C`（引用字面量 @ `0x101DB308`）。**全部 22 个有效槽位（1–10、14–25）与 Z30 完全一致**（`AA\0\0, i, i`）；但 **11 个保留槽位（11–13、26–33）** 的格式与 Z30 不同（Z50 将索引写在字节 2，如 `00 00 0b 00 00 00 00 00 00 00 00 00`），移植时必须保留 Z50 原有保留槽位。
   - **MTP 加速 (`mtp_fast`)**：`prop_list_object = 0x1053C0DC`，`handle_to_file`、`record_acquire`、`record_release`、`count_only = 0xC2924858` 全部唯一命中。
   - **视频自动方向 (`video_rot`)**：`orientation = 0x101AF4CE`、`mux_configure = 0x102C4EDA`（与 Z30 逐字节相同）、`mux_configure_error = 0x102C4F20`、`matrix_copy = 0x102C42FA`、`stock_matrix = 0x102C3904`（矩阵完全相同）。

## 3. 已确认的关键差异（绝不能盲目照搬 Z30）

| 项目 | Z30 C 1.20 | Z50 C 2.60 | 影响 |
| :--- | :--- | :--- | :--- |
| 主 RAM 上限 | `0xC7A00000` | `0xC9200000` | 内存检查边界需更新 |
| `image_pool` 锁机制 | 有独立 `pool_is_empty` 与 `image_pool_unlock` 包装 | **内联调用** `0x10172F44`/`0x10172F3E` | Core API 的图像池租约挂点需针对 Z50 调整 |
| **M900 (`0x11A3`)** | 代码中有 7 处 `movw r0, #0x11a3` | **0 处** | Z50 原厂固件不含该扩展快门属性键，无法直接照搬 `m900` |
| **焦距显示 (`focal_length`)** | `0x1032AC50` 附近 | 未匹配到相同函数结构 | 需单独逆向 Z50 取景 UI 控件表 |
| `loader_cell` | `0xC1832D30`（未用菜单记录） | 需单独确认未用零字 | 未验证前写入可能破坏原厂全局状态 |
| EG Flash Bank 容量 | `0x2940000` | 待确认 | 盲目扩充 CJK 字库可能越界变砖 |

## 4. 为什么没有直接生成刷机固件？（初期分析，历史记录）

1. **安全红线**：`loader_cell`、冷启动时 `ui_service_phase`（`0xC1822A0C`）的行为、Z50 的 EG Flash 分区容量以及 `EG163026.BIN` 刷入流程的硬件侧校验（如 `ex1630_021000.bi` 引导/更新阶段是否还有额外检查）**尚未经过仿真或实机验证**。直接交付未经验证的 `.BIN` 去刷实机，变砖风险极高。
2. **本地工具链缺失**：当前环境未安装 `keystone-engine` 与 `unicorn`（无法运行 `wonder-lantern-z30` 的 `tests/test_card_loader.py` 离线仿真测试）。

## 5. 下一步可执行路径

1. 运行 `python verify_z50_profile.py` 复核所有已确认地址与字节特征。
2. 补齐 `loader_cell`、`overlay_busy`、`image_pool_count/dram`、`language_hans/hant` 并针对 Z50 适配 `image_pool` 内联锁挂点。
3. 安装 `keystone-engine` 和 `unicorn`（`pip install keystone-engine unicorn`），接入 `tests/test_card_loader.py` 做完整的离线 ARM/Thumb 仿真回归。
4. 检查 `ex1630_021000.bi` 与 EG bank 分区大小确认刷机安全性。
5. 将本目录整理出的 `z50_260.py` 与验证数据反馈到 **[WonderLantern/Fenestra#22](https://github.com/WonderLantern/Fenestra/issues/22)**，与正在做 Z50 实机测试/dump 的社区开发者协同完成真机验证。

## 6. 后续深挖与真机只读探针更新（2026-12-28）

> 本节记录 2026-12-28 当时状态（15 项功能、67 / 67 Unicorn 仿真、`EG163026.BIN` 尚未真机刷写），已被第 7、8 节及根目录 [README.md](../README.md) / [README.zh-CN.md](../README.zh-CN.md) 的当前状态取代。

### 6.1 实体 Z50 C 2.60 只读 SAPP 探针验证（零 NOR 写入）
复用 `n510z/z50-sapp` 引导流程（`回放 ▶ + MENU + OK` 先按住再插电池）与 `sapp_pio_log.py` 单扇区 PIO 安全日志，在实体 Z50 C 2.60 上实测：
- **64 GB exFAT SDXC 卡在 `DSC BootLoader Ver.0.02` 原生可用**（ROM FAT 读取与 SDHCI PIO 单扇区回写 `BOOTLOG.BIN` @ LBA `68608` 均一次成功）。
- 现场寄存器：`EX pin (0x0428201C) = 0x00008200`、`SCTLR = 0x00C50878`、`CBAR = 0x04300000`、`CNTFRQ = 48 MHz`。
- **Boot 块 0（`0x10000000..0x1001FFFF`，128 KiB）**：CRC-32 **`0x0FD0999D`**。
- **HWBOOT-4 区间（`0x10000000..0x1003FFFF`，256 KiB）**：CRC-32 **`0x7EAD26AD`**。
- **MAIN（`0x10020000`，`31,404,090 B`）**：开启 I-Cache + 4 字节按字读取后 **`12,466.6 ms`** 算完，CRC-32 **`0x8921510D`** — 与 `crc32(eg1630_026000.bi[:-2] + b'\xff\xff')` 逐比特一致（更新包末尾 2 B CRC-16 `0x93C5` 在 NOR 中保持擦除态 `0xFFFF`）。

### 6.2 `shutter-sound`（#15）已完成验证
- `CFG_SITE = 0x1007322C`（内联，回 `0x10073258`/`0x10073234`）、`DATA_FN = 0x100734E6`、`SHOT_HOOK = 0x10079292`
- `AUDIO_STATE = 0xC21ADD38`、`AUDIO_BUSY_BYTE = 0xC18903B0`、`AUDIO_CFG = 0x10072C34`、`PCM_PLAY = 0x10072DEA`、`AUDIO_SEND_CMD = 0x100A9C74`、`AUDIO_CB = 0x101C85C1`、`AUDIO_STOP = 0x101C87E4`
- 事件 ID 与 Z30 一致：`0x0418001E` / `0x04180022` / `0x04180023`、`EV_SHOT = 0x04190004`；Z30 静音键 `0x188C` 在 Z50 不存在，故由 `Z50/SHUTTER.ON`（`1`–`6`）显式门控。

### 6.3 新增逆向锚点（零猜测，待补最后数据/单位或重编译 C 载荷）
- **`battery-percent`**：
  - 4/4 绘制钩子已齐：`SITE = 0x1045B720`、`IMAGE = 0x1045D710`、`RECT = 0x1045CEB0`、`CLEAR = 0x1045D3F2`（24B 精确一致）。
  - `BatteryCheckService.c`（`0x101F8D14`、`0x101F8C5A`）：实时状态块 `0xC23582E8`（`+0x00` 原始均值、`+0x08` = `0xC23582F0` 经 `0x101F8EB0` 换算后的实时电压、`+0x0C` = `0xC23582F4` 实时格数 `0..4`、`+0xA8` = `0xC2358390` `0x4C` B 快照）；电池曲线指针 `0xC2357E7C`（`+0x40..+0x4C` 四档阈值）；NTC 热敏电阻 `0xC2357EBC` 对照表 `0x11305A94`（`3025..2206`）；`0x101F8930` 离散电量映射（含 `0x64`=100%、`0x23`=35%）。
  - **待确认**：`[0xC23582F0]` 数值单位（mV vs 其他缩放值）需真机读数或进一步反汇编标定确认。
- **`focus-lock`**：
  - 镜头驱动命令 `0x48` 构建器 `0x1010244C`（1-of-1 匹配 Z30 `0x100F7CC4`，字面量 `0xC18E4B60`），`BUFFER` 辅助 `0x100CE68C`（Z30 `0x100FBB6C`）。
  - `LensInfo_c`：`0x1015F9B6`、`0x101633CC`、`0x10163A5A`、`0x10163B1E`（基址 `0xC18DD5C0` / `0xC18DD640`），Z 卡口属性查询 `0x1015DF20`（`0x101A`/`0x5005`/`0x5006`/`0x502F`/`0x5030`/`0x6042`）。
  - **待确认**：`DIST`/`SERIAL`/`POS`/`SCALE` RAM 字段，以及从源码重编译 `modules/focus_lock/focus_lock.c`（Z30 为 9,976 B 预编译 C 载荷）。
- **`nef-compression`**：仅 1/6 匹配（`0x101D0210`，`strb.w r1, [sl, #0x25a]`），其余 5/6 在 Z50 上不走 `0x25A → 0x22C` 管道，暂不打包。
- **`af-tracker` / `skin-soften`**：分别为 15,876 B / 6,560 B 的预编译 C 模块（硬编码 Z30 RAM/ROM 地址），需完成 Z50 偏移映射后重编译。
- **`m900` 扫描器修正**：`scan_all_features.py` 已按 `@Ryzonyx` 建议标记 `MASK`-only key-driven getter（`0x100C487C` 标 `Warn=1`），防止误判 `0x11A3` 存在。

## 7. `track-recover`（#16）已完成验证与 `af-jump-confirm` 锚点（2026-12-29）

### 7.1 `track-recover`（#16，仅改 `Z50/WL.PATCH`，`EG163026.BIN` 不变）
- 开关：`A:\Z50\TRKREC.ON`（`1`）；关闭时零写入、原样直通。
- 全部 Z50 C 2.60 地址均 1-of-1 核实：`SITE = 0x100C3076`（12 B，`a0f11003cde900101a1f1431`）、`RESUME = 0x100C3088`、`MATCHER = 0x101066EA`（唯一调用点 `0x100C3084`）、`tracker_init = 0x10106390`、`WORK = 0xC238C1B0`（`+0x44` 位置，`+0x2A4` 会话缓冲）、`STATUS = 0xC18FA618`（8/8）、`INIT = 0xC18FA668`、`CENTRE = 0xC18FA658`（3/3）、`OUTPUT = 0xC18FA688`（`+0x204/+0x208` @ `matcher+0x5EA=0x10106CD4`）、`WEAK = 0xC18FA708`（2/2）、`RECT = 0xC2956ECC`（5/5）、`VIEW = 0xC182C574`、`MS_CLOCK = 0xC18FFFF0`。
- 仿真验证：**`84 / 84` Unicorn ARMv7 测试通过**（新增 17 项 `track-recover` 用例）；`Z50/WL.PATCH` 为 `8,216 B`（`tail=7,276 B`, `relocs=53`, `edits=27`, `body_crc32=0xaadb5758`, SHA-256 `c19d94cfd6d8a2454bac4d7e03038914847582ab1db453bd2ada417ea61f192d`）。

### 7.2 `af-jump-confirm`（已锚定核心，暂不打包）
- 已结合 `eg1630_026000.bi` 与反编译 `eg1630_026000.c.gz`（基址偏移 `0x00000000`）核实：`SITE = 0x10196BC0`（`FUN_00176bc0`，唯一调用点 `0x10198128` / `FUN_0017801a`）、`DECISION = 0xC1890318`（`+0x08 ctx`, `+0x18 sample`, `+0x1C speed/32x40B 环`, `+0x28` 数组）、`TO_STEPS = 0x101B14A5`（32/32 B 一致）、`LENS_FACTORS = 0xC21A49C0`。
- 仍缺 2 个门控地址：`AF_MODE`（Z30 `0xC237C7F9`）与 `HALF_PRESS`（Z30 `0xC237F680`）；坚持零猜地址原则，暂不打包。

## 8. 关键修复、真机首刷验证与 `menu-framework` 锚点（2026-12-29）

### 8.1 上机前/真机捕获并修复的 3 项关键问题
1. **`Z50_FS_OK` 致命常量修复**：从 Z30 的 `0x04370080`（Z50 中 `0` 命中）改为 Z50 C 2.60 的 **`0x04390080`**（`130` 处命中；反汇编 `open=0x102E3646`、`read=0x102E37B8`、`close=0x102E36D2` 及 `[0x102E3830]-9` 证实）。
2. **`Z50_LOADER_CELL` 安全迁移**：从 `0xC19019F0`（`bodyvr + 0x3F0`）迁至 **`0xC19015F0`**（`th_brk` 与 `bodyvr` 之间 `0xD8` B 全零对齐空白区，0 静态引用，低于 `scatter[11]` ZI 起点 `0xC1901A00` 共 `0x410` B）。
3. **`jpeg_encode @ 0x100A9EBA` 漏解引用 `[r0]` 修复**：真机实拍发现 `r0` 实际为 `desc**`（指向描述符指针的指针），补上 `ldr r0, [r0]; cmp r0, #0; beq jp_out;` 并同步修正 Unicorn 测试夹具（`_run_jpeg` 传入 `args_a = &desc_a`）。

### 8.2 当时构建产物（`84 / 84` Unicorn PASS；2026-12-30 已扩展至 `94 / 94`，见 §8.5）
- `EG163026.BIN`：`31,409,130 B`（`+5,040 B`），`resident_id = 0x5e0aec7f`，`loader_cell = 0xc19015f0`，SHA-256 `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0`。
- `Z50/WL.PATCH`：`8,220 B`（`tail = 7,280 B`，`relocs = 53`，`edits = 27`，`body_crc32 = 0xbcbda23a`），SHA-256 `6d103d8286780d89615f77791080d4e20b2ac6aae1a67228d258e7337654a7ed`。

### 8.3 实体 Nikon Z50 (C 2.60) 真机实测记录
- **阶段 1（底座 + `Z50/WL.SKIP`）**：官方固件菜单接受并刷入 `EG163026.BIN`，重启日志 `WL.PATCH S=0F B=00000000 T=00000000 E=00000000 K=000A V=0205 R=5E0AEC7F F=00000000`。
- **阶段 2（纯 `WL.PATCH`）**：日志 `WL.PATCH S=01 B=C2BD0000 T=00001C70 E=0000001B K=000A V=0205 R=5E0AEC7F F=00000000`（注：早期首启曾偶发 1 次 `S=07` 零写入安全退出，删 `WL.LOG` 重启后持续稳定 `S=01`）。
- **已验证通过**：`grid3x3`（原生 `d8` 九宫格）、`bitrate-slowmo-uncap`（`DSC_1495.MOV` 4K 29.97p 视频 `143,417 kbps` / 总 `144,886 kbps`）、`video-rot`（竖拍自动竖屏）、`REDNIGHT.ON=2`（红光流畅稳定）、`STAMP.ON=1`（修复 `[r0]` 后出现橙色日期水印）、`STAR.ON=2`（1/8s 明显提亮，流畅稳定）。
- **部分/待优化/未触发**：`wifi-5ghz`（热点连通，手机显示 Wi-Fi 3 / 2.4 GHz，符合上游仅改国家请求表不强制切 5 GHz 的设计）；`GRAIN.ON=3`（定量生效，`DSC_1506.JPG` `5568×3712` `mean_luma=143.8` `adj_diff_mean=10.567 / max=37`，对比修复前 `DSC_1502.JPG` `mean_luma=130.4` `adj_diff_mean=0.832 / max=12`，但单线程逐字节循环过慢导致卡顿/第 3 张黑屏，待优化）；`ISODBL.ON=1`（未触发，键掩码 `(1, 0x20000000)` 待真机抓键）。
- **尚未真机测试**：`SOFT.ON`、`LUT.BIN`、`NETPR.ON`、`AFPRI.ON`、`TRKREC.ON`、`SHUTTER.ON`+`SHUTTER.WAV`、`mtp-fast`。

### 8.4 `menu-framework` & 第 8 标签锚点（`z50_menu_anchors.py`）
- 新增 [MENU_FRAMEWORK_Z50_ANCHORS.md](MENU_FRAMEWORK_Z50_ANCHORS.md) 与 [z50_menu_anchors.py](z50_menu_anchors.py)，已对照原厂 `eg1630_026000.bi` 全项 `[PASS]`（`PAGE_GET=0x1041468A`、`TAB_BAR_RAM=0xC183770C`、`TAB_META_RAM=0xC187A378`、`ROW_RENDER=0x1041B72C`、`TEXT_ASCII_FN=0x10413658`、`LAST_TAB_PROPERTY=0x3107`、`STORE_SITE=0x103F8084`、`RESTORE_SITE=0x103F8138` 等）。下一步将搭建英文 ASCII 最小版第 8 标签菜单（仅更新 `Z50/WL.PATCH`，无需重刷底座）。

### 8.5 响应 `wonder-lantern-z30#154` 审查意见（2026-12-30）
- 依据 `@RealCaCl2` 在 `#154` 的建议，`build_z50_card.py` 将 `loader_cell` 校验（以及 `EG163026.BIN` CRC-16 与反向还原校验）从 Python `assert` 改为显式 `ValueError`（新增 `Z50_KNOWN_OCCUPIED_RANGES` 与 `validate_loader_cell`，`python -O` 下仍生效）；`check_repro.py` 亦改用显式 `ValueError` 并校验 `EG163026.json` 与 `WL.PATCH.json` 的 `resident_id` 一致性。
- 在 [HOOK_AND_LOADER_CELL_AUDIT.md](HOOK_AND_LOADER_CELL_AUDIT.md) 补充 `377dc424` / `bf19d68d`（`0xC19019F0`, `0x5710151b`）与 `0d131992`+（`0xC19015F0`, `0x5e0aec7f`）成对哈希对照表。
- `test_z50_card_unicorn.py` 扩展至 **`94 / 94` PASS（`python -O` 下验证）**，覆盖 `validate_loader_cell` 全部负向用例（含初始值为 0 且零精确引用的 `0xC19019F0` 与 `0xC1901524`、`python -O` 子进程验证）以及 `0x5e0aec7f` ↔ `0x5710151b` **双向 `S=05` 错配拒绝**；输出二进制与 `0d131992` 逐字节一致。
