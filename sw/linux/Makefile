# RV64 Linux guest userspace (COMPILER_SW_SPEC.md CC-019..021, SW-014..016).
#
# Built against the guest Linux sysroot (glibc 2.33 of the pinned Chipyard riscv-tools
# riscv64-unknown-linux-gnu toolchain, linux/env.sh) -- never the bare-metal CRT or
# linker scripts of sw/firmware.  Every binary is a Linux user ELF; -march has no V
# because the guest kernel runs LINUX_SCALAR_ONLY (RVV is not advertised, LNX-012) and
# none has a CacheFlex instruction (the BL qualification checks that with objdump).
#
#   make -C sw/linux O=<build dir> CROSS=<prefix> [all|lib|bins|clean]
#
# Products: $(O)/rootfs/... mirrors the initramfs paths (linux/scripts/bundle.py).

O ?= build
CROSS ?= riscv64-unknown-linux-gnu-
CC := $(CROSS)gcc
AR := $(CROSS)ar
STRIP := $(CROSS)strip
OBJDUMP := $(CROSS)objdump

ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
SRC := $(ROOT)/sw/linux
GEN := $(ROOT)/contracts/generated

MARCH := rv64imafdc
MABI := lp64d
CFLAGS := -march=$(MARCH) -mabi=$(MABI) -O2 -g0 -std=gnu11 -Wall -Wextra -Werror \
          -ffile-prefix-map=$(ROOT)=. -I$(SRC)/include -I$(GEN) -D_GNU_SOURCE
LDFLAGS := -Wl,--build-id=none
ROOTFS := $(O)/rootfs

