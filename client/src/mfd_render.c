#include "mfd_render.h"
#include "mfd_font.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct {
    int x, y, w, h;
} px_rect_t;

static px_rect_t grid_rect(const mfd_fb_t *fb, const mfd_json_val_t *w) {
    int cw = fb->width / 48;
    int ch = fb->height / 27;
    px_rect_t r = { 0, 0, fb->width, fb->height };
    const mfd_json_val_t *arr = mfd_json_get(w, "rect");
    if (arr && arr->type == JSON_ARRAY && arr->u.arr.len == 4) {
        r.x = (int)arr->u.arr.items[0]->u.n * cw;
        r.y = (int)arr->u.arr.items[1]->u.n * ch;
        r.w = (int)arr->u.arr.items[2]->u.n * cw;
        r.h = (int)arr->u.arr.items[3]->u.n * ch;
    }
    return r;
}

static bool is_widget_stale(const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    if (mfd_json_bool(w, "stale", false)) return true;
    int64_t ts = (int64_t)mfd_json_num(w, "ts", 0);
    int64_t stale_after = (int64_t)mfd_json_num(w, "stale_after_s", 0);
    if (ts > 0 && stale_after > 0) {
        int64_t synced_now = (int64_t)time(NULL) + ctx->time_offset_s;
        if ((synced_now - ts) > stale_after) return true;
    }
    return false;
}

static void draw_frame_and_title(mfd_fb_t *fb, px_rect_t r, const char *title, mfd_color_t border_col) {
    const int pad = 6;
    int fx = r.x + pad, fy = r.y + pad, fw = r.w - pad * 2, fh = r.h - pad * 2;
    if (fw <= 4 || fh <= 4) return;
    mfd_fb_stroke_rect(fb, fx, fy + 10, fw, fh - 10, 2, border_col);
    if (title && title[0]) {
        const mfd_font_face_t *f = mfd_font_nearest(28);
        int tw = mfd_font_measure(f, title);
        mfd_fb_fill_rect(fb, fx + 14, fy, tw + 16, f->cell_h, MFD_COL_BLACK);
        mfd_font_draw(fb, f, fx + 22, fy, title, MFD_COL_CYAN);
    }
}

static void draw_stale_tag(mfd_fb_t *fb, px_rect_t r) {
    const mfd_font_face_t *f = mfd_font_nearest(28);
    const char *tag = "STALE";
    int tw = mfd_font_measure(f, tag);
    int x = r.x + r.w - tw - 18;
    int y = r.y + 8;
    mfd_fb_fill_rect(fb, x - 6, y, tw + 12, f->cell_h, MFD_COL_AMBER);
    mfd_font_draw(fb, f, x, y, tag, MFD_COL_BLACK);
}

static void draw_header(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    const mfd_font_face_t *f_title = mfd_font_nearest(40);
    const mfd_font_face_t *f_sub   = mfd_font_nearest(32);

    const char *title = mfd_json_str(w, "title", "MFD");
    int ty = r.y + (r.h - f_title->cell_h) / 2;
    mfd_font_draw(fb, f_title, r.x + 16, ty, title, MFD_COL_WHITE);

    /* Synced clock in center */
    time_t local_sec = (time_t)((int64_t)time(NULL) + ctx->time_offset_s + ctx->utc_offset_s);
    struct tm tmv;
    gmtime_r(&local_sec, &tmv);
    static const char *DAYS[7] = {"SUN","MON","TUE","WED","THU","FRI","SAT"};
    static const char *MONS[12] = {"JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"};
    char clk[64];
    snprintf(clk, sizeof(clk), "%s %02d %s %02d:%02d",
             DAYS[tmv.tm_wday % 7], tmv.tm_mday, MONS[tmv.tm_mon % 12], tmv.tm_hour, tmv.tm_min);
    mfd_font_draw_aligned(fb, f_title, r.x, ty, r.w, "center", clk, MFD_COL_CYAN);

    /* Right side: outdoor reading + page index */
    char right_buf[96] = {0};
    const mfd_json_val_t *right = mfd_json_get(w, "right");
    const mfd_json_val_t *pg = mfd_json_get(w, "page");
    int pi = pg ? (int)mfd_json_num(pg, "i", 1) : 1;
    int pn = pg ? (int)mfd_json_num(pg, "n", 1) : 1;
    if (right) {
        const char *rl = mfd_json_str(right, "label", "OUT");
        const char *rv = mfd_json_str(right, "value", "--");
        const char *rs = mfd_json_str(right, "src", "");
        snprintf(right_buf, sizeof(right_buf), "%s %s %s   P%d/%d", rl, rv, rs, pi, pn);
    } else {
        snprintf(right_buf, sizeof(right_buf), "P%d/%d", pi, pn);
    }
    int sy = r.y + (r.h - f_sub->cell_h) / 2;
    mfd_font_draw_aligned(fb, f_sub, r.x, sy, r.w - 16, "right", right_buf, MFD_COL_WHITE);

    /* Bottom rule */
    mfd_fb_fill_rect(fb, r.x, r.y + r.h - 3, r.w, 3, MFD_COL_CYAN);
}

