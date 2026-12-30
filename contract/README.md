# contract

The agent contract: what an agent backend implements so the experiment layer (and any other
caller) can use it the same way.

The current version is **[`agent-contract@2/`](agent-contract@2/README.md)**: the API, the
event schema and the conformance suite, implemented by `agent-lc` (schema `agent_lc_v1`).

`agent-contract@1` (the native backend's, with projection views and fingerprints) was
removed from this branch on 2026-11-03 together with the native backend. It is in git history
(tag `baseline/pre-restructure`), and the sessions recorded under it stay in Neon
`agent_lc_v0`.

A breaking change is a new contract version (`agent-contract@3`), never an edit of an
existing one.
