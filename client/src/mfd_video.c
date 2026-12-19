#include "mfd_video.h"
#include "mfd_font.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static inline uint8_t clamp8(int v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

void mfd_video_init(mfd_video_t *v) {
    memset(v, 0, sizeof(*v));
    v->pid = -1;
    v->pipe_fd = -1;
}

static void free_luts(mfd_video_t *v) {
    free(v->sx_lut);
    free(v->sy_lut);
    v->sx_lut = NULL;
    v->sy_lut = NULL;
    v->lut_w = 0;
    v->lut_h = 0;
}

void mfd_video_stop(mfd_video_t *v) {
    if (v->pipe_fd >= 0) {
        close(v->pipe_fd);
        v->pipe_fd = -1;
    }
    if (v->pid > 0) {
        kill(v->pid, SIGTERM);
        int status = 0;
        for (int i = 0; i < 15; i++) {
            pid_t r = waitpid(v->pid, &status, WNOHANG);
            if (r == v->pid || r < 0) {
                v->pid = -1;
                break;
            }
            struct timespec ts = {0, 20000000}; nanosleep(&ts, NULL);
        }
        if (v->pid > 0) {
            kill(v->pid, SIGKILL);
            waitpid(v->pid, &status, 0);
            v->pid = -1;
        }
    }
    v->frame_got = 0;
    v->has_frame = false;
    v->url[0] = '\0';
    v->shown_frames = 0;
    v->shown_window_ts = 0;
}

static int start_ffmpeg(mfd_video_t *v) {
    int pfd[2];
    if (pipe(pfd) < 0) return -1;

    pid_t pid = fork();
    if (pid < 0) {
        close(pfd[0]);
        close(pfd[1]);
        return -1;
    }
    if (pid == 0) {
        /* Child: redirect stdout -> pipe, stdin & stderr -> /dev/null */
        close(pfd[0]);
        dup2(pfd[1], STDOUT_FILENO);
        close(pfd[1]);
        int dn = open("/dev/null", O_RDWR);
        if (dn >= 0) {
            dup2(dn, STDIN_FILENO);
            dup2(dn, STDERR_FILENO);
            if (dn > 2) close(dn);
        }
        /* Direct Protect RTSP decode. H.264 uses the Pi V4L2 M2M hardware decoder;
         * HEVC (no usable hardware decoder on the Pi 3) uses the software decoder.
         * Never log v->url (contains stream alias). */
        bool hevc = (strcmp(v->codec, "hevc") == 0 || strcmp(v->codec, "h265") == 0);
        char *argv_hw[] = {
            "ffmpeg", "-loglevel", "error", "-nostdin",
            "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-flags", "low_delay",
            "-c:v", "h264_v4l2m2m",
            "-i", v->url,
            "-an", "-sn", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-", NULL
        };
        char *argv_sw[] = {
            "ffmpeg", "-loglevel", "error", "-nostdin",
            "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-flags", "low_delay",
            "-threads", "3",
            "-c:v", "hevc",
            "-i", v->url,
            "-an", "-sn", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-", NULL
        };
        execvp("ffmpeg", hevc ? argv_sw : argv_hw);
        _exit(127);
    }

    close(pfd[1]);
    int flags = fcntl(pfd[0], F_GETFL, 0);
    if (flags >= 0) fcntl(pfd[0], F_SETFL, flags | O_NONBLOCK);

    v->pid = pid;
    v->pipe_fd = pfd[0];
    v->frame_got = 0;
    v->fps_window_ts = time(NULL);
    v->fps_frames = 0;
    fprintf(stderr, "mfd-video: started ffmpeg pid=%d (%dx%d -> %dx%d, %s)\n",
            (int)pid, v->src_w, v->src_h, v->dst_w, v->dst_h,
            (strcmp(v->codec, "hevc") == 0 || strcmp(v->codec, "h265") == 0) ? "hevc software" : "h264 hw");
    return 0;
}

