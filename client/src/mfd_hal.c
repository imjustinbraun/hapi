#include "mfd_hal.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include <zlib.h>

static void parse_ws_host_port(const char *ws_url, char *host, size_t hcap, int *port) {
    *port = 8765;
    host[0] = '\0';
    const char *p = strstr(ws_url, "://");
    p = p ? p + 3 : ws_url;
    const char *slash = strchr(p, '/');
    const char *end = slash ? slash : p + strlen(p);
    const char *colon = memchr(p, ':', (size_t)(end - p));
    if (colon) {
        size_t hl = (size_t)(colon - p);
        if (hl >= hcap) hl = hcap - 1;
        memcpy(host, p, hl);
        host[hl] = '\0';
        *port = atoi(colon + 1);
    } else {
        size_t hl = (size_t)(end - p);
        if (hl >= hcap) hl = hcap - 1;
        memcpy(host, p, hl);
        host[hl] = '\0';
    }
}

void mfd_hal_init(mfd_hal_t *h, const char *ws_url, const char *token) {
    memset(h, 0, sizeof(*h));
    parse_ws_host_port(ws_url, h->host, sizeof(h->host), &h->port);
    snprintf(h->token, sizeof(h->token), "%s", token ? token : "");
}

void mfd_hal_free(mfd_hal_t *h) {
    free(h->bg_buf);
    free(h->fg_buf);
    h->bg_buf = NULL;
    h->fg_buf = NULL;
    h->active = false;
}

static bool ensure_bufs(mfd_hal_t *h, int w, int hgt) {
    if (h->bg_buf && h->fg_buf && h->buf_w == w && h->buf_h == hgt) return true;
    free(h->bg_buf);
    free(h->fg_buf);
    size_t nbytes = (size_t)w * (size_t)hgt * 2;
    h->bg_buf = malloc(nbytes);
    h->fg_buf = malloc(nbytes);
    if (!h->bg_buf || !h->fg_buf) {
        free(h->bg_buf); free(h->fg_buf);
        h->bg_buf = NULL; h->fg_buf = NULL;
        return false;
    }
    h->buf_w = w;
    h->buf_h = hgt;
    return true;
}

