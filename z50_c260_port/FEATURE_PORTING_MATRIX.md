# Nikon Z50 (C 2.60) ← Wonder Lantern Z30 (C 1.20) 全量 37 项功能移植矩阵

> 本文档由 [scan_all_features.py](scan_all_features.py) 对照官方原版 `Z_30_0120.bin` (`eg2090_0120a0.bi`) 与 `Z_50_0260.bin` (`eg1630_026000.bi`) 实测生成，原始扫描数据见 [z50_feature_matrix.json](z50_feature_matrix.json)。
>
> **总计扫描 253 个代码挂点 → 137 个（54.2%）1-of-1 唯一命中**，另加多项 ROM 数据表（码率表 512/512 字节完全一致、Wi-Fi 国家表 22/22 有效槽位一致、视频矩阵完全一致）。

> [!WARNING]
> 以下是**静态逆向匹配结果与移植可行性分级**的扫描快照。更新（2026-12-31）：自扫描以来已有 16 / 37 项功能 + 实验性第 8 标签菜单打包，本地 **`106 / 106` 主补丁 + `34 / 34` 菜单 Unicorn PASS**；`EG163026.BIN` 已在 1 台实体 Z50 上刷入启动（Pass 5 `GRAIN+STAMP=1` 739 ms、`0ab13223` 菜单已验可进可调）；最新 `review` 分支修复待上机复测，`loader_cell` 已迁至 `0xC19015F0`，EG Flash 分区容量上限仍未确认，仍属早期 WIP。当前状态以根目录 [README.md](../README.md) / [README.zh-CN.md](../README.zh-CN.md) 为准，本矩阵仅作可行性分级参考。

---

## Tier 1：挂点高度/完全匹配（优先移植，工作量最小）

| 功能 | 扫描命中 | 核心已验证 Z50 地址 | 备注 |
| :--- | :---: | :--- | :--- |
| **九宫格（3×3，新增）** | **100%** | 原生 `d8` `0x106627C2..0x1066280E`（6×u16 `3→2`）；另有叠加挂点 `0x1045B720` | 当前实际打包**原生 `d8` 6 字数据补丁**（已真机 PASS）；[mods/grid3x3/grid3x3.c](mods/grid3x3/grid3x3.c) 为跨机型通用 Mod 草案 |
| **高码率与慢动作 (`bitrate-slowmo-uncap`)** | **表 512/512B 一致** | 码率表 **`0x106459CC`**（引用 `0x10354408`） | **比 Z30 更友好**：表位于可写区 `<0x10700000` 内 |
| **自定义快门声音 (`shutter-sound`)** | **12/12 (100%)** | `cache_clean=0x101DB010`, `memcpy=0x10172FB4`, `fd_close=0x1029247E` | 核心 I/O/音频底座全命中；菜单入口随菜单框架接入 |
| **MTP 加速 (`mtp-fast`)** | **4/4 (100%)** | `prop_list_object=0x1053C0DC`, `handle_to_file=0x1035139A`, `acquire=0x103537B0`, `release=0x10353490`, `count_only=0xC2924858` | 全部 1-of-1 验证 |
| **视频自动方向 (`video-rot`)** | **5/6 (83.3%)** | `orientation=0x101AF4CE`, `mux_configure=0x102C4EDA`, `matrix_copy=0x102C42FA`, `stock_matrix=0x102C3904` | `mux_configure` 与矩阵和 Z30 逐字节相同 |
| **Wi-Fi 5 GHz (`wifi-5ghz`)** | **22/22 有效槽一致** | 表 **`0x112B6D0C`**（引用 `0x101DB308`） | **注意**：11 个保留槽（11–13、26–33）字节格式不同，需保留 Z50 原值 |
| **电量百分比 (`battery-percent`)** | **4/4 (100%)** | `site=0x1045B720`, `image=0x1045D710`, `rect=0x1045CEB0`, `clear=0x1045D3F2` | 4/4 EXACT 命中（需补电量读取数据地址） |
| **对焦范围锁 (`focus-lock`)** | **3/3 (100%)** | `draw_site=0x1045B720`, `image=0x1045D710`, `lens_fn=0x1010244C` | 3/3 唯一命中 |
| **AF-C 增强 (`af-tracker`)** | **4/4 (100%)** | `pool_alloc=0x10172348`, `pool_free=0x1017235A`, `memcpy=0x10172FB4`, `bzero=0x10173018` | 底座全命中 |
| **柔焦 (`soft-focus`)** | **1/1 (100%)** | 共用 `jpeg_encode=0x100A9EBA` | 直出 JPEG 前处理管线 |
| **胶片日期水印 (`date-stamp`)** | **3/4 (75%)** | `encode_gateway=0x100A9EBA`, `cache_inv=0x101DB04C`, `cache_clean=0x101DB010` | 共用 JPEG 前处理管线 |
| **竖拍界面 (`portrait-ui`)** | **12/14 (85.7%)** | 详见 `z50_feature_matrix.json` | 绝大多数 UI 挂点唯一命中 |
| **双击 ISO (`iso-double-click`)** | **3/4 (75%)** | `dequeue=0x102EFF4E`, `dequeue_ret=0x10172DCE`, `setting=0x1041E0F4` | 按键事件队列与 Z30 同构 |
| **星空红光模式 (`red-night`)** | **2/3 (66.7%)** | `disp_set_rgb_gamma=0x102684F8`（EXACT 32B） | 屏幕 RGB Gamma 函数逐字节相同 |
| **Open Gate 3:2 (`open-gate`)** | **8/12 (66.7%)** | `tile_list=0x100F7C5A`, `encode=0x10293602`, `mux=0x102C4EE4`, `level=0x102AA8FA` | 核心编码/封装/分辨率表 100% 匹配 |
| **1080p 超采样 (`oversampled-1080p`)** | **9/14 (64.3%)** | 详见 `z50_feature_matrix.json` | 依赖 `open-gate` |

