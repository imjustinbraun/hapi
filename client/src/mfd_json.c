#include "mfd_json.h"

#include <ctype.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *s;
    size_t pos;
    int depth;
} parser_t;

static void skip_ws(parser_t *p) {
    while (p->s[p->pos] && (unsigned char)p->s[p->pos] <= ' ') p->pos++;
}

static mfd_json_val_t *parse_val(parser_t *p);

static char *parse_str_raw(parser_t *p) {
    if (p->s[p->pos] != '"') return NULL;
    p->pos++;
    size_t cap = 64, len = 0;
    char *out = malloc(cap);
    if (!out) return NULL;
    while (p->s[p->pos] && p->s[p->pos] != '"') {
        unsigned char c = (unsigned char)p->s[p->pos++];
        if (len + 8 >= cap) {
            cap *= 2;
            char *n = realloc(out, cap);
            if (!n) { free(out); return NULL; }
            out = n;
        }
        if (c == '\\') {
            char e = p->s[p->pos++];
            switch (e) {
                case '"': out[len++] = '"'; break;
                case '\\': out[len++] = '\\'; break;
                case '/': out[len++] = '/'; break;
                case 'b': out[len++] = '\b'; break;
                case 'f': out[len++] = '\f'; break;
                case 'n': out[len++] = '\n'; break;
                case 'r': out[len++] = '\r'; break;
                case 't': out[len++] = '\t'; break;
                case 'u': {
                    unsigned int cp = 0;
                    for (int i = 0; i < 4; i++) {
                        char h = p->s[p->pos++];
                        cp <<= 4;
                        if (h >= '0' && h <= '9') cp |= (unsigned int)(h - '0');
                        else if (h >= 'a' && h <= 'f') cp |= (unsigned int)(h - 'a' + 10);
                        else if (h >= 'A' && h <= 'F') cp |= (unsigned int)(h - 'A' + 10);
                        else { free(out); return NULL; }
                    }
                    if (cp < 0x80) {
                        out[len++] = (char)cp;
                    } else if (cp < 0x800) {
                        out[len++] = (char)(0xC0 | (cp >> 6));
                        out[len++] = (char)(0x80 | (cp & 0x3F));
                    } else {
                        out[len++] = (char)(0xE0 | (cp >> 12));
                        out[len++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                        out[len++] = (char)(0x80 | (cp & 0x3F));
                    }
                    break;
                }
                default: free(out); return NULL;
            }
        } else {
            out[len++] = (char)c;
        }
    }
    if (p->s[p->pos] != '"') { free(out); return NULL; }
    p->pos++;
    out[len] = '\0';
    return out;
}

static mfd_json_val_t *parse_array(parser_t *p) {
    p->pos++; /* '[' */
    mfd_json_val_t *v = calloc(1, sizeof(*v));
    if (!v) return NULL;
    v->type = JSON_ARRAY;
    skip_ws(p);
    if (p->s[p->pos] == ']') { p->pos++; return v; }
    size_t cap = 8;
    v->u.arr.items = malloc(cap * sizeof(mfd_json_val_t *));
    if (!v->u.arr.items) { free(v); return NULL; }
    for (;;) {
        skip_ws(p);
        mfd_json_val_t *it = parse_val(p);
        if (!it) { mfd_json_free(v); return NULL; }
        if (v->u.arr.len == cap) {
            cap *= 2;
            mfd_json_val_t **ni = realloc(v->u.arr.items, cap * sizeof(mfd_json_val_t *));
            if (!ni) { mfd_json_free(it); mfd_json_free(v); return NULL; }
            v->u.arr.items = ni;
        }
        v->u.arr.items[v->u.arr.len++] = it;
        skip_ws(p);
        if (p->s[p->pos] == ',') { p->pos++; continue; }
        if (p->s[p->pos] == ']') { p->pos++; break; }
        mfd_json_free(v);
        return NULL;
    }
    return v;
}

static mfd_json_val_t *parse_object(parser_t *p) {
    p->pos++; /* '{' */
    mfd_json_val_t *v = calloc(1, sizeof(*v));
    if (!v) return NULL;
    v->type = JSON_OBJECT;
    skip_ws(p);
    if (p->s[p->pos] == '}') { p->pos++; return v; }
    size_t cap = 8;
    v->u.obj.kvs = malloc(cap * sizeof(mfd_json_kv_t));
    if (!v->u.obj.kvs) { free(v); return NULL; }
    for (;;) {
        skip_ws(p);
        char *key = parse_str_raw(p);
        if (!key) { mfd_json_free(v); return NULL; }
        skip_ws(p);
        if (p->s[p->pos] != ':') { free(key); mfd_json_free(v); return NULL; }
        p->pos++;
        skip_ws(p);
        mfd_json_val_t *val = parse_val(p);
        if (!val) { free(key); mfd_json_free(v); return NULL; }
        if (v->u.obj.len == cap) {
            cap *= 2;
            mfd_json_kv_t *nk = realloc(v->u.obj.kvs, cap * sizeof(mfd_json_kv_t));
            if (!nk) { free(key); mfd_json_free(val); mfd_json_free(v); return NULL; }
            v->u.obj.kvs = nk;
        }
        v->u.obj.kvs[v->u.obj.len].key = key;
        v->u.obj.kvs[v->u.obj.len].val = val;
        v->u.obj.len++;
        skip_ws(p);
        if (p->s[p->pos] == ',') { p->pos++; continue; }
        if (p->s[p->pos] == '}') { p->pos++; break; }
        mfd_json_free(v);
        return NULL;
    }
    return v;
}

static mfd_json_val_t *parse_val(parser_t *p) {
    if (++p->depth > 64) return NULL;
    skip_ws(p);
    char c = p->s[p->pos];
    mfd_json_val_t *res = NULL;
    if (c == '"') {
        char *str = parse_str_raw(p);
        if (str) {
            res = calloc(1, sizeof(*res));
            if (res) { res->type = JSON_STRING; res->u.s = str; }
            else free(str);
        }
    } else if (c == '[') {
        res = parse_array(p);
    } else if (c == '{') {
        res = parse_object(p);
    } else if (strncmp(p->s + p->pos, "true", 4) == 0) {
        p->pos += 4;
        res = calloc(1, sizeof(*res));
        if (res) { res->type = JSON_BOOL; res->u.b = true; }
    } else if (strncmp(p->s + p->pos, "false", 5) == 0) {
        p->pos += 5;
        res = calloc(1, sizeof(*res));
        if (res) { res->type = JSON_BOOL; res->u.b = false; }
    } else if (strncmp(p->s + p->pos, "null", 4) == 0) {
        p->pos += 4;
        res = calloc(1, sizeof(*res));
        if (res) { res->type = JSON_NULL; }
    } else if (c == '-' || (c >= '0' && c <= '9')) {
        char *end = NULL;
        double num = strtod(p->s + p->pos, &end);
        if (end && end > p->s + p->pos) {
            p->pos = (size_t)(end - p->s);
            res = calloc(1, sizeof(*res));
            if (res) { res->type = JSON_NUMBER; res->u.n = num; }
        }
    }
    p->depth--;
    return res;
}

mfd_json_val_t *mfd_json_parse(const char *text) {
    if (!text) return NULL;
    parser_t p = { text, 0, 0 };
    return parse_val(&p);
}

void mfd_json_free(mfd_json_val_t *v) {
    if (!v) return;
    if (v->type == JSON_STRING) {
        free(v->u.s);
    } else if (v->type == JSON_ARRAY) {
        for (size_t i = 0; i < v->u.arr.len; i++) mfd_json_free(v->u.arr.items[i]);
        free(v->u.arr.items);
    } else if (v->type == JSON_OBJECT) {
        for (size_t i = 0; i < v->u.obj.len; i++) {
            free(v->u.obj.kvs[i].key);
            mfd_json_free(v->u.obj.kvs[i].val);
        }
        free(v->u.obj.kvs);
    }
    free(v);
}

const mfd_json_val_t *mfd_json_get(const mfd_json_val_t *obj, const char *key) {
    if (!obj || obj->type != JSON_OBJECT || !key) return NULL;
    for (size_t i = 0; i < obj->u.obj.len; i++) {
        if (strcmp(obj->u.obj.kvs[i].key, key) == 0) return obj->u.obj.kvs[i].val;
    }
    return NULL;
}

const char *mfd_json_str(const mfd_json_val_t *obj, const char *key, const char *def) {
    const mfd_json_val_t *v = mfd_json_get(obj, key);
    return (v && v->type == JSON_STRING) ? v->u.s : def;
}

double mfd_json_num(const mfd_json_val_t *obj, const char *key, double def) {
    const mfd_json_val_t *v = mfd_json_get(obj, key);
    return (v && v->type == JSON_NUMBER) ? v->u.n : def;
}

bool mfd_json_bool(const mfd_json_val_t *obj, const char *key, bool def) {
    const mfd_json_val_t *v = mfd_json_get(obj, key);
    return (v && v->type == JSON_BOOL) ? v->u.b : def;
}

mfd_json_val_t *mfd_json_clone(const mfd_json_val_t *v) {
    if (!v) return NULL;
    mfd_json_val_t *c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->type = v->type;
    if (v->type == JSON_BOOL) c->u.b = v->u.b;
    else if (v->type == JSON_NUMBER) c->u.n = v->u.n;
    else if (v->type == JSON_STRING) c->u.s = strdup(v->u.s);
    else if (v->type == JSON_ARRAY) {
        c->u.arr.len = v->u.arr.len;
        if (v->u.arr.len) {
            c->u.arr.items = malloc(v->u.arr.len * sizeof(mfd_json_val_t *));
            for (size_t i = 0; i < v->u.arr.len; i++) c->u.arr.items[i] = mfd_json_clone(v->u.arr.items[i]);
        }
    } else if (v->type == JSON_OBJECT) {
        c->u.obj.len = v->u.obj.len;
        if (v->u.obj.len) {
            c->u.obj.kvs = malloc(v->u.obj.len * sizeof(mfd_json_kv_t));
            for (size_t i = 0; i < v->u.obj.len; i++) {
                c->u.obj.kvs[i].key = strdup(v->u.obj.kvs[i].key);
                c->u.obj.kvs[i].val = mfd_json_clone(v->u.obj.kvs[i].val);
            }
        }
    }
    return c;
}

bool mfd_json_obj_merge(mfd_json_val_t *dst, const mfd_json_val_t *src) {
    if (!dst || !src || dst->type != JSON_OBJECT || src->type != JSON_OBJECT) return false;
    for (size_t i = 0; i < src->u.obj.len; i++) {
        const char *k = src->u.obj.kvs[i].key;
        mfd_json_val_t *cloned = mfd_json_clone(src->u.obj.kvs[i].val);
        if (!cloned) return false;
        bool replaced = false;
        for (size_t j = 0; j < dst->u.obj.len; j++) {
            if (strcmp(dst->u.obj.kvs[j].key, k) == 0) {
                mfd_json_free(dst->u.obj.kvs[j].val);
                dst->u.obj.kvs[j].val = cloned;
                replaced = true;
                break;
            }
        }
        if (!replaced) {
            mfd_json_kv_t *nk = realloc(dst->u.obj.kvs, (dst->u.obj.len + 1) * sizeof(mfd_json_kv_t));
            if (!nk) { mfd_json_free(cloned); return false; }
            dst->u.obj.kvs = nk;
            dst->u.obj.kvs[dst->u.obj.len].key = strdup(k);
            dst->u.obj.kvs[dst->u.obj.len].val = cloned;
            dst->u.obj.len++;
        }
    }
    return true;
}
