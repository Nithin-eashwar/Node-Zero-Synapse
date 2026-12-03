"""Deterministic re-index cost: how many entities must be re-embedded after editing one file.
Uses the embedding cache contents only (no model).  python scripts/bench/reindex_count.py <repo> [cache_pkl]"""
import hashlib, json, os, pickle, sys
from collections import Counter
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.parsing.parser import get_all_entities, scan_repository
from backend.ai.embeddings import CodeEmbedder

repo = str(Path(sys.argv[1]).resolve())
ents = get_all_entities(scan_repository(repo, verbose=False))
emb = CodeEmbedder.__new__(CodeEmbedder)  # text builder only, no model
key = lambda t: hashlib.sha1(t.encode("utf-8", "replace")).hexdigest()
base = {key(emb._build_rich_representation(e)) for e in ents}
res = {"repo": repo, "entities": len(ents), "unique_texts": len(base), "files": len({e.get("file") for e in ents})}
for label, (f, n) in {"largest_file": Counter(e.get("file") for e in ents).most_common(1)[0],
                      "median_file": sorted(Counter(e.get("file") for e in ents).items(), key=lambda t: t[1])[len(set(e.get("file") for e in ents)) // 2]}.items():
    edited = [dict(e, docstring=(e.get("docstring") or "") + " edited") if e.get("file") == f else e for e in ents]
    new = [key(emb._build_rich_representation(e)) for e in edited]
    res[label] = {"file": os.path.relpath(f, repo), "entities_in_file": n, "re_embedded": sum(1 for k in set(new) if k not in base)}
if len(sys.argv) > 2:
    cache = pickle.load(open(sys.argv[2], "rb"))
    res["cold_pass_cached_fraction"] = round(sum(1 for k in base if k in cache) / len(base), 4)
print(json.dumps(res, indent=1))
out = ROOT / "scripts" / "results" / "reindex_count.json"
allr = json.loads(out.read_text()) if out.exists() else []
allr.append(res); out.write_text(json.dumps(allr, indent=1))
