# Yaojian: cross-agent handoff

Read this file and [AGENTS.md](../AGENTS.md) before changing code. This is a
portfolio-focused Chinese-law prototype, not a source of legal advice or a
production legal-decision system. Responses and legal-element labels require
human review. Use Simplified Chinese with the project owner.

## Scope and provenance

- Repository: `D:\Projects\Yaojian`. The old competition repository
  `D:\Projects\Legal_Risk_Check` and all `legal_knowledge*` Qdrant collections
  are **read-only**. Never rerun `scripts/setup_data_from_legal_risk_check.py`:
  it was a one-time bootstrap and would overwrite the local `.env` and corpus.
- Scope: reliable statute retrieval, mainland-law claim/element graphs, and an
  MCP integration surface; API-first embeddings, switchable API/local provider.
  The frontend may be refactored later; do not build a large temporary UI.
- The original project's `OpenAIEmbeddings` tokenizer path sent token IDs
  instead of raw strings to SiliconFlow bge-m3. The new provider sends text
  strings only; `doctor` re-embeds indexed text and checks stored vectors.
  There are 5,735 articles from 30 laws in `yaojian_articles_v1`, including
  separate `之X` sub-article identities. The corpus and index are not a
  complete statement of current Chinese law.
- Do not store or echo API keys. `.env`, `.cache/`, and `reports/` are ignored.
  Reports on this machine are **not** in Git; quote essential results in a
  tracked document rather than assuming another agent will have the reports.

## Architecture map

| Layer | Entry points and contract |
| --- | --- |
| Embeddings/index | `src/yaojian/embeddings/`, `index.py`; stable UUID5 over `law_name|article_label`, named dense/lexical Qdrant vectors. |
| Retrieval | `retrieve.py`: `dense`, `sparse`, `hybrid`, `hybrid_rerank`, `union_rerank` (default). Rerank errors raise; never silently fall back. |
| Graph | `config/claims/contract_damages.json` defines one claim, defenses, obligations, non-defenses and cited law; `graph/specs.py` and `graph/schemas.py` define interfaces; `graph/pipeline.py` validates LLM suggestions, fetches cited text, builds JSON + Mermaid. |
| LLM | `graph/llm.py` uses configurable `LLM_MODEL` (currently `deepseek-ai/DeepSeek-V4.1-Flash`) and caches keyed by model, temperature and messages. Prompts live in `graph/prompts/`; changing them invalidates comparability with older reports. |
| MCP | `mcp_server.py`, `citations.py`: stdio tools `search_statutes`, `verify_citation`, `analyze_claim`. `verify_citation` checks this indexed corpus only, not whether a law exists in the world. |
| Web viewer | `web.py` + `static/index.html`: local FastAPI (127.0.0.1:8000) wrapping the same three MCP tool functions; Mermaid 11.4.1 from jsDelivr, `securityLevel: strict`. Deliberately minimal; expected to be replaced by a real frontend. |
| Evaluation | `eval/cases/` for retrieval; `eval/graph/` for graph labels; `eval/graph_eval.py` scores status and fact-span metrics. |

## Evaluation boundaries

- The reviewed retrieval sets have 56 dev, 24 robustness, and 26 held-out v1
  cases. `acceptable_evidence` does **not** count in the core recall
  denominator. Robustness cases are perturbations of dev cases; report by
  `perturbation_type`. Never tune on `heldout_v1.json`.
- Graph dev v1 has 8 cases; graph held-out v1 has 12 contract scenarios, of
  which only 3 are unambiguously positive. Graph held-out v1 was already run
  twice (V3.2 and V4.1 Flash); it is **no longer unseen**. Do not reuse its
  results to tune the model, prompt, spec or rules.
- The previous frozen graph spec/prompt is Git tag `graph-v2-frozen`
  (`b89d6b5`). On that version, V4.1 Flash dev results were selection 8/8,
  element 29/30, defense raised 18/18, defense element 8/11. The V4.1 Flash
  held-out v1 results were 10/10, 14/15, 9/9, 3/3 respectively. Both are tiny
  samples, not accuracy estimates.
- Graph v2 sets (owner legal audit applied 2026-11-04), stored in separate
  files: `eval/graph/dev_v2_cases.json` (11 cases, tunable: 9 positive / 2
  negative; includes positive mitigation v20 and contributory fault v19) and
  `eval/graph/heldout_v2_cases.json` (11 cases, **frozen, never run yet**:
  8 positive / 3 negative). Do not open the held-out file while tuning; run it
  once per frozen change and record the commit. Audit decisions: v08 keeps
  only mitigation (no contributory fault — 591 vs 592(2) must not double
  count); v01/v18 have no force-majeure defense (third-party cause is not
  force majeure); v02 `fm_causation` is `unclear` only; foreseeability is
  labelled per case. v01 assigns pre-signature transit risk to the seller to
  avoid the 607 risk-transfer ambiguity — do not drop that sentence.
- `graph_eval.py` now scores `non_defenses` (`non_defense_accuracy`) and
  reports claim-selection tp/fp/fn/tn; always quote the confusion counts —
  positives outnumber negatives, so accuracy alone is inflated.
- For any graph change: run offline tests, run `doctor` before a live graph
  evaluation, inspect per-case warnings/mismatches on **dev**, freeze code and
  prompts, then evaluate only on a properly reviewed new held-out set. Keep
  old reports as historical observations; LLM calls can vary at temperature 0.

## Running and connecting

PowerShell only (Bash/WSL is unavailable here). The existing venv is
`D:\Projects\Yaojian\.venv`; Docker Desktop + the `qdrant` container provide
`http://127.0.0.1:6333`. Reuse a running container instead of recreating or
re-indexing; only `yaojian_*` collections may ever be recreated.

```powershell
.\.venv\Scripts\pytest -q
.\.venv\Scripts\python -m yaojian doctor
.\.venv\Scripts\python -m yaojian search "问题" --mode union_rerank --top-k 10
.\.venv\Scripts\python -m yaojian analyze "案情"
.\.venv\Scripts\python -m yaojian graph-eval eval/graph/dev_graph_cases.json
.\.venv\Scripts\python -m yaojian mcp
.\.venv\Scripts\python -X utf8 -m yaojian web   # stop with Ctrl+C
```

When testing the web API from PowerShell, send UTF-8 bytes (or use a Python
httpx client): PowerShell's default encoding mangles Chinese narratives, which
then produce zero claims and fact-span warnings — not a pipeline bug.

MCP is stdio: never print diagnostics or credentials to stdout. A host can
launch the installed venv's `python.exe` with `-X utf8 -m yaojian mcp`;
the server resolves the repository root for cwd-relative config. External
agents should treat graph judgments as suggestions and verify citations.

## Current state (2026-11-10): full claim-analysis chain, schema_version "2"

Chain: 案件事实 → 请求权基础 (perspective: who claims what from whom) → 规范依据
(verified before mapping, a3e7bdb) → 构成要件 → 事实涵摄 → 审查状态 → 抗辩审查
(same sub-chain) → 初步法律结论. Built on `c891f9e`; NOT held-out validated.

- 事实涵摄: `Subsumption{fact_id, norm_id, aspect, effect: supports|contradicts,
  reasoning}` on every element / quantum constraint / defense element /
  obligation / blocking rule (`ElementJudgment`, `BlockingRuleJudgment`,
  `ElementResult`). Post-validation drops entries with unknown facts, nulls a
  norm_id not linked to that item (`_allowed_norms`, ids via `_norm_id`), adds
  subsumption facts to `fact_ids` before the no-fact-ids rule, clears entries
  wherever a judgment becomes no_facts (raised=false, trigger rule). A status
  that its own entries do not support is a WARNING only (no status rewrite).
- 初步法律结论: `ClaimAnalysis.conclusion` from `_claim_conclusion`, purely
  from validated statuses (claim summary, raised defenses' summary+effect,
  quantum constraints, triggered non-defenses; gated claims get
  "待核查主体视角，暂不形成结论"). `summary` unchanged.
- Graph: fact→element edges labelled "支持/否定：aspect" from subsumption (fallback
  to status edges), element labels carry article labels, conclusion node
  `R_<instance>`. Web shows 请求权基础/规范依据, then tables 要件 | 规范 | 事实涵摄 |
  审查状态 | 理由, defenses, quantum, 初步法律结论.
- Perspective gate narrowed on dev evidence (all on correct directions):
  `alleged_breacher_id` deprecated (not asked, not compared; replay r04 3/3
  false gate); conduct actors must be the debtor or a listed third party;
  uncertain (reported) facts are not actor-matched (dev w10); request-level
  identity issues no longer gate every claim; mapping-stage duplicates
  removed; direction `certainty` = whether the direction is clear, not whether
  the claim is true (dev w05/w10/w12 were gated as "暂定解释"). Conduct-fact,
  third-party-set and third-party-identity issues are ADVISORY
  (`perspective._ADVISORY`): warnings only, not shown to the mapper (it echoed
  them back as conflicts). Still gating: claimant/respondent/creditor/debtor/
  obligation missing, changed, unregistered, same party or uncertain;
  multiple/missing directions; narrator mismatch; unchecked or model-reported
  conflicts. Natural dev gate rate after: 0/30 — so the gate's true-positive
  value is only shown on synthetic tests; heldout_v5 should include
  respondent-narrator and ambiguous-direction cases.
- graph_eval: `heldout_file` default None (no implicit heldout_v1 read);
  unscored diagnostics `subsumption_coverage`, `perspective_review_rate`.
- Offline: **170 passed**. Dev (V4.1 Flash): dev_v3 16/16, 73/73, raised
  44/44, def-el 9/9, nd 13/13; dev_v2 11/11, 45/45, 27/27, 14/15 (v07
  mit_failure, same residual as `84fb917`), 9/9; dev v1 8/8, 30/30, 18/18,
  11/11; errors 0; subsumption 174/174; perspective review 0/30. Identical
  scores to the `84fb917` baseline.
