# LINUX_RVV guest programs (U50-LNX-02..05), added to the initramfs by linux/rvv/build_rvv_guest.py.
#
#   make -C linux/rvv O=<build dir> CROSS=<linux prefix> VCROSS=<bare-metal V prefix> LIB=<libcacheflex.a>
#
# Vector code is only in vctx_user.S, rvvops_user.S, spm_user.S and the sw/kernels objects.  Those are the project's bare-metal kernel sources,
# compiled by the project's V toolchain (the pinned Linux GCC 12.2 does not know the vl/vtype clobbers they use) with the
# same lp64d ABI, and linked here into Linux user ELFs.  cf_kern_bl_test is built with CF_VARIANT_CF=0 and is scanned
# by build_rvv_guest.py: it must not contain a CacheFlex instruction.

O ?= build
CROSS ?= riscv64-unknown-linux-gnu-
VCROSS ?= riscv64-unknown-elf-
LIB ?= $(O)/libcacheflex.a

THIS := $(lastword $(MAKEFILE_LIST))
ROOT := $(abspath $(dir $(THIS))/../..)
SRC := $(ROOT)/linux/rvv/src
KSRC := $(ROOT)/sw/kernels
GEN := $(O)/gen
BIN := $(O)/rootfs/usr/libexec/cacheflex
CC := $(CROSS)gcc
VCC := $(VCROSS)gcc

CFLAGS := -march=rv64imafdc -mabi=lp64d -O2 -g0 -std=gnu11 -Wall -Wextra -Werror -D_GNU_SOURCE \
          -ffile-prefix-map=$(ROOT)=. -I$(SRC) -I$(ROOT)/sw/linux/include -I$(ROOT)/contracts/generated \
          -I$(ROOT)/linux/rvv/hostshm -I$(ROOT)/host/include
KINC := -I$(GEN) -I$(KSRC) -I$(ROOT)/sw/runtime -I$(ROOT)/sw/compiler -I$(ROOT)/sw/firmware \
        -I$(ROOT)/contracts/generated
VFLAGS := -march=rv64imafdv -mabi=lp64d -mcmodel=medany -O2 -g0 -std=gnu11 -Wall -Wextra -Werror -ffreestanding \
          -fno-common -ffile-prefix-map=$(ROOT)=. $(KINC)
LDFLAGS := -Wl,--build-id=none
COMMON := $(ROOT)/sw/linux/common/cf_lnx.c $(SRC)/lnx_state.c $(O)/vctx_user.o
SPM := $(SRC)/spm_util.c $(O)/spm_user.o
KOBJS := gemm_fp16 attention_fp16 cf_verify cf_vec
HDRS := $(THIS) $(ROOT)/sw/linux/tests/cf_uapi_test.c $(wildcard $(SRC)/*.h $(ROOT)/sw/linux/include/*.h $(ROOT)/contracts/generated/*.h $(KSRC)/*.h \
        $(ROOT)/sw/compiler/*.h $(ROOT)/sw/runtime/*.h $(ROOT)/linux/rvv/hostshm/*.h) $(ROOT)/host/include/u50_handoff.h

TESTS := $(addprefix $(BIN)/,$(sort $(notdir $(basename $(wildcard $(SRC)/cf_*_test.c)))))
KERNS := $(BIN)/cf_kern_bl_test $(BIN)/cf_kern_cf_test

.PHONY: all clean
.SECONDARY:
all: $(TESTS) $(KERNS)

$(GEN)/cf_registry_gen.h: $(ROOT)/sw/compiler/cacheflex_asm.py $(ROOT)/contracts/interface_registry.json | $(GEN)
	python3 $< gen-header --out $@

$(O)/%_user.o: $(SRC)/%_user.S | $(O)
	$(VCC) -march=rv64imafdv -mabi=lp64d -c $< -o $@

NOSPM := %/cf_handoff_test %/cf_vctx_test %/cf_rvvops_test %/cf_uapi_rvv_test
$(filter-out $(NOSPM),$(TESTS)): $(SPM)
$(BIN)/cf_rvvops_test: $(O)/rvvops_user.o
$(TESTS): $(BIN)/%: $(SRC)/%.c $(COMMON) $(LIB) $(HDRS) | $(BIN)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $(filter-out $(HDRS),$(filter %.c %.o %.a,$^)) -lm
	$(CROSS)strip $@

# the kernels and the GEMM / attention program, once per variant
$(O)/bl/%.o $(O)/cf/%.o: VARIANT = $(if $(filter cf,$(notdir $(@D))),1,0)
$(O)/bl/%.o: $(KSRC)/%.c $(GEN)/cf_registry_gen.h $(HDRS) | $(O)/bl
	$(VCC) $(VFLAGS) -DCF_VARIANT_CF=$(VARIANT) -c $< -o $@
$(O)/cf/%.o: $(KSRC)/%.c $(GEN)/cf_registry_gen.h $(HDRS) | $(O)/cf
	$(VCC) $(VFLAGS) -DCF_VARIANT_CF=$(VARIANT) -c $< -o $@

$(BIN)/cf_kern_bl_test: VARIANT = 0
$(BIN)/cf_kern_cf_test: VARIANT = 1
$(BIN)/cf_kern_cf_test: LDFLAGS += -Wl,--wrap=cf_spm_alloc -Wl,--wrap=cf_spm_release
$(BIN)/cf_kern_bl_test: $(addprefix $(O)/bl/,$(addsuffix .o,$(KOBJS)))
$(BIN)/cf_kern_cf_test: $(addprefix $(O)/cf/,$(addsuffix .o,$(KOBJS))) $(SPM)
$(KERNS): $(SRC)/kern_test.c $(SRC)/rt_linux.c $(COMMON) $(LIB) $(HDRS) | $(BIN)
	$(CC) $(CFLAGS) $(KINC) -DCF_VARIANT_CF=$(VARIANT) $(LDFLAGS) -o $@ $(filter-out $(HDRS),$(filter %.c %.o %.a,$^)) -lm
	$(CROSS)strip $@

$(O) $(O)/bl $(O)/cf $(GEN) $(BIN):
	mkdir -p $@

clean:
	rm -rf $(O)
