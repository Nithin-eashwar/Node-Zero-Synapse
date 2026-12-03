# SYNAPSE evaluation: index of results

All experiments run on code, history and issues SYNAPSE was not built on (flask, requests, click; plus SWE-bench
Lite repos), with ground truth from independent sources (jedi static analysis, real git history, real test-suite
failures, real GitHub fixes). Confidence intervals are 95% paired bootstrap. Each file below has method and caveats.

| Area | File | Headline result | Strength |
|---|---|---|---|
| Call-graph accuracy | `callgraph_accuracy.md` | Typed resolver F1 vs jedi: flask 0.758 -> 0.946, requests 0.800 -> 0.985, click 0.810 -> 0.951 | Strong |
| AI answer quality | `answer_quality.md` | "Who calls X?" F1: no context 0.02, code context 0.41, code + graph context 0.89 (+0.48 [0.37, 0.60]); no change on callees (0.72) or lookup (0.96); 135 questions | Strong |
| Change impact | `change_impact.md` | 712 commits, time split: co-change recall@10 0.716 vs most-changed-files baseline 0.571 (+0.146 [0.122, 0.171]); call-graph blast radius below baseline | Strong (co-change); negative (blast radius) |
| Code search | `retrieval.md` | SWE-bench Lite, 63 issues: hybrid search Acc@5 0.730 / Acc@10 0.825 (whole-file BM25 0.667 / 0.730, n.s.); code bodies in keyword index +0.222 Acc@5; old reranker cut Acc@5 to 0.206 (now off); graph expansion n.s. | Good |
| Blast radius vs real test failures | `blast_mutation.md` | 200 function knockouts: constructor/override following doubled click test recall 0.164 -> 0.322 (files 0.261 -> 0.535); flask 0.120 -> 0.155; precision 0.4-0.8; most breakage still missed | Mixed |
| Risk score | `risk_score.md` | 3,571 functions: old blended score AUC 0.666 vs lines of code 0.726; bus-factor and test-coverage factors anti-predictive; replaced with size-based bug likelihood + separate warnings | Negative -> redesign |
| Performance | `performance.md` | Repeat /graph 1.7-2.7 s -> ~0.01 s; graph build ~1.4-1.6x faster (identical output); re-index after one-file edit re-embeds 0.1-12.5% of entities | Supporting |

Earlier finding (not a separate file): on SYNAPSE's own 60-question set, graph expansion added items but lowered
retrieval recall vs plain vector search at equal list size (0.533 vs 0.636), and a vector-id/graph-id mismatch had
made graph expansion a silent no-op (0/508 ids matched) before it was fixed.

Raw data: `scripts/results/` (`callgraph_*.json`, `answer_quality*.json`, `change_impact.json`,
`swebench_localization.json`, `blast_mutation_*.json`, `risk_validation.json`, `perf*.json`, `reindex_count.json`).
Scripts: `scripts/eval/`, `scripts/bench/`.
