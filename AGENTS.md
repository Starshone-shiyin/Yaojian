# Yaojian — agent guide

For project state, evaluation boundaries, and cross-agent handoff, read
[`docs/HANDOFF.md`](docs/HANDOFF.md) before starting work.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .[dev]
copy .env.example .env  # fill SILICONFLOW_API_KEY
```

## Claim packages

Claim specs are pluggable packages: `config/claims/<id>/claim.json` +
optional `guidance.md`; shared judgment components in
`config/components/<id>/component.json` (`{"id","kind","spec"}` +
`guidance.md`), referenced via `{"ref": "<id>"}` in elements,
quantum_constraints, defenses or non_defenses. Flat `config/claims/*.json`
is rejected. `YAOJIAN_CLAIMS` (comma-separated ids, empty = all) limits which
claims `analyze` / `list_claims` expose; graph-eval always loads all specs.

## Test

```powershell
.\.venv\Scripts\pytest -q
```

All tests are offline (HTTP mocked via httpx.MockTransport / monkeypatch).

## Index

Qdrant must run at `QDRANT_URL` (default http://127.0.0.1:6333).

```powershell
.\.venv\Scripts\python -m yaojian index            # create if absent
.\.venv\Scripts\python -m yaojian index --recreate # drop + rebuild (yaojian_* only)
.\.venv\Scripts\python -m yaojian doctor           # anti-regression check
```

## Search

```powershell
.\.venv\Scripts\python -m yaojian search "问题文本" --top-k 10
```

Modes: `dense`, `sparse`, `hybrid` (RRF), `hybrid_rerank` (RRF top30 → bge-reranker-v2-m3),
`union_rerank` (default: dense top30 + unseen sparse top10 → rerank).
`python -m yaojian fusion-exp <casefile>` compares fusion variants on identical candidate lists.

## Eval data

- Source of truth: `eval/cases/source/legal_rag_eval_v1_normalized.json` (user-normalized, cross-checked
  against 元典法律数据库). `dev_cases.json` / `robustness_cases.json` / `heldout_v1.json` are derived from it.
- `dev_cases.json`, `robustness_cases.json`: may be tuned on. Robustness cases perturb dev cases; report by
  `perturbation_type`, not as independent topics.
- `heldout_v1.json`: held-out set. NEVER tune on it — run only after a change is frozen.
  Do not edit its questions or gold labels (legal review is owned by the user / lead).
- `acceptable_evidence` is also-correct but not in the recall denominator. `out_of_corpus_authorities`
  records judicial interpretations not in the corpus; they are not scored.

## Eval

```powershell
.\.venv\Scripts\python -m yaojian eval eval/cases/dev_cases.json
.\.venv\Scripts\python -m yaojian eval eval/cases/robustness_cases.json
```

Writes `reports/<timestamp>_<casefile>.json` + `.md` summary. `doctor` runs
automatically before eval — a suspect index aborts the run.

## Graph eval

```powershell
.\.venv\Scripts\python -X utf8 -m yaojian graph-eval eval/graph/dev_v3_cases.json
```

Gold files are self-contained (inline questions); `run_graph_eval` reads a
separate `heldout_file` only when passed explicitly. Run `doctor` first (graph
eval does not). Reports include three unscored diagnostics:
`subsumption_coverage`, `perspective_review_rate`, and `instance_split`
(gold `expect_min_instances`: did enough instances of the claim get selected).

## MCP

```powershell
.\.venv\Scripts\python -m yaojian mcp   # stdio MCP server
```

Tools: `search_statutes`, `verify_citation`, `analyze_claim`, `list_claims`.
Resources: `yaojian://claims` and `yaojian://claims/{claim_id}` (resolved spec
JSON). `--http` serves streamable HTTP on 127.0.0.1:8765 instead of stdio.
Server chdirs to the repo root at startup, so any host cwd works. DeepSeek
Harness wiring example: `integrations/deepseek-harness/dsh-mcp.example.yaml`
(untested preview).

## Web viewer

```powershell
.\.venv\Scripts\python -X utf8 -m yaojian web   # http://127.0.0.1:8000
```

`src/yaojian/web.py` (FastAPI) calls the MCP tool functions directly — do not
duplicate core logic there. Single static page `src/yaojian/static/index.html`;
insert text only via `textContent`. `/api/examples` reads the dev set only and
returns id + question (no gold); never point it at a heldout file.

## Provenance

`scripts/setup_data_from_legal_risk_check.py` was the one-time bootstrap that
copied the `.env` SiliconFlow lines, the statute corpus, and converted the eval
case files out of the old project. Kept for reference; no need to re-run (it
would overwrite `.env` and the corpus).

## Hard rules

- Embedding API input is always **text strings**, never token IDs. The provider
  asserts item types before any network call.
- Never recreate a collection unless its name starts with `yaojian_`.
- Old project `D:\Projects\Legal_Risk_Check` and its collections
  (`legal_knowledge*`) are READ-ONLY — do not touch.
- Rerank failures raise; never silently fall back to hybrid order.
