/* Phase-1 BL qualification bare-metal image (M-mode, physical addressing).
 * DRAM: 0x8000_0000 + 256 MiB (rocket-chip default for SmallBobcat*Config).
 * The image occupies the first 16 MiB; >= 0x9000_0000 is unmapped and used
 * by the trap tests to provoke access faults. */
OUTPUT_ARCH("riscv")
ENTRY(_start)

MEMORY
{
  ram (rwx) : ORIGIN = 0x80000000, LENGTH = 0x01000000
}

SECTIONS
{
  . = 0x80000000;
  .text.init : { *(.text.init) } > ram
  . = ALIGN(64);
  /* HTIF mailbox + progress word, each on its own 64 B line */
  .tohost : { *(.tohost) } > ram
  .text : { *(.text .text.*) } > ram
  .rodata : { *(.rodata .rodata.* .srodata .srodata.*) } > ram
  . = ALIGN(64);
  .data : {
    *(.data .data.*)
    __global_pointer$ = . + 0x800;
    *(.sdata .sdata.*)
  } > ram
  . = ALIGN(64);
  .bss (NOLOAD) : {
    _bss_start = .;
    *(.sbss .sbss.* .bss .bss.* COMMON)
    . = ALIGN(8);
    _bss_end = .;
  } > ram
  /* Not cleared by crt (DRAM model starts zeroed); large result/scratch buffers */
  . = ALIGN(4096);
  .noinit (NOLOAD) : { *(.noinit .noinit.*) } > ram
  . = ALIGN(4096);
  _stack_bottom = .;
  . += 0x10000;
  _stack_top = .;
  _end = .;
}
