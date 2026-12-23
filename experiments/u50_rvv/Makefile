# Board images of the Phase 2 directed CacheFlex programs (U50-S02, S03, S06, S08, S09, S10).
#
#   make -C sw ENV=u50_board B=<dir> guest          the images of the benchmark and acceptance programs
#   make -C experiments/u50_rvv B=<dir> -j4         these images, beside them: <dir>/elf/cf-<VLEN>/directed/
#
# The test sources and the Phase 1/2 runtime are compiled unchanged with the flags of
# experiments/phase2_cf_rtl/scripts/build_tests.sh, except for the size of the result buffer (512 KiB; the largest log,
# cf_vec at VLEN 2048, takes 261 KiB).  board_rt.c replaces the simulator interface, board.ld the layout.
# Every image passes the same verify-elf and manifest checks as the images of sw/Makefile and carries its ABI stamp.

SHELL := /bin/bash
.SUFFIXES:
.DELETE_ON_ERROR:

ROOT  := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
HERE  := $(ROOT)/experiments/u50_rvv
P1    := $(ROOT)/experiments/phase1_bl_qual/tests/common
P2    := $(ROOT)/experiments/phase2_cf_rtl/tests
B     ?= $(ROOT)/sw/build
O     := $(abspath $(B))
VLENS ?= 128 256 512 1024 2048
RISCV_BIN ?= /opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin
CROSS := $(RISCV_BIN)/riscv64-unknown-elf-
PYTHON ?= python3
ASM_PY := $(PYTHON) $(ROOT)/sw/compiler/cacheflex_asm.py
export TMPDIR ?= /workspace/tmp
export CF_RISCV_BIN := $(RISCV_BIN)

# numeric ids of experiments/phase2_cf_rtl/scripts/p2catalog.py (they are in the header of the result buffer)
# cf_vm.c is not packaged: its strict-decode case executes an undefined CacheFlex word, which verify-elf rejects.
PROGS := cf_vec cf_bridge
ID_cf_vec    := 3
ID_cf_bridge := 4

MARCH  := rv64imafdv
CFLAGS := -march=$(MARCH) -mabi=lp64d -mcmodel=medany -O2 -g -ffreestanding -fno-builtin -fno-tree-vectorize -fno-common \
          -nostdlib -nostartfiles -static -mno-relax -Wall -Wno-unused-function -DP1_OUT_BYTES='(512u << 10)' \
          -I$(P2)/common -I$(P1) -I$(ROOT)/contracts/generated -I$(ROOT)/sw/firmware -I$(ROOT)/host/include \
          -ffile-prefix-map=$(ROOT)=.
HDRS   := $(wildcard $(P1)/*.h $(P2)/common/*.h $(ROOT)/sw/firmware/*.h $(ROOT)/contracts/generated/*.h) \
          $(ROOT)/host/include/u50_mailbox_ext.h $(HERE)/board_weak.h $(HERE)/Makefile
SOURCE_SHA := $(shell git -C $(ROOT) rev-parse HEAD)
BUILD_ID   := cfsw-$(shell git -C $(ROOT) rev-parse --short=12 HEAD)-u50_board
RT     := crt p1_rt cf_rt cf_mode board_rt

.PHONY: all inputs clean
all:

# generated headers and the ABI stamp of every profile come from sw/Makefile, so both sets of images agree on them
STAMPS := $(foreach v,$(VLENS),$(O)/obj/stamp/abi_stamp-cf-$(v).o)
inputs:
	$(MAKE) -C $(ROOT)/sw ENV=u50_board B=$(O) gen
	$(MAKE) -C $(ROOT)/sw ENV=u50_board B=$(O) $(STAMPS)
$(STAMPS): inputs ;

# $(1)=VLEN $(2)=program $(3)=output without suffix
define PROG_RULES
all: $(3).elf $(3).verify.json $(3).manifest.json $(3).dis
$(O)/obj/directed/$(1)/$(2).test.o: $(P2)/$(2).c $(HDRS) | inputs
	@mkdir -p $$(@D)
	$(CROSS)gcc $(CFLAGS) -DVLEN_BITS=$(1) -DP1_TEST_ID=$(ID_$(2)) -Dmain=cf_directed_main -c -o $$@ $$<
$(3).elf: $(foreach o,$(RT) $(2).test,$(O)/obj/directed/$(1)/$(o).o) $(O)/obj/stamp/abi_stamp-cf-$(1).o $(HERE)/board.ld
	@mkdir -p $$(@D)
	@rm -f $(3).verify.json $(3).manifest.json
	@for f in p1_puts p1_exit; do $(CROSS)objdump -r $(O)/obj/directed/$(1)/p1_rt.o | grep -q "CALL.* $$$$f" || \
	  { echo "p1_rt.o does not call $$$$f: the simulator interface was inlined" >&2; exit 1; }; done
	$(CROSS)gcc $(CFLAGS) -T $(HERE)/board.ld -L$(O)/gen -o $$@ $$(filter %.o,$$^) -lgcc
$(3).verify.json: $(3).elf $(ROOT)/sw/compiler/cacheflex_asm.py
	$(ASM_PY) verify-elf $$< --variant CF --vlen $(1) --json $$@ --hist $(3).hist > /dev/null
$(3).manifest.json: $(3).elf $(3).verify.json
	$(ASM_PY) manifest $$< --profile U50CacheFlexVLEN$(1) --march $(MARCH) --source-sha $(SOURCE_SHA) \
	  --build-id $(BUILD_ID) --out $$@
$(3).dis: $(3).elf
	$(ASM_PY) annotate $$< --out $$@
endef

# $(1)=VLEN $(2)=directory of the sources
define OBJ_RULES
$(O)/obj/directed/$(1)/%.o: $(2)/%.c $(HDRS) | inputs
	@mkdir -p $$(@D)
	$(CROSS)gcc $(CFLAGS) $(if $(filter $(P1),$(2)),-include $(HERE)/board_weak.h) -DVLEN_BITS=$(1) -c -o $$@ $$<
$(O)/obj/directed/$(1)/%.o: $(2)/%.S $(HDRS) | inputs
	@mkdir -p $$(@D)
	$(CROSS)gcc $(CFLAGS) -DVLEN_BITS=$(1) -c -o $$@ $$<
endef

$(foreach v,$(VLENS),$(foreach d,$(P1) $(P2)/common $(HERE),$(eval $(call OBJ_RULES,$(v),$(d)))))
$(foreach v,$(VLENS),$(foreach p,$(PROGS),$(eval $(call PROG_RULES,$(v),$(p),$(O)/elf/cf-$(v)/directed/$(p)))))

clean:
	rm -rf $(O)/obj/directed $(foreach v,$(VLENS),$(O)/elf/cf-$(v)/directed)
