# registry

The shared data files that decide what an agent is, what it costs and what it is asked. The
agent backend (`agent-lc/`) reads the agent files; the experiment layer reads the request
sets. Nothing here is code. Moved here from `harness/` and `agent/` on 2026-11-02 and
2026-11-03 with their bytes unchanged, so every profile hash, `registry_hash` and
`price_table_sha256` recorded before the move still matches.

| File | What it is | Read by |
|---|---|---|
| `models.yaml` | Approved models: provider, API id, endpoint, verification source | agent-lc (`registry_hash`, profile hashes) |
| `prices.yaml` | Price per model, **per token** (input, cached input, output; self-hosted models too, at the owner's prices), with source and check date | agent-lc (cost, spend caps, `price_table_sha256`); a model without one is refused `no_price` |
| `model_facts.yaml` | Context window and reasoning facts per model | agent-lc (session manifest only) |
| `model_settings.yaml` | The settings policy every current profile must follow (version 2: open models send their reasoning back) | agent-lc (refuses to start on a breach) |
| `profiles/<app>/<version>.yaml` | Agent profiles: model, settings, tool schema, `reasoning_replay`, call ceiling | agent-lc (one app per profile, hashed) |
| `prompts/system/<scaffold>/<version>.md` | System prompts (the text after the comment header is what the model sees) | agent-lc (`system_prompt_sha256`) |
| `requests/<name>/<version>.yaml` | Request sets: the user messages of an experiment, written by the researcher | the experiment layer |
| `model_sets.yaml` | Named sets of apps for `agent-lc/scripts/chat.ps1` | chat.ps1 |

The old prompt sets (`study-prompts`, `tool-tasks`, `pilot-prompts`, `replay-golden`,
`templates`) and tool-task answer keys (`tasks/`) were removed on 2026-11-04 (in git history):
the new architecture does not use them.

Rules:
- **Never edit a released version; add a new one.** A profile, prompt, request set or model
  entry that a session has used is fixed: change means a new `<version>` file or a new entry.
  The backend refuses to start when a stored profile hash no longer matches its file.
- Prices and model entries come only from the provider's official pages (`source_url`,
  `checked_on`), or for a self-hosted endpoint from the owner.
- Found by `RESEARCH_REGISTRY` (set to `/app/registry` in the Docker images); in a checkout,
  the first `registry/` above the code is used.
