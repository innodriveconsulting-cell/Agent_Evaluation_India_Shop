"""Experiment layer: run research definitions through the agent contract, keep their registry.

It takes an experiment spec and a request set, refuses to start when the chosen experiment
type lacks data, runs the sessions through ``agent-contract@2`` and records where each run's
records are. It does no analysis.
"""

from typing import Final

__version__: Final = "0.1.0"
SPEC_VERSION: Final = 1
REQUEST_SET_VERSION: Final = 1
SUPPORTED_CONTRACTS: Final = frozenset({"agent-contract@2"})
