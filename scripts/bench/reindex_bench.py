"""
Re-index cost after a small edit (P4).

  python scripts/bench/reindex_bench.py <repo_path>

1. cold: embed every entity with an empty cache
2. edit: change the text of every entity in ONE file (simulates editing that file), re-embed all
   a) with the content cache (only changed entities are embedded)
   b) with the cache disabled (old behaviour: everything is re-embedded)
Appends to scripts/results/perf.json.
"""
import json
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    repo = str(Path(sys.argv[1]).resolve())
    os.environ["SYNAPSE_EMBED_CACHE_DIR"] = tempfile.mkdtemp(prefix="synembed_")
    from backend.parsing.parser import get_all_entities, scan_repository
    from backend.ai.embeddings import CodeEmbedder

    ents = get_all_entities(scan_repository(repo, verbose=False))
    emb = CodeEmbedder()
    emb.embed_texts(["warm up"])  # exclude CUDA initialisation from timings

    t = time.perf_counter(); emb.embed_nodes(ents); cold = time.perf_counter() - t
    biggest_file = Counter(e.get("file") for e in ents).most_common(1)[0]
    edited = [dict(e, docstring=(e.get("docstring") or "") + " edited") if e.get("file") == biggest_file[0] else e for e in ents]

    t = time.perf_counter(); emb.embed_nodes(edited); cached = time.perf_counter() - t
    stats = dict(emb.last_cache_stats)
    os.environ["SYNAPSE_EMBED_CACHE"] = "0"
    emb._cache = None
    t = time.perf_counter(); emb.embed_nodes(edited); full = time.perf_counter() - t

    res = {"label": "reindex", "repo": repo, "entities": len(ents), "device": getattr(emb, "device", "?"),
           "edited_file_entities": biggest_file[1], "cold_embed_s": round(cold, 2),
           "reindex_with_cache_s": round(cached, 2), "reindex_without_cache_s": round(full, 2), "cache_stats": stats}
    out = ROOT / "scripts" / "results" / "perf.json"
    allres = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
    allres.append(res)
    out.write_text(json.dumps(allres, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
