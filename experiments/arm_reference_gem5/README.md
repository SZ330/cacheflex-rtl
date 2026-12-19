# Gate G4 — isolated 191-cell Arm SVE / gem5 reference reproduction

`REFERENCE_REPRODUCTION` only: `environment = arm_reference_gem5`, `runtime_mode = arm_reference`
(BENCHMARK_PERF_SPEC.md §4; VERIFICATION_SPEC.md SIM-004, SIM-T13, IT-115, RESULT_SCHEMA; BUILD_REPRO_SPEC.md
§§3–4 build product 5 / `arm-reference-rerun`; SPEC.md SYS-06/SYS-08/SYS-15). Nothing here is ever an RVV/U50
result, and no RVV/U50 number is ever written here.

`3rdparty/cacheflex-ae` is **read-only**. The harness reads it only through the pinned commit's git objects
(`git show <pin>:<path>`, `git archive <pin>`). Any build or run happens in an out-of-tree staged copy under
`$ARMREF_WORK_ROOT` (default `/data2/$USER/armref/work`), with `TMPDIR` on `/data2` and parallelism capped at `-j8`.

## Layout

| Path | Role |
|---|---|
| `run_reference.sh` | `arm-reference-rerun` entry point (exit 0 PASS, 1 FAIL/error, 2 BLOCKED) |
| `armref_cli.py` | CLI: `manifest`, `preflight`, `run`, `validate`, `parse-comparator` |
| `armref/grid.py` | derives / validates the immutable 191-cell manifest |
| `manifest/arm_reference_191.json` | the frozen manifest (pinned SHA, best.json + pinned-file digests, 191 cells) |
| `armref/preflight.py` | host prerequisite probes with full per-probe logs |
| `armref/evidence.py` | per-cell `config.ini` / `stats.txt` / `CHECKSUM_LOGICAL*` / `spmReads` checks, 1.5% checksum audit |
| `armref/comparator.py` | fail-closed parser for the unmodified 5% comparator (`scripts/compare_results.py`) |
| `armref/receipts.py` | RESULT_SCHEMA receipt builders + strict `arm_reference_gem5` validator |
| `armref/runner.py` | orchestration: BLOCKED, or stage → build → smoke → `run_all.sh -j 8` → comparator → receipts |
| `check.sh` | self-check: manifest drift, unit tests (strict), live preflight, published-run validation |
| `tests/` | self-contained pytest suite (never builds or runs gem5) |

## The fixed grid (191 = 21 + 42 + 12 + 108 + 8)

| Suite | Pinned source | Widths (bits) | Cells |
|---|---|---|---:|
| Capacity | `experiments/capacity_motivation/best.json` | 512, 1024, 2048 | 21 |
| GEMM (W1–W7 × BL/CF) | `experiments/vl_length/best.json` | 512, 1024, 2048 | 42 |
| Alternatives (W3/W5 × 6) | `experiments/software_alternatives/best.json` | 2048 | 12 |
| Layer (LLaMA-3.2-1B / BERT-Base) | `experiments/end2end/best.json` | 512, 2048 | 108 |
| Attention (T = 1024/2048) | `experiments/end2end/table4_best.json` | 512, 2048 | 8 |

gem5 `sve_vl_se` counts 128-bit quadwords (VL4/8/16 = 512/1024/2048-bit). Cell ids are
`ARMREF-<SUITE>-<VLEN>-<name>`; variants carry an `ARM-` prefix (`ARM-BL`, `ARM-CF`, `ARM-BL+FA`, `ARM-CF+FA`,
`ARM-SHARED`, `ARM-BL-L1D64K-320GBps`, `ARM-CF-DEDICATEDBW`, ...) so they can never be mistaken for the RISC-V
BL/CF L2 grid. Any 1024-bit Alternatives/Layer/Attention cell is rejected (it belongs under `extensions/` as
`PROJECT_EXTENSION`). `manifest --check` re-derives the manifest from the pinned commit and requires byte equality.

## Usage

```bash
python3 experiments/arm_reference_gem5/armref_cli.py manifest --check     # frozen grid == pinned submodule
python3 experiments/arm_reference_gem5/armref_cli.py preflight            # 0 = all present, 2 = blocked
bash    experiments/arm_reference_gem5/run_reference.sh --jobs 8 --publish  # out/<date>/<run_id>/arm_reference/
python3 experiments/arm_reference_gem5/armref_cli.py validate results/arm_reference_gem5/<run_id>
bash    experiments/arm_reference_gem5/check.sh                           # harness self-check
```

`--publish` copies the run directory to `results/arm_reference_gem5/<run_id>/`. Runs are immutable: an existing
`run_id` is never overwritten.

### Prerequisites (each is a probe; a missing one yields an actionable BLOCKED receipt)

