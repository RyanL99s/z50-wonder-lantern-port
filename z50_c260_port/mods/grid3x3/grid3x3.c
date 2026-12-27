/* SPDX-License-Identifier: MIT
 * Cross-body 9-grid (3x3 rule-of-thirds) overlay mod for Wonder Lantern Core API v6+.
 * Works on any body whose Core provides "wl.camera", "wl.draw", and overlay_bus
 * (Z30 C 1.20, and future Z50 C 2.60 via overlay_bus_site 0x1045B720 / vg_rect 0x1045CEB0).
 *
 * Zero hardcoded body addresses. Draws 4 crisp translucent lines at x=240,480 and y=160,320
 * on the 720x480 live-view OSD, with optional menu toggle saved to WL.CFG ("G3X3").
 */
#include "wl_sdk.h"

#define CFG_TAG   0x33583347u  /* 'G3X3' */
#define OSD_W     720
#define OSD_H     480
#define LINE_T    1
#define GRID_RGBA 0x99FFFFFFu  /* semi-transparent white */

enum {
    MODE_OFF = 0,
    MODE_3X3 = 1,
    MODE_3X3_CROSS = 2,
};

enum {
    ITEM_MODE = 1,
};

WL_MOD_META(
    .mod_id = "wl.grid3x3",
    .version = WL_VER(1, 0),
    .min_core_api = 6,
    .priority = 60,
    .required_caps = WL_CORE_FLAG_OVERLAY | WL_CORE_FLAG_SERVICES | WL_CORE_FLAG_CFG | WL_CORE_FLAG_MENU,
    .name = "3x3 Grid",
    .author = "Wonder Lantern Z50 Port"
);

static const wl_core_api_t *g_api;
static const wl_camera_ops_t *g_cam;
static const wl_draw_ops_t *g_draw;
static uint32_t g_mode = MODE_3X3;
static uint32_t g_drawn = 0;

static void draw_grid(int clear) {
    const int32_t x1 = OSD_W / 3;
    const int32_t x2 = (OSD_W * 2) / 3;
    const int32_t y1 = OSD_H / 3;
    const int32_t y2 = (OSD_H * 2) / 3;

    if (clear) {
        g_draw->clear_rect(x1, 0, LINE_T, OSD_H);
        g_draw->clear_rect(x2, 0, LINE_T, OSD_H);
        g_draw->clear_rect(0, y1, OSD_W, LINE_T);
        g_draw->clear_rect(0, y2, OSD_W, LINE_T);
        g_draw->clear_rect(OSD_W / 2 - 8, OSD_H / 2, 17, LINE_T);
        g_draw->clear_rect(OSD_W / 2, OSD_H / 2 - 8, LINE_T, 17);
        return;
    }

    if (g_mode == MODE_OFF) {
        return;
    }

    /* Two vertical + two horizontal rule-of-thirds lines */
    g_draw->fill_rect(x1, 0, LINE_T, OSD_H, GRID_RGBA);
    g_draw->fill_rect(x2, 0, LINE_T, OSD_H, GRID_RGBA);
    g_draw->fill_rect(0, y1, OSD_W, LINE_T, GRID_RGBA);
    g_draw->fill_rect(0, y2, OSD_W, LINE_T, GRID_RGBA);

    /* Optional subtle center crosshair */
    if (g_mode == MODE_3X3_CROSS) {
        g_draw->fill_rect(OSD_W / 2 - 8, OSD_H / 2, 17, LINE_T, GRID_RGBA);
        g_draw->fill_rect(OSD_W / 2, OSD_H / 2 - 8, LINE_T, 17, GRID_RGBA);
    }
}

static void on_overlay(void *ctx) {
    (void)ctx;
    if (!g_draw || !g_cam->is_photo_liveview()) {
        return;
    }
    if (g_mode != MODE_OFF) {
        draw_grid(0);
        g_drawn = 1u;
    } else if (g_drawn) {
        draw_grid(1);
        g_drawn = 0u;
    }
}

static uint32_t menu_get(uint32_t item_id, void *ctx) {
    (void)ctx;
    return (item_id == ITEM_MODE) ? g_mode : 0u;
}

static void menu_set(uint32_t item_id, uint32_t value, void *ctx) {
    (void)ctx;
    if (item_id != ITEM_MODE) {
        return;
    }
    g_mode = value % 3u;
    if (g_draw && g_drawn && g_mode != MODE_3X3_CROSS) {
        draw_grid(1);
        g_drawn = 0u;
    }
    uint32_t rec[4] = { g_mode, 0u, 0u, 0u };
    (void)g_api->cfg_write(CFG_TAG, rec);
}

static const char *const g_mode_opts[] = {
    WL_TEXT("Off", "\xe5\x85\xb3\xe9\x97\xad", "\xe9\x97\x9c\xe9\x96\x89"),
    WL_TEXT("3x3", "\xe4\xb9\x9d\xe5\xae\xab\xe6\xa0\xbc", "\xe4\xb9\x9d\xe5\xae\xae\xe6\xa0\xbc"),
    WL_TEXT("3x3+", "\xe4\xb9\x9d\xe5\xae\xab\xe6\xa0\xbc+\xe5\x8d\x81\xe5\xad\x97", "\xe4\xb9\x9d\xe5\xae\xae\xe6\xa0\xbc+\xe5\x8d\x81\xe5\xad\x97"),
};

static const wl_menu_item_t g_items[] = {
    {
        .id = ITEM_MODE,
        .kind = WL_MENU_CHOICE,
        .count = 3u,
        .label = WL_TEXT("3x3 Grid", "\xe4\xb9\x9d\xe5\xae\xab\xe6\xa0\xbc\xe7\xbd\x91\xe6\xa0\xbc", "\xe4\xb9\x9d\xe5\xae\xae\xe6\xa0\xbc\xe7\xb6\xb2\xe6\xa0\xbc"),
        .options = g_mode_opts,
    },
};

static const wl_menu_page_t g_menu = {
    .title = WL_TEXT("3x3 Grid", "\xe4\xb9\x9d\xe5\xae\xab\xe6\xa0\xbc", "\xe4\xb9\x9d\xe5\xae\xae\xe6\xa0\xbc"),
    .count = 1u,
    .items = g_items,
    .get = menu_get,
    .set = menu_set,
    .ctx = 0,
};

int wl_mod_init(const wl_core_api_t *api) {
    g_api = api;
    g_cam = (const wl_camera_ops_t *)wl_get_service(api, WL_SERVICE_CAMERA, 1u);
    g_draw = (const wl_draw_ops_t *)wl_get_service(api, WL_SERVICE_DRAW, 1u);
    if (!g_cam || !g_draw) {
        return 0;
    }
    uint32_t rec[4] = { 0 };
    if (api->cfg_read(CFG_TAG, rec) && rec[0] <= MODE_3X3_CROSS) {
        g_mode = rec[0];
    }
    if (!wl_register_overlay(api, 60u, on_overlay, 0)) {
        return 0;
    }
    if (WL_API_HAS(api, register_menu) && api->register_menu) {
        (void)api->register_menu(&g_menu);
    }
    return 1;
}