static bool http_get_zlib_rgb565(const mfd_hal_t *h, const char *path, uint16_t *dst, int w, int hgt) {
    if (!h->host[0] || !path || path[0] != '/') return false;

    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    char port_s[16];
    snprintf(port_s, sizeof(port_s), "%d", h->port);
    if (getaddrinfo(h->host, port_s, &hints, &res) != 0 || !res) return false;

    int fd = socket(res->ai_family, res->ai_socktype, res->ai_protocol);
    if (fd < 0) { freeaddrinfo(res); return false; }

    struct timeval tv = { .tv_sec = 4, .tv_usec = 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    if (connect(fd, res->ai_addr, res->ai_addrlen) < 0) {
        close(fd); freeaddrinfo(res); return false;
    }
    freeaddrinfo(res);

    char req[1024];
    int rlen = snprintf(req, sizeof(req),
                        "GET %s HTTP/1.0\r\nHost: %s:%d\r\nX-MFD-Token: %s\r\nConnection: close\r\n\r\n",
                        path, h->host, h->port, h->token);
    ssize_t sent = 0;
    while (sent < rlen) {
        ssize_t n = send(fd, req + sent, (size_t)(rlen - sent), 0);
        if (n <= 0) { close(fd); return false; }
        sent += n;
    }

    size_t cap = 262144, len = 0;
    unsigned char *raw = malloc(cap);
    if (!raw) { close(fd); return false; }
    for (;;) {
        if (len + 32768 > cap) {
            if (cap >= 4 * 1024 * 1024) { free(raw); close(fd); return false; }
            cap *= 2;
            unsigned char *nr = realloc(raw, cap);
            if (!nr) { free(raw); close(fd); return false; }
            raw = nr;
        }
        ssize_t n = recv(fd, raw + len, cap - len, 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            free(raw); close(fd); return false;
        }
        if (n == 0) break;
        len += (size_t)n;
    }
    close(fd);

    /* Find \r\n\r\n header separator */
    unsigned char *body = NULL;
    for (size_t i = 0; i + 3 < len; i++) {
        if (raw[i] == '\r' && raw[i + 1] == '\n' && raw[i + 2] == '\r' && raw[i + 3] == '\n') {
            body = raw + i + 4;
            break;
        }
    }
    if (!body || len < 12 || memcmp(raw, "HTTP/1.", 7) != 0 || strstr((char *)raw, " 200 ") == NULL) {
        free(raw);
        return false;
    }
    size_t body_len = len - (size_t)(body - raw);
    uLongf dst_len = (uLongf)((size_t)w * (size_t)hgt * 2);
    int zrc = uncompress((Bytef *)dst, &dst_len, body, (uLong)body_len);
    free(raw);
    if (zrc != Z_OK || dst_len != (uLongf)((size_t)w * (size_t)hgt * 2)) {
        fprintf(stderr, "mfd-hal: uncompress failed rc=%d path=%s\n", zrc, path);
        return false;
    }
    return true;
}

static const mfd_json_val_t *find_hal_widget(const mfd_json_val_t *page) {
    if (!page) return NULL;
    const mfd_json_val_t *widgets = mfd_json_get(page, "widgets");
    if (!widgets || widgets->type != JSON_ARRAY) return NULL;
    for (size_t i = 0; i < widgets->u.arr.len; i++) {
        const mfd_json_val_t *w = widgets->u.arr.items[i];
        if (strcmp(mfd_json_str(w, "type", ""), "hal_page") == 0) return w;
    }
    return NULL;
}

bool mfd_hal_sync(mfd_hal_t *h, const mfd_json_val_t *page, const char *page_id, int64_t now_ms) {
    const mfd_json_val_t *w = find_hal_widget(page);
    if (!w) {
        h->active = false;
        h->cur_page_id[0] = '\0';
        return false;
    }
    const char *bg_url = mfd_json_str(w, "bg_url", "");
    const char *fg_url = mfd_json_str(w, "fg_url", "");
    if (!bg_url[0] || !fg_url[0]) {
        h->active = false;
        return false;
    }
    if (!ensure_bufs(h, 1920, 1080)) {
        h->active = false;
        return false;
    }

    if (strcmp(h->cur_bg_url, bg_url) != 0) {
        if (!http_get_zlib_rgb565(h, bg_url, h->bg_buf, 1920, 1080)) {
            h->active = false;
            return false;
        }
        snprintf(h->cur_bg_url, sizeof(h->cur_bg_url), "%s", bg_url);
    }
    if (strcmp(h->cur_fg_url, fg_url) != 0) {
        if (!http_get_zlib_rgb565(h, fg_url, h->fg_buf, 1920, 1080)) {
            h->active = false;
            return false;
        }
        snprintf(h->cur_fg_url, sizeof(h->cur_fg_url), "%s", fg_url);
    }

    /* Parse reveals */
    h->n_reveals = 0;
    const mfd_json_val_t *revs = mfd_json_get(w, "reveals");
    if (revs && revs->type == JSON_ARRAY) {
        for (size_t i = 0; i < revs->u.arr.len && h->n_reveals < MFD_HAL_MAX_REVEALS; i++) {
            const mfd_json_val_t *r = revs->u.arr.items[i];
            mfd_hal_reveal_t *dst = &h->reveals[h->n_reveals++];
            dst->x = (int)mfd_json_num(r, "x", 0);
            dst->y = (int)mfd_json_num(r, "y", 0);
            dst->w = (int)mfd_json_num(r, "w", 0);
            dst->h = (int)mfd_json_num(r, "h", 0);
            dst->t0_ms = (int)mfd_json_num(r, "t0", 0);
            dst->dur_ms = (int)mfd_json_num(r, "dur", 200);
            dst->dir = (int)mfd_json_num(r, "dir", 1);
        }
    }

    /* Parse blinks */
    h->n_blinks = 0;
    const mfd_json_val_t *blks = mfd_json_get(w, "blinks");
    if (blks && blks->type == JSON_ARRAY) {
        for (size_t i = 0; i < blks->u.arr.len && h->n_blinks < MFD_HAL_MAX_BLINKS; i++) {
            const mfd_json_val_t *b = blks->u.arr.items[i];
            mfd_hal_blink_t *dst = &h->blinks[h->n_blinks++];
            dst->x = (int)mfd_json_num(b, "x", 0);
            dst->y = (int)mfd_json_num(b, "y", 0);
            dst->w = (int)mfd_json_num(b, "w", 0);
            dst->h = (int)mfd_json_num(b, "h", 0);
            dst->t0_ms = (int)mfd_json_num(b, "t0", 0);
            dst->burst_ms = (int)mfd_json_num(b, "burst", 1200);
            dst->period_ms = (int)mfd_json_num(b, "period", 4800);
            dst->idle_burst_ms = (int)mfd_json_num(b, "idle_burst", 450);
            dst->dim_pct = (int)mfd_json_num(b, "dim", 25);
            dst->seed = (uint32_t)mfd_json_num(b, "seed", 1);
        }
    }

    if (!h->active || strcmp(h->cur_page_id, page_id ? page_id : "") != 0) {
        snprintf(h->cur_page_id, sizeof(h->cur_page_id), "%s", page_id ? page_id : "");
        h->start_ms = now_ms;
    }
    h->active = true;
    return true;
}

static inline uint16_t blend565(uint16_t bg, uint16_t fg, int pct) {
    int br = (bg >> 11) & 31, bgc = (bg >> 5) & 63, bb = bg & 31;
    int fr = (fg >> 11) & 31, fgc = (fg >> 5) & 63, fb = fg & 31;
    int r = br + ((fr - br) * pct) / 100;
    int g = bgc + ((fgc - bgc) * pct) / 100;
    int b = bb + ((fb - bb) * pct) / 100;
    return (uint16_t)((r << 11) | (g << 5) | b);
}

static void copy_rect(uint16_t *dst, const uint16_t *src, int fw, int fh, int x, int y, int w, int h) {
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > fw) w = fw - x;
    if (y + h > fh) h = fh - y;
    if (w <= 0 || h <= 0) return;
    for (int row = y; row < y + h; row++) {
        memcpy(dst + (size_t)row * (size_t)fw + x, src + (size_t)row * (size_t)fw + x, (size_t)w * 2);
    }
}

