# sw/Makefile - CacheFlex bare-metal guest software (COMPILER_SW_SPEC.md CC-001..017, SW-001..009).
#
#   make -C sw -j8            all guest ELFs: 10 hardware profiles x {O0,O3} x 4 programs, each
#                             verified (BL zero-SPM / CF SPM ops, privilege placement, zero scalar FP16),
#                             with readable disassembly, instruction histograms and a CFIM manifest;
#                             plus build_manifest.json and capability_report.json
#   make -C sw ENV=u50_board  board images (no HTIF console, full GEMM/attention matrices, run parameters from
#                             the host, raw results in the host's result buffer) plus u50_accept; the default
#                             ENV=rtl_sim builds simulation images.  Every product depends on the
#                             configuration stamps in $(B)/config, so changing ENV, toolchain, flags
#                             or source SHA rebuilds it in place (or pass B=<dir> to keep both)
#   make -C sw host           host-model twins (x86 + sw/hostemu CacheFlex model) for numerics tests
#   make -C sw probe          CC-T06 order-probe objects (-O0 / -O3)
#   make -C sw print-toolchain-args   the toolchain-identity arguments of this build (CC-001..005)
#
# Server safety: never run with unbounded -j (scripts/check_sw.sh uses -j8).
# ISA policy: global -march=rv64imafdv -mabi=lp64d only; FP16 arithmetic lives in scoped
# .option arch,+zvfh asm blocks (never _zvfh/_zfh/_zfhmin in -march).

SHELL := /bin/bash
.SUFFIXES:
.DELETE_ON_ERROR:

ROOT      := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
SW        := $(ROOT)/sw
B         ?= $(SW)/build
ENV       ?= rtl_sim
RISCV_BIN ?= /opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin
TRIPLE    := riscv64-unknown-elf
CROSS     := $(RISCV_BIN)/$(TRIPLE)-
CC        := $(CROSS)gcc
OBJDUMP   := $(CROSS)objdump
READELF   := $(CROSS)readelf
PYTHON    ?= python3
HOSTCC    ?= gcc
ASM_PY    := $(PYTHON) $(SW)/compiler/cacheflex_asm.py
export TMPDIR ?= /workspace/tmp
export CF_RISCV_BIN := $(RISCV_BIN)

MARCH     := rv64imafdv
MABI      := lp64d
# CC-T10: an unavailable ISA feature is rejected, never silently targeted (BOOM lacks Zfh/Zfhmin).
ifneq ($(findstring zfh,$(MARCH))$(findstring zvfh,$(MARCH)),)
$(error CC-T10: MARCH=$(MARCH) advertises scalar/vector FP16 extensions; use rv64imafdv)
endif
OPTS      := O0 O3
PROGS     := cf_selftest gemm_bench attn_bench l2_microbench

GEN       := $(B)/gen
AGGREGATES := $(B)/build_manifest.json $(B)/capability_report.json
-include $(GEN)/profiles.mk

SOURCE_SHA := $(shell git -C $(ROOT) rev-parse HEAD 2>/dev/null || echo 0000000000000000000000000000000000000000)
BUILD_ID   := cfsw-$(shell git -C $(ROOT) rev-parse --short=12 HEAD 2>/dev/null || echo unknown)-$(ENV)

ifeq ($(ENV),u50_board)
ENV_DEFS := -DCF_CONSOLE_HTIF=0 -DCF_CONSOLE_UART=0 -DCF_GEMM_FULL=1 -DCF_ATTN_QBLOCKS=0 \
            -DCF_RUN_PARAMS=1 -DCF_RESULT_EXPORT=1 -DCF_PLATFORM_DRAM_SIZE=0x10000000ull
PROGS    += u50_accept
else
ENV_DEFS := -DCF_CONSOLE_HTIF=1
endif

INCS := -I$(ROOT)/contracts/generated -I$(SW)/compiler -I$(SW)/firmware -I$(SW)/runtime -I$(SW)/kernels \
        -I$(SW)/apps -I$(GEN) -I$(ROOT)/host/include
