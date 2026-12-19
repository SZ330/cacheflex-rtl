# Gate G4 — Arm SVE / gem5 reference reproduction: **BLOCKED**

- run_id: `20261219T074606Z-armref-56c523c4` (2026-12-19T07:46:06Z)
- environment `arm_reference_gem5`, runtime_mode `arm_reference`, classification `REFERENCE_REPRODUCTION`
- pinned `3rdparty/cacheflex-ae` 96084d8f693a87e13efaa1bcd9fec24f52c57643 (read-only; never modified)
- frozen manifest `arm_reference_191.json` sha256 e092bb61fc4e39a3a6349dc12a304781f4197d93551a1917767603bd239a182d
- comparator (unmodified 5%, `scripts/compare_results.py`): not run

## Cells (191 = 21 Capacity + 42 GEMM + 12 Alternatives + 108 Layer + 8 Attention)

| Suite | Expected | PASS | FAIL | BLOCKED |
|---|---:|---:|---:|---:|
| Capacity | 21 | 0 | 0 | 21 |
| GEMM | 42 | 0 | 0 | 42 |
| Alternatives | 12 | 0 | 0 | 12 |
| Layer | 108 | 0 | 0 | 108 |
| Attention | 8 | 0 | 0 | 8 |

No gem5 cell was built or simulated and no PASS is claimed (SYS-08). `reproduce.sh` re-plotting of the shipped measurements was **not** used as a substitute for G4.

## Blockers

- **python_dev: Python.h missing (/usr/include/python3.11/Python.h); shared libpython development link missing (/usr/lib64/libpython3.11.so); python3.11-config missing**
  - prerequisite: Python 3.11/3.12 development headers, libpython and venv (gem5 embeds Python)
  - evidence: probe_logs/python_dev.log; preflight.json
  - next action: `Install the development package of the selected interpreter (RHEL 8: sudo dnf install -y python3.11-devel) or point ARMREF_PYTHON at a 3.11/3.12 build with Python.h and libpython.`
- **python_requirements: pinned requirements not satisfied: scons==4.10.1 (found None), numpy==2.4.4 (found None), matplotlib==3.11.0 (found None), contourpy==1.3.3 (found None), cycler==0.12.1 (found None), fonttools==4.63.0 (found None), kiwisolver==1.5.0 (found None), packaging==26.0 (found None), pillow==12.3.0 (found None), pyparsing==3.3.2 (found None), python-dateutil==2.9.0 (found None), six==1.17.0 (found None)**
  - prerequisite: pinned 3rdparty/cacheflex-ae requirements.txt (scons 4.10.1, numpy, matplotlib, ...) in a Python 3.11/3.12 environment
  - evidence: probe_logs/python_requirements.log; preflight.json
  - next action: `/usr/bin/python3.11 -m venv /workspace/armref/venv && /workspace/armref/venv/bin/python -m pip install -r 3rdparty/cacheflex-ae/requirements.txt (needs PyPI or a wheelhouse), then rerun with ARMREF_VENV=/workspace/armref/venv`
- **aarch64_gcc: Arm GNU Toolchain 15.2.rel1 (aarch64-none-linux-gnu-g++ 15.2) not found; seen: /usr/lib64/ccache/aarch64-linux-gnu-g++=12.1.1 (rejected: not the aarch64-none-linux-gnu 15.2 toolchain); /usr/lib64/ccache/aarch64-linux-gnu-gcc=12.1.1 (rejected: not the aarch64-none-linux-gnu 15.2 toolchain)**
  - prerequisite: AArch64 GCC 15.2 (arm-gnu-toolchain-15.2.rel1-x86_64-aarch64-none-linux-gnu, aarch64-none-linux-gnu-g++) with -O3 -march=armv8.2-a+sve+fp16
  - evidence: probe_logs/aarch64_gcc.log; preflight.json
  - next action: `mkdir -p /workspace/armref && PATH=/workspace/armref/venv/bin:$PATH CACHEFLEX_ROOT=/workspace/armref bash 3rdparty/cacheflex-ae/scripts/setup_tools.sh (hash-verified Arm GNU Toolchain 15.2.rel1 + QEMU 7.2.0 into /workspace/armref/tools; needs internet; the read-only submodule is not written), then rerun with ARMREF_TOOLS_DIR=/workspace/armref/tools`
