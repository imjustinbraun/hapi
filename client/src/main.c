#include "mfd_fb.h"
#include "mfd_font.h"
#include "mfd_json.h"
#include "mfd_render.h"
#include "mfd_video.h"
#include "mfd_ws.h"

#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int s) { (void)s; g_stop = 1; }

static int read_token_file(const char *path, char *buf, size_t cap) {
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    if (!fgets(buf, (int)cap, f)) { fclose(f); return -1; }
    fclose(f);
    size_t n = strlen(buf);
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) {
        buf[--n] = '\0';
    }
    return n > 0 ? 0 : -1;
}

static void apply_patch(mfd_json_val_t *page, const mfd_json_val_t *patch) {
    const mfd_json_val_t *ops = mfd_json_get(patch, "ops");
    const mfd_json_val_t *widgets = mfd_json_get(page, "widgets");
    if (!ops || ops->type != JSON_ARRAY || !widgets || widgets->type != JSON_ARRAY) return;
    for (size_t i = 0; i < ops->u.arr.len; i++) {
        const mfd_json_val_t *op = ops->u.arr.items[i];
        const char *id = mfd_json_str(op, "id", NULL);
        const mfd_json_val_t *set = mfd_json_get(op, "set");
        if (!id || !set || set->type != JSON_OBJECT) continue;
        for (size_t j = 0; j < widgets->u.arr.len; j++) {
            mfd_json_val_t *w = widgets->u.arr.items[j];
            const char *wid = mfd_json_str(w, "id", "");
            if (strcmp(wid, id) == 0) {
                mfd_json_obj_merge(w, set);
                break;
            }
        }
    }
}

