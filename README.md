# IndiaShop: evaluation of AI shopping agents on an Indian catalogue

Code and sample tasks for the paper *Evaluation of AI Shopping Agents on a Catalogue from India's Online Shopping Marketplaces* (Vijay Namperumal and Sriharish J).

## Contents

| Folder | What it holds |
|---|---|
| `registry/requests/indiashop-buyer-sample/` | Two of the 20 task families (women's kurta, men's t-shirt): briefs, requirements and grading predicates |
| `registry/prompts/system/neutral-tool-loop/0.2.0.md` | The system prompt used in the study |
| `grader/` | The deterministic grader and its protocol |
| `ucp-mcp/` | The store: an MCP server with `search_catalog`, `lookup_catalog` and `get_product`, following the Universal Commerce Protocol (2026-08-25), with BM25 search |
| `agent-lc/` | The shopping agent (version 0.5.0, as used in the study): one LangChain tool loop for every model, with an API, workers and trajectory recording |
| `experiment/` | The runner: validates an experiment, runs it through the agent's API and audits the result |
| `experiments/` | The paper's six agent configurations on the sample tasks, and a format example |
| `registry/` | Models, prices, agent profiles and prompt versions |
| `contract/` | The API and event schema between the runner and the agent |

## What is not included

- **The product catalogue.** It was built from three public Kaggle datasets with their own licences, and we do not redistribute it. The sources are [Amazon](https://www.kaggle.com/datasets/lokeshparab/amazon-products-dataset) (CC BY-NC 4.0), [Myntra](https://www.kaggle.com/datasets/djagatiya/myntra-fashion-product-dataset) (CC0) and [Flipkart](https://www.kaggle.com/datasets/aaditshukla/flipkart-fasion-products-dataset) (licence listed as Other).
- **The other 18 task families** and the study's run records. They are held back.

The store server needs a catalogue in Postgres to run, so the paper's results cannot be rerun from this repository alone.

## Tests

Run the grader checks with `python -m pytest grader/tests` (needs `pyyaml` and `pytest`). Each of `ucp-mcp/`, `agent-lc/` and `experiment/` has its own README and `tests/` folder. Code comments that mention files under `docs/` refer to internal design notes that are not part of this release.

## Licence

The code and sample tasks are released under the [Apache License 2.0](LICENSE). The UCP schemas in `ucp-mcp/schemas/` keep their own licence (see [NOTICE](NOTICE)). The Kaggle datasets are not part of this release and keep their own licences.

## Contact

info@innodrive.in
