# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/paths.py
"""Where the shared data files live: ``registry/`` at the repo root.

The registry holds the files every backend reads (models, prices, model facts, the settings
policy, profiles, system prompts, model sets). ``RESEARCH_REGISTRY`` names it (set in the
Docker images); without it the first ``registry/`` holding ``models.yaml`` above this file
is used (a checkout).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

REGISTRY_ENV: Final = "RESEARCH_REGISTRY"


def registry_root() -> Path:
    """The registry folder (raises when there is none)."""
    value = os.environ.get(REGISTRY_ENV, "").strip()
    if value:
        return Path(value)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "registry"
        if (candidate / "models.yaml").is_file():
            return candidate
    raise RuntimeError(f"no registry/ found above {__file__}; set {REGISTRY_ENV}")
