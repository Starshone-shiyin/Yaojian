import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
a = json.load(open("reports/20261103_213234_dev_cases.json", encoding="utf-8"))
b = json.load(open("reports/20261103_213348_dev_cases.json", encoding="utf-8"))
for cid in ["risk_property_management_001", "risk_antitrust_market_dominance_001"]:
    ca = [c for c in a["modes"]["hybrid"]["cases"] if c["id"] == cid][0]
    cb = [c for c in b["modes"]["hybrid"]["cases"] if c["id"] == cid][0]
    print(cid)
    for ra, rb in zip(ca["top10"], cb["top10"]):
        mark = "" if ra["point_id"] == rb["point_id"] else "  <-- DIFF"
        print("  %2d %s %.5f d%s s%s | %s %.5f d%s s%s%s" % (
            ra["rank"], ra["point_id"][:8], ra["score"], ra["dense_rank"], ra["sparse_rank"],
            rb["point_id"][:8], rb["score"], rb["dense_rank"], rb["sparse_rank"], mark))
