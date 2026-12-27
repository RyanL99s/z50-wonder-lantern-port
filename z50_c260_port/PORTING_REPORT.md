# Nikon Z50 (C 2.60) ← Wonder Lantern Z30 (C 1.20) 移植分析与验证报告

> **状态：已完成固件解密、架构对比、核心函数/数据地址定位与 `CameraProfile` 脚手架校验；暂未生成可直接刷机的 `EG163026.BIN`。**
>
> 原因见下文「为什么没有直接生成刷机固件」。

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

## 4. 为什么没有直接生成刷机固件？

1. **安全红线**：`loader_cell`、冷启动时 `ui_service_phase`（`0xC1822A0C`）的行为、Z50 的 EG Flash 分区容量以及 `EG163026.BIN` 刷入流程的硬件侧校验（如 `ex1630_021000.bi` 引导/更新阶段是否还有额外检查）**尚未经过仿真或实机验证**。直接交付未经验证的 `.BIN` 去刷实机，变砖风险极高。
2. **本地工具链缺失**：当前环境未安装 `keystone-engine` 与 `unicorn`（无法运行 `wonder-lantern-z30` 的 `tests/test_card_loader.py` 离线仿真测试）。

## 5. 下一步可执行路径

1. 运行 `python verify_z50_profile.py` 复核所有已确认地址与字节特征。
2. 补齐 `loader_cell`、`overlay_busy`、`image_pool_count/dram`、`language_hans/hant` 并针对 Z50 适配 `image_pool` 内联锁挂点。
3. 安装 `keystone-engine` 和 `unicorn`（`pip install keystone-engine unicorn`），接入 `tests/test_card_loader.py` 做完整的离线 ARM/Thumb 仿真回归。
4. 检查 `ex1630_021000.bi` 与 EG bank 分区大小确认刷机安全性。
5. 将本目录整理出的 `z50_260.py` 与验证数据反馈到 **[WonderLantern/Fenestra#22](https://github.com/WonderLantern/Fenestra/issues/22)**，与正在做 Z50 实机测试/dump 的社区开发者协同完成真机验证。