static void draw_footer(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    mfd_fb_fill_rect(fb, r.x, r.y, r.w, 2, MFD_COL_GRAY);
    const mfd_font_face_t *f = mfd_font_nearest(28);
    int cy = r.y + (r.h - f->cell_h) / 2;
    int cx = r.x + 16;

    const mfd_json_val_t *chips = mfd_json_get(w, "chips");
    if (chips && chips->type == JSON_ARRAY) {
        for (size_t i = 0; i < chips->u.arr.len; i++) {
            const mfd_json_val_t *c = chips->u.arr.items[i];
            const char *name = mfd_json_str(c, "name", "?");
            const char *st = mfd_json_str(c, "state", "ok");
            int age = (int)mfd_json_num(c, "age_s", 0);
            char txt[48];
            snprintf(txt, sizeof(txt), " %s %ds ", name, age);
            int tw = mfd_font_measure(f, txt);
            mfd_color_t col = MFD_COL_GREEN;
            if (strcmp(st, "late") == 0) col = MFD_COL_AMBER;
            else if (strcmp(st, "dead") == 0) col = MFD_COL_RED;
            if (strcmp(st, "ok") == 0) {
                mfd_fb_stroke_rect(fb, cx, cy - 2, tw + 8, f->cell_h + 4, 2, col);
                mfd_font_draw(fb, f, cx + 4, cy, txt, col);
            } else {
                mfd_fb_fill_rect(fb, cx, cy - 2, tw + 8, f->cell_h + 4, col);
                mfd_font_draw(fb, f, cx + 4, cy, txt, MFD_COL_BLACK);
            }
            cx += tw + 20;
        }
    }

    if (ctx->link_down) {
        const char *ltxt = " LINK LOST ";
        int tw = mfd_font_measure(f, ltxt);
        mfd_fb_fill_rect(fb, cx, cy - 2, tw + 8, f->cell_h + 4, MFD_COL_RED);
        mfd_font_draw(fb, f, cx + 4, cy, ltxt, MFD_COL_BLACK);
    }

    const char *right = mfd_json_str(w, "right", "mfd");
    mfd_font_draw_aligned(fb, f, r.x, cy, r.w - 16, "right", right, MFD_COL_GRAY);
}

