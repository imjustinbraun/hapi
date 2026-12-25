#include "mfd_fb.h"
#include "mfd_font.h"
#include "mfd_json.h"
#include "mfd_render.h"
#include "mfd_hal.h"
#include "mfd_video.h"
#include "mfd_ws.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <stdint.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int s) { (void)s; g_stop = 1; }

/* ---- Optional non-blocking ALSA/HDMI chime playback (aplay) ---- */
static pid_t g_sound_pid = -1;
static char g_sound_name[64] = "";

static bool sound_name_ok(const char *s) {
    if (!s || !s[0]) return false;
    size_t n = 0;
    for (; s[n]; n++) {
        unsigned char c = (unsigned char)s[n];
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return false;
        if (n >= 47) return false;
    }
    return n > 0;
}

static bool sound_url_ok(const char *s) {
    if (!s || strncmp(s, "/sounds/", 8) != 0) return false;
    if (strstr(s, "..") != NULL) return false;
    for (size_t i = 0; s[i]; i++) {
        unsigned char c = (unsigned char)s[i];
        if (!(isalnum(c) || c == '/' || c == '_' || c == '-' || c == '.')) return false;
        if (i >= 127) return false;
    }
    return true;
}

static bool audio_available(const char *audio_dev) {
    if (!audio_dev || !audio_dev[0] || strcmp(audio_dev, "none") == 0) return false;
    if (access("/usr/bin/aplay", X_OK) != 0) return false;
    const char *card_eq = strstr(audio_dev, "CARD=");
    if (card_eq) {
        char card_name[64];
        size_t i = 0;
        const char *p = card_eq + 5;
        while (*p && *p != ',' && *p != ':' && i < sizeof(card_name) - 1) card_name[i++] = *p++;
        card_name[i] = '\0';
        if (card_name[0]) {
            char proc_path[128];
            snprintf(proc_path, sizeof(proc_path), "/proc/asound/%s", card_name);
            if (access(proc_path, F_OK) != 0) return false;
        }
    }
    return true;
}

static void sound_reap(bool stop_active) {
    if (g_sound_pid <= 0) return;
    int status = 0;
    if (stop_active) {
        kill(g_sound_pid, SIGTERM);
        for (int i = 0; i < 15; i++) {
            pid_t r = waitpid(g_sound_pid, &status, WNOHANG);
            if (r == g_sound_pid || r < 0) {
                if (r == g_sound_pid) {
                    if (WIFEXITED(status))
                        fprintf(stderr, "mfd-client: sound %s stopped pid=%d exit=%d\n", g_sound_name, (int)g_sound_pid, WEXITSTATUS(status));
                    else if (WIFSIGNALED(status))
                        fprintf(stderr, "mfd-client: sound %s stopped pid=%d sig=%d\n", g_sound_name, (int)g_sound_pid, WTERMSIG(status));
                }
                g_sound_pid = -1;
                g_sound_name[0] = '\0';
                return;
            }
            struct timespec ts = { .tv_sec = 0, .tv_nsec = 20000000L };
            nanosleep(&ts, NULL);
        }
        kill(g_sound_pid, SIGKILL);
        waitpid(g_sound_pid, &status, 0);
        fprintf(stderr, "mfd-client: sound %s killed pid=%d\n", g_sound_name, (int)g_sound_pid);
        g_sound_pid = -1;
        g_sound_name[0] = '\0';
        return;
    }
    pid_t r = waitpid(g_sound_pid, &status, WNOHANG);
    if (r == g_sound_pid) {
        if (WIFEXITED(status))
            fprintf(stderr, "mfd-client: sound %s finished pid=%d exit=%d\n", g_sound_name, (int)g_sound_pid, WEXITSTATUS(status));
        else if (WIFSIGNALED(status))
            fprintf(stderr, "mfd-client: sound %s finished pid=%d sig=%d\n", g_sound_name, (int)g_sound_pid, WTERMSIG(status));
        g_sound_pid = -1;
        g_sound_name[0] = '\0';
    } else if (r < 0 && errno == ECHILD) {
        g_sound_pid = -1;
        g_sound_name[0] = '\0';
    }
}

static void parse_ws_origin(const char *ws_url, char *host, size_t hcap, int *port) {
    *port = 8765;
    host[0] = '\0';
    const char *p = strstr(ws_url, "://");
    p = p ? p + 3 : ws_url;
    const char *slash = strchr(p, '/');
    const char *end = slash ? slash : p + strlen(p);
    const char *colon = memchr(p, ':', (size_t)(end - p));
    size_t hl = colon ? (size_t)(colon - p) : (size_t)(end - p);
    if (hl >= hcap) hl = hcap - 1;
    memcpy(host, p, hl);
    host[hl] = '\0';
    if (colon) *port = atoi(colon + 1);
}

