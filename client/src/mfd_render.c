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

static mfd_color_t cg_color(const mfd_json_val_t *obj, const char *key, mfd_color_t def);
static mfd_color_t cg_dark(mfd_color_t c);

/* Optional coloured outline chip in a table cell (N1 category chips, Dec 22, 2026):
   cell = {"t":"PKG", "chip":true, "rgb":[r,g,b]}. Drawn like the Trello owner chips
   (dark tint fill, 2 px border, text in the chip colour) with the 24 px face. */
static void draw_table_chip(mfd_fb_t *fb, const mfd_font_face_t *fr, int x, int y, int col_w,
                            const char *text, const mfd_json_val_t *cell, bool stale) {
    const mfd_font_face_t *f = mfd_font_nearest(24);
    mfd_color_t col = stale ? MFD_COL_GRAY : cg_color(cell, "rgb", MFD_COL_WHITE);
    if (!stale && strcmp(mfd_json_str(cell, "c", ""), "black") == 0) return;  /* level 3 flash off-phase */
    int h = 30;
    int w = mfd_font_measure(f, text) + 22;
    if (w < 104) w = 104;
    if (w > col_w - 8) w = col_w - 8;
    int top = y + (fr->cell_h - h) / 2;
    mfd_color_t fill = stale ? mfd_rgb565(16, 16, 16) : cg_dark(cg_dark(col));
    mfd_fb_fill_rect(fb, x, top, w, h, fill);
    mfd_fb_stroke_rect(fb, x, top, w, h, 2, col);
    mfd_font_draw_aligned(fb, f, x, top + (h - f->cell_h) / 2, w, "center", text, col);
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
                const mfd_json_val_t *rgb = mfd_json_get(cell, "rgb");
                if (mfd_json_bool(cell, "chip", false) && rgb && rgb->type == JSON_ARRAY && mfd_json_str(cell, "t", "")[0]) {
                    draw_table_chip(fb, fr, col_x[ci], y, col_w[ci], mfd_json_str(cell, "t", ""), cell, stale);
                    continue;
                }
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



/* Vertical humidity gauge drawn inside a room tile (BUF-47).
 * Layout, right-justified inside the tile border:
 *   pink triangle (house max RH) | data bar (gray track, green fill) | color legend
 * Scale min..max bottom-up (default 0..80). */
static double hg_frac(double v, double vmin, double vmax) {
    double f = (v - vmin) / (vmax - vmin);
    if (f < 0.0) f = 0.0;
    if (f > 1.0) f = 1.0;
    return f;
}

static void draw_tile_rh_gauge(mfd_fb_t *fb, px_rect_t r, const mfd_json_val_t *g, bool stale) {
    const int pad = 3;
    int fx = r.x + pad, fw = r.w - pad * 2, fy = r.y + pad, fh = r.h - pad * 2;
    int border_r = fx + fw - 1;
    int border_b = fy + fh - 1;
    int leg_r = border_r - 3;
    int leg_w = 6;
    int leg_l = leg_r - leg_w + 1;
    int bar_r = leg_l - 3;
    int bar_w = 12;
    int bar_l = bar_r - bar_w + 1;
    int gb = border_b - 21;          /* bottom row of gauge */
    int gt = gb - 94;                /* top row of gauge */
    int gh = gb - gt;                /* span in px */
    double vmin = mfd_json_num(g, "min", 0.0);
    double vmax = mfd_json_num(g, "max", 80.0);
    if (vmax <= vmin) vmax = vmin + 1.0;
    mfd_color_t track = mfd_rgb565(48, 52, 56);
    mfd_color_t tickc = mfd_rgb565(190, 196, 200);

    /* Data bar track */
    mfd_fb_fill_rect(fb, bar_l, gt, bar_w, gh + 1, track);

    /* Value fill from the bottom */
    const mfd_json_val_t *vv = mfd_json_get(g, "value");
    if (!stale && vv && vv->type == JSON_NUMBER) {
        int top = gb - (int)lround(hg_frac(vv->u.n, vmin, vmax) * gh);
        if (top < gb) mfd_fb_fill_rect(fb, bar_l + 1, top, bar_w - 2, gb - top, MFD_COL_GREEN);
    }

    /* Legend bands on the right */
    static const struct { double a, b; int c; } bands[] = {
        {0, 20, 0}, {20, 30, 1}, {30, 50, 2}, {50, 60, 1}, {60, 80, 0}
    };
    for (size_t i = 0; i < sizeof(bands) / sizeof(bands[0]); i++) {
        double a = bands[i].a, b = bands[i].b;
        if (b <= vmin || a >= vmax) continue;
        int y_top = gb - (int)lround(hg_frac(b, vmin, vmax) * gh);
        int y_bot = gb - (int)lround(hg_frac(a, vmin, vmax) * gh);
        mfd_color_t c = bands[i].c == 0 ? MFD_COL_RED : (bands[i].c == 1 ? MFD_COL_AMBER : MFD_COL_GREEN);
        if (y_bot > y_top) mfd_fb_fill_rect(fb, leg_l, y_top, leg_w, y_bot - y_top, c);
    }

    /* Tick lines at 30 and 50 across bar and legend */
    const double ticks[] = {30.0, 50.0};
    for (size_t i = 0; i < 2; i++) {
        if (ticks[i] <= vmin || ticks[i] >= vmax) continue;
        int y = gb - (int)lround(hg_frac(ticks[i], vmin, vmax) * gh);
        mfd_fb_hline(fb, bar_l, y, leg_r - bar_l + 1, tickc);
    }

    /* Pink triangle on the left marking house max RH, pointing right */
    const mfd_json_val_t *bv = mfd_json_get(g, "bug");
    if (bv && bv->type == JSON_NUMBER) {
        int y = gb - (int)lround(hg_frac(bv->u.n, vmin, vmax) * gh);
        int tip = bar_l - 3;
        int base = tip - 11;
        mfd_fb_fill_triangle(fb, tip, y, base, y - 7, base, y + 7, stale ? MFD_COL_GRAY : MFD_COL_MAGENTA);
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

    /* Optional vertical humidity gauge on the right side of the tile */
    const mfd_json_val_t *hg = mfd_json_get(w, "rh_gauge");
    bool has_hg = hg && hg->type == JSON_OBJECT;

    /* Optional bottom mini-sparkline */
    const mfd_json_val_t *pts = mfd_json_get(w, "points");
    if (pts && pts->type == JSON_ARRAY && pts->u.arr.len >= 2) {
        int gx = fx + 6;
        int gy = vy + fv->cell_h + 4;
        int gw = fw - 12;
        if (has_hg) {
            /* Stop the sparkline before the pink triangle of the gauge */
            int border_r = fx + fw - 1;
            int tri_left = border_r - 3 - 6 - 2 - 12 - 3 - 11;
            int ngw = (tri_left - 6) - gx;
            if (ngw < gw) gw = ngw;
        }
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

    if (has_hg) draw_tile_rh_gauge(fb, r, hg, stale);
}

/* Optional 24h firing strip under a barchart (d1 Gas Furnace Use, Dec 22, 2026).
   timeline: {"label":"24H", "on":[[a,b],...] fractions 0..1 (0 = 24h ago, 1 = now),
              "ticks":[{"p":frac,"l":"4P"},...]}
   Drawn in the space freed by shrinking the bars (see draw_barchart). */
#define MFD_TIMELINE_RESERVE 50

static void draw_barchart_timeline(mfd_fb_t *fb, px_rect_t r, int gx, int gw, int base_y,
                                   const mfd_json_val_t *tl, bool stale) {
    const mfd_font_face_t *fl = mfd_font_nearest(16);
    int label_bottom = base_y + 6 + fl->cell_h;
    int sy = label_bottom + 7;          /* strip top */
    int sh = 16;                        /* strip height */
    int frame_bottom = r.y + r.h - 6;   /* inner edge of the frame border */
    if (sy + sh + 3 + fl->cell_h > frame_bottom - 2) return;

    /* Track: muted slate so idle time reads as a subtle bar on black. */
    mfd_fb_fill_rect(fb, gx, sy, gw, sh, MFD_COL_DIM);
    mfd_fb_stroke_rect(fb, gx - 1, sy - 1, gw + 2, sh + 2, 1, MFD_COL_GRAY);

    const mfd_json_val_t *on = mfd_json_get(tl, "on");
    mfd_color_t oc = stale ? MFD_COL_GRAY : MFD_COL_AMBER;
    if (on && on->type == JSON_ARRAY) {
        for (size_t i = 0; i < on->u.arr.len; i++) {
            const mfd_json_val_t *seg = on->u.arr.items[i];
            if (!seg || seg->type != JSON_ARRAY || seg->u.arr.len < 2) continue;
            const mfd_json_val_t *a = seg->u.arr.items[0], *b = seg->u.arr.items[1];
            if (!a || !b || a->type != JSON_NUMBER || b->type != JSON_NUMBER) continue;
            double fa = a->u.n, fbv = b->u.n;
            if (fbv <= 0.0 || fa >= 1.0) continue;
            if (fa < 0.0) fa = 0.0;
            if (fbv > 1.0) fbv = 1.0;
            int xa = gx + (int)(fa * gw + 0.5);
            int xb = gx + (int)(fbv * gw + 0.5);
            /* Short firings stay visible: at least 3 px wide. */
            if (xb - xa < 3) {
                int mid = (xa + xb) / 2;
                xa = mid - 1;
                xb = xa + 3;
                if (xa < gx) { xa = gx; xb = gx + 3; }
                if (xb > gx + gw) { xb = gx + gw; xa = xb - 3; }
            }
            mfd_fb_fill_rect(fb, xa, sy + 1, xb - xa, sh - 2, oc);
        }
    }

    /* "24H" tag in the left axis gutter, centred on the strip. */
    const char *lab = mfd_json_str(tl, "label", "24H");
    mfd_font_draw_aligned(fb, fl, r.x + 10, sy + sh / 2 - fl->cell_h / 2, 42, "right", lab, MFD_COL_GRAY);

    /* Time ticks + labels (local clock hours every 4h). */
    const mfd_json_val_t *ticks = mfd_json_get(tl, "ticks");
    if (ticks && ticks->type == JSON_ARRAY) {
        int last_right = -10000;
        for (size_t i = 0; i < ticks->u.arr.len; i++) {
            const mfd_json_val_t *tk = ticks->u.arr.items[i];
            double pt = mfd_json_num(tk, "p", -1.0);
            if (pt < 0.0 || pt > 1.0) continue;
            int x = gx + (int)(pt * gw + 0.5);
            mfd_fb_vline(fb, x, sy + sh + 1, 3, MFD_COL_GRAY);
            const char *txt = mfd_json_str(tk, "l", "");
            if (!txt[0]) continue;
            int tw = mfd_font_measure(fl, txt);
            int lx = x - tw / 2;
            if (lx < gx - 4) lx = gx - 4;
            if (lx + tw > gx + gw + 4) lx = gx + gw + 4 - tw;
            if (lx < last_right + 6) continue;
            mfd_font_draw(fb, fl, lx, sy + sh + 4, txt, MFD_COL_GRAY);
            last_right = lx + tw;
        }
    }
    /* "now" marker at the right end. */
    mfd_fb_vline(fb, gx + gw, sy - 3, 3, MFD_COL_GRAY);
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
    const mfd_json_val_t *tl = mfd_json_get(w, "timeline");
    bool has_tl = tl && tl->type == JSON_OBJECT;
    if (has_tl) gh -= MFD_TIMELINE_RESERVE;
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
    if (has_tl) draw_barchart_timeline(fb, r, gx, gw, gy + gh, tl, stale);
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
        snprintf(slot->codec, sizeof(slot->codec), "%s", mfd_json_str(w, "codec", "h264"));
        return;
    }
}

/* ------------------------------------------------------------------ */
static int tr_wrap(const mfd_font_face_t *f, const char *text, int max_w, int max_lines, char lines[][200]);
static void tr_chip(mfd_fb_t *fb, const mfd_font_face_t *f, int x, int y, int h, const char *label, mfd_color_t col);
static int tr_chip_w(const mfd_font_face_t *f, const char *label);

/* calgrid: pixel-positioned calendar day/week grid (Today and Week).   */
/* Coordinates in the widget are absolute 1920x1080 pixels, matching    */
/* the approved mockups. Layout (columns, lanes, colors) is decided by  */
/* the server; the client paints and draws the red now-line from its    */
/* synced clock so the line keeps moving between server updates.        */
/* ------------------------------------------------------------------ */

static mfd_color_t cg_color(const mfd_json_val_t *obj, const char *key, mfd_color_t def) {
    const mfd_json_val_t *a = mfd_json_get(obj, key);
    if (a && a->type == JSON_ARRAY && a->u.arr.len == 3) {
        return mfd_rgb565((uint8_t)a->u.arr.items[0]->u.n, (uint8_t)a->u.arr.items[1]->u.n,
                          (uint8_t)a->u.arr.items[2]->u.n);
    }
    if (a && a->type == JSON_STRING) return mfd_color_from_name(a->u.s);
    return def;
}

static mfd_color_t cg_dark(mfd_color_t c) {
    /* mockup fill = color // 5 per channel */
    unsigned r = ((c >> 11) & 0x1F) / 5, g = ((c >> 5) & 0x3F) / 5, b = (c & 0x1F) / 5;
    return (mfd_color_t)((r << 11) | (g << 5) | b);
}

static int cg_int(const mfd_json_val_t *o, const char *k, int def) {
    return (int)mfd_json_num(o, k, def);
}

/* Copy s into out, truncated with an ellipsis so it fits max_w pixels. */
static void cg_fit(const mfd_font_face_t *f, const char *s, int max_w, char *out, size_t outsz) {
    snprintf(out, outsz, "%s", s ? s : "");
    if (mfd_font_measure(f, out) <= max_w) return;
    size_t len = strlen(out);
    while (len > 0) {
        /* step back one UTF-8 character */
        do { len--; } while (len > 0 && ((unsigned char)out[len] & 0xC0) == 0x80);
        out[len] = '\0';
        char trial[200];
        snprintf(trial, sizeof(trial), "%s\xE2\x80\xA6", out);
        if (mfd_font_measure(f, trial) <= max_w) {
            snprintf(out, outsz, "%s", trial);
            return;
        }
    }
    out[0] = '\0';
}

static void cg_center(mfd_fb_t *fb, const mfd_font_face_t *f, int x0, int x1, int y,
                      const char *s, mfd_color_t col) {
    int tw = mfd_font_measure(f, s);
    mfd_font_draw(fb, f, x0 + ((x1 - x0) - tw) / 2, y, s, col);
}

static int stack_w_calc(const mfd_json_val_t *who, int nwho, const mfd_font_face_t *f) {
    int m = 0;
    for (int k = 0; k < nwho; k++) {
        int cw = mfd_font_measure(f, mfd_json_str(who->u.arr.items[k], "label", "")) + 8;
        if (cw > m) m = cw;
    }
    return m;
}
/* MOCK compact owner chip: 3 px side padding, 1 px border */
static int mk_chip_w(const mfd_font_face_t *f, const char *label) { return mfd_font_measure(f, label) + 8; }
static void mk_chip(mfd_fb_t *fb, const mfd_font_face_t *f, int x, int y, int h, const char *label, mfd_color_t col) {
    int w = mk_chip_w(f, label);
    mfd_fb_fill_rect(fb, x, y, w, h, cg_dark(cg_dark(col)));
    mfd_fb_stroke_rect(fb, x, y, w, h, 1, col);
    mfd_font_draw(fb, f, x + 4, y + (h - f->cell_h) / 2, label, col);
}


/* Short week blocks (option B, Dec 21 2026): on g3 a 15-30 minute block is
 * shorter than its text, so the text spills past the top and bottom borders
 * and they read as lines struck through it. For week blocks under 24 px tall,
 * drop the top and bottom borders, keep the side edges, and clear a small
 * halo behind each glyph so no gridline or neighbouring border crosses it.
 * Short blocks are redrawn in a deferred pass after all other events. */
#define CG_SHORT_MAX_H 24
#define CG_MAX_SHORT 96
typedef struct {
    int bx0, bx1, by0, by1, y0, y1;
    mfd_color_t cc;
    const mfd_json_val_t *ev;
} cg_short_t;
static cg_short_t cg_short[CG_MAX_SHORT];
static int cg_nshort = 0;
static mfd_color_t cg_bg[1920 * 1080];

static int cg_glyph_index(uint32_t cp) {
    if (cp >= 0x20 && cp <= 0x7E) return (int)cp - 0x20;
    for (int i = 95; i < mfd_font_num_glyphs; i++)
        if (mfd_font_codepoints[i] == cp) return i;
    return '?' - 0x20;
}

static uint32_t cg_next_cp(const unsigned char **pp) {
    const unsigned char *p = *pp;
    uint32_t cp = p[0];
    if (cp < 0x80) { p += 1; }
    else if ((cp & 0xE0) == 0xC0 && p[1]) { cp = ((cp & 0x1F) << 6) | (p[1] & 0x3F); p += 2; }
    else if ((cp & 0xF0) == 0xE0 && p[1] && p[2]) { cp = ((cp & 0x0F) << 12) | ((p[1] & 0x3F) << 6) | (p[2] & 0x3F); p += 3; }
    else if ((cp & 0xF8) == 0xF0 && p[1] && p[2] && p[3]) { cp = ((cp & 7) << 18) | ((p[1] & 0x3F) << 12) | ((p[2] & 0x3F) << 6) | (p[3] & 0x3F); p += 4; }
    else { cp = '?'; p += 1; }
    *pp = p;
    return cp;
}

/* pass 0: halo (2 px sideways, 1 px vertically) in the block fill inside the
 * block and in the saved pre-grid background outside it; pass 1: the glyphs */
static void cg_halo_text(mfd_fb_t *fb, const mfd_font_face_t *f, int x, int y, const char *t,
                         mfd_color_t col, const cg_short_t *q) {
    size_t gb = (size_t)f->cell_h * (size_t)f->row_bytes;
    for (int pass = 0; pass < 2; pass++) {
        int cx = x;
        const unsigned char *p = (const unsigned char *)t;
        while (*p) {
            uint32_t cp = cg_next_cp(&p);
            if (cp == '\n') break;
            const uint8_t *bmp = f->bitmaps + (size_t)cg_glyph_index(cp) * gb;
            for (int row = 0; row < f->cell_h; row++) {
                for (int c = 0; c < f->adv_w; c++) {
                    if (!(bmp[row * f->row_bytes + (c >> 3)] & (0x80u >> (c & 7)))) continue;
                    int px = cx + c, py = y + row;
                    if (pass == 0) {
                        for (int dy = -1; dy <= 1; dy++) {
                            for (int dx = -2; dx <= 2; dx++) {
                                int qx = px + dx, qy = py + dy;
                                if (qx < q->bx0 + 2 || qx >= q->bx1 - 2 || qy < 0 || qy >= fb->height) continue;
                                bool inside = (qy >= q->by0 && qy < q->by1);
                                fb->backbuf[(size_t)qy * fb->width + qx] =
                                    inside ? cg_dark(q->cc) : cg_bg[(size_t)qy * fb->width + qx];
                            }
                        }
                    } else if (px >= 0 && py >= 0 && px < fb->width && py < fb->height) {
                        fb->backbuf[(size_t)py * fb->width + px] = col;
                    }
                }
            }
            cx += f->adv_w;
        }
    }
}

static void draw_calgrid(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    cg_nshort = 0;
    const int W = fb->width, H = fb->height;
    const mfd_color_t CYAN = mfd_rgb565(0, 220, 230);
    const mfd_color_t DIMC = mfd_rgb565(0, 90, 100);
    const mfd_color_t GRID = mfd_rgb565(0, 48, 56);
    const mfd_color_t HOUR = mfd_rgb565(0, 110, 120);
    const mfd_color_t WHITE = mfd_rgb565(230, 230, 230);
    const mfd_color_t AMBER = mfd_rgb565(255, 190, 40);
    const mfd_color_t FOOT = mfd_rgb565(0, 160, 120);
    const mfd_color_t RED = mfd_rgb565(255, 60, 60);

    const mfd_font_face_t *f16 = mfd_font_nearest(16);
    const mfd_font_face_t *f20 = mfd_font_nearest(20);
    const mfd_font_face_t *f28 = mfd_font_nearest(28);

    const char *mode = mfd_json_str(w, "mode", "today");
    bool week = strcmp(mode, "week") == 0;
    int start_min = cg_int(w, "start_min", 240);
    int end_min = cg_int(w, "end_min", 1380);
    int span = end_min - start_min;
    if (span <= 0) return;

    int gutter = 92, right = W - 16;
    int top = week ? 150 : 118;
    int bottom = H - 52;

    /* Header */
    mfd_fb_fill_rect(fb, 0, 62, W, 2, CYAN);
    mfd_font_draw(fb, f28, 24, 13, mfd_json_str(w, "title", "CALENDAR"), CYAN);
    time_t local_sec = (time_t)((int64_t)time(NULL) + ctx->time_offset_s + ctx->utc_offset_s);
    struct tm tmv;
    gmtime_r(&local_sec, &tmv);
    static const char *DAYS[7] = {"SUN","MON","TUE","WED","THU","FRI","SAT"};
    static const char *MONS[12] = {"JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"};
    char clk[64];
    snprintf(clk, sizeof(clk), "%s %02d %s  %02d:%02d",
             DAYS[tmv.tm_wday % 7], tmv.tm_mday, MONS[tmv.tm_mon % 12], tmv.tm_hour, tmv.tm_min);
    cg_center(fb, f28, 0, W, 15, clk, CYAN);
    const char *pl = mfd_json_str(w, "page_label", "");
    mfd_font_draw(fb, f28, W - 24 - mfd_font_measure(f28, pl), 13, pl, WHITE);

    const mfd_json_val_t *cols = mfd_json_get(w, "columns");
    int n = (cols && cols->type == JSON_ARRAY) ? (int)cols->u.arr.len : 0;
    if (n <= 0) return;
    if (n > 8) n = 8;
    double col_w = (double)(W - gutter - 16) / n;

    /* Column headers and separators */
    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *c = cols->u.arr.items[i];
        int x0 = gutter + (int)(i * col_w);
        int x1 = gutter + (int)((i + 1) * col_w);
        const char *lab = mfd_json_str(c, "label", "");
        if (!week) {
            mfd_color_t cc = cg_color(c, "color", CYAN);
            mfd_fb_stroke_rect(fb, x0 + 4, 72, (x1 - 4) - (x0 + 4), 40, 2, cc);
            cg_center(fb, f20, x0, x1, 80, lab, cc);
            mfd_fb_fill_rect(fb, x0, top, 1, bottom - top, DIMC);
        } else {
            bool today = mfd_json_bool(c, "today", false);
            cg_center(fb, f20, x0, x1, 76, lab, today ? AMBER : CYAN);
            if (today) {
                mfd_fb_fill_rect(fb, x0 + 1, top, (x1 - x0) - 1, bottom - top, mfd_rgb565(0, 14, 18));
            }
            mfd_fb_fill_rect(fb, x0, 72, 1, bottom - 72, DIMC);
        }
    }
    mfd_fb_fill_rect(fb, gutter + (int)(n * col_w), week ? 72 : top, 1, bottom - (week ? 72 : top), DIMC);

    if (week) {
        mfd_font_draw(fb, f16, 18, 120, "ALL DAY", CYAN);
        mfd_fb_fill_rect(fb, gutter, 146, right - gutter, 1, HOUR);
        const mfd_json_val_t *ad = mfd_json_get(w, "allday");
        if (ad && ad->type == JSON_ARRAY) {
            for (size_t k = 0; k < ad->u.arr.len; k++) {
                const mfd_json_val_t *a = ad->u.arr.items[k];
                int col = cg_int(a, "col", 0), slot = cg_int(a, "slot", 0);
                if (col < 0 || col >= n) continue;
                int x0 = gutter + (int)(col * col_w);
                int x1 = gutter + (int)((col + 1) * col_w);
                mfd_color_t cc = cg_color(a, "color", CYAN);
                int yy = 112 + slot * 16;
                if (yy + 14 > 146) continue;
                mfd_fb_fill_rect(fb, x0 + 4, yy, (x1 - 6) - (x0 + 4), 14, cg_dark(cc));
                /* option B for all-day chips: the 16 px text reaches the 1 px top and
                 * bottom borders, so keep only the side edges */
                mfd_fb_fill_rect(fb, x0 + 4, yy, 1, 14, cc);
                mfd_fb_fill_rect(fb, (x1 - 6) - 1, yy, 1, 14, cc);
                char t[160];
                cg_fit(f16, mfd_json_str(a, "title", ""), (x1 - 6) - (x0 + 8) - 2, t, sizeof(t));
                mfd_font_draw(fb, f16, x0 + 8, yy - 2, t, cc);
            }
        }
    }

    if (W <= 1920 && H <= 1080) {
        /* background before the gridlines, used to clear the halo outside short blocks */
        memcpy(cg_bg, fb->backbuf, (size_t)W * (size_t)H * sizeof(mfd_color_t));
    }
    /* Time grid, 15-minute rows */
    for (int m = start_min; m <= end_min; m += 15) {
        int y = top + (int)((double)(m - start_min) / span * (bottom - top) + 0.5);
        if (m % 60 == 0) {
            mfd_fb_fill_rect(fb, gutter, y, right - gutter, 1, HOUR);
            char lab[16];
            snprintf(lab, sizeof(lab), "%02d:00", m / 60);
            mfd_font_draw(fb, f16, 16, y - 9, lab, CYAN);
        } else {
            mfd_fb_fill_rect(fb, gutter, y, right - gutter, 1, GRID);
        }
    }

    /* Events */
    const mfd_json_val_t *evs = mfd_json_get(w, "events");
    if (evs && evs->type == JSON_ARRAY) {
        for (size_t k = 0; k < evs->u.arr.len; k++) {
            const mfd_json_val_t *e = evs->u.arr.items[k];
            int col = cg_int(e, "col", 0);
            if (col < 0 || col >= n) continue;
            int s = cg_int(e, "start_min", start_min);
            int en = cg_int(e, "end_min", s + 30);
            if (s < start_min) s = start_min;
            if (en > end_min) en = end_min;
            if (en <= start_min || s >= end_min) continue;
            double fx0 = mfd_json_num(e, "x0", 0.0), fx1 = mfd_json_num(e, "x1", 1.0);
            int cx0 = gutter + (int)(col * col_w);
            int cx1 = gutter + (int)((col + 1) * col_w);
            int x0 = cx0 + (int)(fx0 * (cx1 - cx0));
            int x1 = cx0 + (int)(fx1 * (cx1 - cx0));
            int y0 = top + (int)((double)(s - start_min) / span * (bottom - top) + 0.5);
            int y1 = top + (int)((double)(en - start_min) / span * (bottom - top) + 0.5);
            if (y1 - y0 < 8) y1 = y0 + 8;
            mfd_color_t cc = cg_color(e, "color", CYAN);
            int bx0 = x0 + 3, bx1 = x1 - 3, by0 = y0 + 1, by1 = y1 - 1;
            if (bx1 - bx0 < 3 || by1 - by0 < 2) continue;
            mfd_fb_fill_rect(fb, bx0, by0, bx1 - bx0, by1 - by0, cg_dark(cc));
            mfd_fb_stroke_rect(fb, bx0, by0, bx1 - bx0, by1 - by0, (bx1 - bx0 > 6 && by1 - by0 > 6) ? 2 : 1, cc);
            if ((by1 - by0) < CG_SHORT_MAX_H && W <= 1920 && H <= 1080) {   /* g3 and g2 (Dec 21) */
                if (cg_nshort < CG_MAX_SHORT) {
                    cg_short_t *q = &cg_short[cg_nshort++];
                    q->bx0 = bx0; q->bx1 = bx1; q->by0 = by0; q->by1 = by1;
                    q->y0 = y0; q->y1 = y1; q->cc = cc; q->ev = e;
                }
                continue;   /* drawn in the deferred short-block pass */
            }

            /* MOCK: larger event text. week 20 px, today 28 px; shrink a step if the block is short. */
            const mfd_json_val_t *who = mfd_json_get(e, "who");
            int nwho = (who && who->type == JSON_ARRAY) ? (int)who->u.arr.len : 0;
            const mfd_font_face_t *f24m = mfd_font_nearest(24);
            const mfd_font_face_t *f32m = mfd_font_nearest(32);
            const mfd_font_face_t *fe = week ? f24m : f32m;
            int lh = week ? 29 : 38;
            int maxlines = 6;
            int max_w = (x1 - 6) - (x0 + 6);
            int avail_h = (by1 - 2) - (y0 + 2);
            const char *tl0 = mfd_json_str(e, "time", "");
            const char *title = mfd_json_str(e, "title", "");
            char lines[6][200];
            int nl = 0;
            for (int attempt = 0; attempt < 4; attempt++) {
                nl = tr_wrap(fe, title, max_w, maxlines, lines);
                int need = nl * lh + (nwho ? 22 : 0) + ((tl0[0] && !week) ? lh : 0);
                /* short week blocks (about 25-30 min) may use 20 px text that slightly overhangs the box */
                int slack = (week && fe == f20) ? 8 : 3;
                if (need <= avail_h + slack || attempt == 3) break;
                if (week && fe == f20) break;
                if (fe == f32m) { fe = f28; lh = 33; }
                else if (fe == f28) { fe = f24m; lh = 29; }
                else if (fe == f24m) { fe = f20; lh = 24; }
                else { fe = f16; lh = 17; }
            }
            /* MOCK: prefer the largest size that shows the whole title; step down if it would be cut. */
            if (!nwho) {
                const mfd_font_face_t *ladder[5] = {f32m, f28, f24m, f20, f16};
                int lhs[5] = {38, 33, 29, 24, 17};
                int start_i = 0;
                while (ladder[start_i] != fe) start_i++;
                int chosen = -1;
                for (int i = start_i; i < 5; i++) {
                    char tl6[6][200];
                    int full = tr_wrap(ladder[i], title, max_w, 6, tl6);
                    int shown = 0;
                    for (int li = 0; li < full; li++) {
                        int top_y = y0 + 2 + li * lhs[i];
                        if (li > 0 && top_y + ladder[i]->cell_h > by1 + 3) break;
                        shown++;
                    }
                    bool cut = shown < full;
                    for (int li = 0; li < shown; li++) {
                        size_t L = strlen(tl6[li]);
                        if (L >= 3 && strcmp(tl6[li] + L - 3, "\xE2\x80\xA6") == 0) cut = true;
                    }
                    if (tl0[0] && !week && y0 + 2 + full * lhs[i] + ladder[i]->cell_h >= y1 + 2) cut = true;
                    if (!cut) {
                        chosen = i;
                        break;
                    }
                }
                if (chosen < 0) {
                    /* Nothing fits fully: keep the size that shows the most characters. */
                    int vis_at[5] = {0, 0, 0, 0, 0};
                    int best = -1, best_i = start_i;
                    for (int i = start_i; i < 5; i++) {
                        char tl6[6][200];
                        int full = tr_wrap(ladder[i], title, max_w, 6, tl6);
                        int vis = 0;
                        for (int li = 0; li < full; li++) {
                            int top_y = y0 + 2 + li * lhs[i];
                            if (li > 0 && top_y + ladder[i]->cell_h > by1 + 3) break;
                            for (const char *q = tl6[li]; *q; q++) {
                                if (((unsigned char)*q & 0xC0) == 0x80) continue;
                                if ((unsigned char)*q == 0xE2) continue;
                                vis++;
                            }
                        }
                        vis_at[i] = vis;
                        if (vis > best) { best = vis; best_i = i; }
                    }
                    /* Largest size that still shows at least 85% of the best character count. */
                    chosen = best_i;
                    for (int i = start_i; i < 5; i++) {
                        if (vis_at[i] * 100 >= best * 85) { chosen = i; break; }
                    }
                }
                fe = ladder[chosen]; lh = lhs[chosen];
                nl = tr_wrap(fe, title, max_w, maxlines, lines);
            }
            int yy = y0 + 2;
            int chips_w = 0;
            for (int k = 0; k < nwho; k++) {
                chips_w += tr_chip_w(f16, mfd_json_str(who->u.arr.items[k], "label", "")) + (k ? 5 : 0);
            }
            int chip_mode = 0; /* 0 below title, 1 right of title, 2 stacked right of title */
            if (nwho && yy + lh + 21 > by1 - 1) {
                int stack_w = 0;
                for (int k = 0; k < nwho; k++) {
                    int cw = mk_chip_w(f16, mfd_json_str(who->u.arr.items[k], "label", ""));
                    if (cw > stack_w) stack_w = cw;
                }
                for (int attempt = 0; attempt < 3; attempt++) {
                    nl = tr_wrap(fe, title, max_w, maxlines, lines);
                    int tw = nl > 0 ? mfd_font_measure(fe, lines[0]) : 0;
                    if (nl == 1 && tw + 8 + chips_w <= max_w) { chip_mode = 1; break; }
                    if (nl == 1 && tw + 8 + stack_w <= max_w) { chip_mode = 2; break; }
                    if (fe == f24m) { fe = f20; lh = 24; }
                    else if (fe == f20) { fe = f16; lh = 17; }
                    else break;
                }
            }
            int title_y = yy;
            if (nl == 1 && yy + fe->cell_h > by1 + 1) {
                /* center a single line vertically in a short block */
                yy = by0 + ((by1 - by0) - fe->cell_h) / 2 + 1;
                if (yy < y0 - 4) yy = y0 - 4;
                title_y = yy;
            }
            for (int li = 0; li < nl; li++) {
                if (yy + fe->cell_h > by1 + 3 && li > 0) break;
                mfd_font_draw(fb, fe, x0 + 6, yy - 1, lines[li], cc);
                yy += lh;
            }
            if (nwho && chip_mode) {
                int tw = mfd_font_measure(fe, lines[0]);
                int cx = x0 + 6 + tw + 8;
                if (chip_mode == 1) {
                    int chy = by0 + ((by1 - by0) - 20) / 2;
                    for (int k = 0; k < nwho; k++) {
                        const mfd_json_val_t *c = who->u.arr.items[k];
                        const char *lab = mfd_json_str(c, "label", "");
                        int cw = tr_chip_w(f16, lab);
                        if (cx + cw > x1 - 5) break;
                        tr_chip(fb, f16, cx, chy, 20, lab, cg_color(c, "color", WHITE));
                        cx += cw + 5;
                    }
                } else {
                    int total = nwho * 18 + (nwho - 1) * 1;
                    int chy = by0 + ((by1 - by0) - total) / 2;
                    cx = bx1 - 4 - stack_w_calc(who, nwho, f16);
                    for (int k = 0; k < nwho; k++) {
                        const mfd_json_val_t *c = who->u.arr.items[k];
                        const char *lab = mfd_json_str(c, "label", "");
                        mk_chip(fb, f16, cx, chy, 18, lab, cg_color(c, "color", WHITE));
                        chy += 19;
                    }
                }
                        } else if (nwho) {
                int cx = x0 + 6;
                int chy = yy + 1;
                for (int k = 0; k < nwho; k++) {
                    const mfd_json_val_t *c = who->u.arr.items[k];
                    const char *lab = mfd_json_str(c, "label", "");
                    int cw = tr_chip_w(f16, lab);
                    if (cx + cw > x1 - 5 && cx > x0 + 6) { cx = x0 + 6; chy += 23; }
                    if (chy + 20 > by1 + 2) break;
                    tr_chip(fb, f16, cx, chy, 20, lab, cg_color(c, "color", WHITE));
                    cx += cw + 5;
                }
                yy = chy + 22;
            }
            const char *tl = mfd_json_str(e, "time", "");
            if (tl[0] && yy + fe->cell_h < y1 + 2) {
                char t[64];
                cg_fit(fe, tl, max_w, t, sizeof(t));
                mfd_font_draw(fb, fe, x0 + 6, yy - 1, t, WHITE);
            }
        }
    }

    /* Empty-column notes (Today view) */
    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *c = cols->u.arr.items[i];
        if (!mfd_json_bool(c, "empty", false)) continue;
        int x0 = gutter + (int)(i * col_w);
        int x1 = gutter + (int)((i + 1) * col_w);
        cg_center(fb, f16, x0, x1, top + 16, "NO EVENTS TODAY", DIMC);
    }

    /* All-day notes in Today columns */
    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *c = cols->u.arr.items[i];
        const char *note = mfd_json_str(c, "allday_note", "");
        if (!note[0]) continue;
        int x0 = gutter + (int)(i * col_w);
        int x1 = gutter + (int)((i + 1) * col_w);
        char t[160];
        cg_fit(f16, note, (x1 - x0) - 16, t, sizeof(t));
        cg_center(fb, f16, x0, x1, top + 4, t, cg_color(c, "color", CYAN));
    }

    /* Deferred pass: short week blocks, option B */
    if (cg_nshort > 0) {
        const mfd_font_face_t *fs = mfd_font_nearest(16);
        for (int k = 0; k < cg_nshort; k++) {
            cg_short_t *q = &cg_short[k];
            for (int j = q->by0; j < q->by1; j++) {
                if (j < 0 || j >= H) continue;
                for (int i = q->bx0; i < q->bx1; i++)
                    if (i >= 0 && i < W) fb->backbuf[(size_t)j * W + i] = cg_bg[(size_t)j * W + i];
            }
        }
        for (int m = start_min; m <= end_min; m += 15) {
            int y = top + (int)((double)(m - start_min) / span * (bottom - top) + 0.5);
            mfd_color_t gc = (m % 60 == 0) ? HOUR : GRID;
            if (y < 0 || y >= H) continue;
            for (int k = 0; k < cg_nshort; k++) {
                cg_short_t *q = &cg_short[k];
                if (y >= q->by0 && y < q->by1)
                    for (int i = q->bx0; i < q->bx1; i++)
                        if (i >= 0 && i < W) fb->backbuf[(size_t)y * W + i] = gc;
            }
        }
        for (int k = 0; k < cg_nshort; k++) {
            cg_short_t *q = &cg_short[k];
            int bw = q->bx1 - q->bx0, bh = q->by1 - q->by0;
            int t = (bw > 6 && bh > 6) ? 2 : 1;
            mfd_fb_fill_rect(fb, q->bx0, q->by0, bw, bh, cg_dark(q->cc));
            mfd_fb_fill_rect(fb, q->bx0, q->by0, t, bh, q->cc);
            mfd_fb_fill_rect(fb, q->bx1 - t, q->by0, t, bh, q->cc);
        }
        /* keep labels of back-to-back short blocks in the same lane from touching */
        int ly[CG_MAX_SHORT], lhh = 18;
        for (int k = 0; k < cg_nshort; k++) ly[k] = (cg_short[k].y0 + cg_short[k].y1) / 2 - lhh / 2;
        for (int pass = 0; pass < 8; pass++) {
            for (int a = 0; a < cg_nshort; a++) {
                for (int b = a + 1; b < cg_nshort; b++) {
                    cg_short_t *A = &cg_short[a], *B = &cg_short[b];
                    if (A->bx0 >= B->bx1 || B->bx0 >= A->bx1) continue;
                    int *u = ly[a] <= ly[b] ? &ly[a] : &ly[b];
                    int *d = ly[a] <= ly[b] ? &ly[b] : &ly[a];
                    int overlap = (*u + lhh + 1) - *d;
                    if (overlap > 0) { int push = (overlap + 1) / 2; *u -= push; *d += overlap - push; }
                }
            }
        }
        for (int k = 0; k < cg_nshort; k++) {
            cg_short_t *q = &cg_short[k];
            int tx = q->bx0 + 6;
            char t[200];
            cg_fit(fs, mfd_json_str(q->ev, "title", ""), (q->bx1 - 3) - tx, t, sizeof(t));
            int ty = ly[k] + lhh / 2 - fs->cell_h / 2;
            cg_halo_text(fb, fs, tx, ty, t, q->cc, q);
        }
    }

    /* Red now-line from the synced local clock */
    int now_min = tmv.tm_hour * 60 + tmv.tm_min;
    const char *today_date = mfd_json_str(w, "today_date", "");
    char dstr[40];
    snprintf(dstr, sizeof(dstr), "%04d-%02d-%02d", tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday);
    bool same_day = !today_date[0] || strcmp(today_date, dstr) == 0;
    if (same_day && now_min >= start_min && now_min <= end_min) {
        int y = top + (int)((double)(now_min - start_min) / span * (bottom - top) + 0.5);
        int nl_col = cg_int(w, "now_col", -1);
        int lx = gutter, rx = right;
        if (nl_col >= 0 && nl_col < n) {
            lx = gutter + (int)(nl_col * col_w);
            rx = gutter + (int)((nl_col + 1) * col_w);
        }
        mfd_fb_fill_rect(fb, lx, y - 1, rx - lx, 2, RED);
        mfd_fb_fill_triangle(fb, lx - 8, y - 6, lx, y, lx - 8, y + 6, RED);
    }

    if (mfd_json_bool(w, "stale", false) || (w && is_widget_stale(w, ctx))) {
        const char *tag = "STALE";
        int tw = mfd_font_measure(f20, tag);
        mfd_fb_fill_rect(fb, W - 24 - tw - 12 - 110, 16, tw + 12, f20->cell_h, AMBER);
        mfd_font_draw(fb, f20, W - 24 - tw - 6 - 110, 16, tag, MFD_COL_BLACK);
    }

    /* Footer */
    mfd_fb_fill_rect(fb, 0, H - 40, W, 1, DIMC);
    mfd_font_draw(fb, f16, 24, H - 31, mfd_json_str(w, "footer", ""), FOOT);
    const mfd_json_val_t *leg = mfd_json_get(w, "legend");
    if (leg && leg->type == JSON_ARRAY) {
        int x = cg_int(w, "legend_x", 620);
        for (size_t k = 0; k < leg->u.arr.len; k++) {
            const mfd_json_val_t *l = leg->u.arr.items[k];
            mfd_color_t cc = cg_color(l, "color", CYAN);
            const char *nm = mfd_json_str(l, "label", "");
            mfd_fb_fill_rect(fb, x, H - 32, 14, 14, cc);
            mfd_font_draw(fb, f16, x + 20, H - 34, nm, cc);
            x += 22 + mfd_font_measure(f16, nm) + 18;
        }
    }
    const char *fr = mfd_json_str(w, "footer_right", "");
    if (fr[0]) {
        mfd_color_t fc = cg_color(w, "footer_right_color", FOOT);
        mfd_font_draw(fb, f16, W - 24 - mfd_font_measure(f16, fr), H - 31, fr, fc);
    }
}