- `eval/graph/heldout_v5_cases.json` FROZEN 2026-11-11 after owner legal
  review (tag `graph-v6-frozen`; never tune on it, never edit labels). Drafted as (26 cases m01–m26: 18 positive /
  7 negative / 1 null; 6 positive defense triggers; 4 respondent-narrator
  cases). External review (2026-11-11) applied: m21–m26 add non-supported
  gold; `raised` = fact-trigger standard made explicit; null cases skipped
  even in conservative selection; perspective diagnostic is false-alarm-only;
  review_log lists what gold can / cannot validate. graph_eval now reports
  single- vs multi-valued accuracy, per-gold-status element accuracy and
  gold-only trivial baselines (v5 baselines: all-supported elements 50/57,
  defense elements 10/14; all-false raised 48/54, non-defense 16/17) —
  always read accuracies against them. Acceptance is pre-registered and
  machine-checked: top-level `acceptance` (>=N / <=N rules) and
  `acceptance_denominators` in the gold file; graph_eval validates keys, rule
  syntax and gold-only denominators before any case runs and writes
  ACCEPTED / NOT ACCEPTED. Pass/fail is that block, not overall accuracy.
  `acceptance_groups` add key-label gates (owner request): c1 m08 mitigation
  raised; c2 <=1 mitigation error on m05/m09/m12/m26; g m03
  third_party_cause + m26 fm_notice. Diagnostic gold field
  `expect_perspective_review` (separate tp/fp/fn/tn, never in accuracy).
  RUN ONCE 2026-11-11 at `graph-v6-frozen` (report
  `reports/graph/20261111_194334_heldout_v5_cases.*`, V4.1 Flash, temp 0,
  doctor OK): **ACCEPTED** — all criteria and groups pass. Selection 25/25
  (18/0/0/7), elements 57/57 (single 52/52, non-supported 5/5), raised 53/54
  (positive recall 6/6; one fp), defense elements 13/14, non-defense 16/17,
  errors 0, subsumption 105/105, perspective review 2/18 (fp 1 = m23; the
  other is unlisted m11). Cost not recorded by the report. Diagnosis only,
  NOT fixed against this set (needs new dev cases first):
  m06 fm_event unclear (model used "after the deadline", a blocking_rule
  fact, to doubt the event itself); m07 own workers called third party
  (non-defense true; liability unaffected); m08 contributory_fault raised on
  the same mixing fact already used for mitigation (prompt forbids double
  use); m23 narrator-id mismatch between mapping and facts gated a clear
  direction (structural false alarm). heldout_v5 is now spent.