WARN := -Wall -Wextra -Werror -Wno-unused-parameter
GUEST_CFLAGS = -march=$(MARCH) -mabi=$(MABI) -mcmodel=medany -std=gnu11 -ffreestanding -fno-common \
               -fno-math-errno -ffp-contract=off -fno-pic -g $(WARN) $(INCS) -DCF_ENV_NAME='"$(ENV)"' $(ENV_DEFS)
HOST_CFLAGS  = -O2 -g -std=gnu11 -fno-common -ffp-contract=off -fno-math-errno $(WARN) $(INCS) \
               -I$(SW)/hostemu -DCF_HOST_EMU=1 -DCF_ENV_NAME='"host_model"' -DCF_CONSOLE_HTIF=0 \
               -DCF_GEMM_FULL=1 -DCF_ATTN_QBLOCKS=0
LDFLAGS_G    = -march=$(MARCH) -mabi=$(MABI) -mcmodel=medany -nostdlib -nostartfiles -static \
               -T $(SW)/compiler/baremetal.ld -L$(GEN)
LDLIBS_G    := -lgcc

# ---- configuration stamps (CC-001..005) -----------------------------------------------------------
# Every product depends on the exact configuration that made it.  Each stamp holds the toolchain,
# flags, environment or provenance text and is rewritten only when that text changes, so building
# the same targets with another ENV, compiler, flag set or source SHA rebuilds them instead of
# reusing products of a different configuration from the same build directory.
# The toolchain is identified exactly (cacheflex_asm.py toolchain-id, CC-001..005: target triple checked
# against TRIPLE, version, recorded commit or null with its reason, and the role-keyed SHA-256 of every
# toolchain executable this build invokes - the driver and what it runs for the build's own compile and
# link commands (gcc, cc1, as, collect2, ld here), plus the objdump / readelf the verify-elf, annotate and
# round-trip steps run - and of the runtime library it links, runtime:libgcc.a), never by its path and
# version line: another GCC build installed at the same path that prints the same version changes the
# stamp and rebuilds everything.  Evaluated only when a stamp is refreshed; a toolchain that cannot be
# identified fails the build.  TC_GUEST_ARGS are the build's exact flags, so the identity follows them.
shq = '$(subst ','\'',$(1))'
TC_GUEST_ARGS = --triple $(TRIPLE) --cflags=$(call shq,$(GUEST_CFLAGS)) --ldflags=$(call shq,$(LDFLAGS_G) $(LDLIBS_G)) --sources=.c,.S \
                --tool $(OBJDUMP) --tool $(READELF)
CC_ID     = $(shell $(ASM_PY) toolchain-id --cc $(CC) $(TC_GUEST_ARGS) 2>&1 || echo UNIDENTIFIED)
HOSTCC_ID = $(shell $(ASM_PY) toolchain-id --cc $(HOSTCC) --cflags=$(call shq,$(HOST_CFLAGS)) --ldflags=-lm --sources=.c 2>&1 || echo UNIDENTIFIED)
CFG_GUEST := $(B)/config/guest.txt
CFG_PROV  := $(B)/config/provenance.txt
CFG_HOST  := $(B)/config/host.txt
CFG_GUEST_TEXT = cc=$(CC) [$(CC_ID)] env=$(ENV) march=$(MARCH) mabi=$(MABI) cflags=$(GUEST_CFLAGS) ldflags=$(LDFLAGS_G) $(LDLIBS_G)
CFG_PROV_TEXT  = source_sha=$(SOURCE_SHA) build_id=$(BUILD_ID)
CFG_HOST_TEXT  = hostcc=$(HOSTCC) [$(HOSTCC_ID)] cflags=$(HOST_CFLAGS)

# $(1)=stamp $(2)=name of the text variable
define CFG_RULE
$(1): FORCE
	$$(shell mkdir -p $$(@D))$$(file >$$@.new,$$($(2)))
	@if grep -q UNIDENTIFIED $$@.new; then cat $$@.new >&2; rm -f $$@.new; echo "[sw] CC-001: unidentified toolchain" >&2; exit 1; fi
	@if cmp -s $$@.new $$@; then rm -f $$@.new; else mv -f $$@.new $$@; echo "[sw] configuration changed: $$@"; fi
endef
$(eval $(call CFG_RULE,$(CFG_GUEST),CFG_GUEST_TEXT))
$(eval $(call CFG_RULE,$(CFG_PROV),CFG_PROV_TEXT))
$(eval $(call CFG_RULE,$(CFG_HOST),CFG_HOST_TEXT))
.PHONY: FORCE
FORCE:

# ---- sources ------------------------------------------------------------------------------------
USER_SRCS := runtime/cacheflex_rt.c firmware/cf_util.c kernels/cf_vec.c kernels/gemm_fp16.c \
             kernels/attention_fp16.c kernels/cf_verify.c apps/cf_app.c
PRIV_SRCS := firmware/trap_monitor.c firmware/monitor_svc.c runtime/cacheflex_rt.c
PROG_SRC_cf_selftest   := apps/cf_selftest.c
PROG_SRC_gemm_bench    := apps/gemm_bench.c
PROG_SRC_attn_bench    := apps/attn_bench.c
PROG_SRC_l2_microbench := kernels/l2_microbench.c
PROG_SRC_u50_accept    := apps/u50_accept.c
HDRS := $(wildcard $(SW)/*/*.h) $(wildcard $(ROOT)/contracts/generated/*.h) $(GEN)/cf_registry_gen.h \
        $(ROOT)/host/include/u50_result_fmt.h $(ROOT)/host/include/u50_mailbox_ext.h

VARIANTS := bl cf
vdef = -DCF_VARIANT_CF=$(if $(filter cf,$(1)),1,0)
privdef = $(if $(filter cf,$(1)),-DCF_PRIVILEGED,)
objname = $(basename $(notdir $(1)))

# ---- generated inputs ---------------------------------------------------------------------------
REGISTRY := $(ROOT)/contracts/interface_registry.json
$(GEN)/cf_registry_gen.h: $(REGISTRY) $(SW)/compiler/cacheflex_asm.py
	@mkdir -p $(GEN)
	$(ASM_PY) gen-header --out $@
$(GEN)/cf_memmap.ld: $(ROOT)/contracts/generated/cacheflex_memmap.h $(SW)/compiler/cacheflex_asm.py
	@mkdir -p $(GEN)
	$(ASM_PY) gen-ld --out $@
$(GEN)/profiles.mk: $(REGISTRY) $(SW)/compiler/cacheflex_asm.py
	@mkdir -p $(GEN)
	$(ASM_PY) gen-mk --out $@

# ---- guest objects: one set per (variant, opt) ------------------------------------------------
# $(1)=variant $(2)=opt
define OBJ_RULES
$(B)/obj/$(1)/$(2)/crt0.o: $(SW)/firmware/crt0.S $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.o: $(SW)/runtime/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.o: $(SW)/firmware/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.o: $(SW)/kernels/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.o: $(SW)/apps/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.priv.o: $(SW)/firmware/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) $(call privdef,$(1)) -c $$< -o $$@
$(B)/obj/$(1)/$(2)/%.priv.o: $(SW)/runtime/%.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -$(2) $(call vdef,$(1)) $(call privdef,$(1)) -c $$< -o $$@
endef
$(foreach v,$(VARIANTS),$(foreach o,$(OPTS),$(eval $(call OBJ_RULES,$(v),$(o)))))

common_objs = $(B)/obj/$(1)/$(2)/crt0.o $(foreach s,$(USER_SRCS),$(B)/obj/$(1)/$(2)/$(call objname,$(s)).o) \
              $(B)/obj/$(1)/$(2)/trap_monitor.priv.o $(B)/obj/$(1)/$(2)/monitor_svc.priv.o \
              $(if $(filter cf,$(1)),$(B)/obj/$(1)/$(2)/cacheflex_rt.priv.o,)

# ---- per profile: ABI stamp + ELFs ---------------------------------------------------------------
# $(1)=profile key (e.g. cf-512) $(2)=variant $(3)=vlen
define PROFILE_RULES
$(B)/obj/stamp/abi_stamp-$(1).o: $(SW)/firmware/abi_stamp.c $(HDRS) $(CFG_GUEST) $(CFG_PROV)
	@mkdir -p $$(@D)
	$(CC) $(GUEST_CFLAGS) -O2 $(call vdef,$(2)) -DCF_STAMP_PROFILE_CODE=$(CF_PROFILE_CODE_$(1)) \
	  -DCF_STAMP_VLEN_BITS=$(3) -DCF_STAMP_SOURCE_SHA='"$(SOURCE_SHA)"' -DCF_STAMP_BUILD_ID='"$(BUILD_ID)"' -c $$< -o $$@
$(foreach o,$(OPTS),$(foreach p,$(PROGS),$(eval $(call ELF_RULES,$(1),$(2),$(3),$(o),$(p)))))
endef

# $(1)=profile $(2)=variant $(3)=vlen $(4)=opt $(5)=prog
define ELF_RULES
ELF_$(1)_$(4)_$(5) := $(B)/elf/$(1)/$(4)/$(5).elf
ALL_ELFS += $(B)/elf/$(1)/$(4)/$(5).elf
ALL_CHECKS += $(B)/elf/$(1)/$(4)/$(5).verify.json $(B)/elf/$(1)/$(4)/$(5).manifest.json $(B)/elf/$(1)/$(4)/$(5).dis
# rerun invalidation (VERIFICATION_SPEC §6): relinking, re-verifying or re-packaging an image first
# removes its dependent receipts and the build's aggregates, so neither survives a failed rerun
$(B)/elf/$(1)/$(4)/$(5).elf: $(call common_objs,$(2),$(4)) $(B)/obj/$(2)/$(4)/$(call objname,$(PROG_SRC_$(5))).o \
                             $(B)/obj/stamp/abi_stamp-$(1).o $(SW)/compiler/baremetal.ld $(GEN)/cf_memmap.ld $(CFG_GUEST)
	@mkdir -p $$(@D)
	@rm -f $(AGGREGATES) $(B)/elf/$(1)/$(4)/$(5).verify.json $(B)/elf/$(1)/$(4)/$(5).manifest.json
	$(CC) $(LDFLAGS_G) -Wl,-Map=$$(basename $$@).map -o $$@ $(call common_objs,$(2),$(4)) \
	  $(B)/obj/$(2)/$(4)/$(call objname,$(PROG_SRC_$(5))).o $(B)/obj/stamp/abi_stamp-$(1).o $(LDLIBS_G)
# verification precedes packaging: the manifest of an image is built only after (and again checks)
# its verify-elf pass, and a stale manifest never outlives a failed verification of a newer image
$(B)/elf/$(1)/$(4)/$(5).verify.json: $(B)/elf/$(1)/$(4)/$(5).elf $(SW)/compiler/cacheflex_asm.py
	@rm -f $(AGGREGATES) $(B)/elf/$(1)/$(4)/$(5).manifest.json
	$(ASM_PY) verify-elf $$< --variant $(if $(filter cf,$(2)),CF,BL) --vlen $(3) --json $$@ \
	  --hist $(B)/elf/$(1)/$(4)/$(5).hist > /dev/null
$(B)/elf/$(1)/$(4)/$(5).manifest.json: $(B)/elf/$(1)/$(4)/$(5).elf $(B)/elf/$(1)/$(4)/$(5).verify.json \
                                       $(SW)/compiler/cacheflex_asm.py $(CFG_GUEST) $(CFG_PROV)
	@rm -f $(AGGREGATES)
	$(ASM_PY) manifest $$< --profile $(CF_PROFILE_ID_$(1)) --march $(MARCH) --source-sha $(SOURCE_SHA) \
	  --build-id $(BUILD_ID) --out $$@
$(B)/elf/$(1)/$(4)/$(5).dis: $(B)/elf/$(1)/$(4)/$(5).elf $(SW)/compiler/cacheflex_asm.py
	$(ASM_PY) annotate $$< --out $$@
endef

$(foreach k,$(CF_PROFILES),$(eval $(call PROFILE_RULES,$(k),$(word 1,$(subst -, ,$(k))),$(word 2,$(subst -, ,$(k))))))

# ---- CC-T06 order probe ---------------------------------------------------------------------------
PROBES := $(foreach o,$(OPTS),$(B)/probe/order_probe.$(o).o)
$(B)/probe/order_probe.%.o: $(SW)/compiler/order_probe.c $(HDRS) $(CFG_GUEST)
	@mkdir -p $(@D)
	$(CC) $(GUEST_CFLAGS) -$* -DCF_VARIANT_CF=1 -c $< -o $@

# ---- host-model twins -----------------------------------------------------------------------------
HOST_COMMON := $(USER_SRCS) hostemu/cf_emu.c
define HOST_RULES
$(B)/host/$(1)/obj/%.o: $(SW)/runtime/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) -c $$< -o $$@
$(B)/host/$(1)/obj/%.o: $(SW)/firmware/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) -c $$< -o $$@
$(B)/host/$(1)/obj/%.o: $(SW)/kernels/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) -Dmain=cf_app_main -c $$< -o $$@
$(B)/host/$(1)/obj/%.o: $(SW)/apps/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) -Dmain=cf_app_main -c $$< -o $$@
$(B)/host/$(1)/obj/%.o: $(SW)/hostemu/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) $(call privdef,$(1)) -c $$< -o $$@
$(B)/host/$(1)/obj/%.priv.o: $(SW)/firmware/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) $(call privdef,$(1)) -c $$< -o $$@
$(B)/host/$(1)/obj/%.priv.o: $(SW)/runtime/%.c $(HDRS) $(SW)/hostemu/cf_emu.h $(CFG_HOST)
	@mkdir -p $$(@D)
	$(HOSTCC) $(HOST_CFLAGS) $(call vdef,$(1)) $(call privdef,$(1)) -c $$< -o $$@
HOST_OBJS_$(1) := $(foreach s,$(HOST_COMMON),$(B)/host/$(1)/obj/$(call objname,$(s)).o) \
                  $(B)/host/$(1)/obj/host_platform.o $(B)/host/$(1)/obj/monitor_svc.priv.o \
                  $(if $(filter cf,$(1)),$(B)/host/$(1)/obj/cacheflex_rt.priv.o,)
endef
$(foreach v,$(VARIANTS),$(eval $(call HOST_RULES,$(v))))

# $(1)=variant $(2)=prog
define HOST_PROG_RULE
HOST_BINS += $(B)/host/$(1)/$(2)
$(B)/host/$(1)/$(2): $(HOST_OBJS_$(1)) $(B)/host/$(1)/obj/$(call objname,$(PROG_SRC_$(2))).o $(CFG_HOST)
	$(HOSTCC) -o $$@ $$(filter %.o,$$^) -lm
endef
$(foreach v,$(VARIANTS),$(foreach p,$(PROGS),$(eval $(call HOST_PROG_RULE,$(v),$(p)))))

# ---- aggregate reports ----------------------------------------------------------------------------
# exactly this build's images (never a glob of $(B)/elf: leftovers of another configuration are not
# this build); every image's stamp and manifest must carry this build's provenance (IC-001), and the
# report must account for every image and still match its receipts before anything consumes it
$(B)/build_manifest.json: $(ALL_CHECKS) $(SW)/compiler/build_report.py $(SW)/compiler/cacheflex_asm.py $(CFG_GUEST) $(CFG_PROV)
	$(PYTHON) $(SW)/compiler/build_report.py --build $(B) --cc $(CC) $(TC_GUEST_ARGS) --march $(MARCH) \
	  --mabi $(MABI) --opts "$(OPTS)" --env $(ENV) --source-sha $(SOURCE_SHA) --build-id $(BUILD_ID) \
	  --out $@ $(ALL_ELFS)
$(B)/capability_report.json: $(B)/build_manifest.json $(CFG_GUEST)
	$(PYTHON) $(SW)/compiler/build_report.py --check $< --build $(B) $(ALL_ELFS)
	$(ASM_PY) capability-report --march $(MARCH) --mabi $(MABI) $(TC_GUEST_ARGS) \
	  --receipt $(B)/build_manifest.json --out $@

# the toolchain-id / build_report.py arguments of this build's toolchain identity, one per line (tests)
.PHONY: print-toolchain-args
print-toolchain-args:
	@printf '%s\n' $(TC_GUEST_ARGS)

.PHONY: all guest host probe clean gen
gen: $(GEN)/cf_registry_gen.h $(GEN)/cf_memmap.ld $(GEN)/profiles.mk
guest: gen $(ALL_ELFS) $(ALL_CHECKS) $(B)/build_manifest.json $(B)/capability_report.json
host: gen $(HOST_BINS)
probe: gen $(PROBES)
all: guest host probe
.DEFAULT_GOAL := all

clean:
	rm -rf $(B)