/* ------------------------------------------------------------------ */
/* trello: pixel-positioned Trello pages.                               */
/*   mode "list"  - task list with color-coded ASSIGNED chips (t1)      */
/*   mode "board" - swim-lane board (t2)                               */
/* Coordinates are absolute 1920x1080 pixels, matching the mockups.     */
/* ------------------------------------------------------------------ */

static void tr_chip(mfd_fb_t *fb, const mfd_font_face_t *f, int x, int y, int h,
                    const char *label, mfd_color_t col) {
    int w = mfd_font_measure(f, label) + 16;
    mfd_color_t fill = cg_dark(cg_dark(col)); /* approx color / 6 */
    mfd_fb_fill_rect(fb, x, y, w, h, fill);
    mfd_fb_stroke_rect(fb, x, y, w, h, 2, col);
    mfd_font_draw(fb, f, x + 8, y + (h - f->cell_h) / 2, label, col);
}

static int tr_chip_w(const mfd_font_face_t *f, const char *label) {
    return mfd_font_measure(f, label) + 16;
}

/* Draw assigned chips left to right; returns end x. */
static int tr_chips(mfd_fb_t *fb, const mfd_font_face_t *f, int x, int y, int h, int max_x,
                    const mfd_json_val_t *who) {
    if (!who || who->type != JSON_ARRAY) return x;
    for (size_t k = 0; k < who->u.arr.len; k++) {
        const mfd_json_val_t *c = who->u.arr.items[k];
        const char *lab = mfd_json_str(c, "label", "");
        if (!lab[0]) continue;
        int w = tr_chip_w(f, lab);
        if (x + w > max_x) break;
        tr_chip(fb, f, x, y, h, lab, cg_color(c, "color", MFD_COL_WHITE));
        x += w + 6;
    }
    return x;
}