- Post-v5 fixes (NOT held-out validated; next acceptance needs heldout_v6):
  - m23: extraction listed both parties as narrator candidates, the mapper
    narrowed to one. A non-empty strict subset is now advisory
    (perspective._ADVISORY "叙述者候选在映射中缩小"); a different, added or
    emptied narrator still gates. Offline test, no live call needed.
  - Dev cases w17 (real event after delay), w18 (debtor's own staff), w19
    (unseparated damaged goods) reproduced m06/m07/m08 before any change;
    map_elements.md then got three generic rules (timing only in
    blocking_rule; own staff are not third parties; post-breach mishandling
    is mitigation only). w18/w19 fixed; w17 fm_event still unclear but the
    reason moved from "after the deadline" to "is a forest fire force
    majeure" — left as is, not tuned further.
  - Dev regression: dev_v3 (19) selection 19/19, elements 81/82 (w10
    contract_valid unclear: new run-to-run fluctuation, the same class as the
    earlier w14 issue), raised 53/53, defense elements 12/13 (w17), non-def
    16/16; dev_v2 11/11, 45/45, 27/27, 15/15 (v07 now correct), 9/9; dev v1
    8/8, 30/30, 18/18, 11/11; errors 0; subsumption 195/195; perspective
    review 1/33 (w18: the mapper itself reported the cleaner's relation to
    the company as a conflict — model-reported conflicts gate by design).
  - contract_valid unclear/no_facts investigated (2026-11-11): over all dev
    reports it occurred 5 times, on 5 different cases (gd04, w09, w11, w14,
    w10), each once in 8–21 runs, always with the rationale "the narrative
    does not state how the contract was formed". Re-running those 5 cases 3×
    without cache at `f3c2caf` gave 0/15. Judged low-rate sampling noise that
    appears when the mapping prompt changes, not a per-case defect; no
    prompt/code change (a fix could not be shown to work and risks
    regressions). If it recurs on new dev cases, the candidate prompt line is:
    "do not mark contract_valid unclear/no_facts merely because the
    narrative does not state the formation method; require a concrete fact
    pointing to non-formation or invalidity".
- Pluggable claims (2026-11-11, pure refactor, legal text unchanged):
  `config/claims/<id>/claim.json` (+ `guidance.md`) packages and
  `config/components/<id>/component.json` (+ `guidance.md`) shared by
  `{"ref": id}`; no code plugins, no overrides. Loader validates refs/kinds,
  component id, duplicate ids, cannot_support, and guidance vocabulary
  (backticked ids must belong to the claim). `YAOJIAN_CLAIMS` enables a
  subset. Claim-specific rules 3–9 moved verbatim out of map_elements.md into
  guidance files (test: all 38 old sentences still reach the prompt; resolved
  spec == pre-split flat spec, fixtures in tests/fixtures). doctor checks every
  configured norm against the live index. MCP: `list_claims`, resources
  `yaojian://claims[/{id}]`, Chinese server instructions, `mcp --http`
  (127.0.0.1). DeepSeek Harness: integrations/deepseek-harness/
  dsh-mcp.example.yaml (stdio; untested against a running harness).
  Dev regression: dev_v3 19/19, 82/82, 53/53, 12/13 (w17), 16/16; dev_v2
  11/11, 45/45, 27/27, 15/15, 9/9; dev v1 8/8, 30/30, 16/18, 9/11 (gd04 omitted
  mitigation + contributory_fault and blocking_rule unclear; gd05
  mit_extra_loss unclear). 3 no-cache reruns of gd04/gd05: 2 fully correct,
  1 gd04 JSON error (trailing characters after the object, repair also failed;
  response > 6000 chars so the repair saw a truncated copy) -> drops not
  reproduced; treated as sampling noise per the rerun rule. Open: lenient
  first-object JSON parsing would remove that error class (not done here to
  keep the refactor isolated).
- Second claim `liquidated_damages` (2026-11-11, package only, no pipeline
  code change): elements contract_valid (component) / ld_clause / breach;
  defenses force_majeure (component) + ld_reduction (585(2)); non_defense
  third_party_cause (component). Loss is not an element. raised = fact
  trigger; raised=true is not the procedural reduction request and the
  conclusion never auto-reduces. select_claims rule 3 generalized (multiple
  requests -> select each covered claim). graph_eval gained
  `element_accuracy_fixed_by_id`.
  dev_ld_v1 (15 cases, 12 pos / 3 neg; externally reviewed, l13–l15 added
  after review): sel 15/15 (l02 selects both claims), elements 35/36
  (baseline all-supported 30/36), single non-supported 2/3, raised 24/24
  (positive recall 5/5), defense elements 9/9, non_defense 12/12, errors 0.
  Miss: l13 breach unclear (signed delivery note vs opponent's bare claim of
  late delivery; gold contradicted) — not tuned yet.
  Contract_damages regression with both claims enabled: dev_v3 all correct
  (82/82, 13/13), dev_v2 all correct, dev v1 one miss (gd05 mit_extra_loss,
  recurring fluctuation); no damages case selected liquidated_damages.
  Not yet held-out tested: needs heldout_v6 covering both claims.
- heldout_v6 (frozen at tag graph-v7-frozen = 0de5fc3 after three external
  reviews + owner legal review; two files, run 2026-11-12, doctor OK):
  - contract_damages (reports/graph/20261112_105909_heldout_v6_cd_cases.*):
    VALID run, errors 0, NOT ACCEPTED. Passed: (a) 36/37, (b) 3/4, (c) 4/4
    with 1 FP, (d) 19/19, (e) 0, g1. Failed: (f) perspective FP 2 (limit 1),
    g2, g3. Diagnoses only, not tuned:
    n01 model itself reported a subject conflict over the debtor's employee
    (same pattern as dev w18) -> blocked; n09 extraction produced two
    "我们装修公司" entities, request direction ambiguous -> blocked, plus
    contract_valid unclear instead of contradicted; n03 contributory_fault
    raised alongside mitigation (m08 fix did not generalize); n04 fm_event
    unclear "是否达到不可抗力程度" (m06 residual, as in dev w17).
  - liquidated_damages (reports/graph/20261112_111507_heldout_v6_ld_cases.*):
    INVALID as a measurement. SiliconFlow returned 402 Payment Required from
    q09 on; 9/19 cases errored (q09-q12, x03-x07) with no model judgment.
    The 10 completed cases (diagnostic only): q01 not selected (clause
    "赔偿全部损失"); q05 ld_clause unclear + perspective FP (school's quoted
    clause treated as uncertain); q06 ld_excessive unclear; q08 blocking_rule
    unclear; x01 ld_reduction false positive.
  - liquidated_damages COMPLETION (owner-approved, 2026-11-12,
    reports/graph/20261112_121013_heldout_v6_ld_cases.*): same SiliconFlow
    model, LLM cache on. Dry run first with an invalid chat key
    (20261112_120934): the 10 completed cases replayed from cache with
    identical outputs; x03-x07 also completed from cache (their selection
    call was cached, only embeddings had 402'd). Only q09-q12 made new calls.
    So every case was judged by the model once. VALID, errors 0, NOT ACCEPTED:
    (a) element_single_fixed 33 (needs >=34; equals the all-supported trivial
    baseline 33 — q01 unselected zeroes 3 labels, q05 ld_clause unclear).
    Passed b-f, h1 (q09 fm_event unclear), h2 (q06 ld_excessive unclear).
    Diagnostics: q08 blocking_rule unclear; x01 ld_reduction FP; q05
    perspective FP; q12 mutual-claim perspective review missed.
  - Cross-file pattern: objective force-majeure events judged unclear
    ("是否达到不可抗力程度") in BOTH n04 and q09 -> m06 does not generalize.
- Chat LLM moved to DeepSeek official (ce10134): `LLM_BASE_URL` /
  `LLM_API_KEY` / `LLM_MODEL=deepseek-flash`; empty falls back to SiliconFlow.
  Both providers default to thinking mode (probed). Embeddings + rerank stay on
  SiliconFlow. New dev baseline on deepseek-flash (20261112_114623/4): dev_v3
  all correct; dev_v2 v19 error (JSON cut at ~7k chars, repair failed;
  finish_reason not logged); dev v1 all correct; dev_ld_v1 l13 now correct,
  new misses l02 ld_reduction FP and l06 fm_notice unclear. Cache keys include
  the model name, so old SiliconFlow cache entries do not hit on DeepSeek.
- Post-heldout_v6 fixes (2026-11-12, NOT held-out validated; next acceptance
  needs a fresh heldout_v7). Root causes read from the cached v6 outputs:
  - n01: selection put the debtor's employee in third_party_ids (the prompt
    allowed conduct actors only as debtor or third party), then the mapper
    reported a conflict. Fix: ClaimPerspective.debtor_staff_ids (structural
    role; performers include it; overlap with third parties/other roles
    blocks; uncertain staff identity advisory; mapping change blocks).
  - n04/q09: mapper judged "是否影响本案履行" inside fm_event. Fix (force_majeure
    guidance): fm_event = nature of a concrete event only; impact on this
    performance -> fm_causation; unclear only for vague events.
  - n03: mapper treated "good goods also rotted" as a new loss. Fix
    (contract_damages guidance): time test — conduct after the claimant knew of
    the breach is mitigation only, even when it spreads to intact goods.
  - q01: selection judged whether the clause qualifies. Fix (LD applies_when):
    a request made in the name of 违约金 selects the claim; ld_clause decides.
  - New tunable dev sets with contrast cases (owner review pending):
    dev_v4_cases.json (7, contract_damages: d02 independent fleet, d04 genuine
    contributory fault, d07 vague event must not become supported) and
    dev_ld_v2_cases.json (4, incl. e02 loss-only request not selected).
  - Single run on deepseek-flash (20261112_122145, l14 rerun 123131 after a
    WinError 10054 ReadError on a network call): ALL six dev sets fully
    correct (dev_v4, dev_ld_v2, dev_v3, dev_v2, dev graph, dev_ld_v1), errors 0,
    perspective FP 0. One run only; the new dev cases were written in the same
    session as the fixes, so this is not evidence of generalization.
  - External audit of dev_v4 / dev_ld_v2 applied (now 14 + 8 cases): full
    scoring contract written into both files; e01 ld_clause single-valued
    contradicted; d03 quantity unambiguous; added fm_causation / fm_notice /
    breach / causation contradicted cases (d08-d10), selection negatives
    (d11, d12, e06), ld_reduction (e05). Audit point "d07 raised=false makes
    fm_event missing" does NOT hold: an explicit raised=false forces derived
    no_facts that score normally (tests/test_graph.py ~1063-1089).
  - Perspective-review gold semantics corrected: two EXPLICIT opposite
    requests are split by selection into two clearly-directed instances
    (verified in cached outputs of d13 / e07 and heldout_v6 q12), so they are
    NOT review positives. Positives are unknown-direction cases (d14 / e08:
    1/1 tp each). heldout_v6 n12 / q12 "expect true" labels were therefore
    inconsistent with the design (diagnostic only, no gate affected).
  - Completeness repair: complete_json(check=...) reuses the single repair turn
    when the mapping parses but omits spec items (pipeline._missing_items);
    still <= 2 calls; incomplete second answer is kept and filled as missing.
    Fixed d08 (mitigation / contributory_fault omitted).
  - Final dev state (20261112_1652xx-1653xx, mostly cache replays + repairs):
    all six dev sets fully correct, errors 0. Offline 200 passed.
  - Second dev audit closed (95b512d): dev_v4 / dev_ld_v2 revision 3, scorer
    contract tests (raised=false derivation, unscored_defenses, first matching
    instance), unscored `instance_split` diagnostic (`expect_min_instances`).
- heldout_v7 (2026-11-20, DRAFT, not frozen, never run):
  `eval/graph/heldout_v7_cd_draft.json` (23) / `heldout_v7_ld_draft.json`
  (21); builder and audit scripts were lead-local (%TEMP%\lrc_probe\
  build_v7.py, audit_v7.py). Freeze = rename to `*_cases.json`, tag
  `graph-v8-frozen`, doctor, one run per file. External review applied:
  - Blocker r05 (invoked weather event refuted by records -> raised true,
    fm_event contradicted) was unreachable: the trigger rule reset every
    contradicted trigger element. Fix: `DefenseSpec.trigger_reset_statuses`
    (default contradicted+no_facts; force_majeure only no_facts) + force
    majeure guidance bullet; dev_v4 d15 regression (revision 4).
  - r10 / r12 loss -> [unclear]; cd denominators 54 / 6, (a) >=52 (b) >=5.
  - Dev regression then exposed v19 (drilling after knowing of a defect ->
    mitigation): contract_damages guidance now limits the timing rule to the
    claimant's response to the breach's consequences; an independent act
    co-causing the loss is contributory fault.
  - Dev after both changes (20261120_2257xx-2314xx cd sets, 2237xx/2252xx ld
    sets): all scored labels correct except dev_v2 v16 causation unclear
    (sampling); dev_v4 d13 perspective FP (diagnostic). Offline 202 passed.
  - Owner legal review approved (wording cleanup only); frozen as
    `heldout_v7_{cd,ld}_cases.json`, tag `graph-v8-frozen` = a9b9fc2, doctor OK.
  - Single run (deepseek-flash, 20261120_234808_heldout_v7_{cd,ld}_cases.*):
    **heldout_v7 NOT accepted** (both files required).
    - contract_damages: every numeric criterion passed (a 54/54, b 6/6, c 5/5
      with 0 FP, d 23/23, e 0, f 0); g2/g3/g4 passed; **g1 failed**: r15
      (worker dispatched to the debtor by a labour-dispatch agency) predicted
      third_party_cause=true, treating the agency as the third party (model
      still said 593 does not exempt). The only mismatch in the file.
    - liquidated_damages: ACCEPTED (a 37/37, b 4/4, c 5/5 / 0 FP, d 21/21,
      e 0, f 0, h1-h3 0 wrong). Unscored-by-acceptance multi-valued misses:
      t13 ld_clause and breach = supported (mapper judged clause / breach as if
      the contract were effective, deferring effectiveness to contract_valid).
    - Diagnosis only, no tuning on v7. Next: dev reproductions for
      dispatched-worker attribution and for element layering when the contract
      is not effective; acceptance of those needs a fresh heldout_v8.
- Post-v7 dev repair (7ad0edb, 2026-11-21): third_party_cause guidance makes
  dispatched / assigned / casual workers the debtor's side; claim guidance
  forbids supported ld_clause / breach / causation when contract_valid is
  contradicted. dev_v4 r5 (d16-d19) and dev_ld_v2 r4 (e09-e11) reproduce and
  then pass. Full dev regression (2026-11-26): dev_v3, dev_v2, dev_graph all
  1.0; dev_ld_v1 35/36 elements (l13 breach unclear, variance); third_party
  gold=true cases w15 / v01 / v03 / v18 / l07 / d02 / d18 still true.
- Contest branch `contest/sufa` (= origin/main 49438a7): four new claim
  packages `earnest_money` (586-588), `specific_performance` (577/579/580),
  `rescission_restitution` (562-566), `sale_defect` (582/610/615/617/620/621),
  all v1 draft; demo cases `eval/demo/demo_cases.json` (no gold; served by
  `/api/examples`); contest docs in `docs/contest/`. Articles 610/615/617 had
  non-canonical point ids in `yaojian_articles_v1`; re-upserted under the
  uuid5 id (no re-embedding), doctor OK.
- `feat/contract-claims-dev` (2026-11-26):
  - schemas: a dict subsumption item whose `effect` is a string outside
    supports/contradicts is dropped with warning `丢弃无效涵摄条目…` instead
    of failing the whole mapping (fixed dev_v4 d05 error). Other malformed
    items still fail validation.
  - llm: `finish_reason` stored in cache entries (key unchanged); "length"
    prints a truncation note to stderr.
  - Lead-authored dev gold r2 for the four new claims
    (`eval/graph/dev_{earnest_money,specific_performance,rescission_restitution,sale_defect}_v1_cases.json`,
    built by `scripts/build_dev_contract_ext_v1.py`; owner legal review
    pending). Latest runs: earnest_money nd 5/6 (m02 third_party_cause=true
    on a vague "木料没了" excuse), everything else 1.0;
    specific_performance, rescission_restitution, sale_defect all 1.0.
  - earnest_money applies_when: double-return / retention requests select the
    claim even when the payment is called 订金, `deposit_paid` decides.
  - dev_v4 r6: d19 contributory_fault raised accepts [true,false] (claimant's
    own non-payment triggers 592(2) review; model said true three runs running).
  - Open: d10 selection miss once after the applies_when change (variance,
    was correct three runs before); third_party_cause still fires on vague
    excuses without an identified third party (m02, earlier m04). None of the
    four new claims has a heldout; heldout_v8 must cover them and the v7
    failure mechanisms.

## Previous follow-up (2026-11-07): perspective contract and review repair

Started on clean `feat/legal-reasoning-v2` at
`725af42c11d1b9d0f612bacd5d8d5111374107af`. No paid evaluation is authorized
for this repair turn. The previous owner's authorization covered the preceding
experiment only, which is complete. This section supersedes the structural
checker behavior described below, without changing legal rules or old results.

### Evidence and actual causes

The completed frozen-input experiment compared `8e9b08f` with `725af42`:
6 synthetic scenarios × 3 repetitions × 2 versions, 36 mapping tasks / 38 chat
calls. Fixed ordinary-case elements both 42/48; raised A 36/36 vs B 33/36;
non-defense 12/12 vs 11/12; execution errors 0/18 vs 2/18; average mapping
latency 11.95s vs 17.35s; estimated cached chat cost CNY 0.279 vs 0.475.
Expected labels were engineering annotations, NOT independently human-reviewed
legal gold. Extraction/selection were frozen; neither their accuracy nor positive
defense recall was tested. Full local evidence: `reports/role_perspective_20261106/`.

- Format: raw responses `0032`, `0033`, `0050` emitted conflict objects containing
  issue/description/type/fact_ids, while ElementMapping required list[str]. The
  prompt showed only an empty array; llm.complete_json sent only the first line
  of ValidationError (no path or expected type). An initial r06 response was
  malformed JSON; one retry then produced the same object-vs-string mismatch.
- False alarms: perspective._binding compared the entire object, including
  fact_ids and conduct_fact_ids. Three normal responses merely added loss fact
  F4 without changing a participant or performance, yet failed the equality check.
- Reasoning: r03 repeat 2 returned the correct direction but wrote “叙述者乙”
  while narrator_ids was P1 (甲). Neither _binding nor the status summary checked
  prose. The existing certainty guard warned about supported loss/causation based
  only on uncertain F4, but was intentionally advisory; it did not fix the answer.

### Minimal repair and compatibility

- Keep one canonical generated conflict format: strings, with both empty and
  nonempty examples. All JSON examples now validate against their Pydantic models.
  Optional perspective/narrator fields explicitly mean unreported when omitted;
  omitted conflict checks remain unchecked, not implicitly passed. No model can
  supply the program's review/normalization markers to certify its own output.
- ElementMapping narrowly normalizes the observed flat conflict-object shapes
  into lossless JSON strings, retaining every key/value and recording private
  format notes for the final report. No extraction of a guessed “main message”,
  semantic repair, status rewriting or general dict-to-string coercion. Unknown
  shapes still fail. Retry stays bounded to ONE: field paths/types are now sent,
  with at most four compact errors and 6,000 characters of malformed prior output.
  Failure after repair still raises, never returns a successful review result.
- mapping_issues compares identity/relation fields separately from evidence.
  Changed parties, creditor/debtor, conduct actor, third parties or certainty
  still require review. Changed obligation wording is marked for review because
  the program cannot establish semantic equivalence. Valid evidence expansion or
  another registered fact with the same conduct actor does not itself change roles;
  invented IDs, ungrounded sources and mismatched conduct actors still fail checks.
  No fuzzy merging or automatic renumbering of facts/entities.
- Clarify the legacy alleged_breacher_id name: it refers to the alleged conduct
  actor in conduct_fact_ids, not an adjudicated liability bearer. Third-party
  performance does not automatically change the contract debtor or respondent.
- Reasons should cite participant IDs and facts. One optional narrator_ids_used
  echo allows deterministic comparison with extraction. A wrong reported ID is
  detectable; correct IDs plus wrong prose may remain UNDETECTED. No keyword
  classifier or independent model reviewer was introduced.
- ClaimAnalysis adds narrator_ids_used, reasoning_review_status (always required),
  reasoning_review_reasons and format_notes. perspective_status=consistent means
  structural only; reasoning is never automatically certified. Existing uncertain
  fact warnings are also surfaced in review reasons without changing statuses.
  MCP arguments, element fields, legal guards, ClaimSpec and scorer are unchanged;
  strict JSON consumers must tolerate these additive claim fields. Old reports
  parse with unreviewed defaults. No schema change to legal elements or defenses.
- Alternatives considered: a second model audit increases latency/cost; per-element
  role derivation introduces substantially more output/schema and approaches a
  subsumption layer. Chosen: reuse existing references, one narrator echo and an
  honest human-review marker. This reduces protocol and structural risks, but is
  not a general solution to natural-language role drift.

### Verification and next evaluation (not yet authorized)

- Offline suite: **156 passed**, 38 added cases. Tests distinguish structural
  pass, real conflict, false alarm prevention, residual undetected prose error,
  and execution failure. Network/subprocess/held-out file access blocked. Existing
  mutual-duty, narrator, third-party, ambiguous-identity, MCP and defense tests pass.
- Offline replay of all 18 prior B final responses: 18 parse, including two
  previously failed conflict-object responses; those still require role review.
  All three F4-only false alarms disappear; the original malformed first response
  still fails. Prior valid liability labels remain unchanged. r03's false narrator
  statement is NOT automatically discovered: it is explicitly unreviewed, with
  the uncertain-only judgment warning. This is replay, not a new live accuracy result.
  Evidence: `reports/role_perspective_repair_20261107/replay.json`.
- All three prompt message cache keys change (extraction only fixes example enum
  literals). No cache deletion or new model stage; actual Token savings are unknown.
  Prompt character deltas: extraction -24, selection +102, mapping +245 (characters,
  NOT tokens). Known object shapes need no repair call; malformed JSON still may.
- Proposed paid follow-up: A = `725af42`, B = this repair commit, same Flash model,
  parameters, corpus, frozen facts and selection. Reuse six frozen scenarios and
  add one selection-direction reversal inconsistent with an explicit request fact;
  7 scenarios × 2 repetitions × 2 arms = 28 mapping tasks plus bounded retries.
  Engineering annotations need independent human legal review before treating this
  as legal acceptance; do not revise historical labels to fit predictions.
  Historical-cost estimate CNY 1–2, proposed cap CNY 2; obtain separate permission.
- Score positive conflicts and negative cases separately: TP/FP/FN/TN among
  completed outputs, plus conservative rates counting failed tasks as unsuccessful,
  with exceptions/repairs listed independently (never successful interceptions).
  Report uncertainty handling separately from known conflict detection. Keep the
  fixed-denominator legal labels, but separately manually review prose/narrator
  correctness: required is not “detected”. Record calls/tokens/provider-cache usage,
  list-price and cache-adjusted estimates, median/mean latency. Upstream accuracy
  remains out of scope; a later natural dev evaluation must test it independently.

## Previous follow-up (2026-11-06): structured claim perspective checks

Started on clean `feat/legal-reasoning-v2` at
`8e9b08fdc7925d2274677f4834b81f7bcedb1d5c`; that commit was HEAD, not an
unmerged fix elsewhere. Its changes were selection reason delivery to the
mapper, role instructions in two prompts, four offline tests and this handoff;
it added no structured identities or cross-stage role validation. Local
`reports/w14_role_fix_20261106/manifest.json` attributes the subsequent three
fresh w14 runs to that exact commit: each scored elements 4/4, with breach
supported and loss/causation unclear. This small historical result does not
establish general identity consistency or validate the new changes below.

- Existing extraction now emits request-local participants (IDs, names/aliases,
  verbatim source, identity certainty), fact actor ID candidates, and narrator
  candidates separately. No automatic narrator-to-claimant assignment or alias
  matching classifier. Invalid participant sources/duplicate IDs are excluded;
  unresolved actor references require review. Duplicate fact IDs fail explicitly.
- Existing selection now emits candidate `ClaimPerspective` objects per claim:
  claimant/respondent, specific performance and its creditor/debtor, alleged
  actor, third parties, source fact IDs and certainty. `conduct_fact_ids` links
  the alleged actor to extracted behavior facts, not to element subsumption.
  Unknown roles and multiple interpretations survive without forced resolution.
- Before mapping, validate identities, role sources and conduct actor references;
  pass the same facts/participants, candidates, validation issues and verified
  norms. Mapping reports its actual `perspective_used` and explicit conflicts.
  A mismatch in parties, performance, sources or certainty, a missing report,
  uncertain direction, or a reported fact conflict marks `needs_review`.
  Both claim and defense aggregate summaries become `待核查主体视角`; original
  element/raised/triggered labels and existing legal guards remain intact.
- This is a real structural check: downstream agreement cannot mask disagreement
  with a conduct fact's actor ID. It does NOT verify semantic coreference,
  prove that the cited fact entails the role, or detect a rationale that silently
  changes roles while reporting the correct structured binding. `consistent`
  means structurally consistent, not legally verified. Human review remains.
- Additive public JSON fields: Analysis participants/narrator_ids, Fact actor_ids,
  ClaimAnalysis instance/perspective/review fields. Legacy JSON parses with
  empty/unresolved defaults; legacy model outputs cannot bypass the live summary
  gate. Strict consumers rejecting unknown keys need updating. MCP arguments,
  ClaimSpec, legal status values and scoring contract are unchanged. Distinct
  directions of the same claim type get separate graph instance IDs. Existing
  graph_eval scores only the first matching claim type, not multiple directions
  or perspective consistency; report those separately, never infer reliability
  from an unchanged element score.
- All three prompts changed, so all three stages get new message-cache keys;
  no cache deletion, norm-cache change or extra LLM stage. No paid calls,
  held-out reads/runs, database/corpus/gold changes, dependency changes or UI
  rewrite. No explicit subsumption, GraphRAG, Harness or new claim type.
- Offline suite: **118 passed** (32 new synthetic/HTTP-mocked scenarios plus
  existing 86). Network/subprocess and heldout-file reads blocked. Coverage:
  either narrator, admitted conduct, three-domain mirrors, mutual obligations
  and opposing requests, third-party actor distinct from debtor, unknown and
  alternative identities, aliases, upstream/downstream conflicts, invalid
  provenance, summary gating, legacy parsing and unchanged element/MCP fields.
- Next: separately authorize frozen-input dev evaluation. Human-review and
  freeze the new identity/direction annotations before comparing mapping outputs;
  preserve fact certainty and existing gold. Track role conflicts, review-gate
  coverage/false alarms and semantic role errors separately from graph_eval.
  An initial 6-scenario × 3-repeat × 2-version test needs 36 mapping calls
  plus preflight/retries; historical cost extrapolation roughly CNY 1–3, not a
  current provider quote. No authorization for this new paid phase yet. Existing
  held-out exhaustion/freeze/owner-review restrictions below remain unchanged.

## Previous follow-up (2026-11-06): claim-relative role prompt/context

Owner confirmed that request direction, not the narrator's identity, defines
claimant/respondent. A respondent can narrate the case while the pipeline
analyzes the other party's damages claim. This follow-up is offline-only.

- `select_claims.md` now asks the existing `reason` field to describe who seeks
  what compensation from whom, without assuming the narrator is the claimant.
- The mapper now receives the selected claim's existing id/reason/validated
  fact_ids. Previously selection reasoning was only returned in the report.
  `map_elements.md` defines claim-relative roles and says selection reasoning
  is a direction hint, not evidence or a finding of liability; factual conflicts
  must be resolved against the supplied facts and ambiguous direction raised
  in open_questions. Role resolution does not upgrade fact certainty or prove
  loss/causation. No deterministic rewriting of legal judgment statuses.
- No new LLM stage, public schema, ClaimSpec change, gold edit or defense-rule
  change. Selection and mapping prompt caches now have new keys; extraction
  caching is unchanged. Offline suite: **86 passed** (4 added tests), with
  network/subprocess and heldout-file access blocked. Mock tests verify context
  delivery for either narrator, legacy missing reasons, fact-id filtering,
  uncertainty preservation, and no forced status correction. They do NOT
  establish that the live model's role error is cured. No paid calls here.

Evidence motivating this fix (evaluation BEFORE this follow-up): A `0ebf658`
versus B `a3e7bdb`, 35 dev cases, same V4.1 Flash/temperature 0, local cache off,
max_tokens=8192. Selection both 35/35 (tp30 fp0 fn0 tn5); fixed elements
A 148/148, B 147/148; defense raised both 89/89, positive recall 8/8, defense
subjudgments 35/35, non-defense 22/22, runtime errors 0. The sole scored
regression was dev w14: B treated the narrator's counterparty as the claim's
respondent, marked admitted late performance contradicted, and changed the
summary to 要件不满足. Frozen-fact diagnostic (3 samples per cell): both prompts
with A facts 3/3 correct; with B facts, A prompt 3/3 and B prompt 1/3. This is
small-sample context sensitivity, not proof of a stable causal effect of norms.
B input tokens +50.36%; uncached list-price cost +17.54%; provider-cache-adjusted
estimated cost +2.16%; mean latency essentially unchanged. No held-out read/run.
Full evidence is local/ignored under `reports/norm_grounding_20261106/REPORT.md`.
These results do not validate this new fix; next live acceptance needs a
separately authorized frozen-input dev regression, including both narrator roles.

## Norm-grounded element mapping implementation (2026-11-06)

Implemented on `feat/legal-reasoning-v2`, following baseline commit `0ebf658`.
This section supersedes the baseline's not-yet-implemented execution notes;
historical results and evaluation restrictions below remain in force.

- Actual path: extract/validate facts → select claims → fetch and validate ALL
  configured bases of selected claims → LLM element mapping → existing guards
  and summaries → related retrieval → unchanged JSON/Mermaid output.
- Mapping input now includes `verified_norms` (text, corpus point ID, article/
  paragraph metadata and stable `norm_id`) and `norm_ids` on the claim, elements,
  quantum constraints, defenses, obligations, blocking rules and non-defenses.
  Definitions and validated facts remain in the same prompt. This changes model
  input and execution order, not display order. Out-of-corpus authorities are
  not treated as verified bases.
- A request-local article payload cache shares reads across repeated references,
  whole-article/paragraph references and report assembly. Every new analysis
  rechecks the corpus, even when LLM caching is enabled. Missing article, wrong
  returned point ID, missing/invalid paragraph or blank/non-string required text
  raises before ANY selected claim's mapping; there is no memory-based fallback.
  All configured bases are required, including defenses not yet judged raised.
- `map_elements.md` instructs the model to read linked norms before judgment.
  Its existing legal rules and output format remain. ClaimSpec, public Pydantic
  schemas, fact structure, defense guards, MCP API and evaluation contract are
  unchanged. No subsumption fields, UI changes or additional claim types.
- LLM cache keys already include complete messages: new mapping prompts do not
  hit old mapping entries; changes to verified text also change the key. Fact
  extraction/selection caches are unaffected. No cache files are deleted.
- Offline validation: **82 passed** (66 existing + 16 added parameterized test
  cases), with external connections/subprocesses and heldout-file opens blocked.
  MockTransport captures the actual chat request and asserts that every linked
  norm's exact text, definitions and facts are present before judgment. Tests
  also cover call ordering, deduplication, per-request revalidation, changed-text
  cache invalidation, missing/unusable bases, no selected claim and MCP round-trip.
- This proved context delivery, not that the model correctly applies the norms.
  At implementation time no live dev/held-out run, cost measurement or accuracy claim was made. Mapping
  prompts are longer; token cost/latency and legal accuracy need later authorized
  dev evaluation. Corpus presence does not establish current legal validity.
  Explicit subsumption and integrated conclusion consistency remain future work;
  the held-out loader caveat and owner-review/freeze requirements below still apply.

## Experiment creation baseline (2026-11-06): legal-reasoning-v2

This section supersedes the older NEXT TASK plan below and stale future-tense
held-out/draft instructions in the historical notes. This task establishes a
branch baseline only; no pipeline, schema, prompt, ClaimSpec, model or data changes.

- Source branch: `master`, clean including untracked files; source HEAD:
  `206f18bc804e4743c4bd3298070da0c539453a1c`.
- Created and switched to `feat/legal-reasoning-v2` from that HEAD (not a frozen
  tag); verified identical HEAD immediately after creation and unchanged
  `master` ref. The baseline documentation is a separate branch-only commit.
- Recent implementation baseline is `84fb917`, including `5c5330f`: mitigation
  and force-majeure trigger rules, corroborated assertions, advisory certainty
  check, and third-party/non-defense safeguards are already implemented.
  These post-`graph-v5-frozen` changes have dev results, not fresh held-out validation.

### Actual execution and interfaces (verified from code)

At baseline commit `0ebf658`, `src/yaojian/graph/pipeline.py:analyze` executed:
fact extraction → source-span validation → claim selection → per-claim LLM
element mapping (including defenses/obligations/blocking rules/non-defenses)
→ post-validation/guards → fetch configured corpus norms → deterministic
claim/defense summaries → related-statute retrieval → JSON graph + Mermaid.
`_spec_for_llm` passes labels/meanings and rule hints, but not verified norm
text. `_fetch_norm` runs AFTER element mapping. Showing norms before elements
in Web/MCP/graphs does NOT mean the model read those norms before judgment.
Norm-driven reasoning is therefore not yet connected.

- Configuration: `config/claims/contract_damages.json`, modeled by
  `src/yaojian/graph/specs.py:ClaimSpec`; one contract-damages claim, four
  liability elements, foreseeability as a quantum constraint, three defenses,
  obligations/blocking rule, and third-party cause as a non-defense.
- Schema: `src/yaojian/graph/schemas.py`; `Fact` carries source span/certainty;
  `ElementJudgment` carries status, fact_ids, rationale, missing_from_llm.
  `ElementMapping` groups judgments/open_questions; `Analysis` exposes facts,
  selected_claims, related_norms, warnings, graph and Mermaid. There is no
  structured per-fact subsumption field or schema_version yet.
- `_claim_summary` uses liability elements only; defense summaries and quantum
  constraints are separate. It is not an integrated final legal conclusion.
  Existing fact links/rationale are not the planned explicit fact–element–norm
  subsumption relation. Human review remains necessary.

### Validation and evaluation boundary

- Existing tests: `tests/test_graph.py`, `test_mcp.py`, `test_web.py`,
  `test_doctor.py`, `test_siliconflow.py`, `test_retrieve.py`, `test_sparse.py`,
  `test_parser.py`, `test_metrics.py`. Static inspection confirmed fake clients,
  MockTransport/monkeypatch and temporary synthetic evaluation cases.
- Offline baseline: **66 passed in 2.52s**, existing venv, no dependency changes.
  Ran pytest with plugin autoload disabled and an in-process audit guard blocking
  external connections, subprocesses and heldout-file opens. Initial overbroad
  guard caused 5 failures (61 passed) by blocking Windows asyncio socketpair;
  allowing only the standard-library loopback socketpair resolved all five.
- CLI entry points: `python -m yaojian eval <casefile>` (retrieval) and
  `python -m yaojian graph-eval <gold_file>` (graph); implementations are
  `src/yaojian/eval/`, including `graph_eval.py` (not top-level `eval/graph_eval.py`).
  Caution: `run_graph_eval` currently reads `eval/cases/heldout_v1.json` by
  default even for self-contained dev files; future dev runs must explicitly
  supply a nonexistent `heldout_file` via the Python entry point or first fix
  that loading behavior independently. Graph CLI does not automatically run
  doctor; a future live evaluation requires an explicit doctor precheck.
- Latest frozen tag: `graph-v5-frozen` at
  `77458e45eae26a51656ae5d50fc65110a06f4631`. Historical heldout_v4 run:
  selection 18/19 (tp11 fp1 fn0 tn7), elements 52/54 (fixed 52/54), defense
  raised 30/32, positive-defense recall 4/4, defense elements 15/15,
  non-defense 11/11, warnings 0, errors 0. These are historical small-sample
  observations, not current-branch acceptance results.
- Current dev reference (`84fb917`): dev_v3 elements 73/73, raised 44/44;
  dev_v2 elements 45/45, raised 27/27, defense elements 14/15; dev v1 all
  correct; 0 errors. Temperature-0 run variance remains. Cost/latency have
  not been remeasured in this baseline-only task.
- Graph held-out v1, v2, v3 and v4 have been used and are spent for tuning.
  Retrieval `eval/cases/heldout_v1.json` remains prohibited for tuning; its
  execution history is not established by this baseline inspection. Never
  open frozen held-out answers while developing. No held-out files or raw
  held-out reports were opened, and no formal evaluation was run here.
- Next acceptance requires a new heldout_v5, independent of spent cases,
  explicit owner legal audit of questions/gold/scoring and review/frozen
  flags, passing offline and dev regressions, and frozen code/prompts/spec/model
  configuration at a recorded commit/tag. Run once only after owner approval;
  report conditional/fixed metrics, selection confusion counts, positive-defense
  recall, errors/warnings, and execution cost. Historical tags/data/reports
  remain intact; unresolved burden assignments still need owner confirmation.

### Development scope recorded at baseline creation

First implementation commit (now completed as described above): resolve ClaimSpec-sourced
norms against the corpus before element mapping and inject verified text with
stable element/norm identifiers into the mapping input. Add mocked tests proving
fetch-before-mapping order, exact text delivery, and missing-norm failure before
judgment; keep the existing output schema compatible. No LLM-generated article
numbers. A display-order change alone cannot satisfy this commit.

Subsequent commits can add explicit fact/element/norm/subsumption records,
review-state/defense/open-fact/conclusion consistency, versioned interfaces and
cost/regression diagnostics. GraphRAG, DeepSeek Harness migration and additional
claim types are deferred. Do not start any of these during baseline setup.

## Historical NEXT TASK proposal (superseded above): claim-basis restructure + heldout_v5

Goal: make the analysis chain explicit as 案件事实 → 请求权基础 → 规范依据 →
构成要件 → 事实涵摄 → 审查状态 → (抗辩审查, same sub-chain) → 初步法律结论.
Baseline to beat/match = commit `84fb917` dev numbers (see item 2 above, last
paragraph). Current version is NOT yet held-out validated; this task folds
that validation in (one heldout_v5 at the end, not two).

Settled design (do not re-open without the owner):
1. Naming: facts layer is "案件事实" (not "法律事实": legal relevance is only
   established by subsumption). Internal field names may stay `facts`.
2. 规范依据 stays config-sourced + corpus-verified (`basis_norms`, element
   `norms`); the LLM never writes article numbers. Only presentation order
   changes: norms are shown before elements in graph/Web/MCP text.
3. New layer 事实涵摄: `ElementJudgment` gains
   `subsumption: list[{fact_id, aspect, effect: "supports"|"contradicts", reasoning}]`
   (`aspect` = which part of the element the fact speaks to). Keep `fact_ids`
   and `status`; post-validation derives `fact_ids` from subsumption when the
   LLM omits them, drops entries with unknown fact ids (warning). Same shape
   for defense elements, obligations, blocking rules.
4. Consistency checks (status vs. subsumption, e.g. `supported` with zero
   `supports` entries) are ADVISORY warnings only — lesson of the certainty
   guard: never rewrite status from derived signals. Existing
   `trigger_element` and third-party guards stay as they are.
5. Defenses stay a first-class stage (请求权是否消灭/能否行使), each with its
   own norms → elements → subsumption → status. Non-defenses unchanged.
6. Scoring/eval contract unchanged (status / raised / triggered). Subsumption
   is not scored in this task; report its coverage (share of non-`no_facts`
   judgments with ≥1 valid subsumption entry) as a diagnostic.

Steps:
- A. schemas.py + pipeline post-validation + `map_elements.md` output format
  (one worked example in a domain NOT used by any dev/heldout case).
- B. Mermaid/JSON graph: layers in the order above; subsumption as fact→element
  edges labelled supports/contradicts. Web page follows; `textContent` only.
- C. MCP `analyze_claim` output: bump a `schema_version` field; README/AGENTS
  updated.
- D. Offline tests: schema round-trip, unknown-fact subsumption dropped,
  fact_ids derived, advisory warning emitted without status change, graph
  layer order.
- E. Dev regression: dev_v3, dev_v2, dev v1. Acceptance = no metric below the
  `84fb917` baseline beyond one-item run-to-run variance (re-run once to
  confirm any drop); subsumption coverage ≥ 90%.
- F. Draft `eval/graph/heldout_v5_draft.json` (opaque ids, scoring clauses as
  in v4, ~20 cases, ≥5 positive defense triggers, cover the four unvalidated
  fixes: mitigation trigger, evidence-corroborated assertion, advisory
  certainty guard, third-party≠force majeure incl. an asserted-only event).
  STOP for owner legal review; freeze + tag `graph-v6-frozen` + run once only
  after the owner approves.

Out of scope: second claim type; changing gold labels of any spent set.

## Open work / decisions

1. Non-defense guard (third-party cause, Civil Code 593) is implemented: a
   supported `fm_causation` is downgraded to `unclear` only when **all** its
   fact ids come from the triggered non-defense; `fm_event` is never touched,
   so an independent disaster upstream is still evaluated. The trigger hint
   excludes the debtor's own choices (e.g. re-letting the venue to someone
   else; this was a gd03 false trigger). Dev runs on V4.1 Flash after this
   change: 8/8, 29-30/30, 18/18, 10/11; residual errors are run-to-run LLM
   variance on gd04/gd05 (model treats an unquantified extended loss as
   "unclear"). Known systematic weakness — fix only from dev evidence.
