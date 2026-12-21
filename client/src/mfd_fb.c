#include "mfd_fb.h"

#include <fcntl.h>
#include <linux/fb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

mfd_color_t mfd_color_from_name(const char *name) {
    if (!name) return MFD_COL_WHITE;
    if (strcmp(name, "black") == 0)   return MFD_COL_BLACK;
    if (strcmp(name, "white") == 0)   return MFD_COL_WHITE;
    if (strcmp(name, "green") == 0)   return MFD_COL_GREEN;
    if (strcmp(name, "cyan") == 0)    return MFD_COL_CYAN;
    if (strcmp(name, "amber") == 0)   return MFD_COL_AMBER;
    if (strcmp(name, "red") == 0)     return MFD_COL_RED;
    if (strcmp(name, "magenta") == 0) return MFD_COL_MAGENTA;
    if (strcmp(name, "gray") == 0)    return MFD_COL_GRAY;
    if (strcmp(name, "dim") == 0)     return MFD_COL_DIM;
    if (strcmp(name, "blue") == 0)    return mfd_rgb565(90, 150, 255);   /* garage solar export, Dec 21 2026 */
    return MFD_COL_WHITE;
}

int mfd_fb_open_device(mfd_fb_t *fb, const char *dev_path) {
    memset(fb, 0, sizeof(*fb));
    fb->fd = open(dev_path, O_RDWR);
    if (fb->fd < 0) return -1;

    struct fb_var_screeninfo vinfo;
    struct fb_fix_screeninfo finfo;
    if (ioctl(fb->fd, FBIOGET_VSCREENINFO, &vinfo) < 0 ||
        ioctl(fb->fd, FBIOGET_FSCREENINFO, &finfo) < 0) {
        close(fb->fd);
        fb->fd = -1;
        return -1;
    }

    fb->width = (int)vinfo.xres;
    fb->height = (int)vinfo.yres;
    fb->stride_bytes = (int)finfo.line_length;
    fb->hw_len = (size_t)fb->stride_bytes * (size_t)fb->height;
    fb->hw_fb = mmap(NULL, fb->hw_len, PROT_READ | PROT_WRITE, MAP_SHARED, fb->fd, 0);
    if (fb->hw_fb == MAP_FAILED) {
        fb->hw_fb = NULL;
        close(fb->fd);
        fb->fd = -1;
        return -1;
    }

    fb->backbuf = calloc((size_t)fb->width * (size_t)fb->height, sizeof(uint16_t));
    if (!fb->backbuf) {
        mfd_fb_close(fb);
        return -1;
    }
    return 0;
}

int mfd_fb_open_software(mfd_fb_t *fb, int width, int height) {
    memset(fb, 0, sizeof(*fb));
    fb->fd = -1;
    fb->width = width;
    fb->height = height;
    fb->stride_bytes = width * 2;
    fb->backbuf = calloc((size_t)width * (size_t)height, sizeof(uint16_t));
    return fb->backbuf ? 0 : -1;
}

void mfd_fb_close(mfd_fb_t *fb) {
    if (fb->backbuf) {
        free(fb->backbuf);
        fb->backbuf = NULL;
    }
    if (fb->hw_fb) {
        munmap(fb->hw_fb, fb->hw_len);
        fb->hw_fb = NULL;
    }
    if (fb->fd >= 0) {
        close(fb->fd);
        fb->fd = -1;
    }
}

/* TVs upstairs and in the office crop the HDMI edges. Shrink the frame so the
 * margins stay visible even when the TV overscans. */
#define MFD_OVERSCAN_X 64
#define MFD_OVERSCAN_Y 36

