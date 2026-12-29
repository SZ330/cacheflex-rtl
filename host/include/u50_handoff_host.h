/* The host's half of the exchange of u50_handoff.h.  It touches guest memory only through u50_ho_io_t, so
 * that the board tool, the unit tests and a simulated memory can all run the same code. */
#ifndef U50_HANDOFF_HOST_H
#define U50_HANDOFF_HOST_H

#include <stddef.h>
#include <stdint.h>

#include "u50_handoff.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct u50_ho_io {
    void *ctx;
    /* DMA between host memory and guest HBM; 0 or U50_E_*.  reason NULL: a poll, not worth a log line. */
    int (*read)(void *ctx, uint64_t gpa, void *dst, size_t n, const char *reason);
    int (*write)(void *ctx, uint64_t gpa, const void *src, size_t n, const char *reason);
} u50_ho_io_t;

typedef struct u50_ho_round {
    uint32_t round, bytes, stale;
    int warm, reply_matches;
    char h2g_sha[65], guest_h2g_sha[65], g2h_sha[65], guest_g2h_sha[65];
} u50_ho_round_t;

typedef struct u50_handoff {
    uint32_t rounds; /* wanted, 1 .. U50_HO_ROUNDS_MAX */
    uint64_t seed;   /* of the data; 0: a new one per run, because HBM keeps old data over a reset */
    /* progress and outcome */
    uint32_t round, state, done, nlog;
    int prepared, bye, guards_intact, failed;
    char detail[200]; /* the first thing that went wrong */
    u50_ho_round_t log[U50_HO_ROUNDS_MAX];
    uint8_t *h2g, *g2h; /* windows as the host wrote / read them */
} u50_handoff_t;

int u50_handoff_init(u50_handoff_t *h, uint32_t rounds, uint64_t seed);
int u50_handoff_prepare(u50_handoff_t *h, const u50_ho_io_t *io); /* before START: writes every byte of the area */
int u50_handoff_poll(u50_handoff_t *h, const u50_ho_io_t *io);    /* while the guest runs; never waits */
int u50_handoff_finish(u50_handoff_t *h, const u50_ho_io_t *io);  /* after the guest stopped: guard pages, verdict */
int u50_handoff_ok(const u50_handoff_t *h);
void u50_handoff_free(u50_handoff_t *h);

#ifdef __cplusplus
}
#endif

#endif /* U50_HANDOFF_HOST_H */
