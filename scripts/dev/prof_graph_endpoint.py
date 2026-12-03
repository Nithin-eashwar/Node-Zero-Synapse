import json, os, statistics, sys, tempfile, time
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
os.environ.update({"CUDA_VISIBLE_DEVICES": "", "SYNAPSE_DISABLE_AI": "1", "SYNAPSE_GIT_RISK_WARMUP": "0"})
from backend.parsing.parser import get_all_entities, scan_repository
ents = get_all_entities(scan_repository(sys.argv[1], verbose=False))
gf = os.path.join(tempfile.mkdtemp(), "g.json"); json.dump(ents, open(gf, "w"))
os.environ["SYNAPSE_GRAPH_FILE"] = gf
from fastapi.testclient import TestClient
import backend.api.main as api
with TestClient(api.app) as c:
    r = c.get("/graph"); assert r.status_code == 200 and len(r.json()["nodes"]) > 0
    for path in ("/graph", "/graph/condensed"):
        for enc in ("identity", "gzip"):
            xs = []
            for _ in range(5):
                t = time.perf_counter(); r = c.get(path, headers={"Accept-Encoding": enc}); xs.append(time.perf_counter() - t)
            print(f"{path:18} {enc:8} median {statistics.median(xs):.3f}s  body {len(r.content)/1e6:.2f} MB")
