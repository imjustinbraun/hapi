#ifndef MFD_RENDER_H
#define MFD_RENDER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "mfd_fb.h"
#include "mfd_json.h"

typedef struct {
    int64_t time_offset_s;  /* synced_now = local_time + time_offset_s */
    int     utc_offset_s;   /* local timezone offset from UTC (e.g. -21600 for CST) */
    bool    link_down;      /* true -> draw red LINK chip in footer */
    bool    flash_on;       /* toggled at 1 Hz for flashing warnings */
} mfd_render_ctx_t;

typedef struct {
    bool active;
    char url[512];
    char title[128];
    int  x, y, w, h;        /* interior pixel rect for video blit */
    int  src_w, src_h;      /* source stream dimensions (e.g. 1280x720) */
    char codec[16];         /* "h264" (default, HW) or "hevc" (software) */
} mfd_video_slot_t;

/* Render a full protocol v1 "page" JSON object onto fb (48x27 grid). */
void mfd_render_page(mfd_fb_t *fb, const mfd_json_val_t *page_msg,
                     const mfd_json_val_t *alerts_arr, const mfd_render_ctx_t *ctx);

/* Inspect page_msg for an active "video" widget; fills slot->active=true if found. */
void mfd_render_find_video(const mfd_fb_t *fb, const mfd_json_val_t *page_msg,
                           mfd_video_slot_t *slot);

#endif
