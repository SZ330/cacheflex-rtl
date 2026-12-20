// Phase-1 BL qualification: main() for generated tests (gen_tests.py).
// Build with -DP1_TEST=<name> -DP1_TEST_ID=<n>; links <name>_gen.c.
#include "p1_rt.h"

#define P1_CAT2(a, b) a##b
#define P1_CAT(a, b) P1_CAT2(a, b)
#define P1_STR2(a) #a
#define P1_STR(a) P1_STR2(a)

void P1_CAT(P1_TEST, _run)(void);
#ifdef P1_HAS_STRESS
void vmem_stress(void);
#endif

int main(void) {
  p1_out_init(P1_TEST_ID);
  p1_trap_reset();  // vector cases record (rather than die on) any trap
  // Establish a legal vtype before the first whole-register load.
  __asm__ volatile("vsetivli zero, 1, e8, m1, ta, ma" ::: "memory");
  p1_printf("[p1] " P1_STR(P1_TEST) " VLEN=%d vlenb=%lu start\n", VLEN_BITS, p1_csrr(vlenb));
  uint64_t c0 = p1_rdcycle();
  P1_CAT(P1_TEST, _run)();
#ifdef P1_HAS_STRESS
  vmem_stress();
#endif
  p1_printf("[p1] " P1_STR(P1_TEST) " body cycles=%lu traps=%lu\n", p1_rdcycle() - c0,
            p1_trap.count);
  return p1_finish(P1_STR(P1_TEST));
}
