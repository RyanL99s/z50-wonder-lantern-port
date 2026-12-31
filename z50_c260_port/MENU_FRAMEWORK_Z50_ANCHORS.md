# Nikon Z50 (C 2.60) `menu-framework` & `tab.py` 逆向锚点（2026-12-29）

> 所有地址均直接对照 `eg2090_0120a0.bi`（Z30 C 1.20）与 `eg1630_026000.bi`（Z50 C 2.60）字节和反汇编核实。

## 已 1-of-1 实锤的 Z50 地址

| 锚点 | Z30 (C 1.20) | Z50 (C 2.60) | 核实依据 |
| :--- | :--- | :--- | :--- |
| `PAGE_GET` (`getter`) | `0x104571FE` | **`0x1041468A`** | EXACT 8B；`page_tables` 字面量 @`0x104147D0` = `0xC2011538` |
| `route` | `0x103CE804` | **`0x10384326`** | EXACT 8B |
| `touch_page` | `0x10475A58` | **`0x10386C88`** | EXACT 16B |
| `text_ascii` | `0x10454EFE` | **`0x10413658`** | EXACT 16B |
| `text_utf16` | `0x10454F5A` | **`0x104136B4`** | EXACT 32B |
| `row`（行渲染） | `0x1045E33C` | **`0x1041B72C`** | 结构完全一致（`push.w {r0-r11, lr}; mov r8, r0; ldr r0, [r0, #0x28]; sub sp, #0xc`） |
| `tab_build`（图标表引用） | `0x1045E958` | **`0x1041BD30`** | `0x1041B94E` 读取；特殊控制 ID = `0x12AA` |
| `tab_refr`（图标表引用） | `0x1045F19C` / `0x1045F2B0` | **`0x1041C544`** / **`0x1041C680`** | EXACT 8B；共 2 处引用 `ICON_SETS` |
| `ICON_SETS`（9×6×u32） | `0x10734DB4` | **`0x10655BA0`** | `STRIPS + 0x40`；`set[8]` 为备用槽 `0xEA1` |
| `STRIPS`（8×2×u32） / literal | `0x10734D74` / `0x1045DAEC` | **`0x10655B60`** / **`0x1041AFB4`** | `0x1041AC60` 读取 |
| `strip_fn` | `0x1045D79A` | **`0x1041AC60`** | EXACT 8B |
| `RESOURCES` | `0xC1810194` | **`0xC180EAEC`** | `IMAGE_LOOKUP` 字面量 @`0x1046355C` |
| `IMAGE_LOOKUP` | `0x104ED4E2` | **`0x1046323A`** | EXACT 32B |
| `IMAGE_CLAMP` | `0x104ED418` | **`0x10463170`** | EXACT 32B |
| `PAGE_TABLE`（8×u16） / literal | `0x1074BFAC` / `0x10428A40` | **`0x1066C818`** / **`0x103F8298`** | 值 `[0x12, 0x28, 0xD1, 0x125, 0x190, 0x2A6, 0x33A, 0x0]` |
| `PAGE_TABLE_FN` | — | **`0x103F8068`** | 读取 `PAGE_TABLE` |
| `STORE_SITE` | `0x10428984` | **`0x103F8084`** | `movw r0, #0x3107`（Z50 上次标签属性键为 **`0x3107`**，非 Z30 的 `0x3D07`） |
| `RESTORE` | `0x10428A64` | **`0x103F8138`** | `movs r1,#1; movs r0,#2; push {r4,lr}; bl 0x1041468a` |
| `PROPERTY_GET` / `PROPERTY_SET` | — / `0x10465990` | **`0x1041E0F4`** / **`0x1041E100`** | `STORE_SITE` / `RESTORE` 直接调用 |

## 已实锤的 Z50 `TAB_META` 与 7 标签控件表（ROM 初始数据）

- **`TAB_META`（`page 1` 标签栏）@ `0x11D8798C`**：
  - `flags = 0x00001000`
  - `geom = 0x112895B0`
  - `layout = 0x11117668`
  - `controls = 0x11118488`（7 项 × 28 B）
  - `dispatch = 0x1111DCCC`
  - `rows = 0x00070007`（`(7 << 16) | 7`）