static void draw_annunciator(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    const int pad = 6;
    int bx = r.x + pad, by = r.y + pad, bw = r.w - pad * 2, bh = r.h - pad * 2;
    bool stale = is_widget_stale(w, ctx);
    bool flash = mfd_json_bool(w, "flash", false);
    if (flash && !ctx->flash_on) return;

    const char *text = mfd_json_str(w, "text", "");
    const char *text2 = mfd_json_str(w, "text2", "");
    const char *state = mfd_json_str(w, "state", "off");
    const char *cname = mfd_json_str(w, "color", "dim");
    mfd_color_t col = stale ? MFD_COL_GRAY : mfd_color_from_name(cname);

    bool is_on = (strcmp(state, "on") == 0);
    bool filled = !stale && is_on && (strcmp(cname, "amber") == 0 || strcmp(cname, "red") == 0);

    const mfd_font_face_t *f1 = mfd_font_nearest(32);
    const mfd_font_face_t *f2 = mfd_font_nearest(40);

    if (filled) {
        mfd_fb_fill_rect(fb, bx, by, bw, bh, col);
        mfd_font_draw_aligned(fb, f1, bx, by + 12, bw, "center", text, MFD_COL_BLACK);
        if (text2 && text2[0]) {
            mfd_font_draw_aligned(fb, f2, bx, by + bh - f2->cell_h - 10, bw, "center", text2, MFD_COL_BLACK);
        }
    } else {
        mfd_color_t border = is_on ? col : MFD_COL_DIM;
        mfd_fb_stroke_rect(fb, bx, by, bw, bh, 2, border);
        if (is_on && !stale) {
            mfd_fb_fill_rect(fb, bx, by, bw, 6, col);
        }
        mfd_font_draw_aligned(fb, f1, bx, by + 14, bw, "center", text, is_on ? MFD_COL_CYAN : MFD_COL_GRAY);
        if (text2 && text2[0]) {
            mfd_font_draw_aligned(fb, f2, bx, by + bh - f2->cell_h - 10, bw, "center", text2, is_on ? col : MFD_COL_GRAY);
        }
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_value(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    bool frame = mfd_json_bool(w, "frame", false);
    const char *title = mfd_json_str(w, "title", NULL);
    if (frame) draw_frame_and_title(fb, r, title, MFD_COL_GRAY);

    const char *val = mfd_json_str(w, "value", "--");
    const char *unit = mfd_json_str(w, "unit", "");
    const char *size_name = mfd_json_str(w, "size", "value");
    const char *sub = mfd_json_str(w, "sub", NULL);
    const char *trend = mfd_json_str(w, "trend", NULL);
    mfd_color_t vcol = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "color", "white"));
    mfd_color_t scol = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "sub_color", "cyan"));

    int px = mfd_font_size_from_name(size_name);
    const mfd_font_face_t *fv = mfd_font_nearest(px);
    const mfd_font_face_t *fu = mfd_font_nearest(px >= 88 ? 40 : 32);
    const mfd_font_face_t *fs = mfd_font_nearest(32);

    int vw = mfd_font_measure(fv, val);
    int uw = (unit && unit[0]) ? mfd_font_measure(fu, unit) + 6 : 0;
    int tw_tri = (trend && (strcmp(trend, "up") == 0 || strcmp(trend, "down") == 0)) ? 34 : 0;
    int total_w = vw + uw + tw_tri;

    int start_x = r.x + (r.w - total_w) / 2;
    int top_pad = title ? 36 : 12;
    int bot_pad = (sub && sub[0]) ? (fs->cell_h + 18) : 12;
    int vy = r.y + top_pad + ((r.h - top_pad - bot_pad) - fv->cell_h) / 2;

    mfd_font_draw(fb, fv, start_x, vy, val, vcol);
    if (unit && unit[0]) {
        int uy = vy + fv->cell_h - fu->cell_h - 6;
        mfd_font_draw(fb, fu, start_x + vw + 6, uy, unit, MFD_COL_GRAY);
    }
    if (tw_tri > 0) {
        int tx = start_x + vw + uw + 10;
        int cy = vy + fv->cell_h / 2;
        if (strcmp(trend, "up") == 0) {
            mfd_fb_fill_triangle(fb, tx + 10, cy - 12, tx, cy + 10, tx + 20, cy + 10, vcol);
        } else {
            mfd_fb_fill_triangle(fb, tx, cy - 10, tx + 20, cy - 10, tx + 10, cy + 12, vcol);
        }
    }

    if (sub && sub[0]) {
        mfd_font_draw_aligned(fb, fs, r.x + 12, r.y + r.h - fs->cell_h - 14, r.w - 24, "center", sub, scol);
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_bar(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    const mfd_font_face_t *fl = mfd_font_nearest(32);
    const mfd_font_face_t *ff = mfd_font_nearest(28);

    const char *text = mfd_json_str(w, "text", "");
    const char *vtext = mfd_json_str(w, "value_text", "");
    double vmin = mfd_json_num(w, "min", 0.0);
    double vmax = mfd_json_num(w, "max", 100.0);
    double val = mfd_json_num(w, "value", vmin);
    if (vmax <= vmin) vmax = vmin + 1.0;

    int label_w = 220;
    int val_w = 130;
    int tx = r.x + 16 + label_w;
    int tw = r.w - 32 - label_w - val_w;
    int ty = r.y + 18;
    int th = 22;

    mfd_font_draw(fb, fl, r.x + 16, r.y + (r.h - fl->cell_h) / 2 - 4, text, MFD_COL_CYAN);
    mfd_font_draw_aligned(fb, fl, r.x + r.w - val_w - 16, r.y + (r.h - fl->cell_h) / 2 - 4, val_w, "right", vtext,
                          stale ? MFD_COL_GRAY : MFD_COL_WHITE);

    /* Track background */
    mfd_fb_fill_rect(fb, tx, ty, tw, th, MFD_COL_DIM);
    mfd_fb_stroke_rect(fb, tx, ty, tw, th, 1, MFD_COL_GRAY);

    /* Value fill */
    double frac = (val - vmin) / (vmax - vmin);
    if (frac < 0.0) frac = 0.0;
    if (frac > 1.0) frac = 1.0;
    int fw = (int)round(frac * (tw - 2));
    mfd_color_t fcol = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "fill", "white"));
    if (fw > 0) mfd_fb_fill_rect(fb, tx + 1, ty + 1, fw, th - 2, fcol);

    /* Colored bands strip underneath */
    const mfd_json_val_t *bands = mfd_json_get(w, "bands");
    if (bands && bands->type == JSON_ARRAY) {
        for (size_t i = 0; i < bands->u.arr.len; i++) {
            const mfd_json_val_t *b = bands->u.arr.items[i];
            double bf = (mfd_json_num(b, "from", vmin) - vmin) / (vmax - vmin);
            double bt = (mfd_json_num(b, "to", vmax) - vmin) / (vmax - vmin);
            if (bf < 0.0) bf = 0.0;
            if (bt > 1.0) bt = 1.0;
            int x0 = tx + (int)round(bf * tw);
            int x1 = tx + (int)round(bt * tw);
            mfd_fb_fill_rect(fb, x0, ty + th + 4, x1 - x0, 5, mfd_color_from_name(mfd_json_str(b, "color", "gray")));
        }
    }

    /* Ticks */
    const mfd_json_val_t *ticks = mfd_json_get(w, "ticks");
    if (ticks && ticks->type == JSON_ARRAY) {
        for (size_t i = 0; i < ticks->u.arr.len; i++) {
            const mfd_json_val_t *tk = ticks->u.arr.items[i];
            double tf = (mfd_json_num(tk, "at", vmin) - vmin) / (vmax - vmin);
            int x = tx + (int)round(tf * tw);
            mfd_fb_vline(fb, x, ty - 4, th + 14, MFD_COL_GRAY);
            const char *tl = mfd_json_str(tk, "label", "");
            if (tl[0]) mfd_font_draw(fb, ff, x - mfd_font_measure(ff, tl) / 2, ty + th + 12, tl, MFD_COL_GRAY);
        }
    }

    /* Target bug triangle */
    const mfd_json_val_t *bug = mfd_json_get(w, "bug");
    if (bug && bug->type == JSON_OBJECT) {
        double bf = (mfd_json_num(bug, "at", vmin) - vmin) / (vmax - vmin);
        if (bf >= 0.0 && bf <= 1.0) {
            int bx = tx + (int)round(bf * tw);
            mfd_color_t bcol = mfd_color_from_name(mfd_json_str(bug, "color", "magenta"));
            mfd_fb_fill_triangle(fb, bx, ty - 2, bx - 9, ty - 14, bx + 9, ty - 14, bcol);
        }
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_sparkline(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    bool frame = mfd_json_bool(w, "frame", true);
    const char *title = mfd_json_str(w, "title", NULL);
    if (frame) draw_frame_and_title(fb, r, title, MFD_COL_GRAY);

    const mfd_font_face_t *ff = mfd_font_nearest(28);
    int px0 = r.x + 110;
    int py0 = r.y + 48;
    int pw  = r.w - 140;
    int ph  = r.h - 92;
    if (pw <= 10 || ph <= 10) return;

    const mfd_json_val_t *yobj = mfd_json_get(w, "y");
    double ymin = yobj ? mfd_json_num(yobj, "min", 0.0) : 0.0;
    double ymax = yobj ? mfd_json_num(yobj, "max", 100.0) : 100.0;
    if (ymax <= ymin) ymax = ymin + 1.0;

    /* Subtle horizontal gridlines + Y min/max labels */
    mfd_fb_hline(fb, px0, py0, pw, MFD_COL_DIM);
    mfd_fb_hline(fb, px0, py0 + ph / 2, pw, MFD_COL_DIM);
    mfd_fb_hline(fb, px0, py0 + ph, pw, MFD_COL_GRAY);
    mfd_fb_vline(fb, px0, py0, ph, MFD_COL_GRAY);

    if (mfd_json_bool(w, "show_minmax", true)) {
        char buf[32];
        snprintf(buf, sizeof(buf), "%.1f", ymax);
        mfd_font_draw_aligned(fb, ff, r.x + 12, py0 - ff->cell_h / 2, 90, "right", buf, MFD_COL_GRAY);
        snprintf(buf, sizeof(buf), "%.1f", ymin);
        mfd_font_draw_aligned(fb, ff, r.x + 12, py0 + ph - ff->cell_h / 2, 90, "right", buf, MFD_COL_GRAY);
    }

    /* Reference lines (e.g. magenta dashed target) */
    const mfd_json_val_t *ref_lines = mfd_json_get(w, "lines");
    if (ref_lines && ref_lines->type == JSON_ARRAY) {
        for (size_t i = 0; i < ref_lines->u.arr.len; i++) {
            const mfd_json_val_t *ln = ref_lines->u.arr.items[i];
            double ly = mfd_json_num(ln, "y", ymin);
            if (ly < ymin || ly > ymax) continue;
            int ypix = py0 + ph - (int)round(((ly - ymin) / (ymax - ymin)) * ph);
            mfd_color_t lc = mfd_color_from_name(mfd_json_str(ln, "color", "magenta"));
            if (mfd_json_bool(ln, "dash", true)) {
                mfd_fb_dashed_hline(fb, px0, ypix, pw, 10, 8, lc);
                mfd_fb_dashed_hline(fb, px0, ypix + 1, pw, 10, 8, lc);
            } else {
                mfd_fb_hline(fb, px0, ypix, pw, lc);
            }
            const char *lbl = mfd_json_str(ln, "label", "");
            if (lbl[0]) {
                mfd_font_draw(fb, ff, px0 + 8, ypix - ff->cell_h - 2, lbl, lc);
            }
        }
    }

    /* Series polyline */
    const mfd_json_val_t *ser = mfd_json_get(w, "series");
    const mfd_json_val_t *vals = ser ? mfd_json_get(ser, "v") : NULL;
    mfd_color_t scol = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "color", "white"));
    if (vals && vals->type == JSON_ARRAY && vals->u.arr.len > 1) {
        size_t n = vals->u.arr.len;
        bool have_prev = false;
        int prev_x = 0, prev_y = 0;
        for (size_t i = 0; i < n; i++) {
            const mfd_json_val_t *pt = vals->u.arr.items[i];
            if (!pt || pt->type != JSON_NUMBER) {
                have_prev = false;
                continue;
            }
            double v = pt->u.n;
            if (v < ymin) v = ymin;
            if (v > ymax) v = ymax;
            int x = px0 + (int)round(((double)i / (double)(n - 1)) * pw);
            int y = py0 + ph - (int)round(((v - ymin) / (ymax - ymin)) * ph);
            if (have_prev) {
                mfd_fb_line(fb, prev_x, prev_y, x, y, 2, scol);
            }
            prev_x = x;
            prev_y = y;
            have_prev = true;
        }
    }

    /* Time axis labels */
    const mfd_json_val_t *axis = mfd_json_get(w, "axis");
    const mfd_json_val_t *alabels = axis ? mfd_json_get(axis, "labels") : NULL;
    if (alabels && alabels->type == JSON_ARRAY && alabels->u.arr.len > 1) {
        size_t n = alabels->u.arr.len;
        for (size_t i = 0; i < n; i++) {
            const mfd_json_val_t *al = alabels->u.arr.items[i];
            if (!al || al->type != JSON_STRING) continue;
            int x = px0 + (int)round(((double)i / (double)(n - 1)) * pw);
            mfd_fb_vline(fb, x, py0 + ph, 6, MFD_COL_GRAY);
            int tw = mfd_font_measure(ff, al->u.s);
            int lx = x - tw / 2;
            if (i == 0) lx = px0;
            if (i == n - 1) lx = px0 + pw - tw;
            mfd_font_draw(fb, ff, lx, py0 + ph + 8, al->u.s, MFD_COL_GRAY);
        }
    }

    /* Last value in top-right */
    const mfd_json_val_t *last = mfd_json_get(w, "last");
    if (last && last->type == JSON_OBJECT) {
        const char *lt = mfd_json_str(last, "text", "");
        mfd_color_t lc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(last, "color", "white"));
        mfd_font_draw_aligned(fb, ff, r.x, r.y + 8, r.w - 22, "right", lt, lc);
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_label(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    const mfd_font_face_t *f = mfd_font_nearest(mfd_font_size_from_name(mfd_json_str(w, "size", "label")));
    mfd_color_t col = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "color", "white"));
    mfd_font_draw_aligned(fb, f, r.x + 12, r.y + (r.h - f->cell_h) / 2, r.w - 24,
                          mfd_json_str(w, "align", "left"), mfd_json_str(w, "text", ""), col);
}

