# Does the risk score predict bugs? (P3)

Scripts: `scripts/eval/risk_validation.py`, `risk_pooled.py`, `risk_loro.py`.
Raw: `scripts/results/risk_validation.json`, `risk_pooled.json`, `risk_loro.json`
(and `*_unfiltered.json` before the large-commit filter).

**Protocol.** Same repos and cut dates as `change_impact.md` (flask, requests, click; 8/6/4/2 years before
the latest commit). At each cut, every function in non-test source files is scored with Synapse's risk model
using only history up to the cut (`GitRiskAnalyzer(as_of=cut)`, original formula and weights, typed call graph).
Label: a bug-fix commit (subject matches fix/bug/issue/#n...) in the next 2 years edited lines inside the
function. Changed lines are mapped to functions in each fix commit's parent version, then matched to the
snapshot by path (through renames) and qualified name. Commits touching more than 10 `.py` files or more than
50 functions are ignored (sweeping reformat/typing passes); this rule was fixed before seeing its effect.
Scores are ranked within each split and pooled; 95% intervals from 1000 bootstrap resamples stratified by split.

**Data:** 3571 function-snapshots, 403 bug-fixed.

| Predictor | AUC | 95% interval |
|---|---|---|
| Lines of code | **0.726** | 0.700 - 0.754 |
| Synapse risk score (current) | 0.666 | 0.637 - 0.696 |
| complexity factor | 0.662 | 0.633 - 0.692 |
| change-frequency factor | 0.584 | 0.557 - 0.613 |
| past file churn | 0.571 | 0.541 - 0.601 |
| centrality factor | 0.568 | 0.536 - 0.598 |
| dependency factor | 0.542 | 0.512 - 0.569 |
| test-coverage factor | **0.460** | 0.431 - 0.491 (below chance) |
| bus-factor factor | **0.451** | 0.422 - 0.478 (below chance) |

Paired difference, Synapse risk minus LOC: -0.061 [-0.087, -0.034].
Same ordering with the unfiltered labels and with the "changed at all" label.

**Leave-one-repo-out** (fit on two repos, test on the third, AUC):

| Held-out | Synapse risk | LOC | Refit 6 factors | Fitted size+complexity+history |
|---|---|---|---|---|
| click | 0.664 | 0.690 | 0.665 | 0.692 |
| flask | 0.638 | 0.736 | 0.647 | 0.727 |
| requests | 0.708 | 0.814 | 0.745 | 0.815 |

**Findings**
1. The current risk score ranks future bug-fix locations better than chance, but worse than counting lines.
2. Two of the six factors are anti-predictive. Functions with one author and no reaching tests were *less*
   likely to be bug-fixed: many-author, well-tested code is the core code that gets the most attention and fixes.
   These factors describe knowledge and testing gaps, not defect likelihood.
3. Re-weighting the six factors does not help; a fitted model rediscovers size and matches LOC alone.

**Function-level history** (how often the same function was edited or bug-fixed in the 2 years before the cut,
mapped through renames) was added afterwards. Leave-one-repo-out AUC:

| Held-out | LOC | Size + complexity + function history (fitted) | Function history only |
|---|---|---|---|
| click | 0.690 | 0.690 | 0.564 |
| flask | 0.736 | 0.735 | 0.577 |
| requests | 0.814 | 0.814 | 0.654 |

It carries some signal alone but adds nothing once size is known.

**Product change (option A, approved).** `backend/graph/risk_model.py`:
- `bug_likelihood`: the function's size percentile in its repo, shown with declared bands
  (top 5% CRITICAL, top 15% HIGH, top 40% MEDIUM) and the validation numbers above. A ranking, not a probability.
- `warnings`: many dependents, no test reaches it, single owner, usually changes with an unconnected file,
  chokepoint. Reported as facts; never summed into a score.
- `risk_score`/`risk_level` in blast-radius responses and the graph view's node colours now come from
  `bug_likelihood` (the graph view previously coloured nodes by connection count only). The old weighted total is
  used only when no size data exists and is labelled `legacy_weighted_factors_unvalidated`.

**Caveats.** Keyword-labelled bug fixes; a fix touches where the bug was fixed, not necessarily where it was
introduced; three small, well-maintained Python libraries; size correlating with defects is a known, partly
trivial effect (larger functions have more lines to fix).