2. Done 2026-11-04: prompt fixed on dev evidence, frozen as tag
   `graph-v3-frozen` (`df53540`), `heldout_v2` run **once** (V4.1 Flash):
   selection 11/11 (tp8 tn3), elements 38/40, defense raised 22/24, defense
   elements 15/15, non-defense 8/8. `heldout_v2` is now spent for tuning.
   Held-out findings (do NOT fix by looking at heldout_v2 again; reproduce on
   new dev cases first):
   - v17: the "loss existence" rule over-applies to a loss the *opposing party*
     merely asserts without evidence (model marked loss/causation supported
     while its own rationale says proof is pending).
   - v12: polarity slip — `mit_failure` ("守约方未采取措施") marked supported
     while the rationale says the claimant did mitigate. A deterministic
     rationale/status consistency check or polarity-neutral element labels
     are candidate fixes.
   - v12/v15: mitigation raised although the claimant did mitigate (harmless
     when elements are contradicted, but noisy).
   2026-11-05 follow-up on dev evidence only: `eval/graph/dev_v3_cases.json`
   (7 new cases w01–w07) reproduced the opponent-assertion and
   mitigation-raised failures on the frozen `graph-v3-frozen` code (elements
   28/30, raised 16/18). Fixes: `extract_facts.md` marks the opposing party's
   unconfirmed assertions `certainty=uncertain` (but splits out the narrator's
   own embedded loss as `stated`); `map_elements.md` adds the
   loss-perspective rule, explicit `mit_failure` polarity (incl. "claimant did
   not know → not a failure"), mitigation raised only on facts of delay/neglect,
   and "alternative cause is causation, not contributory fault"; pipeline
   certainty guard downgrades any `supported` resting only on uncertain facts
   to `unclear` (+ warning). After: dev_v3 30/30, 18/18, 4/4, nd 6/6; dev_v2
   45/45, 26/27 (v01 FM raised), 15/15, nd 9/9; dev v1 30/30, 18/18, 10/11
   (gd04 fm_causation — the known run-to-run variance). Not yet frozen.
   heldout_v3 is now FROZEN as `eval/graph/heldout_v3_cases.json` (owner
   approved 2026-11-05; code tag `graph-v4-frozen`). Run ONCE on 2026-11-05
   (V4.1 Flash, temperature 0): selection 19/19 (tp11 fp0 fn0 tn8, conservative
   19/19, errors 0); elements 54/55 (fixed cohort 54/55); defense raised 30/32,
   positive-defense recall 5/5; defense elements 15/15; non-defense 10/10;
   fact spans 100%. heldout_v3 is now spent for tuning. Findings (diagnosis
   only, reproduce on new dev cases before fixing):
   - h06 breach downgraded to `unclear`: extraction merged the opponent's
     assertion ("对方说工程停了") with the narrator's own experience (equipment
     returned, rent unpaid) into one `uncertain` fact, and the certainty guard
     then downgraded `breach`. A side effect of the 2026-11-05 certainty rule:
     the "split out the narrator's own part" instruction was not followed.
     Candidate fixes: stronger split rule/examples, or exempt `breach` facts
     the narrator states as the opponent's conduct.
   - h03 mitigation and h15 force majeure raised although gold is false; their
     elements were contradicted/unclear, so the defense summary is 待核实 (no
     wrong exoneration). h15 repeats the dev v01 pattern (third-party
     shortage → force majeure raised); h03 ignores the "already mitigated →
     raised=false" rule.
   Follow-up on dev only (post graph-v4-frozen, NOT frozen): dev_v3 gained
   w08–w11 (assertion+own-experience in one sentence; mirror case where the
   breach itself is only asserted; already-remedied mitigation). The h06
   failure did not reproduce on them, but a probe showed the root cause —
   extraction merging "对方称X" with the narrator's observed acts into one
   fact (certainty then arbitrary). Fixes in `extract_facts.md`: one source per
   fact (reported speech split from observed acts; example deliberately from
   a different domain than the probes); the opponent's speech act itself
   (refusal, cancellation, demand) is `stated`, only its factual claims are
   `uncertain` (gd03 regression). `map_elements.md`: the claimant-narrator's
   own loss is a fact (v01 regression); contract formation can be inferred
   from ongoing performance of goods/services (w09, w11). Final run: dev_v3
   49/49, raised 29/29; dev_v2 45/45, 27/27, 15/15, nd 9/9; dev v1 30/30,
   18/18, 11/11; 0 errors. Intermediate runs showed temperature-0 variance on
   v05 foreseeability and v07 blocking rule (both previously correct; not
   tuned). Next acceptance needs a new heldout_v4.
   heldout_v4 is FROZEN as `eval/graph/heldout_v4_cases.json` (owner approved
   2026-11-05; code tag `graph-v5-frozen`). Run ONCE 2026-11-05 (V4.1 Flash,
   temperature 0): selection 18/19 (tp11 fp1 fn0 tn7; conservative 18/19;
   errors 0); elements 52/54 (fixed 52/54); defense raised 30/32,
   positive-defense recall 4/4; defense elements 15/15; non-defense 11/11;
   warnings 0. heldout_v4 is now spent. Findings (diagnosis only):
   - k09 loss/causation `unclear`: the one-source-per-fact split separated
     "业主称多花了5000元" (uncertain) from "发票拿给我们看过了" (stated), and
     the mapper cited only the uncertain facts. The two 2026-11-05 extraction
     rules interact: corroboration that lands in a separate fact no longer
     upgrades the claim. Candidate fix: corroborated assertions stay `stated`,
     or the mapper must cite corroborating facts.
   - k01/k19 mitigation raised with mit_failure `contradicted` (summary
     待核实, no wrong outcome). Same pattern as heldout_v3 h03 — now seen in
     two held-out sets, so systematic: the model raises mitigation whenever
     substitute measures are mentioned. Candidate fix: define "raised" for
     mitigation in the spec, or a deterministic rule.
   - k08 (mall slip-and-fall, gold applies=false) was selected as contract
     damages via a consumer-contract theory. Gold is defensible (no purchase
     stated; Art. 1198 tort), but Art. 186 concurrence makes it arguable —
     flagged to the owner, gold unchanged.
   Follow-up on dev only (post graph-v5-frozen, NOT frozen):
   - Spec `trigger_element` (mitigation → `mit_failure`): when the LLM itself
     marks the trigger element `contradicted` (claimant already mitigated),
     post-validation sets raised=false + warning. Deterministic, not in the
     prompt (cache unaffected). Addresses the k01/k19/h03 pattern.
   - Corroboration (k09 type reproduced on new dev w13; w12 passed by
     chance; w14 is the no-evidence mirror): an assertion corroborated by
     evidence the narrator saw stays `stated` even if the evidence is a
     separate fact; the mapper must cite both and judge `supported`.
     Prompt examples are deliberately from other domains than dev cases.
   - Certainty guard is now ADVISORY: a cached-output ablation over all dev
     sets showed it fixed nothing and broke v05 (and heldout_v3 h06); it now
     only warns "-> review" for supported/contradicted resting solely on
     uncertain facts. Prompt: uncertain facts can neither establish nor
     negate an element alone (w05).
   - Contract formation inferred from performance regardless of whether the
     narrator is provider or recipient (w14, third occurrence).
   Final dev: dev_v3 (14 cases) 63/63, raised 38/38; dev_v2 45/45, 26/27
   (v01 FM raised again: fm_event `unclear`, so trigger rule does not apply;
   outcome 待核实; recurring third-party pattern, not tuned); dev v1 30/30,
   18/18, 11/11; 0 errors. Next acceptance needs heldout_v5.
   Third-party → force majeure (v01/h15 pattern, 3 occurrences): spec
   `trigger_element` for force_majeure = `fm_event`; the rule now fires on
   `contradicted` OR `no_facts` (never on `unclear`, so a vaguely asserted
   event — dev w16 — keeps FM raised, and a supported event at the supplier
   is untouched). Prompt: a third party's act is not an "objective event"
   fact, so with no independent event `fm_event` is `no_facts`, not
   `unclear`. New dev w15 (pure third party) / w16 (asserted storm). After:
   dev_v3 (16) 73/73, raised 44/44; dev_v2 45/45, 27/27 (v01 fixed),
   defense elements 14/15 (v07 mit_failure supported despite the
   "didn't know" rule — passed in earlier runs, variance, not tuned); dev v1
   all correct; 0 errors. Draft history: (20 cases k01–k20: 11 positive / 8
   negative / 1 null; scoring contract copied from heldout_v3) is a lead
   draft; owner audit #1 applied (note fixes k03/k11/k12; scoring text now
   says the `missing` rule applies only to selected claims and errored cases
   score non_defenses wrong in the fixed cohort only — text-only, matching
   what graph_eval.py already did; the frozen heldout_v3 file carries the
   older, ambiguous wording but was scored with this same behaviour). Do not
   run it until
   `owner_review_completed` is true, it is renamed to `heldout_v4_cases.json`,
   and the current code is tagged frozen. History of the draft:
   it was a lead draft; owner audit #1 applied
   (now 20 cases: 11 positive / 8 negative / 1 null, opaque ids h01–h20, a
   formal `scoring` contract with a worked example, structured
   `owner_review_completed` / `frozen` flags). Do not run it until
   `owner_review_completed` is true, it is split out as
   `heldout_v3_cases.json`, and the code is tagged frozen.
   `graph_eval.py` now also reports fixed-cohort metrics (`*_fixed`: every
   gold-positive case's labels in the denominator, unselected = wrong) and
   records analysis exceptions in `errors` instead of aborting the run. Quote
   both conditional and fixed numbers.
   Owner audit #2 (2026-11-05) applied: errored cases earn no tp/fp/fn/tn
   (`claim_selection_accuracy_conservative` counts them wrong); every judgment
   the LLM did not emit carries `missing_from_llm` (elements, status field,
   defense/raised, blocking rule, non-defense/triggered) and is scored as
   `missing`; sub-judgments of an explicit raised=false defense are derived
   and score normally; per-case `unscored_defenses`; per-defense raised
   tp/fp/fn/tn + `defense_raised_positive_recall` (an all-false system gets
   ~84% raised accuracy on heldout_v3 — always quote recall). h17 fixed;
   claim spec `applies_when` now lists liquidated damages (585), repair/
   replacement and restitution after invalidity as out of scope (benchmark
   scope rule). Strict scoring exposed whole-`defenses` omissions (w05, gd01);
   `map_elements.md` now has a completeness requirement. After: dev_v3, dev_v2,
   dev v1 all labels correct, 0 warnings, 0 errors (single runs; temperature-0
   variance remains). Burden assignments in the claim spec (blocking rule → claimant,
   fm_notice → respondent, foreseeability → claimant) still await the owner's
   explicit confirmation. Never silently "fix" gold from a held-out prediction.
3. Add gap-driven supplementary retrieval once more claims are configured.
   MCP and a minimal local web viewer (2026-11-05) exist.
4. The graph spec is an initial contract-damages slice (Civil Code 577/583/584,
   force majeure 590/180, mitigation 591, contributory fault 592(2), third
   party 593), not a complete model of contractual remedies. Article 593
   alone is not evidence that every independent event affecting an upstream
   supplier fails the 590 force-majeure test: examine direct effect and
   alternatives. If unsure, leave the status `unclear` for human review.

## 学说标签与审计（2026-11-27）

本地教材笔记不入库；`data/doctrine_tags/违约责任.json` 只存出处、编号、
改写学理卡与标签（140 块）。顶层 `source` 为 book/chapter/note_file，
`blocks` 含 id、anchor、pages、可选 pages_inferred、role、concepts、articles、
elements、claims、card、relations[{from,type,to,basis}]、source_type、stance、core。
`src/yaojian/doctrine/audit.py` 为纯函数；配置 ID 来自已解析 spec.model_dump()
的所有递归 id（剔除 claim 本身）。审计不会修订标签。

```powershell
.\.venv\Scripts\python -X utf8 scripts/audit_doctrine_tags.py data/doctrine_tags/违约责任.json --vault 'D:\Projects\Study_with_Codex\Obisidian\法学'
```

首次实跑：0 error、38 warn（33 个非教材来源页码警告、4 个区段未见条文号、
1 个编者卡连续重合12字）；退出码0。离线全套233 passed（原212 + 新21）。
下一步：完成选择题 A/B/C 流程验证；给“合同的履行”“合同的权利义务终止”
“买卖合同”三章打标签后扩大评测，原书文字和题库始终只在本地使用。

## 学说选择题 A/B/C 验证（2026-11-27）

新增 `src/yaojian/eval/doctrine_mcq.py` 和 CLI `doctrine-mcq`。
题库仅由 `QA_BANK_DIR` 从本地加载，不复制题干、选项、答案解析入库。
纯函数负责字面概念匹配、选卡排序、精确集合评分和无错选的多选部分分；
模型使用 `graph.llm` 现有客户端与缓存，条件/采样序号进消息缓存键。
每题每条件3次，4个问题并发（各题内部顺序执行）。不做输出修复，解析失败计错；
调用异常仅记录类型，避免泄漏服务地址或凭据。多数票按完整选项集合，
没有严格多数（包括三种不同答案）计错。报告另列按采样序号配对的翻转。

```powershell
$env:QA_BANK_DIR = 'D:\Projects\Q&A\data\derived\law\21st-century-law-exercises'
.\.venv\Scripts\python -X utf8 -m yaojian doctor
.\.venv\Scripts\python -X utf8 -m yaojian doctrine-mcq --tags data/doctrine_tags/违约责任.json
```

A无卡；B按题干和选项包含concepts匹配，core优先、命中概念数降序、id升序，
取前8块；C为全章非自测core块与B结果去重并集。B按需求不排除自测，
所以C通过B并集也可能带入自测。模型收到的卡片仅含card及书名/pages/stance。
报告保留卡片编号、逐次答案/理由/错误、输入SHA256、模型/温度、排除原因；
报告与缓存仅在本地，均被gitignore。

本次 doctor OK；deepseek-flash，temperature=0。
原始17道选择题，SC-009（原文待复核）、SC-010（失效引文条款对应待复核）
的review.issues非空，按规则排除，实际**15题（8单选+7多选）×3×3=135次回答**。
调用错误0、解析错误0。报告：
`reports/20261127_203657_549267_doctrine_mcq.json` / `.md`。
报告落盘后补齐输入哈希、排除原因与人工复核记录；没有重跑或更换回答。

|条件|平均正确率|三次最小/最大|多数票|多选部分分|
|---|---:|---:|---:|---:|
|A 无卡|80.00% (36/45)|73.33% / 86.67%|80.00% (12/15)|84.13%|
|B 检索卡|75.56% (34/45)|66.67% / 86.67%|73.33% (11/15)|87.30%|
|C 全章卡|82.22% (37/45)|73.33% / 86.67%|80.00% (12/15)|85.71%|

以多数票复核（题号完整前缀 LAW-B001-CIV-038-）：
- C正确但A错误：无。逐采样配对时，MC-003 第2次是C对A错。
- A正确但B/C错误：SC-008、MC-005，均为B错、C对。
- 逐采样A对B错：SC-005 #2、SC-008 #1/#2、MC-005 #2/#3；无A对C错。
- MC-004：B多数票正确，C三次为AC/ACD/B，未形成严格多数。

B确实带入无关卡：SC-005检索到违约金调减自测卡hsy-09-09-132；
SC-007通用概念卡挤占前8，未取到直接相关的减损卡（但三条件均答对）。
MC-005的B包含通用概念区分和无关定金卡，B两次以“返还不属违约责任方式”
漏选A，A/C各3次均对，这是可能的上下文误导，尚不能证实具体卡的因果作用。
SC-008的B为空卡，却从A的2/3降到0/3，不能归因为错误卡。
不根据本次结果修改标签、检索规则或标准答案。

**只有15道可用题，结果只能作流程验证和方向信号，不能作为泛化结论。**
B平均比A低4.44个百分点；C高2.22个百分点（仅多对一个采样），
多数票C与A持平。最终离线全套**248 passed**（原212 + 审计21 + 选择题15）。

下一步：给“合同的履行”“合同的权利义务终止”“买卖合同”三章打标签，
先审计，再扩大评测题量；人工复核目前的选卡噪声、空命中和概念区分过度应用。
后续改进应预先固定选卡规则并另留新题验证，不从本轮小样本推断因果效果。

## 江奖合同题学说评测（2026-11-28）

`doctrine-mcq --questions <local.json|local.jsonl>` 支持显式本地题库；省略时仍按
QA_BANK_DIR读取原第九章。新增indeterminate_choice支持，保持原题型和完全匹配
评分，并单列不定项部分分。读取时仍排除review.issues非空或无标准答案的题，
拒绝重复ID。原v1消息、A/B/C选卡排序和三次采样缓存规则未改。
报告增加题型数、案例组数、卡片章节和题库审核/覆盖元数据；这些元数据不进入模型提示。

本轮输入为2025年第26届江奖二次复审的21道合同法候选题（4单选、5多选、12不定项），
8道隔离题及3道手机跨领域题不进入评测。来源原文和JSON仅在Q&A本地忽略目录，
Yaojian不存题干/选项。来源参考答案仍待人工法律复核；本轮不构成法律金标准验收。
卡片仍仅为违约责任章140块（C基础为25块非自测core），其余章节尚未补齐。
因此只能测现有上下文和检索的实际影响，不能推断完整学理卡方案的收益。

```powershell
.\.venv\Scripts\pytest -q
.\.venv\Scripts\python -X utf8 -m yaojian doctor
.\.venv\Scripts\python -X utf8 -m yaojian doctrine-mcq --questions 'D:/Projects/Q&A/data/derived/law/jiangping-scholarship/2025-round1/contract-candidates-v1/contract_eval_candidates.json'
```

运行前全套252 passed，doctor OK。189次回答（21×3×3），完整答案集合严格多数；
同一题三次结果并非独立题目。输入题库、标签和运行代码SHA256另存本地
`reports/jiangping_run_manifest.json`。

结果：`reports/20261128_150535_379337_doctrine_mcq.json` / `.md`。
模型deepseek-flash，温度0；输入/运行代码指纹与运行前一致。189个采样完成，
调用异常0；A的IC-125第3次返回空白（finish_reason=stop），解析失败1，按错计，不修复、不重采样。
21题属14个案例/知识组；按来源参考答案计分：

|条件|平均正确率|最小/最大|多数票|多选部分分|不定项部分分|
|---|---:|---:|---:|---:|---:|
|A|55.56% (35/63)|47.62% / 61.90%|52.38% (11/21)|48.33%|57.87%|
|B|58.73% (37/63)|57.14% / 61.90%|61.90% (13/21)|81.67%|59.03%|
|C|53.97% (34/63)|52.38% / 57.14%|52.38% (11/21)|65.00%|59.03%|

多数票翻转（前缀LAW-JP026-CIV-001-）：B对A错=MC-059、MC-061、IC-105；
C对A错=MC-061；A对B/C错=IC-095（B、C均错）。C净正确题数与A相同。
MC-061：A 1/3、B 3/3、C 2/3，差异集中于未登记建筑物的返还范围。
MC-053、MC-060、IC-104各条件均无完整匹配；它们原有的学理口径审核提示保留。
不能将所有来源答案不匹配直接当成已确认的法律错误。

检索诊断：B在12、60、99、100、105为空卡；hsy-09-09-132在6、53、56、94、95、104
中仅因“请求”命中。确有无关卡混入；B在59/105的改善也缺少相关卡支撑，
不能将改善或退步确认为具体卡的因果作用。IC-095加卡后理由倾向追补抵债差额，留待人工复核。

本轮B比A平均高3.17个百分点（仅多对2个采样），C低1.59个百分点。
样本小、案例相关、参考答案待人工审查且卡片覆盖不足，只是流程与方向信号。
与原15题80%相比匹配率下降，但题目构成不同，不能据此作模型能力变化判断。
后续仍应补齐计划中的三章卡、人工确认题目口径，再固定新评测；不因本轮输出改金标准或选卡规则。

## 全书学说卡（2026-12-01）

范围扩为韩世远笔记目录内全部32章，包括分则合同、无因管理及不当得利。
用户明确授权现有LLM API分段处理原文；原笔记、带原文的LLM消息缓存及报告仍只在本机，
不进入Git。`build_doctrine_tags.py`必须显式传入`--allow-external-source`才会创建客户端。

新增卡沿用前述source/blocks格式；新ID为`hsy-<两位章号>-u-<四位序号>`。
正文每个非空行、正文中的note/example提示框正文行、每道自测各生成一块；
复习汇总与来源核验不重复制卡，quote法条提示框不另外摘录。
完整标题路径锚点和明确链接页码由本地程序注入，不让模型生成；自测锚点仍解析到success框。
自测卡为改写的问题，core=false；普通note/example及自测保持编者归属，
明确标为“教材案例”“教材脚注”的提示框保留对应教材来源与明确页码。
card、关系basis与整个输入片段连续重合达到12字即退回改写，不因编者类型而放行。

每批须ID齐全且无额外字段，通过原有审计后才缓存；失败先重试，再递归拆小。
整章齐备、审计无error才写入，已有标签文件始终跳过，不覆盖原违约责任140块。
新卡标记`review.status=agent_generated_pending_human_review`，保留模型、源文件SHA256及
被全库每要件5块core上限抑制的ID。上限保留既有core，按新章节/块顺序接纳新建议；
这只是可复现的初筛，后续可由人工重新挑选核心卡。
尚未配置的制度允许elements/claims为空，不为凑映射而扩充或借用其他要件。
结构审计通过不等于已完成人工学理复核。

```powershell
$vault = 'D:\Projects\Study_with_Codex\Obisidian\法学'
$notes = Join-Path $vault '20_课程笔记\06_民商法学\合同法\合同法学-韩世远'
.\.venv\Scripts\python -X utf8 scripts/inventory_doctrine_notes.py --notes $notes
.\.venv\Scripts\python -X utf8 scripts/build_doctrine_tags.py --vault $vault --notes $notes --allow-external-source --workers 8 --batch-size 12
.\.venv\Scripts\python -X utf8 scripts/audit_doctrine_library.py data/doctrine_tags --vault $vault --report reports/doctrine_library_audit.json
.\.venv\Scripts\pytest -q
```

`--chapter N`可限定单章；重跑复用本地已校验批次，并跳过已经落盘的章节。
纯分段、组装、全局core限额、缓存隔离及模拟客户端的拆批/重跑测试均离线。
全库审计额外检查跨章重复ID、跨章同要件core上限，报告只含编号及统计。

本次完成31章新增**2915块**，加既有违约责任140块，共**32章3055块**，
其中自测611块、core616块。原计划三章均已覆盖：合同的履行126块、
合同的权利义务终止147块、买卖合同99块。原违约责任文件无diff。
模型deepseek-flash，temperature=0；全套离线测试**277 passed**。

初次批处理报告`reports/20261201_110626_doctrine_author.json`中，建设工程章有一批未完成：
模型反复把普通教材案例框标成自测，锚点校验据此失败。已按原文问题补写为案例审查提纲，
没有编造案例答案，并从已校验子批次重组完整章节；补写ID记在该章review中。
补上“仅question/success成对的块可标自测”及明确教材提示框归属的回归测试。
随后补明部分卡的指代、改写过近的关系理由、删除含混关系，纠正明确教材脚注/案例的归属；
104个块记录了整理操作（含批量归属纠正），不代表104块已完成人工学理审查。
重新按章序计算全库core限额，68条新core建议被抑制，编号均在review中保留。

最终报告：
- `reports/20261201_doctrine_quality_review.json`：31章2915个新块完整，
  强化组装检查无问题，包括编者卡及关系basis的连续12字重复检查。
- `reports/20261201_doctrine_library_audit.json`：32章全库**0 error / 622 warn**；
  无正文漏覆盖、无自测数量差异、无重复ID，同要件全库core最多5块。

警告组成：560条新core没有已配置要件映射；24条新article_absent均为源文条号区间
展开后的中间条号（例如604—611中的605—610），现有审计按字面数字查找而提示；
另38条为原违约责任的既有警告（条号4、编者页码33、编者卡重复1），保留不改。
新卡没有页码、锚点、结构、照抄或要件归属error；这不等于争议立场、概念关系与
每条规则的适用边界已获得人工法律确认。

本轮只补卡，未重新运行选择题评测，不据此宣称A/B/C收益。
下一步先抽查争议观点、跨段指代、关系方向与core取舍，再冻结选卡规则，
结合已有江奖题及其他章节题扩大评测；来源答案的人工复核边界继续沿用前节。
