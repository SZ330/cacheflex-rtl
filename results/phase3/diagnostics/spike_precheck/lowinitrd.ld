OUTPUT_ARCH(riscv)
ENTRY(_start)
SECTIONS {
  . = 0x80000000;
  .fw : { KEEP(*(.fw)) }
  . = 0x84000000;
  .initrd : { KEEP(*(.initrd)) }
}
_start = 0x80000000;
tohost = 0x0000000080021a78;
fromhost = 0x0000000080021a70;