static void sound_play_async(const char *sound_dir, const char *audio_dev, const char *name,
                             const char *ws_url, const char *url_path) {
    if (!sound_name_ok(name)) {
        fprintf(stderr, "mfd-client: ignored invalid sound name\n");
        return;
    }
    if (!audio_available(audio_dev)) {
        fprintf(stderr, "mfd-client: sound %s skipped (audio device %s unavailable)\n", name, audio_dev ? audio_dev : "none");
        return;
    }
    sound_reap(false);
    if (g_sound_pid > 0) {
        /* Stop prior chime cleanly so ALSA pcm device is free before starting the new one. */
        sound_reap(true);
    }

    char wav_path[512];
    snprintf(wav_path, sizeof(wav_path), "%s/%s.wav", sound_dir, name);
    char fetch_url[384] = "";
    if (access(wav_path, R_OK) != 0 && sound_url_ok(url_path)) {
        char host[128];
        int port = 8765;
        parse_ws_origin(ws_url, host, sizeof(host), &port);
        if (host[0]) snprintf(fetch_url, sizeof(fetch_url), "http://%s:%d%s", host, port, url_path);
    } else if (access(wav_path, R_OK) != 0) {
        char host[128];
        int port = 8765;
        parse_ws_origin(ws_url, host, sizeof(host), &port);
        if (host[0]) snprintf(fetch_url, sizeof(fetch_url), "http://%s:%d/sounds/%s.wav", host, port, name);
    }

    pid_t pid = fork();
    if (pid < 0) {
        perror("mfd-client: sound fork");
        return;
    }
    if (pid == 0) {
        signal(SIGINT, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) { dup2(devnull, STDIN_FILENO); if (devnull > 2) close(devnull); }

        if (access(wav_path, R_OK) != 0) {
            if (!fetch_url[0] || access("/usr/bin/curl", X_OK) != 0) {
                fprintf(stderr, "mfd-client: sound file missing: %s\n", wav_path);
                _exit(2);
            }
            mkdir(sound_dir, 0755);
            char tmp_path[544];
            snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", wav_path);
            pid_t cpid = fork();
            if (cpid == 0) {
                char *cargv[] = { "curl", "-fsS", "-m", "5", "-o", tmp_path, fetch_url, NULL };
                execv("/usr/bin/curl", cargv);
                _exit(127);
            } else if (cpid > 0) {
                int cst = 0;
                waitpid(cpid, &cst, 0);
                if (!WIFEXITED(cst) || WEXITSTATUS(cst) != 0 || rename(tmp_path, wav_path) != 0) {
                    unlink(tmp_path);
                    fprintf(stderr, "mfd-client: failed to download %s\n", fetch_url);
                    _exit(3);
                }
            } else {
                _exit(4);
            }
        }
        char *argv[] = { "aplay", "-q", "-D", (char *)audio_dev, wav_path, NULL };
        execv("/usr/bin/aplay", argv);
        perror("mfd-client: exec aplay");
        _exit(127);
    }

    g_sound_pid = pid;
    snprintf(g_sound_name, sizeof(g_sound_name), "%s", name);
    fprintf(stderr, "mfd-client: sound %s -> %s (%s) pid=%d\n", name, audio_dev, wav_path, (int)pid);
}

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


/* Dec 24, 2026: was 12. Ale's office TV rotates 13 pages, plus "row" in workout mode (14).
   With only 12 slots, and retired ids (d1, fp1) still cached after the H1-H4 rename, new
   pages such as h2/h3/h4/row were silently dropped and skipped by the rotation. */
#define MAX_PAGES 32
#define MAX_ROT 16

static char video_page_id[64] = "";

typedef struct {
    char id[64];
    mfd_json_val_t *msg;
    int rev;
} page_cache_t;

typedef struct {
    int n;
    char ids[MAX_ROT][64];
    int dwell[MAX_ROT];
    int idx;
    int64_t next_ms;
    bool held;
    int64_t hold_until_ms;
    bool locked;
} rotation_t;

static int64_t mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static page_cache_t *cache_find(page_cache_t *cache, const char *id) {
    if (!id || !id[0]) return NULL;
    for (int i = 0; i < MAX_PAGES; i++) {
        if (cache[i].id[0] && strcmp(cache[i].id, id) == 0) return &cache[i];
    }
    return NULL;
}