static void draw_table(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    if (mfd_json_bool(w, "frame", true)) draw_frame_and_title(fb, r, mfd_json_str(w, "title", NULL), MFD_COL_GRAY);
    const mfd_font_face_t *fh = mfd_font_nearest(28);
    const mfd_font_face_t *fr = mfd_font_nearest(32);
    int row_h = (int)mfd_json_num(w, "row_h", 46);

    const mfd_json_val_t *cols = mfd_json_get(w, "columns");
    const mfd_json_val_t *rows = mfd_json_get(w, "rows");
    if (!cols || cols->type != JSON_ARRAY) return;

    int x0 = r.x + 20;
    int y = r.y + 42;
    int col_x[8] = {0}, col_w[8] = {0};
    size_t ncols = cols->u.arr.len < 8 ? cols->u.arr.len : 8;
    int cx = x0;
    for (size_t i = 0; i < ncols; i++) {
        const mfd_json_val_t *c = cols->u.arr.items[i];
        int chars = (int)mfd_json_num(c, "chars", 10);
        col_x[i] = cx;
        col_w[i] = chars * fr->adv_w + 16;
        mfd_font_draw_aligned(fb, fh, col_x[i], y, col_w[i], mfd_json_str(c, "align", "left"),
                              mfd_json_str(c, "title", ""), MFD_COL_CYAN);
        cx += col_w[i] + 12;
    }
    y += fh->cell_h + 6;
    mfd_fb_hline(fb, x0, y, r.w - 40, MFD_COL_DIM);
    y += 8;

    if (rows && rows->type == JSON_ARRAY) {
        for (size_t ri = 0; ri < rows->u.arr.len; ri++) {
            if (y + fr->cell_h > r.y + r.h - 10) break;
            const mfd_json_val_t *row = rows->u.arr.items[ri];
            const mfd_json_val_t *cells = mfd_json_get(row, "cells");
            if (!cells) continue;
            for (size_t ci = 0; ci < ncols; ci++) {
                const mfd_json_val_t *c = cols->u.arr.items[ci];
                const char *key = mfd_json_str(c, "key", "");
                const mfd_json_val_t *cell = mfd_json_get(cells, key);
                if (!cell) continue;
                mfd_color_t cc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(cell, "c", "white"));
                mfd_font_draw_aligned(fb, fr, col_x[ci], y, col_w[ci], mfd_json_str(c, "align", "left"),
                                      mfd_json_str(cell, "t", ""), cc);
            }
            y += row_h;
        }
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_banner(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool flash = mfd_json_bool(w, "flash", false);
    if (flash && !ctx->flash_on) return;
    const char *sev = mfd_json_str(w, "severity", "caution");
    mfd_color_t bg = MFD_COL_AMBER;
    if (strcmp(sev, "warning") == 0) bg = MFD_COL_RED;
    else if (strcmp(sev, "advisory") == 0) bg = MFD_COL_CYAN;
    mfd_fb_fill_rect(fb, r.x + 8, r.y + 4, r.w - 16, r.h - 8, bg);
    const mfd_font_face_t *f1 = mfd_font_nearest(40);
    const mfd_font_face_t *f2 = mfd_font_nearest(32);
    mfd_font_draw_aligned(fb, f1, r.x + 16, r.y + 12, r.w - 32, "center", mfd_json_str(w, "text", "ALERT"), MFD_COL_BLACK);
    const char *det = mfd_json_str(w, "detail", "");
    if (det[0]) {
        mfd_font_draw_aligned(fb, f2, r.x + 16, r.y + r.h - f2->cell_h - 12, r.w - 32, "center", det, MFD_COL_BLACK);
    }
}


static void draw_tile(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    const int pad = 3;
    int fx = r.x + pad, fy = r.y + pad, fw = r.w - pad * 2, fh = r.h - pad * 2;
    if (fw <= 8 || fh <= 8) return;

    mfd_color_t border = stale ? MFD_COL_AMBER : mfd_color_from_name(mfd_json_str(w, "border", "dim"));
    mfd_fb_stroke_rect(fb, fx, fy, fw, fh, 1, border);

    /* Top row: label (left) + optional sub badge (right) */
    const mfd_font_face_t *fl = mfd_font_nearest(16);
    const char *label = mfd_json_str(w, "label", "");
    mfd_font_draw(fb, fl, fx + 8, fy + 5, label, MFD_COL_CYAN);

    const char *sub = mfd_json_str(w, "sub", NULL);
    if (sub && sub[0]) {
        mfd_color_t sc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "sub_color", "gray"));
        mfd_font_draw_aligned(fb, fl, fx + 8, fy + 5, fw - 16, "right", sub, sc);
    }

    /* Main value row */
    int val_px = fh >= 150 ? 32 : (fh >= 105 ? 28 : 24);
    const mfd_font_face_t *fv = mfd_font_nearest(val_px);
    const mfd_font_face_t *fu = mfd_font_nearest(16);
    const char *val = mfd_json_str(w, "val", "--");
    const char *unit = mfd_json_str(w, "unit", "");
    mfd_color_t vc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "color", "white"));
    int vy = fy + 5 + fl->cell_h + 2;
    int vx = fx + 8;
    int adv = mfd_font_draw(fb, fv, vx, vy, val, vc);
    if (unit && unit[0]) {
        mfd_font_draw(fb, fu, vx + adv + 3, vy + fv->cell_h - fu->cell_h - 3, unit, MFD_COL_GRAY);
    }

    /* Optional secondary value on right (e.g. RH% beside Temp) */
    const char *val2 = mfd_json_str(w, "val2", NULL);
    if (val2 && val2[0]) {
        const mfd_font_face_t *fv2 = mfd_font_nearest(fh >= 140 ? 24 : 20);
        mfd_color_t v2c = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "color2", "cyan"));
        mfd_font_draw_aligned(fb, fv2, fx + 8, vy + (fv->cell_h - fv2->cell_h) / 2, fw - 16, "right", val2, v2c);
    }

    /* Optional bottom mini-sparkline */
    const mfd_json_val_t *pts = mfd_json_get(w, "points");
    if (pts && pts->type == JSON_ARRAY && pts->u.arr.len >= 2) {
        int gx = fx + 6;
        int gy = vy + fv->cell_h + 4;
        int gw = fw - 12;
        int gh = (fy + fh - 6) - gy;
        if (gw >= 20 && gh >= 14) {
            mfd_fb_hline(fb, gx, gy + gh, gw, MFD_COL_DIM);
            double vmin = 1e9, vmax = -1e9;
            size_t n = pts->u.arr.len;
            for (size_t i = 0; i < n; i++) {
                const mfd_json_val_t *p = pts->u.arr.items[i];
                if (p && p->type == JSON_NUMBER) {
                    if (p->u.n < vmin) vmin = p->u.n;
                    if (p->u.n > vmax) vmax = p->u.n;
                }
            }
            if (vmin <= vmax) {
                double span = vmax - vmin;
                if (span < 0.5) { vmin -= 0.5; vmax += 0.5; span = vmax - vmin; }
                mfd_color_t sc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(w, "spark_color", "amber"));
                int prev_x = -1, prev_y = -1;
                for (size_t i = 0; i < n; i++) {
                    const mfd_json_val_t *p = pts->u.arr.items[i];
                    if (!p || p->type != JSON_NUMBER) { prev_x = -1; continue; }
                    int px = gx + (int)((double)i * (double)(gw - 1) / (double)(n - 1));
                    double norm = (p->u.n - vmin) / span;
                    if (norm < 0.0) norm = 0.0;
                    if (norm > 1.0) norm = 1.0;
                    int py = gy + gh - 1 - (int)(norm * (double)(gh - 2));
                    if (prev_x >= 0) mfd_fb_line(fb, prev_x, prev_y, px, py, 2, sc);
                    prev_x = px;
                    prev_y = py;
                }
            }
        }
    }
}

