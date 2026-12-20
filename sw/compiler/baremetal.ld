/*
 * baremetal.ld - bare-metal RV64 guest image layout (FW-001..005, CC-006..011).
 *
 * Addresses come from contracts/generated/cacheflex_memmap.h through the generated cf_memmap.ld
 * (sw/compiler/cacheflex_asm.py gen-ld): the image is linked into the registry LOAD_REGION
 * (DRAM 0x8000_0000, the same memory map the DTB describes: UART, CLINT, L2 control and PLIC stay
 * MMIO outside it), the heap ends at the CacheFlex spill-backing pool, and the mailbox is never
 * part of the image.
 *
 * Privilege separation: every object compiled with -DCF_PRIVILEGED is named *.priv.o and lands in
 * .text.monitor together with the trap entry; cacheflex_asm.py verify-elf rejects any privileged
 * CacheFlex op or SPM CSR access outside .text.monitor (BE-04..06).
 */
OUTPUT_ARCH("riscv")
ENTRY(_start)
INCLUDE cf_memmap.ld

CF_BOOT_STACK_BYTES = 0x4000;
CF_USER_STACK_BYTES = 0x40000;

PHDRS
{
  text PT_LOAD FLAGS(5);   /* R X */
  data PT_LOAD FLAGS(6);   /* R W */
}

SECTIONS
{
  . = CF_MM_LOAD_REGION_BASE;
  __image_start = .;

  .text.init : { KEEP(*(.text.init)) } > LOAD :text

  .text.monitor ALIGN(64) :
  {
    __monitor_start = .;
    KEEP(*(.text.trap))
    *.priv.o(.text .text.*)
    __monitor_end = .;
  } > LOAD :text

  .text ALIGN(64) :
  {
    KEEP(*(.text.user_start))
    *(.text .text.*)
  } > LOAD :text

  .rodata ALIGN(64) :
  {
    *(.rodata .rodata.*)
    *(.srodata .srodata.*)
  } > LOAD :text

  .cacheflex.abi ALIGN(8) : { KEEP(*(.cacheflex.abi)) } > LOAD :text

  /* Every PT_LOAD ends on a 4 KiB boundary: the CFIM manifest records each segment's exact p_memsz
   * (registry image_manifest: 4 KiB aligned segments; the U50 loader matches size == p_memsz), so the
   * RX segment is zero-padded here rather than rounded up only in the manifest.  Not named .text.*: BFD
   * would mark the padding SHF_EXECINSTR; BYTE(0) gives the section contents, so the pad is in the file. */
  .rx_pad :
  {
    BYTE(0)
    . = ALIGN(4096);
    __text_end = .;
  } > LOAD :text

  .data ALIGN(4096) :
  {
    __data_start = .;
    *(.data .data.*)
    . = ALIGN(8);
    __global_pointer$ = . + 0x800;
    *(.sdata .sdata.*)
  } > LOAD :data

  .tohost ALIGN(64) : { KEEP(*(.tohost)) } > LOAD :data

  .bss ALIGN(64) (NOLOAD) :
  {
    __bss_start = .;
    *(.sbss .sbss.*)
    *(.bss .bss.*)
    *(COMMON)
    . = ALIGN(8);
    __bss_end = .;
  } > LOAD :data

  .stack ALIGN(4096) (NOLOAD) :
  {
    . += CF_BOOT_STACK_BYTES;
    __boot_stack_top = .;
    __user_stack_bottom = .;
    . += CF_USER_STACK_BYTES;
    __user_stack_top = .;
    . = ALIGN(4096);
    __data_end = .;
  } > LOAD :data

  __image_end = ALIGN(__user_stack_top, 4096);
  __heap_start = __image_end;
  __heap_end = CF_MM_CF_SPILL_BACKING_BASE;

  /DISCARD/ : { *(.comment) *(.note .note.*) *(.eh_frame .eh_frame_hdr) }
}

ASSERT(__image_start == CF_MM_LOAD_REGION_BASE, "image must start at the registry LOAD_REGION base")
ASSERT(__heap_start <= __heap_end, "image overlaps the CacheFlex spill-backing pool")
ASSERT(__heap_end <= CF_MM_LOAD_REGION_BASE + CF_MM_LOAD_REGION_SIZE, "heap beyond LOAD_REGION")
ASSERT(CF_MM_MAILBOX_BASE >= CF_MM_LOAD_REGION_BASE + CF_MM_LOAD_REGION_SIZE, "mailbox inside the image region")
ASSERT(_start == CF_MM_LOAD_REGION_BASE, "_start must be the first instruction of the image")
ASSERT(__text_end % 4096 == 0 && __text_end == __data_start, "RX segment must end 4 KiB aligned at .data")
ASSERT(__data_end % 4096 == 0, "RW segment must end 4 KiB aligned")