/* Word-wrap text into up to max_lines lines of max_w px. Returns line count. */
static int tr_wrap(const mfd_font_face_t *f, const char *text, int max_w, int max_lines,
                   char lines[][200]) {
    int nl = 0;
    char cur[200] = "";
    const char *p = text ? text : "";
    bool overflow = false;
    while (*p) {
        while (*p == ' ') p++;
        if (!*p) break;
        const char *q = p;
        while (*q && *q != ' ') q++;
        char word[160];
        size_t wl = (size_t)(q - p) < sizeof(word) - 1 ? (size_t)(q - p) : sizeof(word) - 1;
        memcpy(word, p, wl); word[wl] = '\0';
        char trial[200];
        if (cur[0]) snprintf(trial, sizeof(trial), "%s %s", cur, word);
        else snprintf(trial, sizeof(trial), "%s", word);
        if (mfd_font_measure(f, trial) <= max_w) {
            snprintf(cur, sizeof(cur), "%s", trial);
        } else {
            if (cur[0]) {
                if (nl < max_lines) snprintf(lines[nl++], 200, "%s", cur);
                else overflow = true;
            }
            snprintf(cur, sizeof(cur), "%s", word);
        }
        p = q;
    }
    if (cur[0]) {
        if (nl < max_lines) snprintf(lines[nl++], 200, "%s", cur);
        else overflow = true;
    }
    if (overflow && nl == max_lines && nl > 0) {
        char t[200];
        cg_fit(f, lines[nl - 1], max_w - mfd_font_measure(f, "\xE2\x80\xA6"), t, sizeof(t));
        size_t tl = strlen(t);
        if (tl > 3 && strcmp(t + tl - 3, "\xE2\x80\xA6") == 0) t[tl - 3] = '\0';
        strncat(t, "\xE2\x80\xA6", sizeof(t) - strlen(t) - 1);
        memcpy(lines[nl - 1], t, 199); lines[nl - 1][199] = '\0';
    }
    for (int i = 0; i < nl; i++) {
        char t[200];
        cg_fit(f, lines[i], max_w, t, sizeof(t));
        memcpy(lines[i], t, 199); lines[i][199] = '\0';
    }
    return nl;
}

