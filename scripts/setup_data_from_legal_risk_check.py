import json
import re
import shutil
from pathlib import Path

OLD = Path(r"D:\Projects\Legal_Risk_Check")
NEW = Path(r"D:\Projects\Yaojian")

# 1. .env: copy only SILICONFLOW_API_KEY / SILICONFLOW_BASE_URL
lines = []
for line in (OLD / ".env").read_text(encoding="utf-8").splitlines():
    if re.match(r"^SILICONFLOW_(API_KEY|BASE_URL)=", line):
        lines.append(line.strip())
(NEW / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("env keys copied:", [l.split("=")[0] for l in lines])

# 2. corpus copy (exclude GB standard)
src = OLD / "src" / "knowledge"
dst = NEW / "data" / "corpus"
n = 0
for f in sorted(src.rglob("*.txt")):
    if "GB_T_35273_2020" in f.name:
        print("excluded:", f.name)
        continue
    target = dst / f.parent.name / f.name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(f, target)
    n += 1
print("copied files:", n)

# 3. convert eval case files
for src_name, dst_name in [
    ("rag_eval_cases.json", "dev_cases.json"),
    ("rag_robustness_perturbation_cases_20260815.json", "robustness_cases.json"),
]:
    data = json.loads((OLD / "tests" / src_name).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    kept, dropped = [], []
    for c in cases:
        ev = c.get("expected_evidence") or []
        ee = []
        bad = False
        for e in ev:
            law = e.get("source") or e.get("law_name") or ""
            if "35273" in law or "GB" in law:
                bad = True
                break
            if e.get("article_no") is None:
                bad = True
                break
            ee.append({"law_name": law, "article_no": e["article_no"]})
        if bad or not ee:
            dropped.append(c["id"])
            continue
        item = {"id": c["id"], "question": c["question"], "expected_evidence": ee}
        if c.get("metadata"):
            item["metadata"] = c["metadata"]
        if c.get("notes"):
            item["notes"] = c["notes"]
        kept.append(item)
    out = {"source": src_name, "dropped_ids": dropped, "cases": kept}
    (NEW / "eval" / "cases" / dst_name).write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(dst_name, "kept:", len(kept), "dropped:", dropped)
