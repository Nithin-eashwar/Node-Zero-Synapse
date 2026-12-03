# Does graph context improve the AI's answers? (P6)

Script `scripts/eval/answer_quality.py`; raw answers `scripts/results/answer_quality.json`, summary `answer_quality_summary.json`.

**Setup.** flask, requests, click (src/ only). 135 questions, 15 per type per repo, sampled with seed 0.
Correct answers come from jedi (independent static analysis), not from Synapse's graph.
- callers: "Which functions in this codebase call `X`?" (X has 2-8 callers)
- callees: "Which functions or classes from this codebase does `X` call?" (3-8 callees)
- lookup (control): "Which function does the following: <first docstring sentence of X>?"

Same Synapse retrieval (hybrid, code bodies, no reranker), same intent prompt, same model (NVIDIA NIM
`poolside/laguna-xs-2.1`, Synapse's default, temperature 0). Only the graph-context block differs.
Answers end with `ANSWER: a, b, c`, graded automatically on function names (precision / recall / F1). 0 API errors.

| Question type | No context | Code context | Code + graph context |
|---|---|---|---|
| Callers (F1) | 0.02 | 0.41 | **0.89** |
| Callees (F1) | 0.09 | 0.72 | 0.72 |
| Lookup (correct function) | 0.18 | 0.96 | 0.96 |

Paired bootstrap (95% CI), graph minus code: callers **+0.48 [+0.37, +0.60]**; callees +0.005 [-0.03, +0.04];
lookup 0.00. Per repo, callers F1 code -> graph: flask 0.44 -> 0.94, requests 0.56 -> 0.91, click 0.23 -> 0.82.

**Reading.**
1. Graph context helps exactly where the answer is not in the retrieved code: who calls a function is spread over
   other files; retrieval finds the function, the graph supplies its callers.
2. Callees are visible in the function body, which retrieval already includes, so the graph adds nothing there.
3. It never hurt lookup questions, so the keyword router (`ROUTE_RE`) gives the same scores as always-on graph
   context; its only benefit would be ~1.5k fewer prompt characters on non-structural questions. Product unchanged.
4. Median latency 3.5 s (code) vs 4.1 s (graph).

**Caveats.** One small model; templated questions; the gold is static calls only (no dynamic dispatch through
decorators); graph answers are bounded by call-graph accuracy (typed resolver F1 0.95-0.99 vs jedi on these repos).
Retrieval-only experiments (docs/eval/retrieval.md) found graph *expansion* doesn't improve ranking; this
measures something different: the graph's facts in the prompt.