static void tr_header(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    const int W = fb->width;
    const mfd_color_t CYAN = mfd_rgb565(0, 220, 230);
    const mfd_color_t WHITE = mfd_rgb565(230, 230, 230);
    const mfd_font_face_t *f28 = mfd_font_nearest(28);
    mfd_fb_fill_rect(fb, 0, 62, W, 2, CYAN);
    mfd_font_draw(fb, f28, 24, 13, mfd_json_str(w, "title", "TRELLO"), CYAN);
    time_t local_sec = (time_t)((int64_t)time(NULL) + ctx->time_offset_s + ctx->utc_offset_s);
    struct tm tmv;
    gmtime_r(&local_sec, &tmv);
    static const char *DAYS[7] = {"SUN","MON","TUE","WED","THU","FRI","SAT"};
    static const char *MONS[12] = {"JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"};
    char clk[64];
    snprintf(clk, sizeof(clk), "%s %02d %s  %02d:%02d",
             DAYS[tmv.tm_wday % 7], tmv.tm_mday, MONS[tmv.tm_mon % 12], tmv.tm_hour, tmv.tm_min);
    cg_center(fb, f28, 0, W, 15, clk, CYAN);
    const char *pl = mfd_json_str(w, "page_label", "");
    mfd_font_draw(fb, f28, W - 24 - mfd_font_measure(f28, pl), 13, pl, WHITE);
}

