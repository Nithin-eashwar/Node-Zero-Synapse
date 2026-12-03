# Retrieval on a held-out benchmark: SWE-bench Lite file localization (P2)

Script `scripts/eval/swebench_localization.py`; raw per-issue ranks in `scripts/results/swebench_localization.json`.
Run on a Kaggle T4/P100 GPU (`kaggle/` kernel), same code as local.

**Task.** 63 real GitHub issues from SWE-bench Lite (pytest 17, sphinx 16, astropy 6, requests 6, pylint 6, xarray 5,
seaborn 4, flask 3), all whose fix touches files in these mid-sized repos. Query = the issue text; gold = the file the
real fix edited. Each repo is indexed at the issue's base commit. Nobody on this project wrote these questions.
The gold file was indexed in 63/63 cases; 0 errors.

| Retriever | Acc@1 | Acc@5 | Acc@10 | MRR |
|---|---|---|---|---|
| Whole-file BM25 (standard baseline) | 0.349 | 0.667 | 0.730 | 0.490 |
| Synapse BM25, description-only docs (old) | 0.190 | 0.413 | 0.587 | 0.303 |
| Synapse BM25, docs + code (new) | 0.238 | 0.635 | 0.683 | 0.407 |
| Embeddings, description-only | 0.381 | 0.651 | 0.730 | 0.504 |
| Embeddings, docs + code | 0.365 | 0.635 | 0.794 | 0.497 |
| **Hybrid (RRF), docs + code (new default)** | 0.381 | **0.730** | **0.825** | 0.537 |
| Hybrid + lexical reranker (old default) | 0.063 | 0.206 | 0.381 | 0.171 |
| Hybrid + call-graph neighbours | 0.460 | 0.683 | 0.778 | 0.568 |

Paired bootstrap (4000 resamples, 95% CI):
- Code bodies in the keyword index: Acc@5 +0.222 [+0.127, +0.333]. In embeddings: no change (-0.016 [-0.079, +0.048]).
- Reranker: Acc@5 -0.524 [-0.651, -0.397]. Cause: it adds an RRF score (max ~0.03) to keyword-overlap and
  name-substring boosts (0-1+), so ordering collapses to keyword overlap; long issue texts match many names.
  The earlier 60-question dev set showed the same direction (0.542 -> 0.502). **Now off by default** (`SYNAPSE_RAG_RERANKER=1` restores it).
- Hybrid vs whole-file BM25: Acc@5 +0.063 [-0.048, +0.175], Acc@10 +0.095 [0.000, +0.190]. Better, not conclusively.
- Graph neighbours vs hybrid: Acc@1 +0.079 [-0.032, +0.190], Acc@10 -0.048 [-0.111, 0.000]. Moves the right file to
  the top more often but pushes others out; not significant either way. Not enabled by default.

**Caveats.** 63 issues, two repos are half of them (per-repo: hybrid beats BM25 on pytest and sphinx, ties on the
other six). File-level localization only. The reranker finding was found on this benchmark, but the dev set agreed
before it was run. Code bodies were decided before the run.
