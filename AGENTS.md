# Yaojian — agent guide

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .[dev]
copy .env.example .env  # fill SILICONFLOW_API_KEY
```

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
.\.venv\Scripts\python -m yaojian search "问题文本" --mode hybrid --top-k 10
```

Modes: `dense`, `sparse`, `hybrid` (RRF), `hybrid_rerank` (bge-reranker-v2-m3).

## Eval

```powershell
.\.venv\Scripts\python -m yaojian eval eval/cases/dev_cases.json
.\.venv\Scripts\python -m yaojian eval eval/cases/robustness_cases.json
```

Writes `reports/<timestamp>_<casefile>.json` + `.md` summary. `doctor` runs
automatically before eval — a suspect index aborts the run.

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