static void tr_footer(mfd_fb_t *fb, const mfd_json_val_t *w) {
    const int W = fb->width, H = fb->height;
    const mfd_color_t DIMC = mfd_rgb565(0, 90, 100);
    const mfd_color_t FOOT = mfd_rgb565(0, 160, 120);
    const mfd_font_face_t *f16 = mfd_font_nearest(16);
    mfd_fb_fill_rect(fb, 0, H - 40, W, 1, DIMC);
    mfd_font_draw(fb, f16, 24, H - 31, mfd_json_str(w, "footer", ""), FOOT);
    const char *fr = mfd_json_str(w, "footer_right", "");
    if (fr[0]) mfd_font_draw(fb, f16, W - 24 - mfd_font_measure(f16, fr), H - 31, fr, FOOT);
}

static void draw_trello_list(mfd_fb_t *fb, const mfd_json_val_t *w) {
    const int W = fb->width, H = fb->height;
    const mfd_color_t DIMC = mfd_rgb565(0, 90, 100);
    const mfd_color_t WHITE = mfd_rgb565(230, 230, 230);
    const mfd_font_face_t *f16 = mfd_font_nearest(16);
    const mfd_font_face_t *f20 = mfd_font_nearest(28); /* MOCK: rows 20 -> 28 */
    const mfd_font_face_t *fhdr = mfd_font_nearest(20); /* MOCK: column headers 16 -> 20 */
    const mfd_font_face_t *fchip = mfd_font_nearest(20); /* MOCK: chips 16 -> 20 */
    const int left = 48, right = W - 48, top = 92, bottom = H - 64;
    mfd_fb_stroke_rect(fb, left, top, right - left, bottom - top, 2, DIMC);
    mfd_font_draw(fb, fhdr, left + 18, top + 12, mfd_json_str(w, "subtitle", ""), mfd_rgb565(0, 220, 230));

    const int c_list = left + 18, c_task = left + 220, c_who = left + 1180, c_due_r = right - 60;
    int y = top + 58;
    mfd_font_draw(fb, fhdr, c_list, y, "LIST", DIMC);
    mfd_font_draw(fb, fhdr, c_task, y, "TASK", DIMC);
    mfd_font_draw(fb, fhdr, c_who, y, "ASSIGNED", DIMC);
    mfd_font_draw(fb, fhdr, c_due_r - mfd_font_measure(fhdr, "DUE"), y, "DUE", DIMC);
    y += 36;
    mfd_fb_fill_rect(fb, left + 12, y, right - left - 24, 1, DIMC);
    y += 14;

    const int row_h = 56;
    const mfd_json_val_t *rows = mfd_json_get(w, "rows");
    int hidden = 0;
    if (rows && rows->type == JSON_ARRAY) {
        for (size_t i = 0; i < rows->u.arr.len; i++) {
            const mfd_json_val_t *r = rows->u.arr.items[i];
            if (y + 32 > bottom - 6) { hidden = (int)(rows->u.arr.len - i); break; }
            mfd_font_draw(fb, f20, c_list, y, mfd_json_str(r, "list", ""), cg_color(r, "list_color", mfd_rgb565(0, 220, 230)));
            char t[200];
            cg_fit(f20, mfd_json_str(r, "task", ""), c_who - c_task - 24, t, sizeof(t));
            mfd_font_draw(fb, f20, c_task, y, t, WHITE);
            const mfd_json_val_t *who = mfd_json_get(r, "who");
            if (!who || who->type != JSON_ARRAY || who->u.arr.len == 0) {
                mfd_font_draw(fb, f20, c_who, y, "--", DIMC);
            } else {
                tr_chips(fb, fchip, c_who, y - 1, 32, c_due_r - 90, who);
            }
            const char *due = mfd_json_str(r, "due", "--");
            bool has_due = strcmp(due, "--") != 0;
            mfd_font_draw(fb, f20, c_due_r - mfd_font_measure(f20, due), y, due, has_due ? WHITE : DIMC);
            y += row_h;
        }
    }
    if (hidden > 0) {
        char m[40];
        snprintf(m, sizeof(m), "+%d MORE", hidden);
        mfd_font_draw(fb, f16, right - 18 - mfd_font_measure(f16, m), bottom - 24, m, DIMC);
    }
    const char *msg = mfd_json_str(w, "message", "");
    if (msg[0]) cg_center(fb, f20, left, right, top + 200, msg, mfd_rgb565(255, 190, 40));
}

