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

    args = ap.parse_args()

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
    return 1


if __name__ == "__main__":
    sys.exit(main())