---

## Tier 2：核心挂点命中，需补少量外围地址/适配（中期移植）

| 功能 | 扫描命中 | 核心发现与待补项 |
| :--- | :---: | :--- |
| **照片 LUT (`photo-lut`)** | **8/14 (57.1%)** | `jpeg_encode=0x100A9EBA` + 5 调用点、`isp_table_upload=0x1011385C`、`isp_apply_params=0x100E19F2`、`ipu_lut_unit31=0x1018D4AE` 全部命中；**另确认 Z50 原厂支持 `B:\NIKON\CUSTOMPC\*.NP3`**。详见 [LUT_AND_GRID_Z50.md](LUT_AND_GRID_Z50.md) |
| **扩展菜单框架与第 8 标签 (`menu-framework`)** | **7/14 (50%)** | 主标签分发函数命中 **`0x1041468A`** (`cmp r0, #7`)；需补 Z50 字体表与菜单对象偏移 |
| **两页 i 菜单 (`imenu-page2`)** | **8/14 (57.1%)** | 多数 i 菜单布局函数命中，需确认 Z50 i 菜单项表地址 |
| **预拍摄 (`pre-capture`)** | **7/12 (58.3%)** | 核心内存/拷贝/采集入口命中，需确认拍照队列缓冲 |
| **实况照片 (`live-photo`)** | **7/12 (58.3%)** | 与预拍摄共享核心路径 |
| **3D 跟踪 (`3d-tracking`)** | **6/11 (54.5%)** | `enter_tracking_mode=0x10410858`, `get_setting=0x1041E0F4` 已命中；需定位检测框写入点 |
| **六种画幅 (`aspect-profiles`)** | **6/12 (50%)** | 需补 Z50 裁剪/黑边取景框几何表 |
| **胶片颗粒 (`film-grain`)** | **2/4 (50%)** | 共用 `jpeg_encode=0x100A9EBA`；需补 NEF 颗粒元数据写入点 |
| **跟踪恢复 (`track-recover`)** | **2/4 (50%)** | 依赖 `3d-tracking` |
| **陀螺仪防抖 + Gyroflow (`gyro-evr`)** | **4/9 (44.4%)** | IMU 采样点 `0x101B0190` 已确认；需补 Z50 e-VR 结果挂点 |