static page_cache_t *cache_slot(page_cache_t *cache, const char *id) {
    page_cache_t *e = cache_find(cache, id);
    if (e) return e;
    if (!id || !id[0]) return NULL;
    for (int i = 0; i < MAX_PAGES; i++) {
        if (!cache[i].id[0]) {
            snprintf(cache[i].id, sizeof(cache[i].id), "%s", id);
            return &cache[i];
        }
    }
    return NULL;
}

static int rotation_index(const rotation_t *rot, const char *id) {
    for (int i = 0; i < rot->n; i++) {
        if (strcmp(rot->ids[i], id) == 0) return i;
    }
    return -1;
}

static void cache_drop(page_cache_t *e) {
    mfd_json_free(e->msg);
    e->msg = NULL;
    e->rev = 0;
    e->id[0] = '\0';
}

/* Free cache slots held by pages that are no longer in this client's configured page list
   (e.g. legacy ids d1/fp1 after the rename to h2/h3), so newly added pages can be cached. */
static void cache_evict_unlisted(page_cache_t *cache, const mfd_json_val_t *cfg) {
    const mfd_json_val_t *pages = mfd_json_get(cfg, "pages");
    if (!pages || pages->type != JSON_ARRAY || pages->u.arr.len == 0) return;
    for (int i = 0; i < MAX_PAGES; i++) {
        if (!cache[i].id[0]) continue;
        bool listed = false;
        for (size_t j = 0; j < pages->u.arr.len && !listed; j++) {
            const mfd_json_val_t *p = pages->u.arr.items[j];
            const char *id = (p && p->type == JSON_OBJECT) ? mfd_json_str(p, "id", "") : "";
            if (id[0] && strcmp(id, cache[i].id) == 0) listed = true;
        }
        if (!listed) {
            fprintf(stderr, "mfd-client: dropping cached page %s (no longer configured)\n", cache[i].id);
            cache_drop(&cache[i]);
        }
    }
}

/* config.pages: [{id, dwell_s, enabled, rotate}]. Only entries with rotate=true join the rotation. */
static void rotation_load_config(rotation_t *rot, const mfd_json_val_t *cfg) {
    const mfd_json_val_t *pages = mfd_json_get(cfg, "pages");
    if (!pages || pages->type != JSON_ARRAY) return;
    char prev[64] = "";
    if (rot->n > 0) snprintf(prev, sizeof(prev), "%s", rot->ids[rot->idx]);
    rot->n = 0;
    for (size_t i = 0; i < pages->u.arr.len && rot->n < MAX_ROT; i++) {
        const mfd_json_val_t *p = pages->u.arr.items[i];
        if (!p || p->type != JSON_OBJECT) continue;
        if (!mfd_json_bool(p, "enabled", true)) continue;
        if (!mfd_json_bool(p, "rotate", false)) continue;
        const char *id = mfd_json_str(p, "id", "");
        if (!id[0]) continue;
        int dwell = (int)mfd_json_num(p, "dwell_s", 25);
        if (dwell < 5) dwell = 5;
        if (dwell > 600) dwell = 600;
        snprintf(rot->ids[rot->n], sizeof(rot->ids[rot->n]), "%s", id);
        rot->ids[rot->n][sizeof(rot->ids[rot->n]) - 1] = '\0';
        rot->dwell[rot->n] = dwell;
        rot->n++;
    }
    int pi = rotation_index(rot, prev);
    rot->idx = pi >= 0 ? pi : 0;
}

