// Included ahead of p1_rt.c (Makefile): its simulator interface becomes weak, so board_rt.c and board.ld replace it.
// It has to be weak for the compiler too: a strong p1_puts is inlined into p1_printf at -O2, and the program then waits
// for the simulator's HTIF whatever the linker does.
#pragma weak p1_putc
#pragma weak p1_puts
#pragma weak p1_exit
#pragma weak p1_outbuf
