/* bare-metal stand-in: the instruction that the compiler of the guest programs uses for fmaf() */
#pragma once
static inline float fmaf(float a, float b, float c)
{
	__asm__("fmadd.s %0, %0, %1, %2, rne" : "+f"(a) : "f"(b), "f"(c));
	return a;
}
