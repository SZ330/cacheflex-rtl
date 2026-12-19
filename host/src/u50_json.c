/* u50_json.c - small JSON tree: strict parser (manifests) and ordered writer (receipts). */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "u50_internal.h"

#define U50_JSON_MAX_DEPTH 64

static u50_json_t *jnew(u50_jtype_t t) {
    u50_json_t *j = (u50_json_t *)calloc(1, sizeof(*j));
    if (j) j->type = t;
    return j;
}

u50_json_t *u50_jnull(void) { return jnew(U50_J_NULL); }
u50_json_t *u50_jbool(int b) {
    u50_json_t *j = jnew(U50_J_BOOL);
    if (j) j->b = !!b;
    return j;
}
u50_json_t *u50_jint(int64_t v) {
    u50_json_t *j = jnew(U50_J_NUM);
    if (j) j->is_int = 1, j->i = v, j->num = (double)v;
    return j;
}
u50_json_t *u50_jnum(double v) {
    if (!isfinite(v)) return u50_jnull();
    u50_json_t *j = jnew(U50_J_NUM);
    if (j) j->num = v;
    return j;
}
u50_json_t *u50_jstr(const char *s) {
    if (!s) return u50_jnull();
    u50_json_t *j = jnew(U50_J_STR);
    if (j) j->s = strdup(s);
    return j;
}
u50_json_t *u50_jarr(void) { return jnew(U50_J_ARR); }
u50_json_t *u50_jobj(void) { return jnew(U50_J_OBJ); }

void u50_json_free(u50_json_t *j) {
    if (!j) return;
    for (size_t i = 0; i < j->n; i++) {
        if (j->keys) free(j->keys[i]);
        u50_json_free(j->items[i]);
    }
    free(j->keys);
    free(j->items);
    free(j->s);
    free(j);
}

static void jgrow(u50_json_t *c) {
    if (c->n < c->cap) return;
    size_t cap = c->cap ? c->cap * 2 : 8;
    c->items = (u50_json_t **)realloc(c->items, cap * sizeof(*c->items));
    if (c->type == U50_J_OBJ) c->keys = (char **)realloc(c->keys, cap * sizeof(*c->keys));
    if (!c->items || (c->type == U50_J_OBJ && !c->keys)) abort();
    c->cap = cap;
}

void u50_jpush(u50_json_t *a, u50_json_t *v) {
    if (!a || a->type != U50_J_ARR || !v) {
        u50_json_free(v);
        return;
    }
    jgrow(a);
    a->items[a->n++] = v;
}

u50_json_t *u50_jget(const u50_json_t *o, const char *key) {
    if (!o || o->type != U50_J_OBJ) return NULL;
    for (size_t i = 0; i < o->n; i++)
        if (strcmp(o->keys[i], key) == 0) return o->items[i];
    return NULL;
}

const char *u50_jgetstr(const u50_json_t *o, const char *key) {
    u50_json_t *v = u50_jget(o, key);
    return v && v->type == U50_J_STR ? v->s : NULL;
}

void u50_jset(u50_json_t *o, const char *key, u50_json_t *v) {
    if (!o || o->type != U50_J_OBJ || !v) {
        u50_json_free(v);
        return;
    }
    for (size_t i = 0; i < o->n; i++)
        if (strcmp(o->keys[i], key) == 0) {
            u50_json_free(o->items[i]);
            o->items[i] = v;
            return;
        }
    jgrow(o);
    o->keys[o->n] = strdup(key);
    o->items[o->n++] = v;
}

u50_json_t *u50_jpath(const u50_json_t *o, const char *dotted) {
    char part[128];
    const char *p = dotted;
    const u50_json_t *cur = o;
    while (cur && *p) {
        const char *dot = strchr(p, '.');
        size_t l = dot ? (size_t)(dot - p) : strlen(p);
        if (l >= sizeof(part)) return NULL;
        memcpy(part, p, l);
        part[l] = 0;
        cur = u50_jget(cur, part);
        p = dot ? dot + 1 : p + l;
    }
    return (u50_json_t *)cur;
}

