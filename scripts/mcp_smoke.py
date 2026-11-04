import asyncio
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

PY = r"D:\Projects\Yaojian\.venv\Scripts\python.exe"
GD08 = ("经销商答应月底给我们交1000台空调，到期没交，说是上游工厂没按时给他供货，"
        "责任不在他。我们因此错过了和商场谈好的促销活动，商场还扣了我们5万元违约金。"
        "能让经销商赔这5万吗？")

CALLS = [
    ("verify_citation", {"law_name": "民法典", "article": "593"},
     {"exists": True}),
    ("verify_citation", {"law_name": "民法典", "article": "592", "paragraph": 2},
     {"exists": True, "paragraph_exists": True}),
    ("verify_citation", {"law_name": "民法典", "article": "9999"},
     {"exists": False}),
    ("verify_citation", {"law_name": "刑法", "article": "第一百三十四条之一"},
     {"exists": True}),
    ("search_statutes", {"query": "签了合同对方迟迟不发货，能要求赔偿吗", "top_k": 5},
     {"min_results": 1}),
    ("analyze_claim", {"narrative": GD08}, {"has_disclaimer": True}),
]


def check_expectation(name, payload, expect):
    """payload = parsed JSON dict/list from tool result."""
    if name == "verify_citation":
        for k, v in expect.items():
            assert payload.get(k) == v, f"{name}: {k} expected {v}, got {payload.get(k)}"
    if name == "search_statutes" and "min_results" in expect:
        assert len(payload) >= expect["min_results"], f"{name}: too few results"
    if name == "analyze_claim" and expect.get("has_disclaimer"):
        assert "disclaimer" in payload, f"{name}: no disclaimer"


async def main():
    params = StdioServerParameters(command=PY, args=["-X", "utf8", "-m", "yaojian", "mcp"],
                                   cwd=r"D:\Projects\Yaojian")
    transcript = {"tools": [], "calls": []}
    async with Client(params, read_timeout_seconds=300.0) as client:
        res = await client.list_tools()
        tools = res.tools if hasattr(res, "tools") else (res[0] if isinstance(res, tuple) else res)
        transcript["tools"] = [{"name": t.name, "description": t.description,
                                "input_schema": t.input_schema} for t in tools]
        print("TOOLS:", [t.name for t in tools])
        for name, args, expect in CALLS:
            entry = {"tool": name, "arguments": args}
            try:
                res = await client.call_tool(name, args)
                content = [c.model_dump() for c in res.content]
                entry["content"] = content
                if getattr(res, "is_error", False):
                    entry["ok"] = False
                    entry["error"] = "is_error result"
                    print(f"== {name}: TOOL-ERROR {content}")
                else:
                    text = content[0].get("text", "") if content else ""
                    try:
                        payload = json.loads(text) if isinstance(text, str) else text
                        check_expectation(name, payload, expect)
                        entry["ok"] = True
                    except (json.JSONDecodeError, AssertionError) as ce:
                        entry["ok"] = False
                        entry["error"] = f"expectation failed: {ce}"
                    print(f"== {name} {args.get('article', args.get('law_name', ''))}: ok={entry['ok']}")
                    print("   ", str(text).replace("\n", " ")[:300])
            except Exception as e:
                entry["ok"] = False
                entry["error"] = str(e)
                print(f"== {name}: ERROR {e}")
            transcript["calls"].append(entry)
    transcript["all_ok"] = all(c.get("ok") for c in transcript["calls"])
    with open("reports/mcp_smoke.json", "w", encoding="utf-8") as f:
        json.dump(transcript, f, ensure_ascii=False, indent=2)
    print("saved reports/mcp_smoke.json")


asyncio.run(main())