LIB_SO := $(ROOTFS)/usr/lib/libcacheflex.so.1
LIB_A := $(O)/lib/libcacheflex.a
LIB_SRCS := $(wildcard $(SRC)/lib/*.c)

# Linux user programs (tests/*.c, workloads/*.c).  Each is built as a standalone static
# ELF under $(O)/elf (the deliverable binaries) and, for the initramfs, into one static
# multi-call binary /usr/bin/cf-tools with one symlink per program: the guest kernel unpacks
# every initramfs byte in RTL simulation, and one copy of static glibc instead of one per
# program keeps that cheap while exec stays loader-free.
PROGS := $(sort $(basename $(notdir $(wildcard $(SRC)/tests/*.c $(SRC)/workloads/*.c))))
# dynamically linked against glibc + the shared libcacheflex (SW-014: shared libcacheflex)
DYN_PROGS := cf_hello cf_uapi_test
# diagnostics that execute vector instructions on purpose (LNX-T10 probe): installed under
# /usr/libexec/cacheflex (dynamic) and excluded from the zero-RVV / zero-CacheFlex scan
DIAG_PROGS := $(sort $(basename $(notdir $(wildcard $(SRC)/diag/*.c))))
DIAG_DIR := $(ROOTFS)/usr/libexec/cacheflex
DIAG_OUT := $(addprefix $(DIAG_DIR)/,$(DIAG_PROGS))

BIN := $(ROOTFS)/usr/bin
ELF_OUT := $(addprefix $(O)/elf/,$(PROGS))
MULTI := $(BIN)/cf-tools
LINKS := $(addprefix $(BIN)/,$(PROGS))
TOOL_OBJS := $(addprefix $(O)/tools/,$(addsuffix .o,$(PROGS)))
DYN_OUT := $(addprefix $(BIN)/,$(addsuffix .dyn,$(filter $(PROGS),$(DYN_PROGS))))

.PHONY: all lib bins clean
all: lib bins $(O)/disasm.ok
lib: $(LIB_SO) $(LIB_A)
bins: $(ELF_OUT) $(MULTI) $(LINKS) $(DYN_OUT) $(DIAG_OUT)

$(O)/lib/%.pic.o: $(SRC)/lib/%.c $(wildcard $(SRC)/include/*.h) | $(O)/lib
	$(CC) $(CFLAGS) -fPIC -c $< -o $@
$(O)/lib/%.o: $(SRC)/lib/%.c $(wildcard $(SRC)/include/*.h) | $(O)/lib
	$(CC) $(CFLAGS) -c $< -o $@

$(LIB_SO): $(patsubst $(SRC)/lib/%.c,$(O)/lib/%.pic.o,$(LIB_SRCS)) | $(ROOTFS)/usr/lib
	$(CC) $(CFLAGS) $(LDFLAGS) -shared -Wl,-soname,libcacheflex.so.1 -o $@ $^ -lm
	$(STRIP) --strip-unneeded $@
$(LIB_A): $(patsubst $(SRC)/lib/%.c,$(O)/lib/%.o,$(LIB_SRCS)) | $(O)/lib
	rm -f $@ && $(AR) rcD $@ $^

COMMON_SRCS := $(wildcard $(SRC)/common/*.c)

HDRS := $(wildcard $(SRC)/include/*.h)

$(O)/elf/%: $(SRC)/tests/%.c $(LIB_A) $(COMMON_SRCS) $(HDRS) | $(O)/elf
	$(CC) $(CFLAGS) $(LDFLAGS) -static -o $@ $< $(COMMON_SRCS) $(LIB_A) -lm
	$(STRIP) $@
$(O)/elf/%: $(SRC)/workloads/%.c $(LIB_A) $(COMMON_SRCS) $(HDRS) | $(O)/elf
	$(CC) $(CFLAGS) $(LDFLAGS) -static -o $@ $< $(COMMON_SRCS) $(LIB_A) -lm
	$(STRIP) $@

# multi-call: every program's main() becomes cf_tool_<name>() (all other symbols are static)
$(O)/tools/%.o: $(SRC)/tests/%.c $(HDRS) | $(O)/tools
	$(CC) $(CFLAGS) -Dmain=cf_tool_$* -c $< -o $@
$(O)/tools/%.o: $(SRC)/workloads/%.c $(HDRS) | $(O)/tools
	$(CC) $(CFLAGS) -Dmain=cf_tool_$* -c $< -o $@
$(O)/tools/cf_tools_table.h: $(SRC)/Makefile | $(O)/tools
	printf 'TOOL(%s)\n' $(PROGS) > $@
$(MULTI): $(SRC)/multicall/cf_tools.c $(O)/tools/cf_tools_table.h $(TOOL_OBJS) $(LIB_A) $(COMMON_SRCS) $(HDRS) | $(BIN)
	$(CC) $(CFLAGS) $(LDFLAGS) -I$(O)/tools -static -o $@ $< $(TOOL_OBJS) $(COMMON_SRCS) $(LIB_A) -lm
	$(STRIP) $@
$(LINKS): | $(BIN)
	ln -sfn cf-tools $@

$(DIAG_DIR)/%: $(SRC)/diag/%.c $(COMMON_SRCS) $(HDRS) | $(DIAG_DIR)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< $(COMMON_SRCS) -lm
	$(STRIP) $@
$(BIN)/%.dyn: $(SRC)/tests/%.c $(LIB_SO) $(COMMON_SRCS) $(HDRS) | $(BIN)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< $(COMMON_SRCS) -L$(ROOTFS)/usr/lib -l:libcacheflex.so.1 -lm
	$(STRIP) $@

# BE-07 / LNX-T15: the BL / CacheFlex-disabled userspace contains zero CacheFlex
# (custom-0 / custom-1) and zero RVV instructions.
$(O)/disasm.ok: $(ELF_OUT) $(MULTI) $(DYN_OUT) $(LIB_SO) $(SRC)/scan_insns.py
	python3 $(SRC)/scan_insns.py --objdump $(OBJDUMP) --out $(O)/insn_scan.json $(ELF_OUT) $(MULTI) $(DYN_OUT) $(LIB_SO)
	touch $@

$(O)/lib $(O)/elf $(O)/tools $(BIN) $(ROOTFS)/usr/lib $(DIAG_DIR):
	mkdir -p $@

clean:
	rm -rf $(O)
