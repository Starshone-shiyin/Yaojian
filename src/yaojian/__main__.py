import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(prog="yaojian")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="build the Qdrant index")
    p_index.add_argument("--recreate", action="store_true",
                         help="drop and recreate the yaojian_* collection")
    p_index.add_argument("--corpus", default="data/corpus")

    sub.add_parser("doctor", help="anti-regression check on the live index")

    p_search = sub.add_parser("search", help="run one query")
    p_search.add_argument("query")
    p_search.add_argument("--mode", default="union_rerank",
                          choices=["dense", "sparse", "hybrid", "hybrid_rerank", "union_rerank"])
    p_search.add_argument("--top-k", type=int, default=10)

    p_eval = sub.add_parser("eval", help="run a case file across all modes")
    p_eval.add_argument("case_file")
    p_eval.add_argument("--reports-dir", default="reports")

    p_fexp = sub.add_parser("fusion-exp", help="fusion strategy experiment")
    p_fexp.add_argument("case_file")
    p_fexp.add_argument("--reports-dir", default="reports")

    p_an = sub.add_parser("analyze", help="要件图谱 analysis of one question")
    p_an.add_argument("question")
    p_an.add_argument("--no-cache", action="store_true")

    p_ge = sub.add_parser("graph-eval", help="graph pipeline eval on a gold file")
    p_ge.add_argument("gold_file")
    p_ge.add_argument("--no-cache", action="store_true")
    p_ge.add_argument("--reports-dir", default="reports/graph")

    p_mcp = sub.add_parser("mcp", help="run the MCP server (stdio default)")
    p_mcp.add_argument("--http", action="store_true",
                       help="serve streamable HTTP on 127.0.0.1 instead of stdio")
    p_mcp.add_argument("--port", type=int, default=8765)

    p_web = sub.add_parser("web", help="run the local web viewer")
    p_web.add_argument("--port", type=int, default=8000)

    p_dm = sub.add_parser("doctrine-mcq", help="本地学说选择题 A/B/C 流程验证")
    p_dm.add_argument("--tags", default="data/doctrine_tags/违约责任.json")
    p_dm.add_argument("--reports-dir", default="reports")
    p_dm.add_argument("--questions", type=Path, help="本地JSON或JSONL题库；省略时读取QA_BANK_DIR下原第九章")

    args = ap.parse_args()

    if args.cmd == "doctrine-mcq":
        from .eval.doctrine_mcq import run_doctrine_mcq
        out = run_doctrine_mcq(Path(args.tags), Path(args.reports_dir), questions_file=args.questions)
        print(f"report: {out}")
        print(f"summary: {out.with_suffix('.md')}")
        return 0

    if args.cmd == "index":
        from .index import build_index, doctor
        n = build_index(corpus_dir=Path(args.corpus), recreate=args.recreate)
        print(f"indexed {n} articles")
        doctor()
        print("doctor: OK")
        return 0
    if args.cmd == "doctor":
        from .index import doctor
        doctor()
        print("doctor: OK")
        return 0
    if args.cmd == "search":
        from .retrieve import search
        for r in search(args.query, top_k=args.top_k, mode=args.mode):
            print(f"{r.rank:>2}. {r.score:.4f} 《{r.law_name}》{r.article_label} "
                  f"[{r.chapter_path}]")
            snippet = r.text.replace("\n", " ")[:120]
            print(f"    {snippet}")
        return 0
    if args.cmd == "eval":
        from .eval.runner import run_eval
        out = run_eval(Path(args.case_file), reports_dir=Path(args.reports_dir))
        print(f"report: {out}")
        print(f"summary: {out.with_suffix('.md')}")
        return 0
    if args.cmd == "fusion-exp":
        from .eval.fusion_experiment import run_experiment
        out = run_experiment(Path(args.case_file), reports_dir=Path(args.reports_dir))
        print(f"report: {out}")
        print(f"summary: {out.with_suffix('.md')}")
        return 0
    if args.cmd == "analyze":
        import json
        from datetime import datetime
        from .graph.pipeline import analyze
        a = analyze(args.question, use_cache=not args.no_cache)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        outdir = Path("reports/analyses")
        outdir.mkdir(parents=True, exist_ok=True)
        jpath = outdir / f"{stamp}.json"
        mpath = outdir / f"{stamp}.mmd"
        jpath.write_text(a.model_dump_json(indent=2), encoding="utf-8")
        mpath.write_text(a.mermaid, encoding="utf-8")
        for ca in a.selected_claims:
            print(f"claim {ca.claim_id}（{ca.label}）: {ca.summary}")
            for d in ca.defenses:
                print(f"  defense {d.defense_id}（{d.label}）: raised={d.raised} -> {d.summary}")
        if a.uncovered_requests:
            print(f"uncovered_requests: {a.uncovered_requests}")
        for w in a.warnings:
            print(f"warning: {w}")
        print(f"json: {jpath}")
        print(f"mmd : {mpath}")
        return 0
    if args.cmd == "graph-eval":
        from .eval.graph_eval import run_graph_eval
        out = run_graph_eval(Path(args.gold_file), reports_dir=Path(args.reports_dir),
                             use_cache=not args.no_cache)
        print(f"report: {out}")
        print(f"summary: {out.with_suffix('.md')}")
        return 0
    if args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main(http=args.http, port=args.port)
        return 0
    if args.cmd == "web":
        from .web import main as web_main
        web_main(port=args.port)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
