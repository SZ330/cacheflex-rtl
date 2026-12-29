# Trap entries of the S-mode vector-context test (vctx.c): the roles OpenSBI (M) and Linux (S) have on the card.
#
# M: the timer interrupt is forwarded as STIP (OpenSBI's sbi_timer), ecalls from S re-arm it or end the S phase.
# S: a trap from U saves x1..x31/sepc/sstatus into the task (tp = task while in the kernel, sscratch = task while in
#    U, 0 while in S: the arch/riscv/kernel/entry.S convention); a trap from S (timer while cf_vrestore of the
#    first use runs with interrupts on) uses a frame on the kernel stack.
#include "vctx_entry.h"
  .option norvc

  .macro GPRS op, base            # every register but x0, x2 (sp), x4 (tp)
  \op  x1, 8(\base)
  \op  x3, 24(\base)
  \op  x5, 40(\base)
  \op  x6, 48(\base)
  \op  x7, 56(\base)
  \op  x8, 64(\base)
  \op  x9, 72(\base)
  \op  x10, 80(\base)
  \op  x11, 88(\base)
  \op  x12, 96(\base)
  \op  x13, 104(\base)
  \op  x14, 112(\base)
  \op  x15, 120(\base)
  \op  x16, 128(\base)
  \op  x17, 136(\base)
  \op  x18, 144(\base)
  \op  x19, 152(\base)
  \op  x20, 160(\base)
  \op  x21, 168(\base)
  \op  x22, 176(\base)
  \op  x23, 184(\base)
  \op  x24, 192(\base)
  \op  x25, 200(\base)
  \op  x26, 208(\base)
  \op  x27, 216(\base)
  \op  x28, 224(\base)
  \op  x29, 232(\base)
  \op  x30, 240(\base)
  \op  x31, 248(\base)
  .endm

  .text
# ---- M mode ------------------------------------------------------------------------------------------------
  .align 4
  .globl m_entry
m_entry:
  csrrw sp, mscratch, sp
  addi  sp, sp, -288
  GPRS  sd, sp
  li    t0, KERNEL_ENTRY_CLEAR & 0x600      # VS: with the fix, OpenSBI's handler runs with the vector unit off too
  csrrc t0, mstatus, t0
  sd    t0, 264(sp)
  mv    a0, sp
  call  m_trap_c
  bnez  a0, m_leave
  ld    t0, 264(sp)
  csrw  mstatus, t0
  GPRS  ld, sp
  addi  sp, sp, 288
  csrrw sp, mscratch, sp
  mret
m_leave:                          # end of the S phase: back to the caller of run_s, in M
  addi  sp, sp, 288
  csrw  mscratch, sp
  la    t0, m_jb
  ld    ra, 0(t0)
  ld    sp, 8(t0)
  ld    s0, 16(t0)
  ld    s1, 24(t0)
  ld    s2, 32(t0)
  ld    s3, 40(t0)
  ld    s4, 48(t0)
  ld    s5, 56(t0)
  ld    s6, 64(t0)
  ld    s7, 72(t0)
  ld    s8, 80(t0)
  ld    s9, 88(t0)
  ld    s10, 96(t0)
  ld    s11, 104(t0)
  ret

# void run_s(void (*fn)(void)): fn() in S mode on the kernel stack
  .globl run_s
run_s:
  la    t0, m_jb
  sd    ra, 0(t0)
  sd    sp, 8(t0)
  sd    s0, 16(t0)
  sd    s1, 24(t0)
  sd    s2, 32(t0)
  sd    s3, 40(t0)
  sd    s4, 48(t0)
  sd    s5, 56(t0)
  sd    s6, 64(t0)
  sd    s7, 72(t0)
  sd    s8, 80(t0)
  sd    s9, 88(t0)
  sd    s10, 96(t0)
  sd    s11, 104(t0)
  li    t1, (3 << 11)
  csrc  mstatus, t1
  li    t1, (1 << 11)
  csrs  mstatus, t1
  la    t1, 1f
  csrw  mepc, t1
  la    sp, k_stack_top
  mv    s0, a0
  mret
1:
  jalr  s0
  li    a7, 99
  ecall
2:
  j     2b

# ---- S mode ------------------------------------------------------------------------------------------------
  .align 4
  .globl k_entry
k_entry:
  csrrw tp, sscratch, tp
  bnez  tp, k_from_user
  csrrw tp, sscratch, zero        # from the kernel: tp back, sscratch stays 0
  addi  sp, sp, -288
  GPRS  sd, sp
  csrr  t0, sepc
  sd    t0, 256(sp)
  li    t1, KERNEL_ENTRY_CLEAR
  csrrc t0, sstatus, t1
  sd    t0, 264(sp)
  mv    a0, sp
  call  k_trap_kernel
  ld    t0, 264(sp)
  csrw  sstatus, t0
  ld    t0, 256(sp)
  csrw  sepc, t0
  GPRS  ld, sp
  addi  sp, sp, 288
  sret
k_from_user:
  GPRS  sd, tp
  sd    sp, 16(tp)
  csrrw t0, sscratch, zero        # user tp
  sd    t0, 32(tp)
  csrr  t0, sepc
  sd    t0, 256(tp)
  li    t1, KERNEL_ENTRY_CLEAR    # as _save_context does
  csrrc t0, sstatus, t1
  sd    t0, 264(tp)
  la    sp, k_stack_top
  mv    a0, tp
  call  k_trap_user
# a0 = task to return to
  .globl k_ret_to_user
k_ret_to_user:
  mv    tp, a0
  ld    t0, 264(tp)
  csrw  sstatus, t0
  ld    t0, 256(tp)
  csrw  sepc, t0
  csrw  sscratch, tp
  GPRS  ld, tp
  ld    sp, 16(tp)
  ld    tp, 32(tp)
  sret

  .section .bss
  .align 4
m_jb:
  .space 112
  .align 4
  .space 16384
  .globl k_stack_top
k_stack_top:
  .space 16384
  .globl m_stack_top
m_stack_top:
  .space 16
