#include "mfd_font.h"

#include <stdlib.h>
#include <string.h>

int mfd_font_size_from_name(const char *name) {
    if (!name) return 40;
    if (strcmp(name, "micro") == 0)   return 16;
    if (strcmp(name, "small") == 0)   return 20;
    if (strcmp(name, "compact") == 0) return 24;
    if (strcmp(name, "fine") == 0)    return 28;
    if (strcmp(name, "label") == 0)   return 32;
    if (strcmp(name, "body") == 0)    return 40;
    if (strcmp(name, "value") == 0)   return 56;
    if (strcmp(name, "hero") == 0)    return 88;
    if (strcmp(name, "giant") == 0)   return 120;
    return 40;
}

const mfd_font_face_t *mfd_font_nearest(int px_size) {
    const mfd_font_face_t *best = &mfd_font_faces[0];
    int best_diff = abs(best->px_size - px_size);
    for (int i = 1; i < mfd_font_num_faces; i++) {
        int d = abs(mfd_font_faces[i].px_size - px_size);
        if (d < best_diff) {
            best = &mfd_font_faces[i];
            best_diff = d;
        }
    }
    return best;
}

static int find_glyph_index(uint32_t cp) {
    if (cp >= 0x20 && cp <= 0x7E) return (int)(cp - 0x20);
    for (int i = 95; i < mfd_font_num_glyphs; i++) {
        if (mfd_font_codepoints[i] == cp) return i;
    }
    return (int)('?' - 0x20);
}

static uint32_t next_utf8(const char **p) {
    const unsigned char *s = (const unsigned char *)(*p);
    if (!s[0]) return 0;
    if (s[0] < 0x80) {
        *p += 1;
        return s[0];
    }
    if ((s[0] & 0xE0) == 0xC0 && s[1]) {
        *p += 2;
        return ((uint32_t)(s[0] & 0x1F) << 6) | (uint32_t)(s[1] & 0x3F);
    }
    if ((s[0] & 0xF0) == 0xE0 && s[1] && s[2]) {
        *p += 3;
        return ((uint32_t)(s[0] & 0x0F) << 12) | ((uint32_t)(s[1] & 0x3F) << 6) | (uint32_t)(s[2] & 0x3F);
    }
    if ((s[0] & 0xF8) == 0xF0 && s[1] && s[2] && s[3]) {
        *p += 4;
        return ((uint32_t)(s[0] & 0x07) << 18) | ((uint32_t)(s[1] & 0x3F) << 12) |
               ((uint32_t)(s[2] & 0x3F) << 6) | (uint32_t)(s[3] & 0x3F);
    }
    *p += 1;
    return '?';
}

int mfd_font_measure(const mfd_font_face_t *face, const char *utf8) {
    if (!face || !utf8) return 0;
    int count = 0;
    const char *p = utf8;
    while (*p) {
        next_utf8(&p);
        count++;
    }
    return count * face->adv_w;
}

int mfd_font_draw(mfd_fb_t *fb, const mfd_font_face_t *face, int x, int y,
                  const char *utf8, mfd_color_t fg) {
    if (!fb || !face || !utf8) return 0;
    int cx = x;
    const char *p = utf8;
    size_t glyph_bytes = (size_t)face->cell_h * (size_t)face->row_bytes;
    while (*p) {
        uint32_t cp = next_utf8(&p);
        if (cp == '\n') break;
        int idx = find_glyph_index(cp);
        const uint8_t *bmp = face->bitmaps + (size_t)idx * glyph_bytes;
        for (int row = 0; row < face->cell_h; row++) {
            int py = y + row;
            if (py < 0 || py >= fb->height) continue;
            const uint8_t *rptr = bmp + (size_t)row * (size_t)face->row_bytes;
            for (int col = 0; col < face->adv_w; col++) {
                if (rptr[col >> 3] & (0x80u >> (col & 7))) {
                    int px = cx + col;
                    if (px >= 0 && px < fb->width) {
                        fb->backbuf[(size_t)py * (size_t)fb->width + (size_t)px] = fg;
                    }
                }
            }
        }
        cx += face->adv_w;
    }
    return cx - x;
}

void mfd_font_draw_aligned(mfd_fb_t *fb, const mfd_font_face_t *face,
                           int x, int y, int w, const char *align,
                           const char *utf8, mfd_color_t fg) {
    int tw = mfd_font_measure(face, utf8);
    int dx = x;
    if (align && strcmp(align, "center") == 0) {
        dx = x + (w - tw) / 2;
    } else if (align && strcmp(align, "right") == 0) {
        dx = x + w - tw;
    }
    mfd_font_draw(fb, face, dx, y, utf8, fg);
}
