/* LNX-T13: the host's half of the exchange of u50_handoff.h (rules and round there). */
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cacheflex_memmap.h"
#include "u50_host.h"
#include "u50_internal.h"

#define GPA(off) (CF_MM_HOST_SHARED_BASE + (uint64_t)(off))

_Static_assert(sizeof(u50_ho_block_t) == 2 * U50_HO_LINE, "a control block is two cache lines");
_Static_assert(U50_HO_END <= CF_MM_HOST_SHARED_SIZE, "the exchange area lies inside HOST_SHARED");

static void fail(u50_handoff_t *h, const char *fmt, ...) {
    va_list ap;
    if (h->failed) return;
    h->failed = 1;
    va_start(ap, fmt);
    vsnprintf(h->detail, sizeof(h->detail), fmt, ap);
    va_end(ap);
}

/* splitmix64: data of (seed, what); `what` is a round number or, above them, an area */
static void fill(uint8_t *p, size_t n, uint64_t seed, uint64_t what) {
    uint64_t s = seed ^ (what + 1) * 0xD1342543DE82EF95ull;
    for (size_t i = 0; i < n; i += 8) {
        uint64_t z = (s += 0x9E3779B97F4A7C15ull);
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
        z ^= z >> 31;
        memcpy(p + i, &z, 8);
    }
}
enum { AREA_H2G = 100, AREA_G2H, AREA_GUARD };

static int publish(u50_handoff_t *h, const u50_ho_io_t *io, uint32_t state, uint32_t round, const char *h2g_sha_hex) {
    u50_ho_block_t b;
    memset(&b, 0, sizeof(b));
    b.magic = U50_HO_HOST_MAGIC, b.version = U50_HO_VERSION;
    b.state = state, b.round = round, b.rounds = h->rounds;
    b.bytes = round ? u50_ho_bytes(round) : 0;
    for (int i = 0; h2g_sha_hex && i < 32; i++) {
        unsigned v = 0;
        sscanf(h2g_sha_hex + 2 * i, "%2x", &v);
        b.h2g_sha[i] = (uint8_t)v;
    }
    b.sum = u50_ho_sum(&b);
    return io->write(io->ctx, GPA(U50_HO_HOST_CTL), &b, sizeof(b), "handoff_control");
}

int u50_handoff_init(u50_handoff_t *h, uint32_t rounds, uint64_t seed) {
    memset(h, 0, sizeof(*h));
    if (!rounds || rounds > U50_HO_ROUNDS_MAX) return U50_E_INVAL;
    h->rounds = rounds;
    h->seed = seed;
    h->h2g = (uint8_t *)malloc(U50_HO_WINDOW);
    h->g2h = (uint8_t *)malloc(U50_HO_WINDOW);
    if (!h->h2g || !h->g2h) {
        u50_handoff_free(h);
        return U50_E_NOMEM;
    }
    return U50_OK;
}

void u50_handoff_free(u50_handoff_t *h) {
    free(h->h2g);
    free(h->g2h);
    h->h2g = h->g2h = NULL;
}

int u50_handoff_prepare(u50_handoff_t *h, const u50_ho_io_t *io) {
    uint8_t page[U50_HO_PAGE];
    int rc;
    while (!h->seed) h->seed = u50_now_ns() * 0x9E3779B97F4A7C15ull ^ (uint64_t)time(NULL) << 20 ^ (uint64_t)getpid();
    h->round = 1, h->state = U50_HO_OFFER;
    memset(page, 0, sizeof(page));
    if ((rc = io->write(io->ctx, GPA(U50_HO_GUEST_CTL), page, sizeof(page), "handoff_init")) ||
        (rc = io->write(io->ctx, GPA(U50_HO_HOST_CTL), page, sizeof(page), "handoff_init")))
        return rc;
    fill(h->h2g, U50_HO_WINDOW, h->seed, AREA_H2G);
    fill(h->g2h, U50_HO_WINDOW, h->seed, AREA_G2H);
    if ((rc = io->write(io->ctx, GPA(U50_HO_H2G), h->h2g, U50_HO_WINDOW, "handoff_init")) ||
        (rc = io->write(io->ctx, GPA(U50_HO_G2H), h->g2h, U50_HO_WINDOW, "handoff_init")))
        return rc;
    for (uint32_t i = 0; i < U50_HO_GUARDS; i++) {
        fill(page, sizeof(page), h->seed, AREA_GUARD + i);
        if ((rc = io->write(io->ctx, GPA(u50_ho_guard(i)), page, sizeof(page), "handoff_init"))) return rc;
    }
    if ((rc = publish(h, io, U50_HO_READY, 0, NULL))) return rc;
    h->prepared = 1;
    return U50_OK;
}

static const char *state_name(uint32_t s) {
    return s == U50_HO_OFFER ? "OFFER" : s == U50_HO_REPLY ? "REPLY" : s == U50_HO_BYE ? "BYE" : "another state";
}

/* the guest offered H2G: new data for this round */
static int send(u50_handoff_t *h, const u50_ho_io_t *io) {
    u50_ho_round_t *r = &h->log[h->nlog++];
    r->round = h->round;
    r->bytes = u50_ho_bytes(h->round);
    r->warm = u50_ho_warm(h->round);
    fill(h->h2g, r->bytes, h->seed, h->round);
    u50_sha256_hex(h->h2g, r->bytes, r->h2g_sha);
    int rc = io->write(io->ctx, GPA(U50_HO_H2G), h->h2g, r->bytes, "handoff_h2g");
    if (!rc) rc = publish(h, io, U50_HO_DATA, h->round, r->h2g_sha);
    h->state = U50_HO_REPLY;
    return rc;
}