u50_json_t *u50_jsetpath(u50_json_t *o, const char *dotted, u50_json_t *v) {
    char part[128];
    const char *p = dotted;
    u50_json_t *cur = o;
    for (;;) {
        const char *dot = strchr(p, '.');
        size_t l = dot ? (size_t)(dot - p) : strlen(p);
        if (l >= sizeof(part) || !cur || cur->type != U50_J_OBJ) {
            u50_json_free(v);
            return NULL;
        }
        memcpy(part, p, l);
        part[l] = 0;
        if (!dot) {
            u50_jset(cur, part, v);
            return v;
        }
        u50_json_t *nx = u50_jget(cur, part);
        if (!nx || nx->type != U50_J_OBJ) {
            nx = u50_jobj();
            u50_jset(cur, part, nx);
        }
        cur = nx;
        p = dot + 1;
    }
}

/* ---------------- parser ---------------- */
typedef struct {
    const char *p, *end;
    char *err;
    size_t errlen;
    int depth;
} jparser_t;

static void jerr(jparser_t *ps, const char *msg) {
    if (ps->err && !ps->err[0]) snprintf(ps->err, ps->errlen, "JSON: %s", msg);
}

static void jws(jparser_t *ps) {
    while (ps->p < ps->end && (*ps->p == ' ' || *ps->p == '\t' || *ps->p == '\n' || *ps->p == '\r')) ps->p++;
}

