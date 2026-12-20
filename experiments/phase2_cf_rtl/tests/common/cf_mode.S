# Phase-2 CacheFlex bare-metal tests: M/S trap entries and privilege switching.
#
# cf_trap_entry (mtvec) / cf_strap_entry (stvec) save x1..x31 and the xepc into a 272 B frame (same layout as the
# Phase-1 p1_trap_entry), call cf_trap_c(frame, to_priv) and restore; the C handler may edit saved registers and
# the xepc.  cf_run_in(priv, fn) runs fn() at privilege priv (0 = U, 1 = S) and returns to the M-mode caller when
# fn returns: the trampoline issues `ecall` with a7 = CF_ECALL_RETURN, which cf_trap_c redirects to cf_resume
# (MPP = M), and cf_resume restores the callee-saved context recorded by cf_run_in.
  .section .text
  .option norvc

  .macro SAVE_FRAME
  addi  sp, sp, -272
  sd    x1, 8(sp)
  sd    x3, 24(sp)
  sd    x4, 32(sp)
  sd    x5, 40(sp)
  sd    x6, 48(sp)
  sd    x7, 56(sp)
  sd    x8, 64(sp)
  sd    x9, 72(sp)
  sd    x10, 80(sp)
  sd    x11, 88(sp)
  sd    x12, 96(sp)
  sd    x13, 104(sp)
  sd    x14, 112(sp)
  sd    x15, 120(sp)
  sd    x16, 128(sp)
  sd    x17, 136(sp)
  sd    x18, 144(sp)
  sd    x19, 152(sp)
  sd    x20, 160(sp)
  sd    x21, 168(sp)
  sd    x22, 176(sp)
  sd    x23, 184(sp)
  sd    x24, 192(sp)
  sd    x25, 200(sp)
  sd    x26, 208(sp)
  sd    x27, 216(sp)
  sd    x28, 224(sp)
  sd    x29, 232(sp)
  sd    x30, 240(sp)
  sd    x31, 248(sp)
  addi  t0, sp, 272
  sd    t0, 16(sp)
  .endm

  .macro RESTORE_FRAME
  ld    x1, 8(sp)
  ld    x3, 24(sp)
  ld    x4, 32(sp)
  ld    x5, 40(sp)
  ld    x6, 48(sp)
  ld    x7, 56(sp)
  ld    x8, 64(sp)
  ld    x9, 72(sp)
  ld    x10, 80(sp)
  ld    x11, 88(sp)
  ld    x12, 96(sp)
  ld    x13, 104(sp)
  ld    x14, 112(sp)
  ld    x15, 120(sp)
  ld    x16, 128(sp)
  ld    x17, 136(sp)
  ld    x18, 144(sp)
  ld    x19, 152(sp)
  ld    x20, 160(sp)
  ld    x21, 168(sp)
  ld    x22, 176(sp)
  ld    x23, 184(sp)
  ld    x24, 192(sp)
  ld    x25, 200(sp)
  ld    x26, 208(sp)
  ld    x27, 216(sp)
  ld    x28, 224(sp)
  ld    x29, 232(sp)
  ld    x30, 240(sp)
  ld    x31, 248(sp)
  addi  sp, sp, 272
  .endm

  .align 4
  .globl cf_trap_entry
cf_trap_entry:
  SAVE_FRAME
  csrr  t0, mepc
  sd    t0, 256(sp)
  mv    a0, sp
  li    a1, 3
  call  cf_trap_c
  ld    t0, 256(sp)
  csrw  mepc, t0
  RESTORE_FRAME
  mret

  .align 4
  .globl cf_strap_entry
cf_strap_entry:
  SAVE_FRAME
  csrr  t0, sepc
  sd    t0, 256(sp)
  mv    a0, sp
  li    a1, 1
  call  cf_trap_c
  ld    t0, 256(sp)
  csrw  sepc, t0
  RESTORE_FRAME
  sret

# void cf_run_in(uint64_t priv, void (*fn)(void))
  .globl cf_run_in
cf_run_in:
  la    t0, cf_jb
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
  slli  t2, a0, 11
  csrs  mstatus, t2
  la    t1, cf_priv
  sw    a0, 0(t1)
  la    t1, cf_tramp
  csrw  mepc, t1
  mv    s0, a1
  mret
cf_tramp:
  jalr  s0
  li    a7, 0xCF5E
  ecall
1:
  j     1b

  .globl cf_resume
cf_resume:
  la    t0, cf_jb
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
  la    t1, cf_priv
  li    t2, 3
  sw    t2, 0(t1)
  ret

  .section .bss
  .align 3
cf_jb:
  .space 112