| Probe | Requirement | Override |
|---|---|---|
| `host_platform` | x86-64 Linux | — |
| `ae_pin` | submodule clean at the `contracts/source_lock.json` pin == parent gitlink | — |
| `python`, `python_dev` | Python 3.11/3.12 with `Python.h`, `libpythonX.Y.so`, `pythonX.Y-config`, venv | `ARMREF_PYTHON` |
| `python_requirements` | the pinned `requirements.txt` (scons 4.10.1, numpy 2.4.4, matplotlib 3.11.0, ...) | `ARMREF_VENV` |
| `host_gcc` | GCC/G++ 10–14 (default newest `/opt/rh/gcc-toolset-1[0-4]`) | `ARMREF_HOST_GCC_DIR` |
| `aarch64_gcc` | Arm GNU Toolchain 15.2.rel1 `aarch64-none-linux-gnu-g++` compiling+linking SVE/FP16 at `-O3 -march=armv8.2-a+sve+fp16` | `ARMREF_TOOLS_DIR`, `ARMREF_CROSS_TC` |
| `qemu` | `qemu-aarch64-static` 7.2.0 (the hash-pinned v7.2.0-1 is preferred; its sha256 and pin match are recorded) | `ARMREF_TOOLS_DIR`, `ARMREF_QEMU` |
| `network` | HTTPS to PyPI and the pinned `setup_tools.sh` download hosts (developer.arm.com, github.com); probed only while something still needs bootstrapping | `ARMREF_NET_URLS`, `*_proxy` / `no_proxy` |
| `gem5_build_deps` | make, m4, pkg-config, wget, tar, xz, sha256sum, git, zlib headers | — |
| `disk` | ≥ 20 GiB free for the work root on `/data2` (or the git-ignored `out/`), `TMPDIR` not on `/tmp` | `ARMREF_WORK_ROOT` |
| `parallelism` | `--jobs` in 1..8 (`run_reference.sh` clamps larger values to 8) | — |

Provisioning in dependency order (exactly what the BLOCKED receipts' `next_action` fields say; `$H` is
`ARMREF_HOME`, default `/data2/$USER/armref`):

```bash
sudo dnf install -y python3.11-devel                                     # Python.h, libpython3.11.so, python3.11-config
python3.11 -m venv $H/venv && $H/venv/bin/python -m pip install -r 3rdparty/cacheflex-ae/requirements.txt
mkdir -p $H && PATH=$H/venv/bin:$PATH CACHEFLEX_ROOT=$H bash 3rdparty/cacheflex-ae/scripts/setup_tools.sh
bash experiments/arm_reference_gem5/run_reference.sh --jobs 8 --publish
```

`setup_tools.sh` is the artifact's own hash-verified installer; with `CACHEFLEX_ROOT` pointing outside the
submodule it writes only `$H/tools` (it needs internet access and a 3.11/3.12 `python3`, hence the venv on PATH).

## What a run does when every prerequisite is present

1. `git archive <pin>` into `$ARMREF_WORK_ROOT/<run_id>/cacheflex-ae`; every pinned file the run depends on
   (`run_all.sh`, `scripts/compare_results.py`, the five `best.json`, ...) must be byte-identical to its blob.
2. Symlink the provisioned toolchain/QEMU/venv to the paths `setup_env.sh` expects (`tools/`, `.venv`).
3. `scons build/ARM/gem5.opt -j8`, `scons build/arm64/abi/arm64/m5op.o arm64.CROSS_COMPILE=aarch64-none-linux-gnu- -j8`
   (+ the SETUP.md copy to `build/arm64/out/`), `tests/smoke_qemu.sh`, `kernels/gemm/cacheflex/build.sh`,
   `tests/smoke_gem5.sh`.
4. The unmodified `bash run_all.sh -j 8` (optional `--timeout-hours`; a timeout after launch is `FAIL`), then the
   unmodified comparator again standalone for a clean log + exit code.
5. Post-run: staged pinned files and the read-only submodule must be untouched.
6. Per cell: copy `config.ini`, `stats.txt`, gem5 log to `evidence/<suite>/<vlen>/<name>/`; check clean exit, no
   crash marker, ROI stats block, SVE VL, `spmReads > 0` for every CacheFlex cell (0 for cache-only cells),
   unique finite `CHECKSUM_LOGICAL*`; audit checksum groups at 1.5%.

A cell is `PASS` only if its own checks pass **and** `run_all.sh` exited 0, the comparator log parses as exactly one
`RESULT COMPARISON PASSED: limit=5% (...)` with exit 0 and a `[CHECK]` line for each of the five data files, the
1.5% checksum audit passed, and nothing pinned was modified. G4 is `PASS` only if all 191 cells are `PASS`.

Checksum and SPM rules (BENCHMARK_PERF_SPEC.md §4 as amended by SPE-133):
- The run-level `checksum_receipts.json` must cover all 79 cells whose pinned kernel prints `CHECKSUM_LOGICAL*`:
  21 Capacity, 42 GEMM, 12 Alternatives (`_L1` / `_WEIGHTED_L1`) and 4 BERT LayerNorm. Each checksum must be
  present, finite and within 1.5% of its BL/CF group.
- The other 112 Layer/Attention cells print no checksum. They carry the run-level file as their `checksum_logical`
  artifact, and their own log is never labelled as a checksum receipt. They are judged by clean exit, ROI stats,
  `system.l2.spmReads` and the comparator.
- `system.l2.spmReads` must be > 0 in all 76 CacheFlex (SPM) cells and == 0 in all 115 cache-only cells.
`reproduce.sh` re-plotting of the shipped measurements is never a substitute, and any artifact path under
`results/reference/` is rejected.

## Receipts

`<run>/manifest.json` is the G4 gate receipt (`test_id G4`, `cell_id ARMREF-G4-191`, VLEN 0);
`<run>/cells/<suite>/<cell_id>.json` are the 191 per-cell receipts (`test_id IT-115`). All pass
`contracts/validate_receipt.py --expected-environment arm_reference_gem5` and the stricter
`armref_cli.py validate`, which additionally binds every receipt to the pinned SHA and the frozen-manifest digest,
re-reads the comparator log / stats / checksum artifacts for PASS, requires exactly the 191 manifest cells with
coherent statuses, and verifies `SHA256SUMS`. Artifact paths are relative to the receipt's directory.
