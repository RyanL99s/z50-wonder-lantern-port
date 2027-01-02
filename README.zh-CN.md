# 非官方 Nikon Z50 (C 2.60) Wonder Lantern 移植 — WIP（单机真机初步验证）

[English](README.md) | **简体中文**

> **⚠️ 风险提示：仍属早期 WIP，无法保证 0% 变砖风险！**
>
> 当前常驻底座（`EG163026.BIN` `31,409,130 B`，`loader_cell=0xC19015F0`，`Z50_FS_OK=0x04390080`）已在 **1 台实体 Nikon Z50 (C 2.60)** 上刷入并启动（`WL.LOG` `S=0F` / `S=01`）。当前 `review` 分支包含 `battery-percent`（`0x1045B720` / `0xC2357E60`，已加构建字节断言与 4 项 Unicorn 测试）及 Z30 同款共享选择子页 `PICKER_PAGE (0x3B1)` + `ICON_SETS[7]`，本地通过 **`116/116` 主补丁 + `51/51` 菜单 + `5/5` 双核 `par_for` Unicorn（`python -O`）**。**仅单台机身初步验证，请勿在唯一主力机上盲刷！**
>
> **本仓库不包含任何尼康原厂固件或二进制补丁**。使用者必须自行从尼康官网获取官方 `Z_50_0260.bin`（及可选 `Z_30_0120.bin`）并在本地构建。
>
> 本项目为**非官方社区 WIP 衍生移植**，并非 Wonder Lantern 官方发布。遵循 [Wonder Lantern Community License](LICENSE)（免费、开源、不含尼康固件权利）。

---

## 一、工作方式（功能层 SD 卡加载、拔卡即还原）

沿用 Wonder Lantern Z30 的常驻加载器 v2.5 架构：
- **常驻 `EG163026.BIN`**：仅在原厂固件末尾增加 **`+5,040 B`** 加载器底座（保留原厂字库，`31,409,130 B` / `0x1DF43EA`，CRC-16 OK），不含任何功能补丁。
- **`Z50/WL.PATCH`**：全部 17 项功能代码放在 SD 卡中（WLCP Format 2；默认版 `20,472 B` / `tail=19,436 B` / `relocs=77` / `edits=27`，实验性中文菜单版 `31,300 B` / `tail=29,004 B` / `relocs=334` / `edits=36` / `init=2`，均通过 3-base 重定位校验），每次开机仅加载进 **RAM** 运行，**不写回 Flash**。
- **拔卡 / 安全模式还原**：拔掉 SD 卡，或放入空文件 `Z50/WL.SKIP`，重启即恢复原厂逻辑；内置 CRC (`S=07`)、`resident_id` (`S=05`)、原厂字节比对 (`S=09`) 三道保护，异常时零写入退出。
- **说明**：尼康 Z30 / Z50 目前没有已知的“完全零刷机纯 SD 卡冷启动（autoboot）”入口，因此必须先刷一次 5 KB 常驻加载器底座；**全部变砖风险也集中在首次刷入 `EG163026.BIN` 这一步**。

---

## 二、当前状态总览（17 / 37 已打包 + 实验性中文第 8 标签菜单，116 / 116 主补丁 + 51 / 51 菜单 + 5 / 5 双核 Unicorn PASS）

“已打包”不等于真机通过：8 项在单机上通过（高码率、视频自动方向、九宫格、星空红光、柔焦最高约 34% 亮区、胶片颗粒 Pass 5、日期水印 `1` 档、星光 `2` 档），其余为部分成功、未触发或尚未实测。

> **真机使用提示（已知限制）**：**`色彩滤镜`（`photo-lut`）叠加 `噪点=3` 时建议单拍**；高速连拍退出回放后可能短暂黑屏（等待一会可自行恢复或重启恢复，无需拔电池，照片已保存）。另奇数宽度且 `c_stride == w` 时 `odd1` 边界路径存在写越 1 字节的潜伏已知限制（Z50 实拍均为偶数宽）。