static void ensure_buffers(mfd_video_t *v) {
    size_t need = (size_t)v->src_w * (size_t)v->src_h * 3 / 2;
    if (need != v->frame_size) {
        free(v->frame_buf);
        v->frame_buf = (uint8_t *)malloc(need);
        v->frame_size = v->frame_buf ? need : 0;
        v->frame_got = 0;
    }
    if (v->dst_w != v->lut_w || v->dst_h != v->lut_h) {
        free_luts(v);
        if (v->dst_w > 0 && v->dst_h > 0) {
            v->sx_lut = (int *)malloc((size_t)v->dst_w * sizeof(int));
            v->sy_lut = (int *)malloc((size_t)v->dst_h * sizeof(int));
            if (v->sx_lut && v->sy_lut) {
                for (int x = 0; x < v->dst_w; x++) v->sx_lut[x] = x * v->src_w / v->dst_w;
                for (int y = 0; y < v->dst_h; y++) v->sy_lut[y] = y * v->src_h / v->dst_h;
                v->lut_w = v->dst_w;
                v->lut_h = v->dst_h;
            }
        }
    }
}

void mfd_video_sync(mfd_video_t *v, const mfd_video_slot_t *slot) {
    if (!slot || !slot->active || !slot->url[0]) {
        if (v->pid > 0 || v->url[0]) {
            mfd_video_stop(v);
        }
        return;
    }

    bool same = (strcmp(v->url, slot->url) == 0 &&
                 strcmp(v->codec, slot->codec[0] ? slot->codec : "h264") == 0 &&
                 v->src_w == slot->src_w && v->src_h == slot->src_h &&
                 v->dst_x == slot->x && v->dst_y == slot->y &&
                 v->dst_w == slot->w && v->dst_h == slot->h);
    if (same && v->pid > 0) {
        snprintf(v->title, sizeof(v->title), "%s", slot->title);
        return;
    }

    if (v->pid > 0) mfd_video_stop(v);

    strncpy(v->url, slot->url, sizeof(v->url) - 1);
    v->url[sizeof(v->url) - 1] = '\0';
    strncpy(v->title, slot->title, sizeof(v->title) - 1);
    v->title[sizeof(v->title) - 1] = '\0';
    snprintf(v->codec, sizeof(v->codec), "%s", slot->codec[0] ? slot->codec : "h264");
    v->dst_x = slot->x;
    v->dst_y = slot->y;
    v->dst_w = slot->w;
    v->dst_h = slot->h;
    v->src_w = slot->src_w > 0 ? slot->src_w : 1280;
    v->src_h = slot->src_h > 0 ? slot->src_h : 720;
    ensure_buffers(v);
    v->next_retry_ts = 0;
    start_ffmpeg(v);
}

static void draw_hud_overlay(const mfd_video_t *v, mfd_fb_t *fb) {
    const mfd_font_face_t *f = mfd_font_nearest(20);
    int pad = 8;
    /* Top-left LIVE badge */
    char badge[160];
    snprintf(badge, sizeof(badge), "LIVE · %s", v->title[0] ? v->title : "CAM");
    int bw = mfd_font_measure(f, badge) + 16;
    int bh = f->cell_h + 6;
    mfd_fb_fill_rect(fb, v->dst_x + pad, v->dst_y + pad, bw, bh, MFD_COL_BLACK);
    mfd_fb_stroke_rect(fb, v->dst_x + pad, v->dst_y + pad, bw, bh, 1, MFD_COL_GREEN);
    mfd_font_draw(fb, f, v->dst_x + pad + 8, v->dst_y + pad + 3, badge, MFD_COL_GREEN);

    /* Top-right FPS readout */
    char fps_s[32];
    snprintf(fps_s, sizeof(fps_s), "%d FPS", v->last_fps);
    int fw = mfd_font_measure(f, fps_s) + 14;
    int fx = v->dst_x + v->dst_w - fw - pad;
    mfd_fb_fill_rect(fb, fx, v->dst_y + pad, fw, bh, MFD_COL_BLACK);
    mfd_fb_stroke_rect(fb, fx, v->dst_y + pad, fw, bh, 1, MFD_COL_CYAN);
    mfd_font_draw(fb, f, fx + 7, v->dst_y + pad + 3, fps_s, MFD_COL_CYAN);
}

