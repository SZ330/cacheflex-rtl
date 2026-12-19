#!/usr/bin/env bash
# V1 sw-compiler check: generated headers compile (host + RISC-V guest), .insn golden encodings
# assemble bit-exactly with GCC 13.2.0, and FP16 gating keeps scalar FP16 out of guest objects;
# then the real sw/ build (every guest ELF at -O0/-O3 with the native GCC 13.2.0 toolchain, verified,
# plus the order probe and the host-model twins; bounded -j${CF_JOBS} <= 8) and the tests/sw domain
# suite.  A failing build fails the check.  sw/ without tests/sw exits 3 (NOT_RUN); before the sw
# domain starts (neither exists) the CC/BE gates are reported NOT_RUN and the check exits 0.
set -uo pipefail
CF_CHECK_NAME=check_sw
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
if [ -f "${CF_ROOT}/sw/Makefile" ]; then
  cf_log "-- build: make -C sw -j${CF_JOBS} all (TMPDIR=${TMPDIR})"
  build_log="$(mktemp "${TMPDIR}/check_sw_build.XXXXXX.log")" || cf_die "mktemp failed"
  if ! make -C "${CF_ROOT}/sw" -j"${CF_JOBS}" all >"${build_log}" 2>&1; then
    tail -n 60 "${build_log}" >&2
    cf_die "sw build FAILED (full log: ${build_log})"
  fi
  cf_python - "${CF_ROOT}/sw/build/build_manifest.json" <<'PY' || cf_die "sw build manifest reports failures"
import json, sys
m = json.load(open(sys.argv[1]))
ok = sum(1 for i in m["images"] if i["verify_pass"])
print("[check_sw] sw build OK: %s; %d/%d guest images verified (%s)" % (m["toolchain"]["version"], ok, len(m["images"]),
      " ".join(m["opts"])))
sys.exit(0 if m["pass"] and ok == len(m["images"]) else 1)
PY
  rm -f "${build_log}"
fi
cf_domain_check sw tests/test_generated_headers_compile.py tests/sw "CC-001..005, BE-01..07" sw
