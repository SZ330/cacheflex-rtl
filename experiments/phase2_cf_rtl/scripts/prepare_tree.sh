#!/bin/bash
# Build the CacheFlex overlay tree $P2_CY = pinned 3rdparty/chipyard + hw/cacheflex/overlay.
#
#   prepare_tree.sh            (idempotent; keeps sbt target/ dirs so Scala compiles stay incremental)
#
# * fails closed when an overlaid pinned file drifted (overlay.py verify) or a pinned repo the overlay
#   touches is dirty (the build must be attributable to the pinned SHAs + the overlay hash);
# * copies contracts/generated/CacheFlexContracts.scala (the registry-generated Scala constants) into the
#   cacheflex-contracts sbt project of the overlay tree, after checking its registry SHA-256 header;
# * writes $P2_CY/cacheflex_provenance.json (pinned SHAs, overlay hash, contracts hash).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"

OVL_TOOL="$P2_DIR/scripts/overlay.py"
python3 "$OVL_TOOL" verify

for r in "" generators/boom generators/sifive-cache generators/rocket-chip; do
  d="$CY_DIR/$r"
  if [ -n "$(git -C "$d" status --porcelain --untracked-files=no --ignore-submodules=all)" ]; then
    echo "prepare_tree: pinned repo 3rdparty/chipyard/$r has local modifications; refusing to build" >&2
    exit 1
  fi
done

mkdir -p "$P2_CY"
# Pristine copy: no VCS metadata, no software/ (FireMarshal, unused by the simulator build), keep sbt
# products (target/, project/target, project/project) and the overlay-managed files untouched.
EXCL="$P2_OUT/rsync_exclude.txt"
{
  echo "- .git"
  echo "- /software/"
  echo "- /toolchains/"
  echo "P target/"
  echo "P /project/target/"
  echo "P /project/project/"
  echo "P /generators/cacheflex-contracts/"
  echo "P /cacheflex_provenance.json"
  python3 - "$P2_HW/overlay_manifest.json" <<'PY'
import json, sys
for rel in json.load(open(sys.argv[1]))["files"]:
    print("P /" + rel)
    print("- /" + rel)
PY
} > "$EXCL"
rsync -a --delete --filter="merge $EXCL" "$CY_DIR/" "$P2_CY/"
python3 "$OVL_TOOL" apply "$P2_CY"

# Registry-generated Scala contracts (no hand-duplicated constants in the RTL).
GEN="$P2_ROOT/contracts/generated/CacheFlexContracts.scala"
REG_SHA="$(sha256sum "$P2_ROOT/contracts/interface_registry.json" | cut -d' ' -f1)"
grep -q "Registry SHA-256: $REG_SHA" "$GEN" || {
  echo "prepare_tree: $GEN is stale (registry SHA-256 $REG_SHA); run make contracts-generate" >&2; exit 1; }
CDST="$P2_CY/generators/cacheflex-contracts/src/main/scala/CacheFlexContracts.scala"
mkdir -p "$(dirname "$CDST")"
cmp -s "$GEN" "$CDST" || cp "$GEN" "$CDST"

python3 - "$P2_CY/cacheflex_provenance.json" "$CY_DIR" "$P2_ROOT" "$REG_SHA" "$(python3 "$OVL_TOOL" hash)" <<'PY'
import json, subprocess, sys
out, cy, root, reg, ovl = sys.argv[1:]
def head(d):
    return subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
prov = {
    "schema": "cacheflex-provenance/1",
    "parent": head(root),
    "chipyard": head(cy),
    "boom": head(cy + "/generators/boom"),
    "sifive_cache": head(cy + "/generators/sifive-cache"),
    "rocket_chip": head(cy + "/generators/rocket-chip"),
    "overlay": "hw/cacheflex/overlay",
    "overlay_sha256": ovl,
    "interface_registry_sha256": reg,
}
old = None
try:
    old = json.load(open(out))
except (OSError, ValueError):
    pass
if old != prov:
    json.dump(prov, open(out, "w"), indent=1, sort_keys=True)
print(json.dumps(prov))
PY