| # | 功能 | 控制方式 | 状态 |
| :---: | :--- | :--- | :--- |
| 1 | 高码率录像 (`bitrate-slowmo-uncap`) | 常开（表 `0x106459CC`，512/512B 一致） | **真机 PASS**（`DSC_1495.MOV` 4K 29.97p 视频 `143,417 kbps` / 总 `144,886 kbps`，安全限 `<180 Mbps`） |
| 2 | Wi-Fi 5 GHz (`wifi-5ghz`) | 常开（表 `0x112B6D0C` → RAM 副本，34 槽 = 槽 0 占位 + 22 有效 + 11 保留） | **真机部分**（热点连通，手机显示 Wi-Fi 3 / 2.4 GHz；上游仅改国家请求表不强制切 5 GHz） |
| 3 | 视频自动方向 (`video-rot`) | 常开（`0x102C4EDA` / `0x102C42FA`） | **真机 PASS**（竖拍视频电脑端自动竖屏） |
| 4 | MTP 加速 (`mtp-fast`) | 常开（`0x1053C0DC`） | Unicorn PASS（暂未真机测） |
| 5 | 九宫格 3×3 (`grid3x3`) | 原生 `d8` 开关（6 字节 `0x106627C2..0x1066280E`） | **真机 PASS**（原生 `d8` 显示 3×3 九宫格） |
| 6 | 星空红光 (`red-night`) | `Z50/REDNIGHT.ON`（`1`/`2`/`3`） | **真机 PASS (`2` 档，`2f07a97c`)**：纯暗红（`[sp,#152]`）+ `rn_apply`/`rn_keepalive` **开机与休眠唤醒均自动恢复暗红**（首次回调前短暂闪一下原色，无需进菜单） |
| 7 | 柔焦 (`soft-focus`) | `Z50/SOFT.ON`（`1`/`2`/`3`） | **真机 PASS (`62bbc235`，单机最高 `33.7%` 亮区)**：寄存器常驻 + 8 字展开 32B 突发并融合 `film-grain`（`DSC_1559` `31.4%` 亮场 `2 s`、`DSC_1563..1565` 三连拍 `135.6 MB` 零卡死、每张落盘约 `2–3 s`，`>50%` 纯天空待补测） |
| 8 | 真 3D LUT 直出 JPEG (`photo-lut`) | `Z50/LUT.BIN` 或菜单第 6 行（`LUT01..08.BIN`，`WL3L` 17³） | **真机部分通过 (`25928f89`/`2f07a97c`)**：`128 KiB` `32³` 9-bit delta-YUV + 32 B 突发 + 无损展开快路径（`NV16` 平滑 `15.82 insns/px`，`lut_R=0.50`）；**槽位切换色彩确实变化（缓存一致性 PASS），单张带色落盘约 `3 s`（`DSC_1568..1587`，含黑白 `uniqY=256`）**；已知限制：`LUT + 噪点=3` 连拍退出回放后可能短暂黑屏（可等待或重启恢复、无需拔电池，照片已保存；**叠加噪点建议单拍**） |
| 9 | 胶片颗粒 (`film-grain`) | `Z50/GRAIN.ON`（`1`/`2`/`3`） | **真机 PASS**（`GRAIN.ON=3 + STAMP.ON=1`：`739 ms`，**7.24x**；`ms_clock` 动态种子真机证实：`DSC_1588` vs `DSC_1589` 残差相关系数 = **`-0.0179`**） |
| 10 | 日期水印 (`date-stamp`) | `Z50/STAMP.ON`（`1`/`2`） | **真机 PASS（`1` & `2` 档）**（橙色 `'YY MM DD` / `'YY MM DD HH:MM` 真机确认正常、无重影） |
| 11 | 双击 ISO 切换自动 ISO (`iso-double-click`) | `Z50/ISODBL.ON`（`1`） | **真机未触发**（掩码 `(1, 0x20000000)` 待真机抓键） |
| 12 | 星光视图 (`starlight`) | `Z50/STAR.ON`（`1`/`2`/`3`） | **真机 PASS**（`2` 档 1/8s 明显提亮，流畅稳定） |
| 13 | 网络任务优先级 (`net-priority`) | `Z50/NETPR.ON`（`1`/`2`） | Unicorn PASS（待真机测） |
| 14 | AF 优先级 (`af-priority`) | `Z50/AFPRI.ON`（`1`） | Unicorn PASS（待真机测） |
| 15 | 自定义快门声音 (`shutter-sound`) | `Z50/SHUTTER.ON`（`1`–`6`）+ `Z50/SHUTTER.WAV` | Unicorn PASS（待真机测；Z30 静音键 `0x188C` 在 Z50 不存在） |
| 16 | 跟踪找回 / 遮挡防跳 (`track-recover`) | `Z50/TRKREC.ON`（`1`） | Unicorn PASS（待真机测） |
| + | 第 8 标签机内菜单 (`menu-min`，实验版) | `z50_menu_min.py`（`output/z50_card_menu_test/`，6 行，路线 1 简体中文，`WLC2` 12 B `WL.CFG`） | **真机 PASS（6 行核心交互 + 串字重查 PASS）**：简体中文正常显示、暗红开机/唤醒自动恢复、实体 `OK`（`key=0x1B -> 0x270`）保存 `WL.CFG` 不切换，**加入第 6 行后切回 Setup 与回放无串字 PASS**（维护者确认 `2027-01-01`），LUT 切槽色彩变化 PASS（`load_lut_slot` 已补展开前清 `lut_yuv_ptr` 与 `dmb ish`） |

