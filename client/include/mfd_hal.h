#ifndef MFD_HAL_H
#define MFD_HAL_H

#include <stdbool.h>
#include <stdint.h>

#include "mfd_fb.h"
#include "mfd_json.h"

#define MFD_HAL_MAX_REVEALS 128
#define MFD_HAL_MAX_BLINKS  32

typedef struct {
    int x, y, w, h;
    int t0_ms;
    int dur_ms;
    int dir; /* 0 = instant, 1 = left-to-right, 2 = top-to-bottom */
} mfd_hal_reveal_t;

typedef struct {
    int x, y, w, h;
    int t0_ms;
    int burst_ms;
    int period_ms;
    int idle_burst_ms;
    int dim_pct;
    uint32_t seed;
} mfd_hal_blink_t;

typedef struct {
    char host[128];
    int port;
    char token[256];

    uint16_t *bg_buf;
    uint16_t *fg_buf;
    int buf_w, buf_h;

    char cur_bg_url[256];
    char cur_fg_url[256];
    char cur_page_id[64];

    mfd_hal_reveal_t reveals[MFD_HAL_MAX_REVEALS];
    int n_reveals;
    mfd_hal_blink_t blinks[MFD_HAL_MAX_BLINKS];
    int n_blinks;

    bool active;
    int64_t start_ms;
    int64_t last_frame_ms;
} mfd_hal_t;

void mfd_hal_init(mfd_hal_t *h, const char *ws_url, const char *token);
void mfd_hal_free(mfd_hal_t *h);

/* Sync HAL state from current page JSON. Returns true if page is a HAL party-mode page. */
bool mfd_hal_sync(mfd_hal_t *h, const mfd_json_val_t *page, const char *page_id, int64_t now_ms);

/* Composite the HAL animated frame at now_ms into fb->backbuf. Returns true if drawn. */
bool mfd_hal_draw(mfd_hal_t *h, mfd_fb_t *fb, int64_t now_ms);

#endif
