# Performance (P4)

Machine: Lenovo LOQ 83DV laptop, CPU only (GPU hidden with CUDA_VISIBLE_DEVICES=""). AI disabled for API timings.
Old = the code before the performance changes, new = after. Scripts: `scripts/bench/api_bench.py`, `scripts/bench/reindex_count.py`;
raw: `scripts/results/perf_before.json` (old code), `perf_after_rounds.json` and `perf_after.json` (new code), `scripts/results/reindex_count.json`.
Old and new were run alternately, 2 rounds each; endpoint times are medians of 3-5 requests.

| Step | sphinx (5,254 entities) old -> new | astropy (7,046 entities) old -> new |
|---|---|---|
| Graph build | 5.7-11.4 s -> 3.5-5.1 s | 17.6-19.2 s -> 12.4-14.3 s |
| API startup (load + build) | 7.6-10.9 s -> 5.6-7.9 s | 15.8-16.6 s -> 11.6-12.1 s |
| GET /graph (repeat request) | 1.7-2.0 s -> 0.010 s | 2.7 s -> 0.009 s |
| GET /graph/condensed (repeat) | 0.74-0.91 s -> 0.010 s | 1.0-1.1 s -> 0.007 s |
| Blast radius, first call (computes centrality) | 3.1-6.5 s -> 2.8-5.6 s (unchanged) | 4.5-5.5 s -> 5.1-5.4 s (unchanged) |
| Blast radius, later calls | ~5 ms | ~6 ms |

Graph output is byte-identical before/after (sphinx relationships compared).

**Re-indexing after editing one file** (count of entities re-embedded; deterministic, device-independent):

| Repo | Entities | Edit the largest file | Edit a median-size file |
|---|---|---|---|
| sphinx | 5,254 | 659 (12.5%) | 10 (0.19%) |
| astropy | 7,046 | 161 (2.3%) | 6 (0.09%) |

Before the cache every re-index embedded all entities. On this CPU a full sphinx embedding pass took ~50 min
(measured while other jobs ran, so inflated); on GPU it is minutes.

**What changed.** Typed resolver walks each function's AST once instead of 3-4 times; no per-edge console print;
/graph and /graph/condensed cache the serialized JSON bytes per graph version (the first version cached the dict, which
saved nothing because FastAPI re-encoded 6.4 MB each request); content-addressed embedding cache; index refresh keyed
on content instead of entity count (fixes stale answers after an edit).

**Not improved.** First blast-radius call is dominated by betweenness centrality (O(V*E)); later calls are cached.
Timings vary 20-50% between rounds (disk cache, background load); ranges are shown rather than single numbers.