void mfd_video_reblit(const mfd_video_t *v, mfd_fb_t *fb) {
    if (!v->has_frame || !v->frame_buf || !v->sx_lut || !v->sy_lut) return;
    int W = v->src_w, H = v->src_h;
    const uint8_t *Y = v->frame_buf;
    const uint8_t *U = Y + (size_t)W * (size_t)H;
    const uint8_t *V = U + (size_t)(W / 2) * (size_t)(H / 2);

    bool one_to_one = (v->dst_w == W && v->dst_h == H);
    for (int dy = 0; dy < v->dst_h; dy++) {
        int py = v->dst_y + dy;
        if (py < 0 || py >= fb->height) continue;
        int yy = one_to_one ? dy : v->sy_lut[dy];
        const uint8_t *yr = Y + (size_t)yy * (size_t)W;
        const uint8_t *ur = U + (size_t)(yy >> 1) * (size_t)(W >> 1);
        const uint8_t *vr = V + (size_t)(yy >> 1) * (size_t)(W >> 1);
        uint16_t *out = fb->backbuf + (size_t)py * (size_t)fb->width + v->dst_x;

        if (one_to_one && v->dst_x >= 0 && v->dst_x + W <= fb->width) {
            for (int x = 0; x < W; x++) {
                int c = yr[x] - 16;
                int d = ur[x >> 1] - 128;
                int e = vr[x >> 1] - 128;
                int c298 = 298 * c + 128;
                int r = clamp8((c298 + 409 * e) >> 8);
                int g = clamp8((c298 - 100 * d - 208 * e) >> 8);
                int b = clamp8((c298 + 516 * d) >> 8);
                out[x] = (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
            }
        } else {
            for (int dx = 0; dx < v->dst_w; dx++) {
                int px = v->dst_x + dx;
                if (px < 0 || px >= fb->width) continue;
                int xx = v->sx_lut[dx];
                int c = yr[xx] - 16;
                int d = ur[xx >> 1] - 128;
                int e = vr[xx >> 1] - 128;
                int c298 = 298 * c + 128;
                int r = clamp8((c298 + 409 * e) >> 8);
                int g = clamp8((c298 - 100 * d - 208 * e) >> 8);
                int b = clamp8((c298 + 516 * d) >> 8);
                out[dx] = (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
            }
        }
    }
    draw_hud_overlay(v, fb);
}

bool mfd_video_poll(mfd_video_t *v, mfd_fb_t *fb) {
    if (!v->url[0]) return false;

    if (v->pid < 0) {
        time_t now = time(NULL);
        if (now >= v->next_retry_ts) {
            start_ffmpeg(v);
        }
        return false;
    }

    if (v->pipe_fd < 0 || !v->frame_buf || v->frame_size == 0) return false;

    bool got_frame = false;
    /* Drain available bytes; if multiple frames are queued, keep the latest */
    for (int iter = 0; iter < 64; iter++) {
        size_t rem = v->frame_size - v->frame_got;
        ssize_t n = read(v->pipe_fd, v->frame_buf + v->frame_got, rem);
        if (n > 0) {
            v->frame_got += (size_t)n;
            if (v->frame_got >= v->frame_size) {
                v->frame_got = 0;
                v->has_frame = true;
                v->total_frames++;
                v->fps_frames++;
                time_t now = time(NULL);
                if (now > v->fps_window_ts) {
                    v->last_fps = v->fps_frames / (int)(now - v->fps_window_ts);
                    v->fps_frames = 0;
                    v->fps_window_ts = now;
                }
                got_frame = true;
            }
        } else if (n == 0) {
            /* EOF: ffmpeg exited */
            fprintf(stderr, "mfd-video: ffmpeg EOF, scheduling retry\n");
            char saved_url[512];
            snprintf(saved_url, sizeof(saved_url), "%s", v->url);
            saved_url[sizeof(saved_url) - 1] = '\0';
            mfd_video_stop(v);
            snprintf(v->url, sizeof(v->url), "%s", saved_url);
            v->next_retry_ts = time(NULL) + 5;
            break;
        } else {
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            if (errno == EINTR) continue;
            break;
        }
    }

    if (got_frame) {
        mfd_video_reblit(v, fb);
        v->shown_frames++;
        time_t now2 = time(NULL);
        if (v->shown_window_ts == 0) v->shown_window_ts = now2;
        if (now2 - v->shown_window_ts >= 10) {
            fprintf(stderr, "mfd-video: displayed %.1f fps over %ds (%s)\n",
                    (double)v->shown_frames / (double)(now2 - v->shown_window_ts),
                    (int)(now2 - v->shown_window_ts), v->codec[0] ? v->codec : "h264");
            v->shown_frames = 0;
            v->shown_window_ts = now2;
        }
    }
    return got_frame;
}