---

## Tier 3：自动命中率较低，需基于 Ghidra 反编译单独逆向

| 功能 | 扫描命中 | 原因与切入点 |
| :--- | :---: | :--- |
| **自定义 DISP 与示波器 (`custom-disp`)** | 0/13 | Z50 LCD 控制器寄存器/DISP 窗口表与 Z30 地址不同（`0x20144000` 未出现），需在 `eg1630_026000.c.gz` 中定位直方图绘制入口 |
| **照片斑马纹 (`photo-zebra`)** | 3/14 | 需定位 Z50 斑马纹阈值/Fn 键列表 |
| **磨皮 (`skin-soften`)** | 1/3 | 共用 `jpeg_encode=0x100A9EBA` 即可做像素处理；人脸检测框锁存点需单独定位 |
| **NEF 压缩菜单 (`nef-menu`)** | 2/12 | 压缩模式枚举加载指令偏移不同（见 `nef/compression.py` 6 处 `ldrb`） |
| **星光视图 (`starlight`)** | 1/3 | 需定位曝光模拟/慢快门预览时序挂点 |
| **焦距显示 (`focal-length`)** | 1/4 | Z50 控件描述表结构与 Z30（`0x1032AC50`）不同 |
| **对焦框颜色 (`af-frame-colour`)** | 0/2 | 需定位 Z50 AF 框 RGB 颜色常量 |
| **对焦跳变确认 (`af-jump-confirm`)** | 0/2 | 需定位 Z50 AF 状态机挂点 |
| **主体护盾 (`subject-shield`)** | 0/3 | 依赖 AF 目标选择挂点 |
| **网络优先 (`net-priority`)** / **AF 优先 (`af-priority`)** | 0/0 | 需对照各自 Z30 C/Python payload 单独逆向 |

---

## Tier 4：已确认原厂固件差异，无法直接套用 Z30 补丁

| 功能 | 差异证据 | 结论 |
| :--- | :--- | :--- |
| **M 档 900 秒曝光 (`m900`)** | Z30 中 `movw r0, #0x11a3` 出现 **7 次**；Z50 中出现 **0 次** | Z50 原厂固件不含 `0x11A3` 扩展快门属性键，**不能直接移植 `m900`**（如需长曝光只能走完全不同的快门定时逻辑） |

---

## 整体推进路线图

1. **先打通 Layer 0 常驻底座（`EG163026.BIN`）**：补齐 `loader_cell`、确认 Z50 EG Flash 分区容量、用 `keystone-engine` + `unicorn` 跑通 `test_card_loader.py`。
2. **第一批功能上线（Tier 1，风险最低）**：`grid3x3`（九宫格）、`bitrate-slowmo-uncap`、`mtp-fast`、`video-rot`、`wifi-5ghz`（保留 Z50 保留槽）、`date-stamp`、`soft-focus`、`iso-double-click`、`red-night`、`shutter-sound`。
3. **第二批功能上线（Tier 2）**：`photo-lut`（优先路线 B 直出 JPEG 3D LUT + 原厂 `.NP3`）、`menu-framework`（第 8 标签）、`open-gate`、`oversampled-1080p`、`3d-tracking`、`portrait-ui`、`gyro-evr`。
4. **第三批功能（Tier 3）**：基于 `nikon-z50-firmware-tools/decompiled/eg1630_026000.c.gz` 逐项逆向补齐 `custom-disp` 示波器、`photo-zebra`、`nef-menu`、`focal-length`、`af-frame-colour` 等。
