#ifndef MFD_FONT_H
#define MFD_FONT_H

#include <stdint.h>
#include "mfd_fb.h"

typedef struct {
    int px_size;
    int adv_w;
    int cell_h;
    int row_bytes;
    const uint8_t *bitmaps;
} mfd_font_face_t;

extern const uint32_t mfd_font_codepoints[];
extern const int mfd_font_num_glyphs;
extern const mfd_font_face_t mfd_font_faces[];
extern const int mfd_font_num_faces;

/* Map spec size name ("fine","label","body","value","hero","giant") to px */
int mfd_font_size_from_name(const char *name);
const mfd_font_face_t *mfd_font_nearest(int px_size);

/* Measure UTF-8 string width in pixels */
int mfd_font_measure(const mfd_font_face_t *face, const char *utf8);

/* Draw UTF-8 string at (x, y) top-left; returns advance in pixels */
int mfd_font_draw(mfd_fb_t *fb, const mfd_font_face_t *face, int x, int y,
                  const char *utf8, mfd_color_t fg);

/* Aligned draw inside [x, x+w]: align is "left", "center", or "right" */
void mfd_font_draw_aligned(mfd_fb_t *fb, const mfd_font_face_t *face,
                           int x, int y, int w, const char *align,
                           const char *utf8, mfd_color_t fg);

#endif
