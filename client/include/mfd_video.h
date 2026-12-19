#ifndef MFD_VIDEO_H
#define MFD_VIDEO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include <time.h>

#include "mfd_fb.h"
#include "mfd_render.h"

typedef struct {
    pid_t     pid;
    int       pipe_fd;
    char      url[512];
    char      title[128];
    char      codec[16];
    int       dst_x, dst_y, dst_w, dst_h;
    int       src_w, src_h;
    uint8_t  *frame_buf;
    size_t    frame_size;
    size_t    frame_got;
    int      *sx_lut;
    int      *sy_lut;
    int       lut_w, lut_h;
    time_t    next_retry_ts;
    time_t    fps_window_ts;
    int       fps_frames;
    int       last_fps;
    uint64_t  total_frames;
    bool      has_frame;
    uint64_t  shown_frames;
    time_t    shown_window_ts;
} mfd_video_t;

void mfd_video_init(mfd_video_t *v);
void mfd_video_stop(mfd_video_t *v);
/* Sync desired video slot from current page (starts/restarts/stops ffmpeg cleanly). */
void mfd_video_sync(mfd_video_t *v, const mfd_video_slot_t *slot);
/* Non-blocking drain of ffmpeg stdout pipe. Returns true if a complete frame was blitted into fb. */
bool mfd_video_poll(mfd_video_t *v, mfd_fb_t *fb);
/* Re-blit the last received frame into fb (e.g. after a UI redraw). */
void mfd_video_reblit(const mfd_video_t *v, mfd_fb_t *fb);

#endif
