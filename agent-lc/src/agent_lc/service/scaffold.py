# First copied on 2026-11-02 from agent/src/agent_server/scaffold.py (commit 68cdd32); only the
# system prompt loading is kept (LangChain builds the requests). agent-lc owns this file.
"""neutral-tool-loop: the profile's system prompt, from ``registry/prompts/system``.

LangChain's ``create_agent`` builds every request; this backend gives it only the system
prompt text (the part of the file after its comment header). Its sha256 is recorded in each
session's manifest (``system_prompt_sha256``).
"""

from __future__ import annotations

from agent_lc.common.prompts import load_text


class NeutralToolLoop:
    """The scaffold of a profile: its system prompt."""

    def __init__(self, ref: str, system_prompt: str | None = None) -> None:
        self.ref = ref
        self.system_prompt = (
            system_prompt if system_prompt is not None else load_text("system", ref)
        )
