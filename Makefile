# CacheFlex reproducible entry points (BUILD_REPRO_SPEC.md section 4).
# Targets whose flow or hardware is not available return an actionable BLOCKED receipt
# (exit 2) under out/<date>/<run_id>/<profile>/manifest.json; nothing ever reports a fake PASS.
#
# Server safety: TMPDIR on /data2, SBT_OPTS="-Xmx8g -Xss8m", OCELOT_JOBS/CF_JOBS capped at 8
# (scripts/lib/common.sh clamps them), and top-level targets never run in parallel.

SHELL := /bin/bash
.DEFAULT_GOAL := help
.NOTPARALLEL:

export TMPDIR := /workspace/tmp
export SBT_OPTS := -Xmx8g -Xss8m
OCELOT_JOBS ?= 8
CF_JOBS ?= 8
export OCELOT_JOBS CF_JOBS

WIDTHS := 128 256 512 1024 2048
U50_RUNS := scalar rvv cf linux

RTL_BL := $(addprefix rtl-bl-,$(WIDTHS))
RTL_CF := $(addprefix rtl-cf-,$(WIDTHS))
RTL_LINUX := $(addprefix rtl-linux-,$(WIDTHS))
U50_SYNTH := $(addprefix u50-synth-,$(WIDTHS))
U50_ROUTE := $(addprefix u50-route-,$(WIDTHS))
U50_RUN := $(addprefix u50-run-,$(U50_RUNS))

.PHONY: help check-sources check-host check-contracts check-oracle check-sw check-rtl check-linux \
        check-host-sw check-fpga check-all contracts-generate contracts-audit source-lock host-snapshot \
        arm-reference-rerun $(RTL_BL) $(RTL_CF) $(RTL_LINUX) $(U50_SYNTH) $(U50_ROUTE) $(U50_RUN)

help:
	@echo "Phase-0 gates:   check-sources check-host check-contracts check-oracle"
	@echo "Domain checks:   check-sw check-rtl check-linux check-host-sw check-fpga (check-all runs every check)"
	@echo "Contracts:       contracts-generate contracts-audit source-lock host-snapshot"
	@echo "RTL:             rtl-{bl,cf,linux}-{$(subst $(eval) ,$(comma),$(WIDTHS))}"
	@echo "U50:             u50-synth-<w> u50-route-<w> u50-run-{scalar,rvv,cf,linux}"
	@echo "Arm reference:   arm-reference-rerun"
comma := ,

check-sources:
	bash scripts/check_sources.sh

check-host:
	bash scripts/check_host.sh

check-contracts:
	bash scripts/check_contracts.sh

check-oracle:
	bash scripts/check_oracle.sh

check-sw:
	bash scripts/check_sw.sh

check-rtl:
	bash scripts/check_rtl.sh

check-linux:
	bash scripts/check_linux.sh

check-host-sw:
	bash scripts/check_host_sw.sh

check-fpga:
	bash scripts/check_fpga.sh

check-all: check-contracts check-oracle check-sw check-host-sw check-rtl check-linux check-fpga

contracts-generate:
	python3 contracts/gen_contracts.py --generate

contracts-audit:
	python3 contracts/audit_isa_conflicts.py --write

source-lock:
	bash scripts/check_sources.sh --write-lock

host-snapshot:
	bash scripts/check_host.sh --write

$(RTL_BL): rtl-bl-%:
	bash scripts/run_rtl.sh bl $*

$(RTL_CF): rtl-cf-%:
	bash scripts/run_rtl.sh cf $*

$(RTL_LINUX): rtl-linux-%:
	bash scripts/run_rtl.sh linux $*

$(U50_SYNTH): u50-synth-%:
	bash scripts/run_u50.sh synth $*

$(U50_ROUTE): u50-route-%:
	bash scripts/run_u50.sh route $*

$(U50_RUN): u50-run-%:
	bash scripts/run_u50.sh run $*

arm-reference-rerun:
	bash scripts/run_arm_reference.sh
