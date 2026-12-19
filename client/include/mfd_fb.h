#ifndef MFD_FB_H
#define MFD_FB_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Exact MFD visual language palette (HANDOFF.md section 8.1), RGB565LE */
typedef uint16_t mfd_color_t;

static inline mfd_color_t mfd_rgb565(uint8_t r, uint8_t g, uint8_t b) {
    return (uint16_t)(((r & 0xF8u) << 8) | ((g & 0xFCu) << 3) | (b >> 3));
}

#define MFD_COL_BLACK   ((mfd_color_t)0x0000)
#define MFD_COL_WHITE   mfd_rgb565(0xE8, 0xE8, 0xE8)
#define MFD_COL_GREEN   mfd_rgb565(0x00, 0xE0, 0x60)
#define MFD_COL_CYAN    mfd_rgb565(0x00, 0xD8, 0xF0)
#define MFD_COL_AMBER   mfd_rgb565(0xFF, 0xB0, 0x00)
#define MFD_COL_RED     mfd_rgb565(0xFF, 0x30, 0x30)
#define MFD_COL_MAGENTA mfd_rgb565(0xFF, 0x40, 0xFF)
#define MFD_COL_GRAY    mfd_rgb565(0x70, 0x70, 0x70)
#define MFD_COL_DIM     mfd_rgb565(0x30, 0x30, 0x30)

mfd_color_t mfd_color_from_name(const char *name);

typedef struct {
    int width;
    int height;
    int stride_bytes;      /* hardware fb stride, or width * 2 for software */
    uint16_t *backbuf;     /* width * height RGB565LE backbuffer */
    uint8_t *hw_fb;        /* mmap'd /dev/fb0, or NULL in software mode */
    int fd;                /* /dev/fb0 fd, or -1 */
    size_t hw_len;
} mfd_fb_t;

int  mfd_fb_open_device(mfd_fb_t *fb, const char *dev_path);
int  mfd_fb_open_software(mfd_fb_t *fb, int width, int height);
void mfd_fb_close(mfd_fb_t *fb);
void mfd_fb_present(mfd_fb_t *fb);
int  mfd_fb_write_ppm(const mfd_fb_t *fb, const char *path);

void mfd_fb_clear(mfd_fb_t *fb, mfd_color_t col);
void mfd_fb_pixel(mfd_fb_t *fb, int x, int y, mfd_color_t col);
void mfd_fb_hline(mfd_fb_t *fb, int x, int y, int len, mfd_color_t col);
void mfd_fb_vline(mfd_fb_t *fb, int x, int y, int len, mfd_color_t col);
void mfd_fb_dashed_hline(mfd_fb_t *fb, int x, int y, int len, int dash, int gap, mfd_color_t col);
void mfd_fb_fill_rect(mfd_fb_t *fb, int x, int y, int w, int h, mfd_color_t col);
void mfd_fb_stroke_rect(mfd_fb_t *fb, int x, int y, int w, int h, int thickness, mfd_color_t col);
void mfd_fb_line(mfd_fb_t *fb, int x0, int y0, int x1, int y1, int thickness, mfd_color_t col);
void mfd_fb_fill_triangle(mfd_fb_t *fb, int x0, int y0, int x1, int y1, int x2, int y2, mfd_color_t col);

#endif