static void put_utf8(char **o, unsigned cp) {
    char *q = *o;
    if (cp < 0x80) {
        *q++ = (char)cp;
    } else if (cp < 0x800) {
        *q++ = (char)(0xC0 | (cp >> 6)), *q++ = (char)(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        *q++ = (char)(0xE0 | (cp >> 12)), *q++ = (char)(0x80 | ((cp >> 6) & 0x3F));
        *q++ = (char)(0x80 | (cp & 0x3F));
    } else {
        *q++ = (char)(0xF0 | (cp >> 18)), *q++ = (char)(0x80 | ((cp >> 12) & 0x3F));
        *q++ = (char)(0x80 | ((cp >> 6) & 0x3F)), *q++ = (char)(0x80 | (cp & 0x3F));
    }
    *o = q;
}

static int hex4(const char *p, unsigned *v) {
    *v = 0;
    for (int i = 0; i < 4; i++) {
        char c = p[i];
        *v <<= 4;
        if (c >= '0' && c <= '9') *v |= (unsigned)(c - '0');
        else if (c >= 'a' && c <= 'f') *v |= (unsigned)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') *v |= (unsigned)(c - 'A' + 10);
        else return -1;
    }
    return 0;
}

static char *jstring(jparser_t *ps) {
    if (ps->p >= ps->end || *ps->p != '"') {
        jerr(ps, "expected string");
        return NULL;
    }
    ps->p++;
    const char *s = ps->p;
    size_t max = 0;
    while (s < ps->end && *s != '"') {
        if (*s == '\\') s++;
        s++, max++;
    }
    char *out = (char *)malloc(max * 4 + 1), *o = out;
    if (!out) return NULL;
    while (ps->p < ps->end && *ps->p != '"') {
        unsigned char c = (unsigned char)*ps->p++;
        if (c < 0x20) {
            jerr(ps, "control character in string");
            free(out);
            return NULL;
        }
        if (c != '\\') {
            *o++ = (char)c;
            continue;
        }
        if (ps->p >= ps->end) break;
        char e = *ps->p++;
        switch (e) {
        case '"': *o++ = '"'; break;
        case '\\': *o++ = '\\'; break;
        case '/': *o++ = '/'; break;
        case 'b': *o++ = '\b'; break;
        case 'f': *o++ = '\f'; break;
        case 'n': *o++ = '\n'; break;
        case 'r': *o++ = '\r'; break;
        case 't': *o++ = '\t'; break;
        case 'u': {
            unsigned cp, lo;
            if (ps->end - ps->p < 4 || hex4(ps->p, &cp)) goto bad;
            ps->p += 4;
            if (cp >= 0xD800 && cp < 0xDC00) {
                if (ps->end - ps->p < 6 || ps->p[0] != '\\' || ps->p[1] != 'u' || hex4(ps->p + 2, &lo) ||
                    lo < 0xDC00 || lo > 0xDFFF)
                    goto bad;
                ps->p += 6;
                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
            } else if (cp >= 0xDC00 && cp < 0xE000) {
                goto bad;
            }
            if (cp == 0) goto bad; /* embedded NUL would truncate C strings */
            put_utf8(&o, cp);
            break;
        }
        default:
            goto bad;
        }
    }
    if (ps->p >= ps->end) {
        jerr(ps, "unterminated string");
        free(out);
        return NULL;
    }
    ps->p++;
    *o = 0;
    return out;
bad:
    jerr(ps, "bad escape");
    free(out);
    return NULL;
}

static u50_json_t *jvalue(jparser_t *ps);

static u50_json_t *jnumber(jparser_t *ps) {
    const char *s = ps->p;
    int is_int = 1;
    if (ps->p < ps->end && *ps->p == '-') ps->p++;
    if (ps->p >= ps->end || !(*ps->p >= '0' && *ps->p <= '9')) {
        jerr(ps, "bad number");
        return NULL;
    }
    if (*ps->p == '0') ps->p++;
    else
        while (ps->p < ps->end && *ps->p >= '0' && *ps->p <= '9') ps->p++;
    if (ps->p < ps->end && *ps->p == '.') {
        is_int = 0, ps->p++;
        if (ps->p >= ps->end || !(*ps->p >= '0' && *ps->p <= '9')) {
            jerr(ps, "bad number");
            return NULL;
        }
        while (ps->p < ps->end && *ps->p >= '0' && *ps->p <= '9') ps->p++;
    }
    if (ps->p < ps->end && (*ps->p == 'e' || *ps->p == 'E')) {
        is_int = 0, ps->p++;
        if (ps->p < ps->end && (*ps->p == '+' || *ps->p == '-')) ps->p++;
        if (ps->p >= ps->end || !(*ps->p >= '0' && *ps->p <= '9')) {
            jerr(ps, "bad number");
            return NULL;
        }
        while (ps->p < ps->end && *ps->p >= '0' && *ps->p <= '9') ps->p++;
    }
    char tmp[64];
    size_t l = (size_t)(ps->p - s);
    if (l >= sizeof(tmp)) {
        jerr(ps, "number too long");
        return NULL;
    }
    memcpy(tmp, s, l);
    tmp[l] = 0;
    u50_json_t *j = jnew(U50_J_NUM);
    if (!j) return NULL;
    j->num = strtod(tmp, NULL);
    if (is_int) {
        char *e;
        long long v = strtoll(tmp, &e, 10);
        if (*e == 0 && (double)v == j->num) j->is_int = 1, j->i = v;
    }
    return j;
}

static u50_json_t *jcontainer(jparser_t *ps, int obj) {
    u50_json_t *c = jnew(obj ? U50_J_OBJ : U50_J_ARR);
    if (!c) return NULL;
    ps->p++;
    if (++ps->depth > U50_JSON_MAX_DEPTH) {
        jerr(ps, "nesting too deep");
        goto fail;
    }
    jws(ps);
    if (ps->p < ps->end && *ps->p == (obj ? '}' : ']')) {
        ps->p++;
        ps->depth--;
        return c;
    }
    for (;;) {
        char *key = NULL;
        jws(ps);
        if (obj) {
            key = jstring(ps);
            if (!key) goto fail;
            if (u50_jget(c, key)) {
                jerr(ps, "duplicate key");
                free(key);
                goto fail;
            }
            jws(ps);
            if (ps->p >= ps->end || *ps->p != ':') {
                jerr(ps, "expected ':'");
                free(key);
                goto fail;
            }
            ps->p++;
        }
        u50_json_t *v = jvalue(ps);
        if (!v) {
            free(key);
            goto fail;
        }
        jgrow(c);
        if (obj) c->keys[c->n] = key;
        c->items[c->n++] = v;
        jws(ps);
        if (ps->p < ps->end && *ps->p == ',') {
            ps->p++;
            continue;
        }
        if (ps->p < ps->end && *ps->p == (obj ? '}' : ']')) {
            ps->p++;
            ps->depth--;
            return c;
        }
        jerr(ps, obj ? "expected ',' or '}'" : "expected ',' or ']'");
        goto fail;
    }
fail:
    u50_json_free(c);
    return NULL;
}

static int jlit(jparser_t *ps, const char *lit) {
    size_t l = strlen(lit);
    if ((size_t)(ps->end - ps->p) >= l && memcmp(ps->p, lit, l) == 0) {
        ps->p += l;
        return 1;
    }
    return 0;
}

static u50_json_t *jvalue(jparser_t *ps) {
    jws(ps);
    if (ps->p >= ps->end) {
        jerr(ps, "unexpected end");
        return NULL;
    }
    char c = *ps->p;
    if (c == '{') return jcontainer(ps, 1);
    if (c == '[') return jcontainer(ps, 0);
    if (c == '"') {
        char *s = jstring(ps);
        if (!s) return NULL;
        u50_json_t *j = jnew(U50_J_STR);
        if (!j) {
            free(s);
            return NULL;
        }
        j->s = s;
        return j;
    }
    if (jlit(ps, "true")) return u50_jbool(1);
    if (jlit(ps, "false")) return u50_jbool(0);
    if (jlit(ps, "null")) return u50_jnull();
    return jnumber(ps);
}

u50_json_t *u50_json_parse(const char *text, size_t len, char *err, size_t errlen) {
    jparser_t ps = {text, text + len, err, errlen, 0};
    if (err && errlen) err[0] = 0;
    u50_json_t *j = jvalue(&ps);
    if (!j) return NULL;
    jws(&ps);
    if (ps.p != ps.end) {
        jerr(&ps, "trailing data");
        u50_json_free(j);
        return NULL;
    }
    return j;
}

u50_json_t *u50_json_parse_file(const char *path, char *err, size_t errlen) {
    uint8_t *data;
    size_t len;
    if (u50_read_file(path, &data, &len) != U50_OK) {
        if (err && errlen) snprintf(err, errlen, "cannot read %s", path);
        return NULL;
    }
    u50_json_t *j = u50_json_parse((const char *)data, len, err, errlen);
    free(data);
    return j;
}

/* ---------------- writer ---------------- */
typedef struct {
    char *b;
    size_t n, cap;
} jbuf_t;

static void jb_put(jbuf_t *b, const char *s, size_t l) {
    if (b->n + l + 1 > b->cap) {
        size_t cap = b->cap ? b->cap : 1024;
        while (b->n + l + 1 > cap) cap *= 2;
        char *nb = (char *)realloc(b->b, cap);
        if (!nb) abort();
        b->b = nb, b->cap = cap;
    }
    memcpy(b->b + b->n, s, l);
    b->n += l;
    b->b[b->n] = 0;
}
static void jb_puts(jbuf_t *b, const char *s) { jb_put(b, s, strlen(s)); }

static void jb_str(jbuf_t *b, const char *s) {
    jb_put(b, "\"", 1);
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        char tmp[8];
        switch (*p) {
        case '"': jb_puts(b, "\\\""); break;
        case '\\': jb_puts(b, "\\\\"); break;
        case '\n': jb_puts(b, "\\n"); break;
        case '\r': jb_puts(b, "\\r"); break;
        case '\t': jb_puts(b, "\\t"); break;
        default:
            if (*p < 0x20 || *p == 0x7F) {
                snprintf(tmp, sizeof(tmp), "\\u%04x", *p);
                jb_puts(b, tmp);
            } else {
                jb_put(b, (const char *)p, 1);
            }
        }
    }
    jb_put(b, "\"", 1);
}

