"""Where the shared data files live: ``registry/`` at the repo root.

``RESEARCH_REGISTRY`` names it (set in the Docker image); without it the first ``registry/``
holding ``models.yaml`` above this file is used (a checkout).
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
        root = Path(value)
        if not root.is_dir():
            raise FileNotFoundError(f"{REGISTRY_ENV}={value} is not a folder")
        return root
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "registry"
        if (candidate / "models.yaml").is_file():
            return candidate
    raise FileNotFoundError(f"no registry/ found; set {REGISTRY_ENV}")
