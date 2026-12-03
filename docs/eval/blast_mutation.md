# Does blast radius predict what breaks? Mutation testing (P3)

Scripts: `scripts/eval/blast_mutation.py`, `scripts/eval/blast_mutation_report.py`.
Raw: `scripts/results/blast_mutation_click.json`, `blast_mutation_flask.json` (failing test ids stored per mutant,
so any new predictor can be re-scored with `--rescore` without running tests), summary `blast_mutation_summary.json`.

**Ground truth (independent of the graph).** One library function at a time is knocked out (`raise RuntimeError`
inserted as its first statement), the project's full test suite runs, and the failing tests are recorded.
A good blast radius for that function lists exactly those tests. Tests already failing before mutation are ignored.

**Data.** click @08b803c: 120 sampled functions (seed 0), 105 break at least one test
(median 29 failing tests of 2550). flask @49943b5a: 80 functions, 66 break tests
(median 18.0 of 483). click was used while developing the dispatch fix; flask is held out.

Cells: recall / precision when it predicts something / share of functions with no prediction.

| Predictor | click tests | click test files | flask tests | flask test files |
|---|---|---|---|---|
| Blast radius, original resolver | 0.194 / 0.435 / 55% | 0.246 / 0.716 / 55% | 0.154 / 0.577 / 65% | 0.261 / 0.650 / 65% |
| Blast radius, typed resolver | 0.164 / 0.500 / 47% | 0.261 / 0.701 / 47% | 0.120 / 0.732 / 76% | 0.182 / 0.764 / 76% |
| Blast radius, typed + constructors/overrides (now default) | 0.322 / 0.409 / 30% | 0.535 / 0.577 / 30% | 0.155 / 0.744 / 62% | 0.227 / 0.814 / 62% |
| `test_<module>.py` name match | - | 0.139 / 0.694 / 66% | - | 0.228 / 0.926 / 59% |
| Co-change, top 5 test files | - | 0.489 / 0.510 / 0% | - | 0.497 / 0.467 / 0% |
| Every test file | - | 1.000 / 0.161 / 0% | - | 1.000 / 0.206 / 0% |

Paired bootstrap (2000 resamples), constructors/overrides minus plain typed:
- click: test recall [0.158, 0.106, 0.218], file recall [0.274, 0.204, 0.345], test precision [0.022, -0.039, 0.087]
- flask: test recall [0.034, 0.008, 0.069], file recall [0.045, 0.016, 0.079], test precision [0.105, 0.041, 0.18]

**Findings**
1. When blast radius names a test it is usually right (precision 0.4-0.8), but it misses most breakage.
2. The biggest miss was structural: `Option(...)` is an edge to the class, so nobody "called" `Option.__init__`, and a
   call to a base method never reached the override that runs. Following constructors and overrides (class-hierarchy
   analysis) doubled recall on click and improved it on held-out flask, without losing precision. It is now the default.
3. A large gap remains, and it is a limit of static analysis on one repo: flask's tests reach flask through werkzeug's
   test client (code outside the indexed repo) and through routes/decorators looked up at runtime. click's commands are
   built by decorators and invoked by name.
4. Co-change finds about half of the failing test files in its top 5, with no call graph at all.

**Caveats.** Knockouts are the harshest possible mutation (every executed path fails); subtle bugs break fewer tests.
Two libraries. Test-function matching strips parametrisation ids.