### 暂未打包的功能（坚持零猜地址原则）
- **已找到部分核心锚点，待补单位/数据或重编译 C 载荷**：`af-jump-confirm`（`SITE=0x10196BC0`、`DECISION=0xC1890318`、`TO_STEPS=0x101B14A5`、`LENS_FACTORS=0xC21A49C0` 已确认，待补 `AF_MODE` 与 `HALF_PRESS`）、`battery-percent`（4/4 绘制钩子含 `CLEAR 0x1045D3F2` + `BatteryCheckService` `0xC23582F0`/`0xC23582F4` 已定位，待真机确认电压单位）、`focus-lock`（命令 `0x48` 构建器 `0x1010244C`、`BUFFER 0x100CE68C` 与 `LensInfo_c` `0x101633CC..0x10163B1E` 已定位，待补 `DIST`/`POS`/`SERIAL` 并重编译 C 载荷）、`nef-compression`（仅 1/6 命中 `0x101D0210`）、`iso-double-click` 录像子项 `0xC08` 与锁检查。
- **大型多钩子专属系统（待逐项 Ghidra 逆向）**：`imenu-page2`、`portrait-ui`、`open-gate`、`oversampled-1080p`、`pre-capture`、`live-photo`、`3d-tracking`、`gyro-evr`、`aspect-profiles`、`af-tracker`、`custom-disp`、`photo-zebra`、`skin-soften`、`focal-length`、`af-frame-colour`、`subject-shield`。
- **原厂差异确认无法直接移植**：`m900`（`movw r0, #0x11a3` 在 Z30 出现 7 次，在 Z50 出现 **0 次**）。

---

## 三、已完成静态安全审计发现（欢迎开发者复核）

