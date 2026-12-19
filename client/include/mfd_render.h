#ifndef MFD_RENDER_H
#define MFD_RENDER_H

#include <stdint.h>
#include "mfd_fb.h"
#include "mfd_json.h"

typedef struct {
    int64_t time_offset_s;  /* synced_now = local_time + time_offset_s */
    int     utc_offset_s;   /* local timezone offset from UTC (e.g. -21600 for CST) */
    bool    link_down;      /* true -> draw red LINK chip in footer */
    bool    flash_on;       /* toggled at 1 Hz for flashing warnings */
} mfd_render_ctx_t;

/* Render a full protocol v1 "page" JSON object onto fb (48x27 grid). */
void mfd_render_page(mfd_fb_t *fb, const mfd_json_val_t *page_msg,
                     const mfd_json_val_t *alerts_arr, const mfd_render_ctx_t *ctx);

#endif