static void dim_rect(uint16_t *dst, const uint16_t *bg, const uint16_t *fg, int fw, int fh,
                     int x, int y, int w, int h, int pct) {
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > fw) w = fw - x;
    if (y + h > fh) h = fh - y;
    if (w <= 0 || h <= 0) return;
    for (int row = y; row < y + h; row++) {
        size_t off = (size_t)row * (size_t)fw + (size_t)x;
        for (int c = 0; c < w; c++) {
            dst[off + (size_t)c] = blend565(bg[off + (size_t)c], fg[off + (size_t)c], pct);
        }
    }
}

bool mfd_hal_draw(mfd_hal_t *h, mfd_fb_t *fb, int64_t now_ms) {
    if (!h->active || !h->bg_buf || !h->fg_buf) return false;
    if (fb->width != h->buf_w || fb->height != h->buf_h) return false;

    int64_t el = now_ms - h->start_ms;
    if (el < 0) el = 0;

    memcpy(fb->backbuf, h->bg_buf, (size_t)fb->width * (size_t)fb->height * 2);

    for (int i = 0; i < h->n_reveals; i++) {
        const mfd_hal_reveal_t *r = &h->reveals[i];
        if (el < r->t0_ms) continue;
        int rw = r->w, rh = r->h;
        if (r->dur_ms > 0 && el < r->t0_ms + r->dur_ms) {
            double p = (double)(el - r->t0_ms) / (double)r->dur_ms;
            if (r->dir == 1) rw = (int)(r->w * p);
            else if (r->dir == 2) rh = (int)(r->h * p);
        }
        copy_rect(fb->backbuf, h->fg_buf, fb->width, fb->height, r->x, r->y, rw, rh);
    }

    for (int i = 0; i < h->n_blinks; i++) {
        const mfd_hal_blink_t *b = &h->blinks[i];
        if (el < b->t0_ms) continue;
        bool in_flicker = false;
        if (el < b->t0_ms + b->burst_ms) {
            in_flicker = true;
        } else if (b->period_ms > 0 && b->idle_burst_ms > 0) {
            int64_t ph = (el - b->t0_ms - b->burst_ms) % b->period_ms;
            if (ph < b->idle_burst_ms) in_flicker = true;
        }
        if (in_flicker) {
            /* Irregular ~9 Hz flicker matching reference CRT plates */
            uint32_t step = (uint32_t)(el / 110);
            uint32_t hash = (b->seed * 7919u + step * 2654435761u);
            hash ^= hash >> 13;
            hash *= 1274126177u;
            bool lit = ((hash >> 16) % 100u) < 52u;
            if (!lit) {
                dim_rect(fb->backbuf, h->bg_buf, h->fg_buf, fb->width, fb->height,
                         b->x, b->y, b->w, b->h, b->dim_pct);
            }
        }
    }

    h->last_frame_ms = now_ms;
    return true;
}
