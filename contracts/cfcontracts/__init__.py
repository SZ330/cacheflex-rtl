"""Reference library for the frozen CacheFlex Phase-0 interface registry.

Everything here derives from contracts/interface_registry.json; no module
hard-codes a cross-stack constant on its own.
"""

from .registry import REGISTRY_PATH, REPO_ROOT, load_registry, to_int  # noqa: F401