- **7 个原厂标签控件（`0x11118488..0x1111854B`，stride=28 B）**：
  - `[0]` `set=0`, `id=0x12A4` (Playback)
  - `[1]` `set=1`, `id=0x12A5` (Photo Shooting)
  - `[2]` `set=2`, `id=0x12A6` (Movie Shooting)
  - `[3]` `set=3`, `id=0x12A7` (Custom Settings)
  - `[4]` `set=4`, `id=0x12A8` (Setup Menu)
  - `[5]` `set=5`, `id=0x12A9` (Retouch)
  - `[6]` `set=6`, `id=0x12AA` (My Menu)

- **`TAB_META_RAM`（运行期 RAM 地址）@ `0xC187A378`**（page 1 `TAB_BAR_RAM = 0xC183770C` `+0x28` 处指针，即 `0xC1837734`，ROM 初值 `@0x11D44D48`）
- **`TAB_BAR_RAM` = `0xC183770C`**（slot 1：`id = 0x10002`, `parent = 0x0`, `meta = 0xC187A378`）；注：`0xC1837738`（`+44`）是 slot 2 子页（`id = 0x20002`, `parent = 0xC183770C`, `meta = 0xC187A390`, `2×2` 行），并非标签栏；`PAGE_TABLES_RAM` = `0xC2011538`
- **`SETUP_TAB` = `4`**（page `0x190`），`SETUP_TAB_EVENTS_ROM = 0x1111A34C`，打开事件 **`(0x24A, 0x24F, 0x263, 0x270)`**，`SETUP_TAB_OPEN_NOP = 0x1041CE20`（`bx lr`）

## 已实现（`z50_menu_min.py`，实验性第 8 标签菜单）
1. 原计划尝试 hook `ROW_RENDER (0x1041B72C)`，真机二分确认真实调用点 `0x1041BA84` 传入 `(page_obj, ctrl*, out_desc*, row_idx)` 与早期 3 参假设不符，导致 `MENU` 黑屏；现已**完全移除 `ROW_RENDER` hook**，保持原厂字节不变。
2. 现版 [z50_menu_min.py](z50_menu_min.py) 已按**路线 1** 升级为简体中文（纯 SD 卡 `WL.PATCH`，不重刷 `EG163026.BIN`）：保留 `ROW_CTRL_FLAGS = 0x1209` 以确保原厂 `0x1041B644` 构建值列控件，通过 `TEXT_UTF16_FN @ 0x104136B4`（样式 `0x75`，运行时表 `0xC201D9C8 + 0xE10 + 0x75*16 = 0xC201EF28` 字节 0 覆写为原厂 `font[2]` `0x106F4123` 847 字）写入槽 `280..290`，并包装 `root_cb[0]`（由原厂 `0x1041C4B2/0x1041C480/0x1041C35C` 在 `page_build` 后调用）把标题（`0x944`）、5 行标签（`0x104148D6`）与 5 行值（`0x10414924`）经 `WIDGET_BIND @ 0x10412E3E`（先 `kind=0` 再 `kind=3`）切换为 UTF-16。提供 **5 个开关**（`日期水印` / `暗红夜视` / `星光` / `噪点` / `柔焦`）与 `WLC2` 12 B `A:\Z50\WL.CFG` 持久化，复用原厂备用图标集 `set[8] = 0xEA1`（不挂接 `IMAGE_LOOKUP`）；构建期解析原厂 `font[2]` 校验零缺字且 ≤24 UTF-16 码元。
3. 最小版不移植 Z30 的 `shot`/`config`/`data`/`nav_0..3`/`ev_nop`；全程仅更新 SD 卡 `Z50/WL.PATCH`（不重刷 `EG163026.BIN`）。早期英文版 `0ab13223` 已在真机确认可进入第 8 标签并上下左右/OK 调整；最新 `review` 分支修复（路线 1 简体中文、首次空白、`WL.CFG` 重试、AAPCS 栈对齐与 `save_cfg` 失败重试）待上机复测。
4. 已知限制：当前路线 1 固定显示简体中文，未读取 Z50 语言属性 `0x1400`（`zh-Hans`/`zh-Hant` 枚举值尚未在 Z50 上验证）；`font[2]` 缺失 `胶`/`颗`/`粒`/`档`/`野`/`笼` 等字，因此行名使用 `噪点` 而非 `胶片颗粒`。

