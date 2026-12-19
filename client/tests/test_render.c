#include "mfd_fb.h"
#include "mfd_json.h"
#include "mfd_render.h"

#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static char *read_all(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    char *buf = malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return NULL; }
    if (fread(buf, 1, (size_t)sz, f) != (size_t)sz) { free(buf); fclose(f); return NULL; }
    buf[sz] = '\0';
    fclose(f);
    return buf;
}

int main(int argc, char **argv) {
    const char *out_ppm = argc > 1 ? argv[1] : "/tmp/mfd-test.ppm";
    const char *json_path = argc > 2 ? argv[2] : NULL;

    char *raw = NULL;
    if (json_path) {
        raw = read_all(json_path);
        if (!raw) { fprintf(stderr, "failed reading %s\n", json_path); return 1; }
    } else {
        raw = "{\"v\":1,\"t\":\"page\",\"page_id\":\"a1\",\"rev\":1,\"title\":\"ALE'S OFFICE\",\"widgets\":["
              "{\"id\":\"hdr\",\"type\":\"header\",\"rect\":[0,0,48,2],\"title\":\"ALE'S OFFICE\",\"right\":{\"label\":\"OUT\",\"value\":\"30F\",\"src\":\"NWS\"},\"page\":{\"i\":1,\"n\":1}},"
              "{\"id\":\"a1.ann.alarm\",\"type\":\"annunciator\",\"rect\":[0,2,11,3],\"text\":\"ALARM\",\"text2\":\"ARMED NIGHT\",\"state\":\"on\",\"color\":\"green\"},"
              "{\"id\":\"a1.office.temp\",\"type\":\"value\",\"rect\":[0,6,24,8],\"title\":\"ATTIC / ALE'S OFFICE\",\"frame\":true,\"value\":\"69.8\",\"unit\":\"°F\",\"size\":\"hero\",\"color\":\"amber\",\"sub\":\"DELTA -2.7F\",\"sub_color\":\"amber\",\"trend\":\"flat\"},"
              "{\"id\":\"ftr\",\"type\":\"footer\",\"rect\":[0,25,48,2],\"chips\":[{\"name\":\"HA\",\"state\":\"ok\",\"age_s\":1}],\"right\":\"mfd v0.1 test\"}"
              "]}";
    }

    mfd_json_val_t *page = mfd_json_parse(raw);
    if (!page) { fprintf(stderr, "JSON parse failed\n"); return 1; }

    mfd_fb_t fb;
    if (mfd_fb_open_software(&fb, 1920, 1080) < 0) return 1;

    mfd_render_ctx_t ctx = { .time_offset_s = 0, .utc_offset_s = -21600, .link_down = false, .flash_on = true };
    mfd_render_page(&fb, page, NULL, &ctx);

    size_t lit = 0;
    for (size_t i = 0; i < (size_t)fb.width * (size_t)fb.height; i++) {
        if (fb.backbuf[i] != 0) lit++;
    }
    if (lit < 1000) {
        fprintf(stderr, "FAIL: too few lit pixels (%zu)\n", lit);
        return 1;
    }

    if (mfd_fb_write_ppm(&fb, out_ppm) < 0) {
        fprintf(stderr, "FAIL: could not write %s\n", out_ppm);
        return 1;
    }
    printf("OK: rendered %zu lit pixels to %s\n", lit, out_ppm);

    mfd_fb_close(&fb);
    mfd_json_free(page);
    if (json_path) free(raw);
    return 0;
}