- **qemu: qemu-aarch64(-static) 7.2.0 not found; seen: none**
  - prerequisite: QEMU 7.2.0 user-mode qemu-aarch64-static
  - evidence: probe_logs/qemu.log; preflight.json
  - next action: `mkdir -p /workspace/armref && PATH=/workspace/armref/venv/bin:$PATH CACHEFLEX_ROOT=/workspace/armref bash 3rdparty/cacheflex-ae/scripts/setup_tools.sh (installs the pinned qemu-aarch64-static v7.2.0-1, sha256 dce64b2dc6b005485c7aa735a7ea39cb0006bf7e5badc28b324b2cd0c73d883f, into /workspace/armref/tools/usr/bin), then rerun with ARMREF_TOOLS_DIR=/workspace/armref/tools`
- **gem5 build/ARM/gem5.opt + m5op.o were not built and run_all.sh -j 8 was not launched because mandatory prerequisites are missing (python_dev, python_requirements, aarch64_gcc, qemu)**
  - prerequisite: every BENCHMARK_PERF_SPEC.md section 4 prerequisite present, then an out-of-tree gem5 ARM build at -j8 and the unmodified run_all.sh -j 8 + 5% comparator
  - evidence: preflight.json and probe_logs/ in the run directory
  - next action: `after resolving the blockers above: bash experiments/arm_reference_gem5/run_reference.sh --jobs 8 --publish`

## Host preflight

| Probe | OK | Detail |
|---|---|---|
| host_platform | yes | Linux/x86_64 |
| ae_pin | yes | pinned and clean |
| python | yes | selected /usr/bin/python3.11 (3.11.11) |
| python_dev | **no** | Python.h missing (/usr/include/python3.11/Python.h); shared libpython development link missing (/usr/lib64/libpython3.11.so); python3.11-config missing |
| python_requirements | **no** | pinned requirements not satisfied: scons==4.10.1 (found None), numpy==2.4.4 (found None), matplotlib==3.11.0 (found None), contourpy==1.3.3 (found None), cycler==0.12.1 (found None), fonttools==4.63.0 (found None), kiwisolver==1.5.0 (found None), packaging==26.0 (found None), pillow==12.3.0 (found None), pyparsing==3.3.2 (found None), python-dateutil==2.9.0 (found None), six==1.17.0 (found None) |
| host_gcc | yes | gcc/g++ 14.2.1 in /opt/rh/gcc-toolset-14/root/usr/bin |
| aarch64_gcc | **no** | Arm GNU Toolchain 15.2.rel1 (aarch64-none-linux-gnu-g++ 15.2) not found; seen: /usr/lib64/ccache/aarch64-linux-gnu-g++=12.1.1 (rejected: not the aarch64-none-linux-gnu 15.2 toolchain); /usr/lib64/ccache/aarch64-linux-gnu-gcc=12.1.1 (rejected: not the aarch64-none-linux-gnu 15.2 toolchain) |
| qemu | **no** | qemu-aarch64(-static) 7.2.0 not found; seen: none |
| network | yes | reachable: https://pypi.org/simple/, https://developer.arm.com/, https://github.com/ |
| gem5_build_deps | yes | all present |
| disk | yes | 760.0 GiB free at /workspace |
| parallelism | yes | jobs=8 |

## Reproduce / validate

```
bash experiments/arm_reference_gem5/run_reference.sh --jobs 8 --publish
python3 experiments/arm_reference_gem5/armref_cli.py validate <run_dir>
```
