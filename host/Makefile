# host/ - AMD Alveo U50 host control library, JSON CLI tools and unit tests
# (U50_FPGA_HOST_SPEC.md sections 3-4).  Driven by tests/host (scripts/check_host_sw.sh).
#
#   make -C host [BUILD_DIR=<dir>]          library, CLI tools (bin/u50-*) and the unit-test binary
#   make -C host test                       run the C unit tests (mock device)
#   make -C host U50_WITH_XRT=1             also link the XRT backend (needs $XILINX_XRT)
#
# Constants come only from contracts/generated/*.h and $(BUILD_DIR)/gen/u50_registry_gen.h, which is
# generated from contracts/interface_registry.json at build time (never edited by hand).

HOST_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
REPO_ROOT := $(abspath $(HOST_DIR)/..)
BUILD_DIR ?= $(HOST_DIR)/build
GEN_DIR := $(BUILD_DIR)/gen
OBJ_DIR := $(BUILD_DIR)/obj
BIN_DIR := $(BUILD_DIR)/bin
CONTRACTS := $(REPO_ROOT)/contracts
REGISTRY := $(CONTRACTS)/interface_registry.json
PYTHON ?= python3

# BUILD_REPRO_SPEC host C/C++ toolchain: gcc-toolset-14 when installed.
GT14 := /opt/rh/gcc-toolset-14/root/usr/bin
ifeq ($(origin CC),default)
CC := $(if $(wildcard $(GT14)/gcc),$(GT14)/gcc,cc)
endif
ifeq ($(origin CXX),default)
CXX := $(if $(wildcard $(GT14)/g++),$(GT14)/g++,c++)
endif
AR := ar

WARN := -Wall -Wextra -Werror -Wno-format-truncation
CPPFLAGS += -D_GNU_SOURCE -I$(HOST_DIR)/include -I$(HOST_DIR)/src -I$(CONTRACTS)/generated -I$(GEN_DIR) \
            -DU50_REPO_ROOT='"$(REPO_ROOT)"' -MMD -MP
CFLAGS ?= -O2 -g
CFLAGS += -std=c11 $(WARN)
CXXFLAGS ?= -O2 -g
CXXFLAGS += -std=c++17 $(WARN)
LDLIBS += -lm

LIB_SRCS := u50_util.c u50_json.c u50_mock.c u50_xrt.c u50_host.c u50_load.c u50_oracle.c u50_receipt.c u50_handoff.c
LIB_OBJS := $(addprefix $(OBJ_DIR)/,$(LIB_SRCS:.c=.o))
ifeq ($(U50_WITH_XRT),1)
ifeq ($(XILINX_XRT),)
$(error U50_WITH_XRT=1 needs XILINX_XRT (source /opt/xilinx/xrt/setup.sh))
endif
CPPFLAGS += -DU50_WITH_XRT -I$(XILINX_XRT)/include
LIB_OBJS += $(OBJ_DIR)/u50_xrt_impl.o
LDLIBS += -L$(XILINX_XRT)/lib -lxrt_coreutil -lstdc++ -luuid
endif
LIB := $(BUILD_DIR)/libu50host.a
TOOLS := u50-info u50-load u50-run u50-dump u50-reset u50-bench u50-oracle
TOOL_BINS := $(addprefix $(BIN_DIR)/,$(TOOLS))
UNIT := $(BIN_DIR)/test_u50_unit
CXX_CHECK := $(BIN_DIR)/test_u50_cxx

.PHONY: all lib tools test clean gen
all: lib tools $(UNIT) $(CXX_CHECK)
lib: $(LIB)
tools: $(TOOL_BINS)
gen: $(GEN_DIR)/u50_registry_gen.h

$(GEN_DIR)/u50_registry_gen.h: $(REGISTRY) $(HOST_DIR)/tools/gen_u50_registry.py
	@mkdir -p $(@D)
	$(PYTHON) $(HOST_DIR)/tools/gen_u50_registry.py $(REGISTRY) $@

$(OBJ_DIR)/%.o: $(HOST_DIR)/src/%.c $(GEN_DIR)/u50_registry_gen.h
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

$(OBJ_DIR)/u50_xrt_impl.o: $(HOST_DIR)/src/u50_xrt_impl.cpp $(GEN_DIR)/u50_registry_gen.h
	@mkdir -p $(@D)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -c $< -o $@

$(LIB): $(LIB_OBJS)
	@mkdir -p $(@D)
	rm -f $@
	$(AR) rcs $@ $^

$(OBJ_DIR)/u50_cli.o: $(HOST_DIR)/cli/u50_cli.c $(GEN_DIR)/u50_registry_gen.h
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

$(BIN_DIR)/u50: $(OBJ_DIR)/u50_cli.o $(LIB)
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

# One multi-call binary; each tool name selects its command (argv[0]).
$(TOOL_BINS): $(BIN_DIR)/u50
	ln -sf u50 $@

$(OBJ_DIR)/test_u50_unit.o: $(HOST_DIR)/tests/test_u50_unit.c $(GEN_DIR)/u50_registry_gen.h
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

$(UNIT): $(OBJ_DIR)/test_u50_unit.o $(LIB)
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

# The public header must be usable from C++ (C/C++ library, HOST-001).
$(CXX_CHECK): $(HOST_DIR)/tests/test_u50_cxx.cpp $(LIB) $(HOST_DIR)/include/u50_host.h
	@mkdir -p $(@D)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -o $@ $< $(LIB) $(LDLIBS)

test: $(UNIT) $(CXX_CHECK)
	$(UNIT)
	$(CXX_CHECK)

clean:
	rm -rf $(BUILD_DIR)

-include $(wildcard $(OBJ_DIR)/*.d)