static void draw_barchart(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    draw_frame_and_title(fb, r, mfd_json_str(w, "title", ""), stale ? MFD_COL_AMBER : MFD_COL_GRAY);

    const mfd_json_val_t *bars = mfd_json_get(w, "bars");
    if (!bars || bars->type != JSON_ARRAY || bars->u.arr.len == 0) {
        const mfd_font_face_t *f = mfd_font_nearest(24);
        mfd_font_draw_aligned(fb, f, r.x + 16, r.y + r.h / 2 - f->cell_h / 2, r.w - 32, "center", "NO DATA", MFD_COL_GRAY);
        return;
    }

    const mfd_font_face_t *fl = mfd_font_nearest(16);
    int gx = r.x + 56;
    int gy = r.y + 54;
    int gw = r.w - 76;
    int gh = r.h - 94;
    if (gw < 40 || gh < 30) return;

    double max_v = mfd_json_num(w, "max", 0);
    size_t n = bars->u.arr.len;
    for (size_t i = 0; i < n; i++) {
        double v = mfd_json_num(bars->u.arr.items[i], "v", 0);
        if (v > max_v) max_v = v;
    }
    if (max_v < 1.0) max_v = 1.0;

    /* Horizontal gridlines & Y ticks */
    const char *unit = mfd_json_str(w, "unit", "");
    for (int t = 0; t <= 2; t++) {
        int ty = gy + gh - (gh * t / 2);
        mfd_fb_dashed_hline(fb, gx, ty, gw, 4, 6, MFD_COL_DIM);
        char lbl[24];
        snprintf(lbl, sizeof(lbl), "%.0f%s", max_v * t / 2.0, unit);
        mfd_font_draw_aligned(fb, fl, r.x + 10, ty - fl->cell_h / 2, 42, "right", lbl, MFD_COL_GRAY);
    }
    mfd_fb_hline(fb, gx, gy + gh, gw, MFD_COL_GRAY);

    int slot_w = gw / (int)n;
    int bar_w = slot_w > 16 ? (slot_w * 60 / 100) : (slot_w - 2);
    if (bar_w > 64) bar_w = 64;
    if (bar_w < 4) bar_w = 4;

    for (size_t i = 0; i < n; i++) {
        const mfd_json_val_t *b = bars->u.arr.items[i];
        double v = mfd_json_num(b, "v", 0);
        const char *lbl = mfd_json_str(b, "label", "");
        mfd_color_t bc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(b, "c", "cyan"));
        int sx = gx + (int)i * slot_w;
        int bx = sx + (slot_w - bar_w) / 2;
        int bh = (int)((v / max_v) * (double)(gh - 4));
        if (bh < 2 && v > 0.01) bh = 2;
        if (bh > gh) bh = gh;
        if (bh > 0) {
            mfd_fb_fill_rect(fb, bx, gy + gh - bh, bar_w, bh, bc);
        }
        if (v > 0.05 && slot_w >= 36) {
            char vbuf[16];
            snprintf(vbuf, sizeof(vbuf), "%.1f", v);
            mfd_font_draw_aligned(fb, fl, sx, gy + gh - bh - fl->cell_h - 2, slot_w, "center", vbuf, MFD_COL_WHITE);
        }
        if (lbl[0] && (slot_w >= 48 || (i % 2 == 0))) {
            mfd_font_draw_aligned(fb, fl, sx, gy + gh + 6, slot_w, "center", lbl, MFD_COL_GRAY);
        }
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_forecast(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    draw_frame_and_title(fb, r, mfd_json_str(w, "title", "WEATHER"), stale ? MFD_COL_AMBER : MFD_COL_GRAY);

    const mfd_json_val_t *days = mfd_json_get(w, "days");
    if (!days || days->type != JSON_ARRAY || days->u.arr.len == 0) {
        const mfd_font_face_t *f = mfd_font_nearest(24);
        mfd_font_draw_aligned(fb, f, r.x + 16, r.y + r.h / 2 - f->cell_h / 2, r.w - 32, "center", "FORECAST UNAVAILABLE", MFD_COL_GRAY);
        return;
    }

    size_t n = days->u.arr.len;
    if (n > 7) n = 7;
    int ix = r.x + 12;
    int iy = r.y + 40;
    int iw = r.w - 24;
    int ih = r.h - 52;
    int col_w = iw / (int)n;

    const mfd_font_face_t *f_day  = mfd_font_nearest(20);
    const mfd_font_face_t *f_hi   = mfd_font_nearest(32);
    const mfd_font_face_t *f_lo   = mfd_font_nearest(20);
    const mfd_font_face_t *f_cond = mfd_font_nearest(16);

    for (size_t i = 0; i < n; i++) {
        const mfd_json_val_t *d = days->u.arr.items[i];
        int cx = ix + (int)i * col_w;
        if (i > 0) mfd_fb_vline(fb, cx, iy + 4, ih - 8, MFD_COL_DIM);
        mfd_color_t cc = stale ? MFD_COL_GRAY : mfd_color_from_name(mfd_json_str(d, "c", "white"));
        mfd_font_draw_aligned(fb, f_day,  cx, iy + 4, col_w, "center", mfd_json_str(d, "day", ""), MFD_COL_CYAN);
        mfd_font_draw_aligned(fb, f_cond, cx, iy + 32, col_w, "center", mfd_json_str(d, "cond", ""), cc);
        mfd_font_draw_aligned(fb, f_hi,   cx, iy + 62, col_w, "center", mfd_json_str(d, "hi", "--"), stale ? MFD_COL_GRAY : MFD_COL_WHITE);
        mfd_font_draw_aligned(fb, f_lo,   cx, iy + 104, col_w, "center", mfd_json_str(d, "lo", ""), MFD_COL_GRAY);
    }
    if (stale) draw_stale_tag(fb, r);
}

static void draw_video_placeholder(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    (void)ctx;
    const char *title = mfd_json_str(w, "title", "CAMERA");
    const char *status = mfd_json_str(w, "status", "connecting");
    const char *msg = mfd_json_str(w, "message", NULL);
    mfd_color_t border = strcmp(status, "live") == 0 ? MFD_COL_GREEN :
                         (strcmp(status, "unavailable") == 0 ? MFD_COL_AMBER : MFD_COL_CYAN);
    mfd_fb_stroke_rect(fb, r.x + 2, r.y + 2, r.w - 4, r.h - 4, 2, border);
    mfd_fb_fill_rect(fb, r.x + 4, r.y + 4, r.w - 8, r.h - 8, MFD_COL_BLACK);

    const mfd_font_face_t *f1 = mfd_font_nearest(32);
    const mfd_font_face_t *f2 = mfd_font_nearest(24);
    mfd_font_draw_aligned(fb, f1, r.x + 16, r.y + r.h / 2 - f1->cell_h - 4, r.w - 32, "center",
                          title, MFD_COL_CYAN);
    const char *sub = msg ? msg : (strcmp(status, "unavailable") == 0 ? "STREAM NOT CONFIGURED" : "ACQUIRING RTSP STREAM...");
    mfd_font_draw_aligned(fb, f2, r.x + 16, r.y + r.h / 2 + 8, r.w - 32, "center",
                          sub, strcmp(status, "unavailable") == 0 ? MFD_COL_AMBER : MFD_COL_GRAY);
}

void mfd_render_find_video(const mfd_fb_t *fb, const mfd_json_val_t *page_msg,
                           mfd_video_slot_t *slot) {
    memset(slot, 0, sizeof(*slot));
    if (!page_msg) return;
    const mfd_json_val_t *widgets = mfd_json_get(page_msg, "widgets");
    if (!widgets || widgets->type != JSON_ARRAY) return;
    for (size_t i = 0; i < widgets->u.arr.len; i++) {
        const mfd_json_val_t *w = widgets->u.arr.items[i];
        if (strcmp(mfd_json_str(w, "type", ""), "video") != 0) continue;
        const char *url = mfd_json_str(w, "url", NULL);
        const char *status = mfd_json_str(w, "status", "live");
        if (!url || !url[0] || strcmp(status, "unavailable") == 0) continue;
        px_rect_t r = grid_rect(fb, w);
        slot->active = true;
        strncpy(slot->url, url, sizeof(slot->url) - 1);
        strncpy(slot->title, mfd_json_str(w, "title", "CAMERA"), sizeof(slot->title) - 1);
        /* Interior of 4px border */
        slot->x = r.x + 4;
        slot->y = r.y + 4;
        slot->w = r.w - 8;
        slot->h = r.h - 8;
        slot->src_w = (int)mfd_json_num(w, "src_w", 1280);
        slot->src_h = (int)mfd_json_num(w, "src_h", 720);
        return;
    }
}

void mfd_render_page(mfd_fb_t *fb, const mfd_json_val_t *page_msg,
                     const mfd_json_val_t *alerts_arr, const mfd_render_ctx_t *ctx) {
    mfd_fb_clear(fb, MFD_COL_BLACK);
    const mfd_json_val_t *widgets = mfd_json_get(page_msg, "widgets");
    if (widgets && widgets->type == JSON_ARRAY) {
        for (size_t i = 0; i < widgets->u.arr.len; i++) {
            const mfd_json_val_t *w = widgets->u.arr.items[i];
            const char *t = mfd_json_str(w, "type", "");
            if (strcmp(t, "header") == 0)           draw_header(fb, w, ctx);
            else if (strcmp(t, "footer") == 0)      draw_footer(fb, w, ctx);
            else if (strcmp(t, "annunciator") == 0) draw_annunciator(fb, w, ctx);
            else if (strcmp(t, "value") == 0)       draw_value(fb, w, ctx);
            else if (strcmp(t, "bar") == 0)         draw_bar(fb, w, ctx);
            else if (strcmp(t, "sparkline") == 0)   draw_sparkline(fb, w, ctx);
            else if (strcmp(t, "label") == 0)       draw_label(fb, w, ctx);
            else if (strcmp(t, "table") == 0)       draw_table(fb, w, ctx);
            else if (strcmp(t, "tile") == 0)        draw_tile(fb, w, ctx);
            else if (strcmp(t, "barchart") == 0)    draw_barchart(fb, w, ctx);
            else if (strcmp(t, "forecast") == 0)    draw_forecast(fb, w, ctx);
            else if (strcmp(t, "video") == 0)       draw_video_placeholder(fb, w, ctx);
            else if (strcmp(t, "frame") == 0)       draw_frame_and_title(fb, grid_rect(fb, w), mfd_json_str(w, "title", NULL),
                                                                         mfd_color_from_name(mfd_json_str(w, "color", "gray")));
            else if (strcmp(t, "divider") == 0) {
                px_rect_t dr = grid_rect(fb, w);
                mfd_fb_hline(fb, dr.x, dr.y + dr.h / 2, dr.w, mfd_color_from_name(mfd_json_str(w, "color", "gray")));
            }
        }
    }
    if (alerts_arr && alerts_arr->type == JSON_ARRAY) {
        for (size_t i = 0; i < alerts_arr->u.arr.len && i < 3; i++) {
            draw_banner(fb, alerts_arr->u.arr.items[i], ctx);
        }
    }
}
