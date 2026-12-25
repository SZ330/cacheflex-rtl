/* Board image of a Phase 2 directed CacheFlex program: machine mode, physical addressing, 256 MiB of guest DRAM.
 *
 * Differences from the simulation layout (experiments/phase1_bl_qual/tests/common/link.ld):
 *  - p1_outbuf is the host's result buffer in HOST_SHARED, given by address.  It is no section, so no PT_LOAD of the
 *    image covers memory that belongs to the host.
 *  - The whole program runs in machine mode, so all of its code is monitor code (.text.monitor).
 *  - The PT_LOADs are 4 KiB aligned and padded and the symbols of the CFIM manifest exist (sw/compiler/baremetal.ld).
 */
OUTPUT_ARCH("riscv")
ENTRY(_start)
INCLUDE cf_memmap.ld   /* registry addresses and the memory region LOAD */

PHDRS
{
  text PT_LOAD FLAGS(5);
  data PT_LOAD FLAGS(6);
}

SECTIONS
{
  p1_outbuf = CF_MM_HOST_SHARED_BASE;

  . = CF_MM_LOAD_REGION_BASE;
  .text.monitor : { KEEP(*(.text.init)) *(.text .text.*) } > LOAD :text
  .rodata ALIGN(64) : { *(.rodata .rodata.* .srodata .srodata.*) } > LOAD :text
  .cacheflex.abi ALIGN(8) : { KEEP(*(.cacheflex.abi)) } > LOAD :text
  .rx_pad : { BYTE(0) . = ALIGN(4096); } > LOAD :text

  .data ALIGN(4096) :
  {
    *(.data .data.*)
    __global_pointer$ = . + 0x800;
    *(.sdata .sdata.*)
  } > LOAD :data
  .tohost ALIGN(64) : { *(.tohost) } > LOAD :data
  .bss ALIGN(64) (NOLOAD) :
  {
    _bss_start = .;
    *(.sbss .sbss.* .bss .bss.* COMMON)
    . = ALIGN(8);
    _bss_end = .;
  } > LOAD :data
  .noinit ALIGN(4096) (NOLOAD) : { *(EXCLUDE_FILE(*p1_rt.o) .noinit) } > LOAD :data
  .stack ALIGN(4096) (NOLOAD) :
  {
    _stack_bottom = .;
    . += 0x10000;
    _stack_top = .;
  } > LOAD :data
  _end = .;

  /DISCARD/ : { *p1_rt.o(.noinit) *(.comment) *(.note .note.*) *(.eh_frame .eh_frame_hdr) }
}

__bss_start = _bss_start;
__bss_end = _bss_end;
__user_stack_bottom = _stack_bottom;
__user_stack_top = _stack_top;

ASSERT(_start == CF_MM_LOAD_REGION_BASE, "_start must be the first instruction of the image")
ASSERT(_end % 4096 == 0, "the RW segment must end 4 KiB aligned")
/* the programs use cold DRAM lines from 16 MiB on (cf_bridge.c DW_X) */
ASSERT(_end <= CF_MM_LOAD_REGION_BASE + 0x01000000, "the image must stay in the first 16 MiB")