void mfd_fb_present(mfd_fb_t *fb) {
    if (!fb->hw_fb || !fb->backbuf) return;
    const int mx = MFD_OVERSCAN_X;
    const int my = MFD_OVERSCAN_Y;
    const int dw = fb->width - 2 * mx;
    const int dh = fb->height - 2 * my;
    if (dw < 16 || dh < 16 || fb->width > 1920) return;

    static int xmap[1920];
    static int mapped_w = 0;
    if (mapped_w != fb->width) {
        for (int x = 0; x < dw; x++) {
            int sx = x * fb->width / dw;
            if (sx >= fb->width) sx = fb->width - 1;
            xmap[x] = sx;
        }
        mapped_w = fb->width;
    }

    for (int y = 0; y < fb->height; y++) {
        uint16_t *dst = (uint16_t *)(fb->hw_fb + (size_t)y * (size_t)fb->stride_bytes);
        if (y < my || y >= fb->height - my) {
            memset(dst, 0, (size_t)fb->width * 2);
            continue;
        }
        int sy = (y - my) * fb->height / dh;
        if (sy >= fb->height) sy = fb->height - 1;
        const uint16_t *src = fb->backbuf + (size_t)sy * (size_t)fb->width;
        memset(dst, 0, (size_t)mx * 2);
        uint16_t *out = dst + mx;
        for (int x = 0; x < dw; x++) out[x] = src[xmap[x]];
        memset(dst + mx + dw, 0, (size_t)(fb->width - mx - dw) * 2);
    }
}

int mfd_fb_write_ppm(const mfd_fb_t *fb, const char *path) {
    FILE *f = fopen(path, "wb");
    if (!f) return -1;
    fprintf(f, "P6\n%d %d\n255\n", fb->width, fb->height);
    uint8_t *row = malloc((size_t)fb->width * 3);
    if (!row) { fclose(f); return -1; }
    for (int y = 0; y < fb->height; y++) {
        const uint16_t *src = fb->backbuf + (size_t)y * (size_t)fb->width;
        for (int x = 0; x < fb->width; x++) {
            uint16_t p = src[x];
            uint8_t r = (uint8_t)(((p >> 11) & 0x1F) * 255 / 31);
            uint8_t g = (uint8_t)(((p >> 5) & 0x3F) * 255 / 63);
            uint8_t b = (uint8_t)((p & 0x1F) * 255 / 31);
            row[x * 3 + 0] = r;
            row[x * 3 + 1] = g;
            row[x * 3 + 2] = b;
        }
        fwrite(row, 1, (size_t)fb->width * 3, f);
    }
    free(row);
    fclose(f);
    return 0;
}

void mfd_fb_clear(mfd_fb_t *fb, mfd_color_t col) {
    if (col == 0) {
        memset(fb->backbuf, 0, (size_t)fb->width * (size_t)fb->height * 2);
        return;
    }
    size_t n = (size_t)fb->width * (size_t)fb->height;
    for (size_t i = 0; i < n; i++) fb->backbuf[i] = col;
}

void mfd_fb_pixel(mfd_fb_t *fb, int x, int y, mfd_color_t col) {
    if (x < 0 || y < 0 || x >= fb->width || y >= fb->height) return;
    fb->backbuf[(size_t)y * (size_t)fb->width + (size_t)x] = col;
}

void mfd_fb_hline(mfd_fb_t *fb, int x, int y, int len, mfd_color_t col) {
    if (y < 0 || y >= fb->height || len <= 0) return;
    int x0 = x < 0 ? 0 : x;
    int x1 = x + len;
    if (x1 > fb->width) x1 = fb->width;
    uint16_t *dst = fb->backbuf + (size_t)y * (size_t)fb->width;
    for (int i = x0; i < x1; i++) dst[i] = col;
}

void mfd_fb_vline(mfd_fb_t *fb, int x, int y, int len, mfd_color_t col) {
    if (x < 0 || x >= fb->width || len <= 0) return;
    int y0 = y < 0 ? 0 : y;
    int y1 = y + len;
    if (y1 > fb->height) y1 = fb->height;
    for (int j = y0; j < y1; j++) {
        fb->backbuf[(size_t)j * (size_t)fb->width + (size_t)x] = col;
    }
}