static int receive(u50_handoff_t *h, const u50_ho_io_t *io, const u50_ho_block_t *g) {
    u50_ho_round_t *r = &h->log[h->nlog - 1];
    r->stale = g->stale;
    u50_hex(g->h2g_sha, 32, r->guest_h2g_sha);
    u50_hex(g->g2h_sha, 32, r->guest_g2h_sha);
    int rc = io->read(io->ctx, GPA(U50_HO_G2H), h->g2h, r->bytes, "handoff_g2h");
    if (rc) return rc;
    u50_sha256_hex(h->g2h, r->bytes, r->g2h_sha);
    r->reply_matches = 1;
    for (uint32_t i = 0; i < r->bytes / 4 && r->reply_matches; i++)
        r->reply_matches = u50_rd32le(h->g2h + 4 * i) == u50_ho_reply(u50_rd32le(h->h2g + 4 * i), i, r->round);
    if (strcmp(r->guest_h2g_sha, r->h2g_sha) != 0)
        fail(h, "round %u: the guest hashed other data than the host wrote", r->round);
    else if (strcmp(r->guest_g2h_sha, r->g2h_sha) != 0)
        fail(h, "round %u: the host read other data than the guest hashed", r->round);
    else if (!r->reply_matches)
        fail(h, "round %u: the reply is not the one of this round's data", r->round);
    if (h->failed) return U50_OK;
    h->done = r->round;
    if ((rc = publish(h, io, U50_HO_ACK, r->round, NULL))) return rc;
    h->state = h->round == h->rounds ? U50_HO_BYE : U50_HO_OFFER;
    if (h->round < h->rounds) h->round++;
    return U50_OK;
}

int u50_handoff_poll(u50_handoff_t *h, const u50_ho_io_t *io) {
    u50_ho_block_t g;
    if (!h->prepared || h->failed || h->bye) return U50_OK;
    int rc = io->read(io->ctx, GPA(U50_HO_GUEST_CTL), &g, sizeof(g), NULL);
    if (rc) goto out;
    /* nothing yet, or a block that is only half there: look again at the next poll */
    if (g.magic != U50_HO_GUEST_MAGIC || g.sum != u50_ho_sum(&g)) return U50_OK;
    if (g.version != U50_HO_VERSION) fail(h, "the guest speaks version %u of the exchange, not %u", g.version, U50_HO_VERSION);
    else if (g.state == U50_HO_GUEST_FAIL) fail(h, "the guest gave up in round %u", g.round);
    else if (h->state == U50_HO_REPLY && g.state == U50_HO_OFFER && g.round == h->round) return U50_OK; /* at work */
    else if (h->state == U50_HO_OFFER && g.state == U50_HO_REPLY && g.round + 1 == h->round) return U50_OK;
    else if (h->state == U50_HO_BYE && g.state == U50_HO_REPLY && g.round == h->round) return U50_OK;
    else if (g.state != h->state || g.round != h->round || g.bytes != u50_ho_bytes(h->round))
        fail(h, "expected %s of round %u, the guest published %s of round %u with %u bytes", state_name(h->state), h->round,
             state_name(g.state), g.round, g.bytes);
    else if (g.state == U50_HO_BYE) h->bye = 1;
    else rc = g.state == U50_HO_OFFER ? send(h, io) : receive(h, io, &g);
    if (h->failed && !rc) rc = publish(h, io, U50_HO_ABORT, h->round, NULL);
out:
    if (rc) fail(h, "round %u: transfer failed: %s", h->round, u50_errname(rc));
    return rc;
}

int u50_handoff_finish(u50_handoff_t *h, const u50_ho_io_t *io) {
    uint8_t want[U50_HO_PAGE], got[U50_HO_PAGE];
    uint32_t warm = 0, stale = 0;
    int rc = u50_handoff_poll(h, io); /* what the guest published last */
    if (!h->prepared) return U50_E_STATE;
    if (!h->bye) fail(h, "the guest stopped after %u of %u rounds", h->done, h->rounds);
    h->guards_intact = 1;
    for (uint32_t i = 0; i < U50_HO_GUARDS && !rc; i++) {
        fill(want, sizeof(want), h->seed, AREA_GUARD + i);
        if ((rc = io->read(io->ctx, GPA(u50_ho_guard(i)), got, sizeof(got), "handoff_guard"))) break;
        if (memcmp(want, got, sizeof(got)) != 0) {
            h->guards_intact = 0;
            fail(h, "the guard page at 0x%llx changed during the run", (unsigned long long)GPA(u50_ho_guard(i)));
        }
    }
    if (rc) {
        h->guards_intact = 0;
        fail(h, "the guard pages could not be read: %s", u50_errname(rc));
    }
    /* a cold cache would make every round pass without any discard: the warm rounds must have been warm */
    for (uint32_t i = 0; i < h->done; i++)
        if (h->log[i].warm && h->log[i].bytes <= 0x10000) warm++, stale += h->log[i].stale;
    if (warm && !stale) fail(h, "no line of a warm round still read as the old data: the caches were not tested");
    return rc;
}

int u50_handoff_ok(const u50_handoff_t *h) {
    return h->prepared && !h->failed && h->bye && h->guards_intact && h->done == h->rounds;
}