static void draw_trello_board(mfd_fb_t *fb, const mfd_json_val_t *w) {
    const int W = fb->width, H = fb->height;
    const mfd_color_t DIMC = mfd_rgb565(0, 90, 100);
    const mfd_color_t WHITE = mfd_rgb565(230, 230, 230);
    const mfd_color_t AMBER = mfd_rgb565(255, 190, 40);
    const mfd_font_face_t *f16 = mfd_font_nearest(16);
    const mfd_color_t CARDBG = mfd_rgb565(4, 12, 14);
    const mfd_json_val_t *lanes = mfd_json_get(w, "lanes");
    int n = (lanes && lanes->type == JSON_ARRAY) ? (int)lanes->u.arr.len : 0;
    if (n <= 0) return;
    if (n > 6) n = 6;
    const int gap = 14, left = 24, top = 84, bottom = H - 56;
    double col_w = (double)(W - left * 2 - gap * (n - 1)) / n;

    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *ln = lanes->u.arr.items[i];
        int x0 = left + (int)(i * (col_w + gap));
        int x1 = x0 + (int)col_w;
        mfd_color_t col = cg_color(ln, "color", mfd_rgb565(0, 220, 230));
        mfd_color_t headbg = mfd_rgb565((uint8_t)(((col >> 11) & 31) * 8 / 7 / 4), 0, 0);
        {
            unsigned r = ((col >> 11) & 31), g = ((col >> 5) & 63), b = (col & 31);
            headbg = (mfd_color_t)(((r / 7) << 11) | ((g / 7) << 5) | (b / 7));
        }
        mfd_fb_fill_rect(fb, x0, top, x1 - x0, 46, headbg);
        mfd_fb_stroke_rect(fb, x0, top, x1 - x0, bottom - top, 2, col);
        const mfd_json_val_t *cards = mfd_json_get(ln, "cards");
        int nc = (cards && cards->type == JSON_ARRAY) ? (int)cards->u.arr.len : 0;
        char title[80];
        snprintf(title, sizeof(title), "%s  %d", mfd_json_str(ln, "title", ""), nc);
        cg_center(fb, mfd_font_nearest(20), x0, x1, top + 10, title, col);

        int y = top + 60;
        int shown = 0;
        for (int k = 0; k < nc; k++) {
            const mfd_json_val_t *c = cards->u.arr.items[k];
            char lines[3][200];
            int nl = tr_wrap(f16, mfd_json_str(c, "task", ""), (x1 - 8) - (x0 + 16) - 4, 3, lines);
            if (nl == 0) nl = 1, lines[0][0] = '\0';
            const mfd_json_val_t *who = mfd_json_get(c, "who");
            bool has_who = who && who->type == JSON_ARRAY && who->u.arr.len > 0;
            const char *due = mfd_json_str(c, "due", "");
            int card_h = 12 + nl * 22 + (has_who ? 8 + 24 : 0) + (due[0] ? 20 : 0) + 10;
            if (y + card_h > bottom - 8) break;
            mfd_fb_fill_rect(fb, x0 + 8, y, (x1 - 8) - (x0 + 8), card_h, CARDBG);
            mfd_fb_stroke_rect(fb, x0 + 8, y, (x1 - 8) - (x0 + 8), card_h, 1, DIMC);
            int yy = y + 8;
            for (int li = 0; li < nl; li++) {
                mfd_font_draw(fb, f16, x0 + 16, yy, lines[li], WHITE);
                yy += 22;
            }
            if (has_who) {
                yy += 4;
                tr_chips(fb, f16, x0 + 16, yy, 24, x1 - 10, who);
                yy += 28;
            }
            if (due[0]) {
                char d[40];
                snprintf(d, sizeof(d), "DUE %s", due);
                mfd_font_draw(fb, f16, x0 + 16, yy, d, AMBER);
            }
            y += card_h + 10;
            shown++;
        }
        if (shown < nc) {
            char m[32];
            snprintf(m, sizeof(m), "+%d MORE", nc - shown);
            cg_center(fb, f16, x0, x1, bottom - 24, m, DIMC);
        }
        if (nc == 0) cg_center(fb, f16, x0, x1, top + 70, "NO CARDS", DIMC);
    }
}

