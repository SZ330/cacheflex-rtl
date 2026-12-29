/*
 * What the normal-L2 (Phase-1 BL) RTL does with the CacheFlex management instructions and CSRs: bare metal, seconds.
 *
 * LNX-T16 runs the words of cf_umode_probes.h as a Linux user process, hours into a simulation.  This runs the same
 * words first, one at a time, in U-mode and again in M-mode, and requires mcause = 2 at the word itself with rd
 * unchanged.  The M-mode pass tells why it traps: on this RTL the instructions and CSRs do not exist at all, so the
 * U-mode result is no evidence for the privilege check of a CacheFlex core (ABI-03 needs the CacheFlex RTL).
 *
 * Built by run_umode_cf_trap.sh with the start-up code, console and exit of experiments/phase1_bl_qual/tests/common.
 */
#include "p1_rt.h"
#include "cf_umode_probes.h"

#define SENTINEL 0x5a5a1234c3c3a5a5ul
#define ECALL 0x00000073u

/* {mcause, mepc, mtval, mstatus, a0} at the first trap after entering mode mpp at pc */
void probe(uint64_t pc, uint64_t mpp, uint64_t rec[5]);
__asm__(
	".text\n"
	".align 2\n"
	".globl probe\n"
	"probe:\n"
	"	li	t0, 3 << 11\n"
	"	csrc	mstatus, t0\n"
	"	slli	a1, a1, 11\n"
	"	csrs	mstatus, a1\n"
	"	csrw	mepc, a0\n"
	"	la	t0, 1f\n"
	"	csrrw	t0, mtvec, t0\n"
	"	addi	sp, sp, -32\n"
	"	sd	t0, 0(sp)\n"
	"	sd	a2, 8(sp)\n"
	"	csrw	mscratch, sp\n"
	"	li	a0, 0x5a5a1234c3c3a5a5\n"
	"	li	a1, 0\n"
	"	li	a2, 0\n"
	"	mret\n"
	"	.align 2\n"
	"1:	csrr	sp, mscratch\n"
	"	ld	t1, 8(sp)\n"
	"	csrr	t0, mcause\n"
	"	sd	t0, 0(t1)\n"
	"	csrr	t0, mepc\n"
	"	sd	t0, 8(t1)\n"
	"	csrr	t0, mtval\n"
	"	sd	t0, 16(t1)\n"
	"	csrr	t0, mstatus\n"
	"	sd	t0, 24(t1)\n"
	"	sd	a0, 32(t1)\n"
	"	ld	t0, 0(sp)\n"
	"	csrw	mtvec, t0\n"
	"	addi	sp, sp, 32\n"
	"	ret\n");

static uint32_t code[2 * CF_UMODE_NUM_PROBES + 2] __attribute__((aligned(64)));

int main(void)
{
	static const struct { uint64_t mpp; const char *name; uint64_t ecall; } modes[] = { { 0, "U", 8 }, { 3, "M", 11 } };
	uint64_t r[5], cause[CF_UMODE_NUM_PROBES];
	unsigned m, i;

	p1_csrw(pmpaddr0, ~0ull);	/* U-mode may use all of memory */
	p1_csrw(pmpcfg0, 0x1f);
	for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
		code[2 * i] = cf_umode_probes[i].insn;
		code[2 * i + 1] = ECALL;	/* reached only if the word does not trap */
	}
	code[2 * i] = 0x00100513u;		/* control: li a0, 1; ecall runs in the mode */
	code[2 * i + 1] = ECALL;
	__asm__ volatile("fence.i");

	for (m = 0; m < 2; m++) {
		probe((uint64_t)(uintptr_t)&code[2 * CF_UMODE_NUM_PROBES], modes[m].mpp, r);
		P1_CHECK(r[0] == modes[m].ecall && r[4] == 1 && ((r[3] >> 11) & 3) == modes[m].mpp,
			 "%s-mode control: mcause=%lu mpp=%lu a0=%lx", modes[m].name, r[0], (r[3] >> 11) & 3, r[4]);
		for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
			uint64_t pc = (uint64_t)(uintptr_t)&code[2 * i];

			p1_set_progress(100 * m + i + 1);
			probe(pc, modes[m].mpp, r);
			cause[i] = r[0];
			P1_CHECK(r[0] == 2 && r[1] == pc && r[4] == SENTINEL && ((r[3] >> 11) & 3) == modes[m].mpp,
				 "%s-mode %s: mcause=%lu mepc=%lx (word at %lx) mtval=%lx mstatus=%lx rd=%lx", modes[m].name,
				 cf_umode_probes[i].name, r[0], r[1], pc, r[2], r[3], r[4]);
		}
		/* one line per mode, <word>:<mcause> in table order: the console takes most of the simulated cycles */
		p1_printf("PROBE mode=%s %08x:%lu %08x:%lu %08x:%lu %08x:%lu %08x:%lu %08x:%lu %08x:%lu %08x:%lu %08x:%lu "
			  "%08x:%lu %08x:%lu %08x:%lu %08x:%lu\n", modes[m].name, code[0], cause[0], code[2], cause[1],
			  code[4], cause[2], code[6], cause[3], code[8], cause[4], code[10], cause[5], code[12], cause[6],
			  code[14], cause[7], code[16], cause[8], code[18], cause[9], code[20], cause[10], code[22], cause[11],
			  code[24], cause[12]);
	}
	return p1_finish("umode_cf_trap");
}