1. **`ex1630_021000.bi` 不是固件更新器**：该文件（`524,290 B`，Cortex-M 向量表位于 `0x08000000`）中对 `EG1630`、`BIN`、`CRC`、`Z_50`、`UPDATE`、`FLASH` 均为 **0 命中**，是副/电源 MCU 固件。真正的更新器位于 **`EG` (`eg1630_026000.bi`) 内部**：分发表 `0x11368550`（16 B 步长）为 `EX1630??.BIN` → `0x101B7EA7`、`EG1630??.BIN` → `0x101B7EA3`、`Z_50_???.BIN` → `0x0`（空指针）、`_TPT01??.BIN` → `0x101B7EAB`；三个非空回调均为 `movs r0, #1; bx lr`。
2. **`loader_cell` 已迁至 `0xC19015F0` 并加固校验（详见 [HOOK_AND_LOADER_CELL_AUDIT.md](z50_c260_port/HOOK_AND_LOADER_CELL_AUDIT.md)）**：
   - 从 `bodyvr + 0x3F0`（`0xC19019F0`）迁入 `th_brk` 与 `bodyvr` 之间 `0xD8` B 全零对齐空白区 `0xC1901528..0xC19015FF`（`0` 静态引用，低于 `scatter[11]` ZI 起点 `0xC1901A00` 共 `0x410` B；注意静态无引用本身不能单独证明运行期绝对空闲）。
   - 按 `@RealCaCl2` 在 `wonder-lantern-z30#154` 的审阅建议：`build_z50_card.py` 已将 `assert` 替换为显式 `ValueError`（`validate_loader_cell` + `Z50_KNOWN_OCCUPIED_RANGES`，`python -O` 下仍生效），保留旧哈希对照表，并补齐负向测试与 `0x5e0aec7f` ↔ `0x5710151b` 双向 `S=05` 错配拒绝测试（当时 `python -O` 下 `94/94` PASS；当前已扩展至 **`112/112` 主补丁 + `47/47` 菜单 PASS**）。
   - 同时修复致命常量 **`Z50_FS_OK`: `0x04370080` → `0x04390080`**（Z50 中 `130` 处命中）及真机捕获的 **`jpeg_encode @ 0x100A9EBA` 漏解引用 `[r0]`**（`r0` 为 `desc**`）。
3. **IMU 触发钩子（`0x101B0190`）与 Z30 同构**：Z50 `fff781fc 0128 c7d1` vs Z30 `0x1021C360` `fff76afc 0128 c7d1`。
4. **容量边界**：输出 `EG163026.BIN` 为 `31,409,130 B`（`0x1DF43EA`），距 `0x1E00000`（30 MiB）仍有约 **47 KiB** 余量，距 32 MiB 仍有约 **2.05 MiB** 余量。

### 仍请审阅者重点帮忙核查的问题
1. `EG` 更新器刷写流程中，在 `movs r0, #1; bx lr` 回调之外是否还有隐藏签名/Gen 2 摘要校验？
2. Z50 物理 EG Flash 分区真实上限是否确定高于 `0x1DF43EA`？
3. `0xC19015F0`（位于 `th_brk` 与 `bodyvr` 之间 `0xD8` B 全零空白区，已通过单机真机启动）在 Wi-Fi / 录像 / 连拍高负载长期运行下是否存在越界覆盖风险？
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
| `EG163026.BIN`（`31,409,130 B`，`loader_cell=0xC19015F0`，`Z50_FS_OK=0x04390080`，`resident_id=0x5e0aec7f`） | `22901258828262fce520264ccc4a28863143c273aa85bc725c2f8b33f69515d0` | 本机 `check_repro.py` + **1× 实体 Z50 C 2.60（`S=0F` / `S=01`）** *(旧 `0xC19019F0`/`0x04370080` 构建 `e1d34164...` 已留档审计表，曾由 `Fenestra#22` 复现)* |
| `Z50/WL.PATCH`（`20,472 B`，`tail=19,436 B`，`relocs=77`，`edits=27`，`init=1`，`body_crc32=0x388fac5e`，`resident_id=0x5e0aec7f`） | `d9226cd6ab52ee649d8a90c82f0084295551dff06eab1e025dfbb820deb2f3fc` | 本机 `check_repro.py`（**116/116** 主补丁 + **5/5** 双核 `par_for` Unicorn，`python -O`；新增 `battery-percent` @ `0x1045B720` / `0xC2357E60`，已加构建字节校验与 4 项 Unicorn 测试；电压估算值中段误差约 ±10%，半按快门采样后显示/更新） |
| 实验版菜单 `Z50/WL.PATCH`（`31,300 B`，`tail=29,004 B`，`relocs=334`，`edits=36`，`init=2`，`body_crc32=0xf345cb7e`，简体中文路线 1，6 行 + Z30 同款共享选择子页 `0x3B1` + `PICKER_CTRL_FLAGS=0x3009` + `ICON_SETS[7]`） | `b4ea60b4105f9fa1237d7352b18f62c57b76ba73b7edfaa307cde5bf30b664ae` | 本机 `check_repro.py` + `test_z50_menu_unicorn.py`（**51/51** Unicorn；补齐 `root_layout`/`picker_layout` 32 B 终止符与 `picker_active_cell` 守卫，`263..279` 与 `0x12D4..0x12DC` 在 28 B 菜单控件表扫描 **0 命中**）。**真机已测**：`PICKER_PAGE` 返回恢复左栏、`ROOT_PAGE` 左键退回标签栏、`ICON_SETS[7]` 深色原厂 6 态图标、电量百分比半按快门后显示、`8:夜景` 翻页正常（`0x3009`）、取消/提交/`MENU` 退出及 Setup/回放/拍摄无串字。**真机待测**：子页顶部标题显示对应行名（而非 `微光插件`） |
| 核心原生函数（`memcpy`/`bzero`/`memcpy_arm`/`cache_*`） | `0x10172FB4` / `0x10173018` / `0x1017306C` / `0x101DB010/4C/80` | 与 `n510z/z50-firmware-re` `symbols.json` **完全一致** |
| T-Kernel SVC（`tk_chg_pri`/`td_ref_dsname`） | `0x10035E48`（`0x80090200`）/ `0x10035D3C`（`0x802E0300`） | 与 `n510z/z50-firmware-re` `z50-svc.json` **完全一致** |
| 实体机只读 SAPP 探针（0 NOR 写入） | Boot 128K `0x0FD0999D` / 256K `0x7EAD26AD` / MAIN `0x8921510D`（`12.47 s`） | 实体 Z50 C 2.60（64 GB exFAT 原生可用；NOR 末尾 2B CRC-16 留 `0xFFFF`） |