static void draw_trello(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    tr_header(fb, w, ctx);
    if (strcmp(mfd_json_str(w, "mode", "list"), "board") == 0) draw_trello_board(fb, w);
    else draw_trello_list(fb, w);
    tr_footer(fb, w);
}


/* Grid of small motion-sensor blocks (BUF-47). Each item: label lines + state
 * "motion" (highlighted amber), "clear" (dim), or "unknown" (gray). */
static void draw_motiongrid(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    const int pad = 3;
    int fx = r.x + pad, fy = r.y + pad, fw = r.w - pad * 2, fh = r.h - pad * 2;
    mfd_fb_stroke_rect(fb, fx, fy, fw, fh, 1, MFD_COL_DIM);
    const mfd_font_face_t *fl = mfd_font_nearest(16);
    const char *title = mfd_json_str(w, "title", "MOTION");
    mfd_font_draw(fb, fl, fx + 8, fy + 5, title, MFD_COL_CYAN);

    const mfd_json_val_t *items = mfd_json_get(w, "items");
    if (!items || items->type != JSON_ARRAY || items->u.arr.len == 0) return;
    int n = (int)items->u.arr.len;
    int active = 0;
    for (int i = 0; i < n; i++) {
        if (strcmp(mfd_json_str(items->u.arr.items[i], "state", ""), "motion") == 0) active++;
    }
    char cnt[24];
    snprintf(cnt, sizeof(cnt), "%d/%d", active, n);
    mfd_font_draw_aligned(fb, fl, fx + 8, fy + 5, fw - 16, "right", cnt, active ? MFD_COL_AMBER : MFD_COL_GRAY);

    int cols = (int)mfd_json_num(w, "cols", 3);
    if (cols < 1) cols = 1;
    int rows = (n + cols - 1) / cols;
    int gx0 = fx + 4, gy0 = fy + 5 + fl->cell_h + 5;
    int gx1 = fx + fw - 4, gy1 = fy + fh - 6;
    int gap = 3;
    int cw = (gx1 - gx0 - gap * (cols - 1)) / cols;
    int ch = (gy1 - gy0 - gap * (rows - 1)) / rows;

    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *it = items->u.arr.items[i];
        int c = i % cols, rr = i / cols;
        int bx = gx0 + c * (cw + gap);
        int by = gy0 + rr * (ch + gap);
        const char *state = mfd_json_str(it, "state", "unknown");
        bool on = strcmp(state, "motion") == 0;
        bool unk = strcmp(state, "clear") != 0 && !on;
        if (on && !stale) {
            mfd_fb_fill_rect(fb, bx, by, cw, ch, MFD_COL_AMBER);
        } else {
            mfd_fb_stroke_rect(fb, bx, by, cw, ch, 1, unk ? MFD_COL_GRAY : MFD_COL_DIM);
        }
        const mfd_json_val_t *lines = mfd_json_get(it, "lines");
        int nl = (lines && lines->type == JSON_ARRAY) ? (int)lines->u.arr.len : 0;
        int lh = fl->cell_h;
        int ty = by + (ch - nl * lh) / 2;
        mfd_color_t tc = on && !stale ? MFD_COL_BLACK : (unk ? MFD_COL_GRAY : mfd_rgb565(120, 120, 120));
        for (int k = 0; k < nl; k++) {
            const mfd_json_val_t *ln = lines->u.arr.items[k];
            if (ln && ln->type == JSON_STRING)
                mfd_font_draw_aligned(fb, fl, bx + 2, ty + k * lh, cw - 4, "center", ln->u.s, tc);
        }
    }
    if (stale) draw_stale_tag(fb, r);
}


