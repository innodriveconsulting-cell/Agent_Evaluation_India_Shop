"""The service side of this backend: API, queue, worker, spend cap, recording, storage.

First copied on 2026-11-02 from the native backend (``agent/src/agent_server``, commit
68cdd32, now in git history); agent-lc owns these files. The contract
(``contract/agent-contract@2``, its conformance suite) is what any backend must answer and
record the same way.
"""

from agent_lc import BACKEND, __version__

CONTRACT_VERSION = "agent-contract@2"  # contract/agent-contract@2 (slim recording)

__all__ = ["BACKEND", "CONTRACT_VERSION", "__version__"]
