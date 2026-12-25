/*
 * crt0.S - bare-metal RV64 startup, trap entry and M->U transition (FW-001..008).
 *
 * _start (hart 0 only): mtvec = cf_trap_entry, mstatus.FS = mstatus.VS = Initial, fcsr = 0 (RNE),
 * mcounteren = CY|TM|IR (user rdcycle/rdinstret; also scounteren when misa.S is set: with S-mode both
 * registers gate U-mode counter reads and scounteren has no reset value), gp, boot stack, BSS zeroing, PMP entry 0 opening
 * all memory to U-mode (skipped when PMP is absent), then cf_fw_main() in M-mode.
 *
 * Trap stacks: while the hart runs U-mode code, mscratch holds the top of the monitor trap stack;
 * while it runs M-mode code mscratch is 0 and traps (probes, guarded privileged ops, ecall from M)
 * push their frame on the current stack.  The frame saves mstatus so nested M-mode traps never
 * corrupt MPP of an outer trap.
 */
#include "monitor_abi.h"

#define MSTATUS_MPP_MASK (3 << 11)
#define MSTATUS_MPIE (1 << 7)
#define MSTATUS_FS_INITIAL (1 << 13)
#define MSTATUS_VS_INITIAL (1 << 9)

#define TF_X(n) ((n) * 8)
#define TF_MEPC (32 * 8)
#define TF_MSTATUS (33 * 8)
#define TF_MCAUSE (34 * 8)
#define TF_MTVAL (35 * 8)
#define TF_SIZE (36 * 8)

  .section .text.init, "ax", @progbits
  .globl _start
_start:
  csrr t0, mhartid
  bnez t0, .Lpark
  la t0, cf_trap_entry
  csrw mtvec, t0
  csrw mscratch, zero
  csrw mie, zero
  li t0, MSTATUS_FS_INITIAL | MSTATUS_VS_INITIAL
  csrs mstatus, t0
  csrw fcsr, zero
  li t0, 7
  csrw mcounteren, t0
  csrr t1, misa
  srli t1, t1, 18 /* misa.S */
  andi t1, t1, 1
  beqz t1, 1f
  csrw scounteren, t0
1:
  .option push
  .option norelax
  la gp, __global_pointer$
  .option pop
  la sp, __boot_stack_top
  la t0, __bss_start
  la t1, __bss_end
1:
  bgeu t0, t1, 2f
  sd zero, 0(t0)
  addi t0, t0, 8
  j 1b
2:
  /* PMP entry 0: NAPOT over the whole address space, RWX for U-mode.  A core without PMP traps on
   * the first write; the temporary mtvec makes that trap resume at 3f. */
  la t0, 3f
  csrw mtvec, t0
  li t0, -1
  csrw pmpaddr0, t0
  li t0, 0x1f
  csrw pmpcfg0, t0
  .balign 4
3:
  la t0, cf_trap_entry
  csrw mtvec, t0
  call cf_fw_main
.Lpark:
  wfi
  j .Lpark

/* void cf_enter_user(uintptr_t entry, uintptr_t user_sp, uintptr_t trap_stack_top) */
  .globl cf_enter_user
cf_enter_user:
  csrw mepc, a0
  csrw mscratch, a2
  li t0, MSTATUS_MPP_MASK | MSTATUS_MPIE
  csrc mstatus, t0
  mv sp, a1
  mret

/* First U-mode instruction: run main(), then exit through the monitor with its return value. */
  .section .text.user_start, "ax", @progbits
  .globl cf_user_start
cf_user_start:
  .option push
  .option norelax
  la gp, __global_pointer$
  .option pop
  call main
  li a7, CF_MCALL_EXIT
  ecall
4:
  j 4b

  .section .text.trap, "ax", @progbits
  .balign 4
  .globl cf_trap_entry
cf_trap_entry:
  csrrw sp, mscratch, sp
  beqz sp, .Lfrom_m
  /* from U-mode: sp = monitor trap stack top, mscratch = interrupted sp */
  addi sp, sp, -TF_SIZE
  sd t0, TF_X(5)(sp)
  csrrw t0, mscratch, zero
  sd t0, TF_X(2)(sp)
  j .Lsave