void mfd_fb_dashed_hline(mfd_fb_t *fb, int x, int y, int len, int dash, int gap, mfd_color_t col) {
    if (dash <= 0) dash = 6;
    if (gap <= 0) gap = 4;
    int pos = 0;
    while (pos < len) {
        int seg = (pos + dash <= len) ? dash : (len - pos);
        mfd_fb_hline(fb, x + pos, y, seg, col);
        pos += dash + gap;
    }
}

void mfd_fb_fill_rect(mfd_fb_t *fb, int x, int y, int w, int h, mfd_color_t col) {
    if (w <= 0 || h <= 0) return;
    int x0 = x < 0 ? 0 : x;
    int y0 = y < 0 ? 0 : y;
    int x1 = x + w; if (x1 > fb->width) x1 = fb->width;
    int y1 = y + h; if (y1 > fb->height) y1 = fb->height;
    for (int j = y0; j < y1; j++) {
        uint16_t *dst = fb->backbuf + (size_t)j * (size_t)fb->width;
        for (int i = x0; i < x1; i++) dst[i] = col;
    }
}

void mfd_fb_stroke_rect(mfd_fb_t *fb, int x, int y, int w, int h, int thickness, mfd_color_t col) {
    if (thickness <= 0) thickness = 1;
    mfd_fb_fill_rect(fb, x, y, w, thickness, col);
    mfd_fb_fill_rect(fb, x, y + h - thickness, w, thickness, col);
    mfd_fb_fill_rect(fb, x, y, thickness, h, col);
    mfd_fb_fill_rect(fb, x + w - thickness, y, thickness, h, col);
}

void mfd_fb_line(mfd_fb_t *fb, int x0, int y0, int x1, int y1, int thickness, mfd_color_t col) {
    int dx = abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
    int dy = -abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
    int err = dx + dy;
    int r = thickness > 1 ? thickness / 2 : 0;
    for (;;) {
        if (r == 0) {
            mfd_fb_pixel(fb, x0, y0, col);
        } else {
            mfd_fb_fill_rect(fb, x0 - r, y0 - r, thickness, thickness, col);
        }
        if (x0 == x1 && y0 == y1) break;
        int e2 = 2 * err;
        if (e2 >= dy) { err += dy; x0 += sx; }
        if (e2 <= dx) { err += dx; y0 += sy; }
    }
}

static int edge_fn(int ax, int ay, int bx, int by, int cx, int cy) {
    return (cx - ax) * (by - ay) - (cy - ay) * (bx - ax);
}

void mfd_fb_fill_triangle(mfd_fb_t *fb, int x0, int y0, int x1, int y1, int x2, int y2, mfd_color_t col) {
    int minx = x0 < x1 ? (x0 < x2 ? x0 : x2) : (x1 < x2 ? x1 : x2);
    int maxx = x0 > x1 ? (x0 > x2 ? x0 : x2) : (x1 > x2 ? x1 : x2);
    int miny = y0 < y1 ? (y0 < y2 ? y0 : y2) : (y1 < y2 ? y1 : y2);
    int maxy = y0 > y1 ? (y0 > y2 ? y0 : y2) : (y1 > y2 ? y1 : y2);
    if (minx < 0) minx = 0;
    if (miny < 0) miny = 0;
    if (maxx >= fb->width) maxx = fb->width - 1;
    if (maxy >= fb->height) maxy = fb->height - 1;
    int area = edge_fn(x0, y0, x1, y1, x2, y2);
    if (area == 0) return;
    for (int y = miny; y <= maxy; y++) {
        for (int x = minx; x <= maxx; x++) {
            int w0 = edge_fn(x1, y1, x2, y2, x, y);
            int w1 = edge_fn(x2, y2, x0, y0, x, y);
            int w2 = edge_fn(x0, y0, x1, y1, x, y);
            if ((area > 0 && w0 >= 0 && w1 >= 0 && w2 >= 0) ||
                (area < 0 && w0 <= 0 && w1 <= 0 && w2 <= 0)) {
                mfd_fb_pixel(fb, x, y, col);
            }
        }
    }
}