int main(int argc, char **argv) {
    const char *ws_url = NULL;
    const char *client_id = "ale-office";
    const char *token_file = NULL;
    const char *fb_dev = "/dev/fb0";
    const char *ppm_out = NULL;
    const char *sound_dir = "/opt/mfd-client/sounds";
    const char *audio_dev = "plughw:CARD=vc4hdmi,DEV=0";
    bool once = false;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--ws") == 0 && i + 1 < argc) ws_url = argv[++i];
        else if (strcmp(argv[i], "--client-id") == 0 && i + 1 < argc) client_id = argv[++i];
        else if (strcmp(argv[i], "--token-file") == 0 && i + 1 < argc) token_file = argv[++i];
        else if (strcmp(argv[i], "--fb") == 0 && i + 1 < argc) fb_dev = argv[++i];
        else if (strcmp(argv[i], "--sound-dir") == 0 && i + 1 < argc) sound_dir = argv[++i];
        else if (strcmp(argv[i], "--audio-device") == 0 && i + 1 < argc) audio_dev = argv[++i];
        else if (strcmp(argv[i], "--ppm") == 0 && i + 1 < argc) ppm_out = argv[++i];
        else if (strcmp(argv[i], "--once") == 0) once = true;
    }

    if (!ws_url || !token_file) {
        fprintf(stderr, "Usage: %s --ws ws://host:port/ws --client-id ID --token-file PATH [--fb /dev/fb0] [--sound-dir DIR] [--audio-device DEV|none] [--ppm out.ppm] [--once]\n", argv[0]);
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
    mfd_hal_t hal;
    mfd_hal_init(&hal, ws_url, token);

    mfd_render_ctx_t ctx = { .time_offset_s = 0, .utc_offset_s = -21600, .link_down = true, .flash_on = true };
    mfd_json_val_t *alerts = NULL;
    time_t started = time(NULL);
    time_t last_status = 0;
    int backoff_s = 1;

    /* Page cache + local rotation state (persists across reconnects) */
    page_cache_t cache[MAX_PAGES];
    memset(cache, 0, sizeof(cache));
    rotation_t rot;
    memset(&rot, 0, sizeof(rot));
    char shown_id[64] = "";
    bool shown_valid = false;     /* shown page chosen (rotation started or goto) */
    bool dirty = true;
    int64_t last_draw_ms = 0;
    int64_t last_flash_ms = 0;

    while (!g_stop) {
        mfd_ws_t ws;
        bool connected = false;
        fprintf(stderr, "mfd-client: connecting to %s as %s...\n", ws_url, client_id);
        if (mfd_ws_connect(&ws, ws_url, 5000) == 0) {
            bool has_audio = audio_available(audio_dev);
            char hello[1024];
            snprintf(hello, sizeof(hello),
                     "{\"v\":1,\"t\":\"hello\",\"client_id\":\"%s\",\"token\":\"%s\",\"proto\":1,"
                     "\"build\":\"mfd-client-c-0.4.4\",\"display\":{\"w\":%d,\"h\":%d,\"hz\":60,\"scale\":1.0},"
                     "\"caps\":{\"video\":[\"h264\"],\"audio\":%s,\"max_streams\":1,\"fonts\":[16,20,24,28,32,40,56,88,120]}}",
                     client_id, token, fb.width, fb.height,
                     has_audio ? "[\"ecam_caution\",\"ecam_warning\"]" : "[]");
            if (mfd_ws_send_text(&ws, hello, strlen(hello)) == 0) {
                connected = true;
                backoff_s = 1;
                ctx.link_down = false;
                fprintf(stderr, "mfd-client: connected and sent hello\n");
            } else {
                mfd_ws_close(&ws);
            }
        }
        if (!connected) {
            ctx.link_down = true;
            fprintf(stderr, "mfd-client: connect failed, retrying in %ds\n", backoff_s);
        }

        /* Session loop: also runs (drawing + rotating cached pages) while disconnected. */
        int64_t retry_at = mono_ms() + (int64_t)backoff_s * 1000;
        if (!connected) backoff_s = backoff_s < 30 ? backoff_s * 2 : 30;

        while (!g_stop) {
            int64_t now_ms = mono_ms();
            if (!connected && now_ms >= retry_at) break;

            struct pollfd pfds[2];
            nfds_t nfds = 0;
            if (connected) {
                pfds[nfds].fd = ws.fd;
                pfds[nfds].events = POLLIN;
                pfds[nfds].revents = 0;
                nfds++;
            }
            if (video.pipe_fd >= 0) {
                pfds[nfds].fd = video.pipe_fd;
                pfds[nfds].events = POLLIN;
                pfds[nfds].revents = 0;
                nfds++;
            }
            int timeout_ms = (video.pipe_fd >= 0 || hal.active) ? 50 : 250;
            int pr = nfds ? poll(pfds, nfds, timeout_ms) : (poll(NULL, 0, timeout_ms), 0);

            if (connected && pr > 0 && (pfds[0].revents & (POLLIN | POLLERR | POLLHUP))) {
                char *msg_str = NULL;
                int r = mfd_ws_recv_text(&ws, &msg_str, 50);
                if (r < 0) { free(msg_str); break; }

                if (r > 0 && msg_str) {
                    mfd_json_val_t *m = mfd_json_parse(msg_str);
                    if (m) {
                        const char *t = mfd_json_str(m, "t", "");
                        if (strcmp(t, "config") == 0) {
                            const mfd_json_val_t *clk = mfd_json_get(m, "clock");
                            if (clk) {
                                double ems = mfd_json_num(clk, "epoch_ms", 0);
                                if (ems > 0) ctx.time_offset_s = (int64_t)(ems / 1000.0) - (int64_t)time(NULL);
                                ctx.utc_offset_s = (int)mfd_json_num(clk, "utc_offset_s", -21600);
                            }
                            cache_evict_unlisted(&cache[0], m);
                            rotation_load_config(&rot, m);
                            rot.locked = false;
                            rot.held = false;
                            fprintf(stderr, "mfd-client: config rotation pages=%d\n", rot.n);
                            if (!shown_valid && rot.n > 0) {
                                /* start local rotation at the first rotation page */
                                snprintf(shown_id, sizeof(shown_id), "%s", rot.ids[0]);
                                rot.idx = 0;
                                rot.next_ms = mono_ms() + (int64_t)rot.dwell[0] * 1000;
                                shown_valid = true;
                            }
                            dirty = true;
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
                            const char *pid = mfd_json_str(m, "page_id", "");
                            page_cache_t *e = cache_slot(&cache[0], pid);
                            if (e) {
                                mfd_json_free(e->msg);
                                e->msg = m;
                                e->rev = (int)mfd_json_num(m, "rev", 1);
                                fprintf(stderr, "mfd-client: received page %s rev=%d%s\n", e->id, e->rev,
                                        mfd_json_bool(m, "background", false) ? " (cache)" : "");
                                if (!shown_valid) {
                                    snprintf(shown_id, sizeof(shown_id), "%s", e->id);
                                    shown_id[sizeof(shown_id) - 1] = '\0';
                                    shown_valid = true;
                                }
                                if (strcmp(e->id, shown_id) == 0) {
                                    dirty = true;
                                    mfd_video_slot_t slot;
                                    mfd_render_find_video(&fb, e->msg, &slot);
                                    mfd_video_sync(&video, &slot);
                                }
                            } else {
                                fprintf(stderr, "mfd-client: page cache full, dropped page %s\n", pid);
                                mfd_json_free(m);
                            }
                        } else if (strcmp(t, "patch") == 0) {
                            const char *pid = mfd_json_str(m, "page_id", "");
                            int rev = (int)mfd_json_num(m, "rev", 0);
                            page_cache_t *e = cache_find(&cache[0], pid);
                            if (e && e->msg && rev == e->rev + 1) {
                                apply_patch(e->msg, m);
                                e->rev = rev;
                                if (strcmp(pid, shown_id) == 0) {
                                    dirty = true;
                                    mfd_video_slot_t slot;
                                    mfd_render_find_video(&fb, e->msg, &slot);
                                    mfd_video_sync(&video, &slot);
                                }
                            } else {
                                char resync[160];
                                snprintf(resync, sizeof(resync),
                                         "{\"v\":1,\"t\":\"resync\",\"page_id\":\"%s\",\"have_rev\":%d}",
                                         pid, (e && e->msg) ? e->rev : 0);
                                mfd_ws_send_text(&ws, resync, strlen(resync));
                            }
                            mfd_json_free(m);
                        } else if (strcmp(t, "goto") == 0) {
                            const char *pid = mfd_json_str(m, "page_id", "");
                            int hold = (int)mfd_json_num(m, "hold_s", 0);
                            if (pid[0]) {
                                snprintf(shown_id, sizeof(shown_id), "%s", pid);
                                shown_id[sizeof(shown_id) - 1] = '\0';
                                shown_valid = true;
                                int ri = rotation_index(&rot, pid);
                                if (ri >= 0) rot.idx = ri;
                                rot.hold_until_ms = hold > 0 ? mono_ms() + (int64_t)hold * 1000 : 0;
                                rot.held = hold > 0;
                                rot.next_ms = mono_ms() + (int64_t)(ri >= 0 ? rot.dwell[ri] : 25) * 1000;
                                rot.locked = (ri < 0);  /* page outside rotation stays until next goto */
                                dirty = true;
                                fprintf(stderr, "mfd-client: goto %s hold=%d\n", pid, hold);
                            }
                            mfd_json_free(m);
                        } else if (strcmp(t, "alerts") == 0) {
                            const mfd_json_val_t *act = mfd_json_get(m, "active");
                            mfd_json_free(alerts);
                            alerts = act ? mfd_json_clone(act) : NULL;
                            dirty = true;
                            mfd_json_free(m);
                        } else if (strcmp(t, "sound") == 0) {
                            const char *sname = mfd_json_str(m, "name", "");
                            const char *surl = mfd_json_str(m, "url", "");
                            sound_play_async(sound_dir, audio_dev, sname, ws_url, surl);
                            mfd_json_free(m);
                        } else {
                            mfd_json_free(m);
                        }
                    }
                }
                free(msg_str);
            }

            sound_reap(false);
            now_ms = mono_ms();

            /* Local rotation */
            if (shown_valid && rot.n > 1 && !rot.locked) {
                if (rot.held && now_ms >= rot.hold_until_ms) {
                    rot.held = false;
                    rot.next_ms = now_ms + (int64_t)rot.dwell[rot.idx] * 1000;
                }
                if (!rot.held && now_ms >= rot.next_ms) {
                    int ni = (rot.idx + 1) % rot.n;
                    /* skip rotation pages not cached yet */
                    for (int k = 0; k < rot.n && !cache_find(&cache[0], rot.ids[ni]); k++) ni = (ni + 1) % rot.n;
                    rot.idx = ni;
                    if (strcmp(shown_id, rot.ids[ni]) != 0) {
                        snprintf(shown_id, sizeof(shown_id), "%s", rot.ids[ni]);
                        shown_id[sizeof(shown_id) - 1] = '\0';
                        dirty = true;
                        fprintf(stderr, "mfd-client: rotate -> %s\n", shown_id);
                    }
                    rot.next_ms = now_ms + (int64_t)rot.dwell[ni] * 1000;
                }
            } else if (shown_valid && rot.n == 1 && !rot.locked && strcmp(shown_id, rot.ids[0]) != 0 &&
                       cache_find(&cache[0], rot.ids[0])) {
                snprintf(shown_id, sizeof(shown_id), "%s", rot.ids[0]);
                dirty = true;
            }

            page_cache_t *shown = shown_valid ? cache_find(&cache[0], shown_id) : NULL;
            mfd_json_val_t *cur_page = (shown && shown->msg) ? shown->msg : NULL;
            if (shown_valid && strcmp(shown_id, video_page_id) != 0) {
                snprintf(video_page_id, sizeof(video_page_id), "%s", shown_id);
                mfd_video_slot_t slot;
                memset(&slot, 0, sizeof(slot));
                if (cur_page) mfd_render_find_video(&fb, cur_page, &slot);
                mfd_video_sync(&video, &slot);
                video.has_frame = false;
            }

            bool is_hal = cur_page && mfd_hal_sync(&hal, cur_page, shown_id, now_ms);
            bool vid_frame = mfd_video_poll(&video, &fb);
            if (now_ms - last_flash_ms >= 1000) { ctx.flash_on = !ctx.flash_on; last_flash_ms = now_ms; }
            bool hal_tick = is_hal && (dirty || (now_ms - hal.last_frame_ms) >= 55);
            bool ui_redraw = cur_page && (is_hal ? hal_tick : (dirty || (now_ms - last_draw_ms) >= 5000));

            if (ui_redraw) {
                if (is_hal) {
                    mfd_hal_draw(&hal, &fb, now_ms);
                } else {
                    mfd_render_page(&fb, cur_page, alerts, &ctx);
                }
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
                last_draw_ms = now_ms;
                dirty = false;
            } else if (vid_frame && !ppm_out) {
                mfd_fb_present(&fb);
            }

            time_t now = time(NULL);
            if (connected && (now - last_status) >= 30) {
                char st[256];
                snprintf(st, sizeof(st),
                         "{\"v\":1,\"t\":\"status\",\"uptime_s\":%lld,\"page_id\":\"%s\",\"rev\":%d,\"link_age_s\":0,\"video_fps\":%d}",
                         (long long)(now - started), shown_id, (shown ? shown->rev : 0), video.last_fps);
                mfd_ws_send_text(&ws, st, strlen(st));
                last_status = now;
            }
        }
        if (connected) {
            mfd_ws_close(&ws);
            ctx.link_down = true;
            dirty = true;
            fprintf(stderr, "mfd-client: link lost, keeping cached pages and local rotation\n");
        }
    }

    sound_reap(true);
    mfd_video_stop(&video);
    mfd_hal_free(&hal);
    for (int i = 0; i < MAX_PAGES; i++) mfd_json_free(cache[i].msg);
    mfd_json_free(alerts);
    mfd_fb_close(&fb);
    return 0;
}
