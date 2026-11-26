"""Minimal local web viewer. Reuses the MCP tool functions so the web page and
MCP hosts see identical results. Started via `python -m yaojian web`."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import mcp_server as tools  # chdirs to repo root on import

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Demo cases when present (id + title + question, no gold); else the dev set.
# Heldout files must never be surfaced in a tuning-adjacent UI.
DEMO_FILE = Path("eval/demo/demo_cases.json")
EXAMPLES_FILE = Path("eval/graph/dev_v2_cases.json")

app = FastAPI(title="Yaojian viewer")


class AnalyzeIn(BaseModel):
    narrative: str = Field(min_length=1, max_length=4000)
    use_cache: bool = True


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = 10
    mode: str | None = None


class VerifyIn(BaseModel):
    law_name: str = Field(min_length=1, max_length=100)
    article: str = Field(min_length=1, max_length=50)
    paragraph: int | None = None


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/examples")
def examples() -> list[dict]:
    if DEMO_FILE.exists():
        data = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
        return [{"id": c["id"], "title": c.get("title", c["id"]),
                 "question": c["question"]} for c in data]
    data = json.loads(EXAMPLES_FILE.read_text(encoding="utf-8"))
    return [{"id": c["id"], "title": c["id"], "question": c["question"]}
            for c in data["cases"]]


@app.post("/api/analyze")
def analyze(body: AnalyzeIn) -> dict:
    return tools.analyze_claim(body.narrative, use_cache=body.use_cache)


@app.post("/api/search")
def search(body: SearchIn) -> list[dict]:
    if body.mode not in (None, "dense", "sparse", "hybrid", "hybrid_rerank", "union_rerank"):
        raise HTTPException(422, f"unknown mode: {body.mode}")
    return tools.search_statutes(body.query, top_k=body.top_k, mode=body.mode)


@app.post("/api/verify")
def verify(body: VerifyIn) -> dict:
    return tools.verify_citation(body.law_name, body.article, paragraph=body.paragraph)


def main(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn
    uvicorn.run(app, host=host, port=port)