---

## 四、本地构建与 Unicorn 仿真复现

> **CI 范围说明：** GitHub Actions（`main` + `review`）只跑 Python 语法检查、源码卫生检查与 `.cube` 转换器自检。Unicorn 测试（`116/116` 主补丁 + `51/51` 菜单 + `5/5` 双核 `par_for`）与固件构建需要本地自备官方固件，**不在 CI 中运行**；相关结果为本地验证，可按以下步骤复现。注意：`check_repro.py` 在本地缺少上游目录或实验版菜单产物时会打印 `[WARN]` 并跳过对应校验，属于本地复现检查。

环境依赖：Python 3.11+（`pip install -r requirements.txt`），同级目录放置 `wonder-lantern-z30-main` 与自行解包的官方固件：
- `Z_50_0260.bin`（SHA-256：`69745c9e8f3156e936918e62a4a1fad18e7078e9ea3b95d8b8e08144b1542e49`）→ `firmware/z50_unpacked/eg1630_026000.bi`
- `Z_30_0120.bin`（SHA-256：`1a5449ef505f1f347ed4e066a6a3f588ea542240680e83f4ebcae3b16da3434a`）→ `firmware/z30_unpacked/eg2090_0120a0.bi`

```powershell
# 1. 校验 CameraProfile 锚点（0 错误）
python z50_c260_port/verify_z50_profile.py

# 2. 本地构建 EG163026.BIN 与 Z50/WL.PATCH（python -O 下同样安全）
python -O z50_c260_port/build_z50_card.py

# 3. 校验可复现哈希、仓库卫生与安全不变量（<180 Mbps、原生 d8 九宫格等）
python z50_c260_port/check_repro.py

# 4. 执行全部 108 项主补丁 + 43 项菜单 Unicorn ARMv7 端到端仿真测试
python -O z50_c260_port/test_z50_card_unicorn.py
python -O z50_c260_port/z50_menu_min.py
python -O z50_c260_port/test_z50_menu_unicorn.py

# 5. 可选：自检并转换任意 Adobe .cube 3D LUT 为 17x17x17 WL3L（Z50/LUT.BIN）
python z50_c260_port/cube_to_z50_lut.py --self-test
python z50_c260_port/cube_to_z50_lut.py your_look.cube output/z50_card/Z50/LUT.BIN
```
