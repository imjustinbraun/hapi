#ifndef MFD_JSON_H
#define MFD_JSON_H

#include <stdbool.h>
#include <stddef.h>

typedef enum {
    JSON_NULL,
    JSON_BOOL,
    JSON_NUMBER,
    JSON_STRING,
    JSON_ARRAY,
    JSON_OBJECT
} mfd_json_type_t;

typedef struct mfd_json_val mfd_json_val_t;

typedef struct {
    char *key;
    mfd_json_val_t *val;
} mfd_json_kv_t;

struct mfd_json_val {
    mfd_json_type_t type;
    union {
        bool b;
        double n;
        char *s;
        struct { mfd_json_val_t **items; size_t len; } arr;
        struct { mfd_json_kv_t *kvs; size_t len; } obj;
    } u;
};

mfd_json_val_t *mfd_json_parse(const char *text);
void            mfd_json_free(mfd_json_val_t *v);

const mfd_json_val_t *mfd_json_get(const mfd_json_val_t *obj, const char *key);
const char           *mfd_json_str(const mfd_json_val_t *obj, const char *key, const char *def);
double                mfd_json_num(const mfd_json_val_t *obj, const char *key, double def);
bool                  mfd_json_bool(const mfd_json_val_t *obj, const char *key, bool def);
mfd_json_val_t       *mfd_json_clone(const mfd_json_val_t *v);
/* Shallow-merge all keys from src_obj into dst_obj (for protocol patch ops) */
bool                  mfd_json_obj_merge(mfd_json_val_t *dst_obj, const mfd_json_val_t *src_obj);

#endif