static void jb_indent(jbuf_t *b, int indent, int level) {
    if (indent <= 0) return;
    jb_put(b, "\n", 1);
    for (int i = 0; i < indent * level; i++) jb_put(b, " ", 1);
}

static void jdump(jbuf_t *b, const u50_json_t *j, int indent, int level) {
    char tmp[64];
    switch (j->type) {
    case U50_J_NULL: jb_puts(b, "null"); break;
    case U50_J_BOOL: jb_puts(b, j->b ? "true" : "false"); break;
    case U50_J_NUM:
        if (j->is_int) snprintf(tmp, sizeof(tmp), "%lld", (long long)j->i);
        else snprintf(tmp, sizeof(tmp), "%.17g", j->num);
        jb_puts(b, tmp);
        break;
    case U50_J_STR: jb_str(b, j->s); break;
    case U50_J_ARR:
    case U50_J_OBJ:
        jb_put(b, j->type == U50_J_OBJ ? "{" : "[", 1);
        for (size_t i = 0; i < j->n; i++) {
            if (i) jb_put(b, ",", 1);
            jb_indent(b, indent, level + 1);
            if (j->type == U50_J_OBJ) {
                jb_str(b, j->keys[i]);
                jb_puts(b, indent > 0 ? ": " : ":");
            }
            jdump(b, j->items[i], indent, level + 1);
        }
        if (j->n) jb_indent(b, indent, level);
        jb_put(b, j->type == U50_J_OBJ ? "}" : "]", 1);
        break;
    }
}

char *u50_json_dump(const u50_json_t *j, int indent) {
    jbuf_t b = {NULL, 0, 0};
    jdump(&b, j, indent, 0);
    return b.b;
}