int main(int argc, char **argv) {
    const char *ws_url = NULL;
    const char *client_id = "ale-office";
    const char *token_file = NULL;
    const char *fb_dev = "/dev/fb0";
    const char *ppm_out = NULL;
    bool once = false;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--ws") == 0 && i + 1 < argc) ws_url = argv[++i];
        else if (strcmp(argv[i], "--client-id") == 0 && i + 1 < argc) client_id = argv[++i];
        else if (strcmp(argv[i], "--token-file") == 0 && i + 1 < argc) token_file = argv[++i];
        else if (strcmp(argv[i], "--fb") == 0 && i + 1 < argc) fb_dev = argv[++i];
        else if (strcmp(argv[i], "--ppm") == 0 && i + 1 < argc) ppm_out = argv[++i];
        else if (strcmp(argv[i], "--once") == 0) once = true;
    }

    if (!ws_url || !token_file) {
        fprintf(stderr, "Usage: %s --ws ws://host:port/ws --client-id ID --token-file PATH [--fb /dev/fb0] [--ppm out.ppm] [--once]\n", argv[0]);
        return 2;
    }

    char token[256] = {0};
    if (read_token_file(token_file, token, sizeof(token)) < 0) {
        fprintf(stderr, "mfd-client: failed to read token file\n");
        return 2;
    }

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    signal(SIGPIPE, SIG_IGN);

    mfd_fb_t fb;
    if (ppm_out) {
        if (mfd_fb_open_software(&fb, 1920, 1080) < 0) {
            fprintf(stderr, "mfd-client: software fb init failed\n");
            return 1;
        }
    } else {
        if (mfd_fb_open_device(&fb, fb_dev) < 0) {
            perror("mfd-client: open fb");
            return 1;
        }
    }

    mfd_video_t video;
    mfd_video_init(&video);

    mfd_render_ctx_t ctx = { .time_offset_s = 0, .utc_offset_s = -21600, .link_down = true, .flash_on = true };
    mfd_json_val_t *cur_page = NULL;
    mfd_json_val_t *alerts = NULL;
    int cur_rev = 0;
    char cur_page_id[64] = "";
    time_t started = time(NULL);
    time_t last_status = 0;
    time_t last_redraw = 0;
    int backoff_s = 1;

    while (!g_stop) {
        mfd_ws_t ws;
        fprintf(stderr, "mfd-client: connecting to %s as %s...\n", ws_url, client_id);
        if (mfd_ws_connect(&ws, ws_url, 5000) < 0) {
            ctx.link_down = true;
            mfd_video_stop(&video);
            if (cur_page) {
                mfd_render_page(&fb, cur_page, alerts, &ctx);
                mfd_fb_present(&fb);
            }
            fprintf(stderr, "mfd-client: connect failed, retrying in %ds\n", backoff_s);
            sleep((unsigned int)backoff_s);
            backoff_s = backoff_s < 30 ? backoff_s * 2 : 30;
            continue;
        }

        backoff_s = 1;
        ctx.link_down = false;

        /* Send protocol v1 hello (token never logged) */
        char hello[1024];
        snprintf(hello, sizeof(hello),
                 "{\"v\":1,\"t\":\"hello\",\"client_id\":\"%s\",\"token\":\"%s\",\"proto\":1,"
                 "\"build\":\"mfd-client-c-0.2\",\"display\":{\"w\":%d,\"h\":%d,\"hz\":60,\"scale\":1.0},"
                 "\"caps\":{\"video\":[\"h264\"],\"max_streams\":1,\"fonts\":[16,20,24,28,32,40,56,88,120]}}",
                 client_id, token, fb.width, fb.height);
        if (mfd_ws_send_text(&ws, hello, strlen(hello)) < 0) {
            mfd_ws_close(&ws);
            continue;
        }
        fprintf(stderr, "mfd-client: connected and sent hello\n");

        while (!g_stop && ws.connected) {
            /* Multiplex websocket fd and optional ffmpeg video pipe fd via poll() */
            struct pollfd pfds[2];
            nfds_t nfds = 1;
            pfds[0].fd = ws.fd;
            pfds[0].events = POLLIN;
            pfds[0].revents = 0;
            if (video.pipe_fd >= 0) {
                pfds[1].fd = video.pipe_fd;
                pfds[1].events = POLLIN;
                pfds[1].revents = 0;
                nfds = 2;
            }

            int pr = poll(pfds, nfds, video.pipe_fd >= 0 ? 50 : 1000);
            bool dirty = false;

            if (pr > 0 && (pfds[0].revents & (POLLIN | POLLERR | POLLHUP))) {
                char *msg_str = NULL;
                int r = mfd_ws_recv_text(&ws, &msg_str, 50);
                if (r < 0) break;

                if (r > 0 && msg_str) {
                    mfd_json_val_t *m = mfd_json_parse(msg_str);
                    free(msg_str);
                    if (m) {
                        const char *t = mfd_json_str(m, "t", "");
                        if (strcmp(t, "config") == 0) {
                            const mfd_json_val_t *clk = mfd_json_get(m, "clock");
                            if (clk) {
                                double ems = mfd_json_num(clk, "epoch_ms", 0);
                                if (ems > 0) ctx.time_offset_s = (int64_t)(ems / 1000.0) - (int64_t)time(NULL);
                                ctx.utc_offset_s = (int)mfd_json_num(clk, "utc_offset_s", -21600);
                            }
                            mfd_json_free(m);
                        } else if (strcmp(t, "time") == 0) {
                            double ems = mfd_json_num(m, "epoch_ms", 0);
                            if (ems > 0) ctx.time_offset_s = (int64_t)(ems / 1000.0) - (int64_t)time(NULL);
                            ctx.utc_offset_s = (int)mfd_json_num(m, "utc_offset_s", ctx.utc_offset_s);
                            mfd_json_free(m);
                        } else if (strcmp(t, "ping") == 0) {
                            int64_t ts = (int64_t)mfd_json_num(m, "ts", (double)time(NULL));
                            char pong[128];
                            snprintf(pong, sizeof(pong), "{\"v\":1,\"t\":\"pong\",\"ts\":%lld}", (long long)ts);
                            mfd_ws_send_text(&ws, pong, strlen(pong));
                            mfd_json_free(m);
                        } else if (strcmp(t, "page") == 0) {
                            mfd_json_free(cur_page);
                            cur_page = m;
                            cur_rev = (int)mfd_json_num(m, "rev", 1);
                            strncpy(cur_page_id, mfd_json_str(m, "page_id", ""), sizeof(cur_page_id) - 1);
                            dirty = true;
                            fprintf(stderr, "mfd-client: received page %s rev=%d\n", cur_page_id, cur_rev);
                            mfd_video_slot_t slot;
                            mfd_render_find_video(&fb, cur_page, &slot);
                            mfd_video_sync(&video, &slot);
                        } else if (strcmp(t, "patch") == 0) {
                            const char *pid = mfd_json_str(m, "page_id", "");
                            int rev = (int)mfd_json_num(m, "rev", 0);
                            if (cur_page && strcmp(pid, cur_page_id) == 0 && rev == cur_rev + 1) {
                                apply_patch(cur_page, m);
                                cur_rev = rev;
                                dirty = true;
                                mfd_video_slot_t slot;
                                mfd_render_find_video(&fb, cur_page, &slot);
                                mfd_video_sync(&video, &slot);
                            } else if (cur_page) {
                                char resync[160];
                                snprintf(resync, sizeof(resync),
                                         "{\"v\":1,\"t\":\"resync\",\"page_id\":\"%s\",\"have_rev\":%d}",
                                         cur_page_id, cur_rev);
                                mfd_ws_send_text(&ws, resync, strlen(resync));
                            }
                            mfd_json_free(m);
                        } else if (strcmp(t, "alerts") == 0) {
                            const mfd_json_val_t *act = mfd_json_get(m, "active");
                            mfd_json_free(alerts);
                            alerts = act ? mfd_json_clone(act) : NULL;
                            dirty = true;
                            mfd_json_free(m);
                        } else {
                            mfd_json_free(m);
                        }
                    }
                }
            }

            bool vid_frame = mfd_video_poll(&video, &fb);
            time_t now = time(NULL);
            bool ui_redraw = cur_page && (dirty || (now - last_redraw) >= 15);

            if (ui_redraw) {
                ctx.flash_on = !ctx.flash_on;
                mfd_render_page(&fb, cur_page, alerts, &ctx);
                if (video.has_frame) {
                    mfd_video_reblit(&video, &fb);
                }
                if (ppm_out) {
                    mfd_fb_write_ppm(&fb, ppm_out);
                    fprintf(stderr, "mfd-client: wrote %s\n", ppm_out);
                    if (once) { g_stop = 1; break; }
                } else {
                    mfd_fb_present(&fb);
                    if (once) { g_stop = 1; break; }
                }
                last_redraw = now;
            } else if (vid_frame && !ppm_out) {
                mfd_fb_present(&fb);
            }

            if ((now - last_status) >= 30) {
                char st[256];
                snprintf(st, sizeof(st),
                         "{\"v\":1,\"t\":\"status\",\"uptime_s\":%lld,\"page_id\":\"%s\",\"rev\":%d,\"link_age_s\":0,\"video_fps\":%d}",
                         (long long)(now - started), cur_page_id, cur_rev, video.last_fps);
                mfd_ws_send_text(&ws, st, strlen(st));
                last_status = now;
            }
        }
        mfd_ws_close(&ws);
    }

    mfd_video_stop(&video);
    mfd_json_free(cur_page);
    mfd_json_free(alerts);
    mfd_fb_close(&fb);
    return 0;
}
