# Change impact on real history (P3)

Script: `scripts/eval/change_impact.py`. Raw: `scripts/results/change_impact.json`.

**Question:** a developer changes file F. Which other files will they also change in that commit?
Ground truth is git (the rest of the commit), not the call graph, so no predictor grades itself.

**Protocol (time split, no leakage):** for each repo, cut dates 8, 6, 4 and 2 years before the latest commit.
At each cut the Synapse graph is built from the snapshot checked out at that date, and co-change/popularity use
only commits up to the cut. Test commits are the non-merge commits in the following 2 years that touch 2-30
`.py` files existing at the snapshot (later renames mapped back). Each changed file is the seed once; the rest of
the commit is the target. Metrics are averaged per commit, then over commits.

**Data:** flask, requests, click. 712 test commits in total.

| Predictor | Recall@5 | Recall@10 | MRR | Returns something |
|---|---|---|---|---|
| Most-changed files (baseline) | 0.394 | 0.571 | 0.441 | 100% |
| Same directory (baseline) | 0.199 | 0.284 | 0.278 | 98% |
| Synapse blast radius, original resolver | 0.222 | 0.350 | 0.240 | 60% |
| Synapse blast radius, typed resolver | 0.256 | 0.325 | 0.266 | 58% |
| Call graph callers+callees, 2 hops (typed) | 0.425 | 0.557 | 0.427 | 92% |
| Co-change (history before the cut) | 0.566 | 0.716 | 0.586 | 100% |
| Co-change + graph, rank fusion | 0.576 | 0.724 | 0.536 | 100% |

Bootstrap over commits (2000 resamples), 95% intervals of differences:
- co-change minus most-changed: Recall@10 +0.146 [0.122, 0.171], MRR +0.144 [0.122, 0.165]
- fusion minus co-change: Recall@10 +0.008 [-0.008, 0.024] (no difference), MRR -0.050 [-0.067, -0.032] (worse)
- call-graph neighbourhood minus most-changed: Recall@10 -0.014 [-0.047, 0.020] (no difference)
- Synapse blast radius (typed) minus most-changed: Recall@10 -0.246 [-0.272, -0.219]
- typed minus legacy inside blast radius: Recall@10 -0.026 [-0.040, -0.011], MRR +0.026 [0.015, 0.037]

Per split (Recall@10):

| Repo | Cut | Train commits | Test commits | Most-changed | Blast (typed) | Co-change | Fusion |
|---|---|---|---|---|---|---|---|
| flask | 2018-11-01 | 2596 | 81 | 0.599 | 0.311 | 0.645 | 0.725 |
| flask | 2020-10-31 | 2938 | 106 | 0.476 | 0.340 | 0.721 | 0.714 |
| flask | 2022-10-31 | 3419 | 46 | 0.504 | 0.238 | 0.640 | 0.619 |
| flask | 2024-10-30 | 3698 | 36 | 0.457 | 0.276 | 0.525 | 0.612 |
| requests | 2018-10-28 | 4161 | 11 | 0.630 | 0.232 | 0.721 | 0.641 |
| requests | 2020-10-27 | 4486 | 28 | 0.791 | 0.309 | 0.792 | 0.798 |
| requests | 2022-10-27 | 4601 | 15 | 0.721 | 0.266 | 0.818 | 0.781 |
| requests | 2024-10-26 | 4730 | 17 | 0.846 | 0.420 | 0.857 | 0.874 |
| click | 2018-11-18 | 899 | 91 | 0.572 | 0.270 | 0.692 | 0.682 |
| click | 2020-11-17 | 1178 | 87 | 0.631 | 0.398 | 0.804 | 0.794 |
| click | 2022-11-17 | 1459 | 58 | 0.610 | 0.346 | 0.724 | 0.734 |
| click | 2024-11-16 | 1677 | 136 | 0.522 | 0.349 | 0.744 | 0.742 |

**Findings**
1. Co-change learned from past history is the strongest predictor of what else changes, in every split.
2. Synapse's blast radius (transitive callers) is far below the trivial "most-changed files" baseline on this task
   and returns nothing for about 40% of files. Caveat: blast radius answers "what may break", this benchmark asks
   "what else gets edited"; callers often need no edit when internals change. Breakage ground truth (test failures)
   is not measured here.
3. A more accurate call graph (P1) does not improve this task. Edge correctness is not the bottleneck.
4. Naive fusion of graph and co-change does not beat co-change alone.

**Product change:** `ImpactAssessment.likely_cochanges` lists files that usually change with the target's file,
with confidence, support and whether the call graph already reaches them.

**Improvement attempts** (four variants declared before running; compared with co-change followed by the same
most-changed filler, 712 commits, bootstrap 95% intervals):

| Variant | Recall@5 diff | Recall@10 diff | MRR diff | Kept |
|---|---|---|---|---|
| v1 time-decayed co-change (half-life 1 year) | -0.012 [-0.028, 0.003] | -0.016 [-0.030, -0.002] | -0.019 [-0.033, -0.006] | no |
| v2 call graph when the file has < 3 co-change commits | -0.005 | 0.000 | -0.002 | no |
| v3 matching `test_<module>.py` first | **+0.018 [0.010, 0.025]** | **+0.009 [0.004, 0.014]** | +0.011 [0.000, 0.021] | **yes** |
| v4 co-change, then graph, then most-changed | 0.000 | 0.000 | 0.000 | no |

Old coupling stays informative (decay hurts); the graph adds nothing even where history is thin. v3 is in the product:
the matching test file is listed first in `likely_cochanges`.

**Caveats:** three Python libraries maintained by small core teams; file level only; git rename detection credits
split files to one side; commits that touch only one file are not evaluable and are excluded.