.Lfrom_m:
  /* from M-mode: restore sp (mscratch stays 0) and push the frame on the current stack */
  csrrw sp, mscratch, sp
  addi sp, sp, -TF_SIZE
  sd t0, TF_X(5)(sp)
  addi t0, sp, TF_SIZE
  sd t0, TF_X(2)(sp)
.Lsave:
  sd x1, TF_X(1)(sp)
  sd x3, TF_X(3)(sp)
  sd x4, TF_X(4)(sp)
  sd x6, TF_X(6)(sp)
  sd x7, TF_X(7)(sp)
  sd x8, TF_X(8)(sp)
  sd x9, TF_X(9)(sp)
  sd x10, TF_X(10)(sp)
  sd x11, TF_X(11)(sp)
  sd x12, TF_X(12)(sp)
  sd x13, TF_X(13)(sp)
  sd x14, TF_X(14)(sp)
  sd x15, TF_X(15)(sp)
  sd x16, TF_X(16)(sp)
  sd x17, TF_X(17)(sp)
  sd x18, TF_X(18)(sp)
  sd x19, TF_X(19)(sp)
  sd x20, TF_X(20)(sp)
  sd x21, TF_X(21)(sp)
  sd x22, TF_X(22)(sp)
  sd x23, TF_X(23)(sp)
  sd x24, TF_X(24)(sp)
  sd x25, TF_X(25)(sp)
  sd x26, TF_X(26)(sp)
  sd x27, TF_X(27)(sp)
  sd x28, TF_X(28)(sp)
  sd x29, TF_X(29)(sp)
  sd x30, TF_X(30)(sp)
  sd x31, TF_X(31)(sp)
  csrr t0, mepc
  sd t0, TF_MEPC(sp)
  csrr t0, mstatus
  sd t0, TF_MSTATUS(sp)
  csrr t0, mcause
  sd t0, TF_MCAUSE(sp)
  csrr t0, mtval
  sd t0, TF_MTVAL(sp)
  .option push
  .option norelax
  la gp, __global_pointer$
  .option pop
  mv a0, sp
  call cf_trap_handler
  ld t0, TF_MEPC(sp)
  csrw mepc, t0
  ld t0, TF_MSTATUS(sp)
  csrw mstatus, t0
  srli t0, t0, 11
  andi t0, t0, 3
  li t1, 3
  beq t0, t1, .Lrestore
  /* returning below M-mode: next trap from there uses the monitor trap stack again */
  addi t0, sp, TF_SIZE
  csrw mscratch, t0
.Lrestore:
  ld x1, TF_X(1)(sp)
  ld x3, TF_X(3)(sp)
  ld x4, TF_X(4)(sp)
  ld x5, TF_X(5)(sp)
  ld x6, TF_X(6)(sp)
  ld x7, TF_X(7)(sp)
  ld x8, TF_X(8)(sp)
  ld x9, TF_X(9)(sp)
  ld x10, TF_X(10)(sp)
  ld x11, TF_X(11)(sp)
  ld x12, TF_X(12)(sp)
  ld x13, TF_X(13)(sp)
  ld x14, TF_X(14)(sp)
  ld x15, TF_X(15)(sp)
  ld x16, TF_X(16)(sp)
  ld x17, TF_X(17)(sp)
  ld x18, TF_X(18)(sp)
  ld x19, TF_X(19)(sp)
  ld x20, TF_X(20)(sp)
  ld x21, TF_X(21)(sp)
  ld x22, TF_X(22)(sp)
  ld x23, TF_X(23)(sp)
  ld x24, TF_X(24)(sp)
  ld x25, TF_X(25)(sp)
  ld x26, TF_X(26)(sp)
  ld x27, TF_X(27)(sp)
  ld x28, TF_X(28)(sp)
  ld x29, TF_X(29)(sp)
  ld x30, TF_X(30)(sp)
  ld x31, TF_X(31)(sp)
  ld sp, TF_X(2)(sp)
  mret
