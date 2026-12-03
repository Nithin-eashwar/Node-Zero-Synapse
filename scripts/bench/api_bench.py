"""
Performance benchmark on a real repository (P4).

  python scripts/bench/api_bench.py <repo_path> [--label before] [--runs 3]

Times: parse, graph build, API startup, GET /graph, GET /graph/condensed, blast radius
(first call includes betweenness centrality; then 20 more functions), all with AI disabled and
git-risk warm-up off so only Synapse's own work is measured. Appends to scripts/results/perf.json.
"""
import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--label", default="run")
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    repo = str(Path(args.repo).resolve())

    from backend.parsing.parser import get_all_entities, scan_repository
    from backend.graph.code_graph import build_dependency_graph

    t = time.perf_counter()
    ents = get_all_entities(scan_repository(repo, verbose=False))
    t_parse = time.perf_counter() - t
    t = time.perf_counter()
    build_dependency_graph(ents)
    t_build = time.perf_counter() - t
    gf = Path(tempfile.mkdtemp(prefix="synbench_")) / "graph.json"
    gf.write_text(json.dumps(ents), encoding="utf-8")

    os.environ.update({"SYNAPSE_GRAPH_FILE": str(gf), "SYNAPSE_DISABLE_AI": "1", "SYNAPSE_GIT_RISK_WARMUP": "0",
                       "SYNAPSE_REPO_PATH": repo})
    from fastapi.testclient import TestClient
    import backend.api.main as api

    t = time.perf_counter()
    client = TestClient(api.app)
    client.__enter__()
    t_start = time.perf_counter() - t

    def timed(path):
        xs = []
        for _ in range(args.runs):
            t0 = time.perf_counter()
            r = client.get(path)
            xs.append(time.perf_counter() - t0)
            assert r.status_code == 200, (path, r.status_code, r.text[:200])
        return round(statistics.median(xs), 3)

    res = {"label": args.label, "repo": repo, "entities": len(ents),
           "edges": api.graph_db["code_graph"].store.number_of_edges(),
           "parse_s": round(t_parse, 2), "build_graph_s": round(t_build, 2), "api_startup_s": round(t_start, 2),
           "get_graph_s": timed("/graph"), "get_graph_condensed_s": timed("/graph/condensed")}

    cg = api.graph_db["code_graph"]
    funcs = sorted(e["unique_id"] for e in ents if e.get("type") == "function" and e.get("unique_id"))
    sample = random.Random(0).sample(funcs, min(21, len(funcs)))
    cx = {e["unique_id"]: e["complexity"] for e in ents if e.get("unique_id") and e.get("complexity")}
    t0 = time.perf_counter()
    cg.calculate_blast_radius(sample[0], cx)
    res["blast_first_s"] = round(time.perf_counter() - t0, 3)
    xs = []
    for uid in sample[1:]:
        t0 = time.perf_counter()
        cg.calculate_blast_radius(uid, cx)
        xs.append(time.perf_counter() - t0)
    res["blast_median_s"] = round(statistics.median(xs), 4)
    res["blast_max_s"] = round(max(xs), 4)
    client.__exit__(None, None, None)

    out = ROOT / "scripts" / "results" / "perf.json"
    allres = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
    allres.append(res)
    out.write_text(json.dumps(allres, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
