# First copied on 2026-11-02 from harness/src/harness/prompts.py (commit 68cdd32); reduced on
# 2026-11-04 to the system prompts this backend loads.
"""System prompts, versioned as files: ``registry/prompts/system/<scaffold>/<version>.md``.

The text after an optional HTML comment header (for reviewers) is what the model sees. It is
checked on load: it must not contain a word that signals a study (``STUDY_WORDS``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from agent_lc.common.paths import registry_root
from agent_lc.common.yaml_io import SpecError

SYSTEM_PROMPTS_DIR: Final = registry_root() / "prompts"

# Words that signal a study. They never appear in anything the agent sees. Whole words and
# their forms ("tests", "replayed"); "attestation" or "latest" do not match.
STUDY_WORDS: Final = re.compile(r"(?i)\b(research|experiment|test|replay)\w*")


def check_model_visible(text: str, where: str) -> str:
    """Return text unchanged, or raise if it contains a study word."""
    match = STUDY_WORDS.search(text)
    if match:
        raise ValueError(f"{where}: model-visible text contains {match.group(0)!r}")
    return text


def load_text(kind: str, ref: str, root: Path = SYSTEM_PROMPTS_DIR) -> str:
    """Load ``prompts/<kind>/<name>/<version>.md`` for ``ref`` = ``name@version``."""
    name, _, version = ref.partition("@")
    path = root / kind / name / f"{version}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecError(f"{path}: cannot read file ({exc.strerror})") from exc
    if text.startswith("<!--"):
        text = text.split("-->", 1)[1].lstrip("\n")
    try:
        return check_model_visible(text.strip() + "\n", str(path))
    except ValueError as exc:
        raise SpecError(str(exc)) from exc