/* Compact vertical stack of motion tags inside a room tile (d1, Dec 21, 2026).
 * Each item keeps its text. Every item is drawn as a small block: black backing so the
 * sparkline does not run through the text, dim outline when clear, gray outline when
 * unknown. While a sensor detects motion the block gets a yellow (amber) outline and
 * yellow text. Items stack bottom-up from the bottom-left of the rect.
 * {"type":"motionstack","rect":[x,y,w,h],"items":[{"text":"FD","state":"clear"}, ...]}
 */
static void draw_motionstack(mfd_fb_t *fb, const mfd_json_val_t *w, const mfd_render_ctx_t *ctx) {
    px_rect_t r = grid_rect(fb, w);
    bool stale = is_widget_stale(w, ctx);
    const mfd_json_val_t *items = mfd_json_get(w, "items");
    if (!items || items->type != JSON_ARRAY || items->u.arr.len == 0) return;
    int n = (int)items->u.arr.len;
    const mfd_font_face_t *f = mfd_font_nearest(16);
    int row_h = f->cell_h + 6;   /* block height */
    int gap = 2;
    int max_tw = 0;
    for (int i = 0; i < n; i++) {
        int tw = mfd_font_measure(f, mfd_json_str(items->u.arr.items[i], "text", ""));
        if (tw > max_tw) max_tw = tw;
    }
    int bw = max_tw + 12;
    if (bw > r.w - 8) bw = r.w - 8;
    int bx = r.x + 7;
    int bottom = r.y + r.h - 7;
    for (int i = 0; i < n; i++) {
        const mfd_json_val_t *it = items->u.arr.items[i];
        const char *state = mfd_json_str(it, "state", "unknown");
        bool on = strcmp(state, "motion") == 0;
        bool clear = strcmp(state, "clear") == 0;
        int by = bottom - (n - i) * row_h - (n - 1 - i) * gap;
        if (by < r.y) by = r.y;
        /* Dec 21, 2026 (Justin): a tag detecting motion is a filled yellow block with
         * black text. Clear/unknown tags are unchanged (gray outline, gray text). */
        bool filled = on && !stale;
        mfd_fb_fill_rect(fb, bx, by, bw, row_h, filled ? MFD_COL_AMBER : MFD_COL_BLACK);
        mfd_color_t outline = on ? MFD_COL_AMBER : MFD_COL_GRAY;
        if (stale) outline = MFD_COL_GRAY;
        if (!filled) mfd_fb_stroke_rect(fb, bx, by, bw, row_h, on ? 2 : 1, outline);
        mfd_color_t tc = stale ? MFD_COL_GRAY : (on ? MFD_COL_BLACK : (clear ? mfd_rgb565(150, 150, 150) : MFD_COL_GRAY));
        mfd_font_draw_aligned(fb, f, bx, by + (row_h - f->cell_h) / 2, bw,
                              "center", mfd_json_str(it, "text", ""), tc);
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
            else if (strcmp(t, "motiongrid") == 0)  draw_motiongrid(fb, w, ctx);
            else if (strcmp(t, "motionstack") == 0) draw_motionstack(fb, w, ctx);
            else if (strcmp(t, "barchart") == 0)    draw_barchart(fb, w, ctx);
            else if (strcmp(t, "forecast") == 0)    draw_forecast(fb, w, ctx);
            else if (strcmp(t, "video") == 0)       draw_video_placeholder(fb, w, ctx);
            else if (strcmp(t, "calgrid") == 0)     draw_calgrid(fb, w, ctx);
            else if (strcmp(t, "trello") == 0)      draw_trello(fb, w, ctx);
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
