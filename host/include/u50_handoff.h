/* LNX-T13: host <-> Linux guest exchange through the reserved HOST_SHARED region.
 *
 * Shared by the host library, the scripted mock guest, the test-only kernel module
 * (linux/rvv/hostshm) and the guest program (linux/rvv/src/cf_handoff_test.c).
 *
 * Host DMA into guest HBM is not coherent with the guest caches (ISA_ABI_SPEC section 5), so
 * every range has ONE writer: the host writes HOST_CTL, H2G and the guard pages, the guest writes
 * GUEST_CTL and G2H.  The guest cleans what it wrote before it hands it over, and discards its
 * copies of what the host wrote before it reads it.  The only cache operation of this SoC writes
 * a dirty line back and then drops it, so a guest that dirtied a host range would overwrite the
 * host's data: the kernel module refuses such writes.
 *
 * One round (round = 1..rounds):
 *   guest  [warm rounds] reads H2G, so that its caches hold the OLD data; publishes OFFER
 *   host   writes new data to H2G by DMA, publishes DATA with its SHA-256
 *   guest  counts the lines of H2G that still read as the old data, discards its copies, hashes
 *          H2G, writes reply(H2G) to G2H through its caches, cleans it, publishes REPLY with both hashes
 *   host   reads G2H by DMA, checks both hashes and the reply itself, publishes ACK
 * After the last ACK the guest publishes BYE.
 */
#ifndef U50_HANDOFF_H
#define U50_HANDOFF_H

#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdint.h>
#endif

/* Offsets from CF_MM_HOST_SHARED_BASE.  The first page is left alone: the RTL harness of the
 * mailbox boot keeps its tohost / fromhost words there. */
#define U50_HO_HOST_CTL 0x001000u
#define U50_HO_GUEST_CTL 0x002000u
#define U50_HO_H2G 0x100000u
#define U50_HO_G2H 0x300000u
#define U50_HO_WINDOW 0x100000u
#define U50_HO_PAGE 0x1000u
#define U50_HO_LINE 64u
#define U50_HO_END (U50_HO_G2H + U50_HO_WINDOW + U50_HO_PAGE)

/* Guard pages around both windows: written by the host before START, by nobody after that. */
#define U50_HO_GUARDS 4u
static inline uint32_t u50_ho_guard(uint32_t i) {
    return (i & 2u ? U50_HO_G2H : U50_HO_H2G) + (i & 1u ? U50_HO_WINDOW : 0u - U50_HO_PAGE);
}

#define U50_HO_VERSION 1u
#define U50_HO_HOST_MAGIC 0x48484643u  /* "CFHH" */
#define U50_HO_GUEST_MAGIC 0x47484643u /* "CFHG" */

#define U50_HO_READY 1u /* host: areas initialised, round 0 */
#define U50_HO_DATA 2u
#define U50_HO_ACK 3u
#define U50_HO_ABORT 4u
#define U50_HO_OFFER 5u /* guest */
#define U50_HO_REPLY 6u
#define U50_HO_BYE 7u
#define U50_HO_GUEST_FAIL 8u

#define U50_HO_ROUNDS_MAX 16u

/* A control block is two cache lines; `sum` tells a block that is only half there. */
typedef struct u50_ho_block {
    uint32_t magic, version, state, round, rounds, bytes;
    uint32_t stale; /* guest REPLY: lines of H2G that still read as the old data before the discard */
    uint32_t sum;   /* u50_ho_sum over the block with sum = 0 */
    uint8_t h2g_sha[32], g2h_sha[32], pad[32];
} u50_ho_block_t;

static inline uint32_t u50_ho_sum(const u50_ho_block_t *b) {
    const uint8_t *p = (const uint8_t *)b;
    uint32_t h = 2166136261u, i;
    for (i = 0; i < sizeof(*b); i++) h = (h ^ (i >= 28 && i < 32 ? 0u : p[i])) * 16777619u; /* FNV-1a */
    return h;
}

/* Sizes of the rounds: cold and warm caches, more than the 512 KiB L2, a single page. */
static inline uint32_t u50_ho_bytes(uint32_t round) {
    switch (round & 3u) {
    case 3: return U50_HO_WINDOW;
    case 0: return U50_HO_PAGE;
    default: return 0x10000u;
    }
}
static inline int u50_ho_warm(uint32_t round) { return (round & 3u) != 1u; }

/* What the guest answers: every word depends on the word received, its place and the round. */
static inline uint32_t u50_ho_reply(uint32_t word, uint32_t i, uint32_t round) {
    return (word << 9 | word >> 23) + 0x9E3779B9u * (i + round);
}

#endif /* U50_HANDOFF_H */
