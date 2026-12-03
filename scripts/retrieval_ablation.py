"""
Retrieval-only GraphRAG ablation (no LLM needed).

Question it answers: does each retrieval stage actually find more of the right code?
Corpus: Synapse's own backend (the benchmark's 60 questions are about Synapse itself).
Metric: entity recall = fraction of a question's expected tokens found in the retrieved set
        (matched against id / name / file / indexed document text, case-insensitive).
Configs (cumulative):
  A  vector only (dense, MPNet)
  B  + BM25 fused with RRF
  C  + lexical rerank + dynamic top-k          (what the pipeline retrieves)
  D  + graph expansion (callers/callees, 1-2 hops)   (full GraphRAG context set)
  E  CONTROL: vector only, widened to the same number of entities as D
     -> if D beats E, the gain comes from the graph, not just from retrieving more.
Usage: python scripts/retrieval_ablation.py
"""
import json, os, sys, time, tempfile, statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["CHROMA_DB_PATH"] = str(ROOT / "scripts" / ".chroma_ablation")
os.environ.setdefault("SYNAPSE_DISABLE_AI", "1")

from backend.parsing.parser import scan_repository, get_all_entities  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.ai.embeddings import CodeEmbedder  # noqa: E402
from backend.ai.store import ChromaVectorStore  # noqa: E402
from backend.ai.prompts import get_prompt_for_query  # noqa: E402
from backend.ai.retrieval_orchestrator import RetrievalOrchestrator, EntityResolver  # noqa: E402


def norm(s):
    return str(s or "").replace("\\", "/").lower()


def main():
    t0 = time.time()
    entities = get_all_entities(scan_repository(str(ROOT / "backend")))
    print(f"[corpus] {len(entities)} entities from backend/ ({time.time()-t0:.1f}s)", flush=True)
    graph = build_dependency_graph(entities)

    embedder = CodeEmbedder()
    store = ChromaVectorStore(collection_name="ablation")
    t1 = time.time()
    if store.collection.count() != len(entities):
        store.add_nodes(entities, embedder.embed_nodes(entities))
    else:
        print("[index] reusing cached vectors", flush=True)
    orch = RetrievalOrchestrator(store)
    orch.index_nodes(entities)
    print(f"[index] done in {time.time()-t1:.1f}s", flush=True)
    resolver = EntityResolver(entities)

    docs = {}
    for d in orch._documents:
        m = d.get("metadata", {})
        docs[d["unique_id"]] = norm(" ".join([d["unique_id"], str(m.get("name", "")), str(m.get("file", "")), d.get("document", "")]))
        gid = resolver._vec_to_graph.get(d["unique_id"])
        if gid:
            docs[gid] = docs[d["unique_id"]]

    def text_of_cands(cands):
        return " ".join(norm(" ".join([c.unique_id, c.name, c.file, c.document])) for c in cands)

    def text_of_ids(ids):
        return " ".join(docs.get(i, norm(i)) for i in ids)

    def recall(expected, text):
        if not expected:
            return 1.0
        return sum(1 for e in expected if norm(e) in text) / len(expected)

    qs = json.load(open(ROOT / "scripts" / "graphrag_benchmark_v1.json", encoding="utf-8"))["questions"]
    rows = []
    for q in qs:
        query, exp = q["query"], q["expected_entities"]
        _, intent = get_prompt_for_query(query)
        emb = embedder.embed_text(query)
        A, _ = orch.search(query, emb, intent.value, use_hybrid=False, use_reranker=False)
        B, _ = orch.search(query, emb, intent.value, use_hybrid=True, use_reranker=False)
        C, _ = orch.search(query, emb, intent.value, use_hybrid=True, use_reranker=True)
        ids_c = resolver.resolve(query, C, prefer_rerank=True)
        D_ids = resolver.expand_for_intent(ids_c, graph.store, intent.value, enabled=True)
        n_d = len(D_ids)
        E = orch._vector_candidates(emb, n_results=max(n_d, 1))
        tA, tB, tC = text_of_cands(A), text_of_cands(B), text_of_cands(C)
        tD = tC + " " + text_of_ids(D_ids)
        tE = text_of_cands(E)
        rows.append({
            "id": q["id"], "category": q["category"],
            "A": recall(exp, tA), "B": recall(exp, tB), "C": recall(exp, tC), "D": recall(exp, tD), "E": recall(exp, tE),
            "nA": len(A), "nB": len(B), "nC": len(C), "nD": n_d, "nE": len(E),
        })

    def agg(key, subset):
        return statistics.mean(r[key] for r in subset)

    cats = ["easy", "medium", "hard", "architecture", "debugging_governance"]
    out = {"entities": len(entities), "questions": len(rows), "overall": {}, "by_category": {}, "avg_set_size": {}}
    for k in "ABCDE":
        out["overall"][k] = round(agg(k, rows), 4)
        out["avg_set_size"][k] = round(statistics.mean(r["n" + k] for r in rows), 1)
    for c in cats:
        sub = [r for r in rows if r["category"] == c]
        out["by_category"][c] = {k: round(agg(k, sub), 4) for k in "ABCDE"}
    # paired comparison D vs E (same set size): per-question wins
    out["D_vs_E"] = {"D_better": sum(r["D"] > r["E"] for r in rows), "tie": sum(r["D"] == r["E"] for r in rows),
                     "E_better": sum(r["E"] > r["D"] for r in rows)}
    out["full_hit_rate"] = {k: round(sum(r[k] >= 0.999 for r in rows) / len(rows), 4) for k in "ABCDE"}
    out["seconds"] = round(time.time() - t0, 1)
    Path(ROOT / "scripts" / "results").mkdir(exist_ok=True)
    json.dump({"summary": out, "rows": rows}, open(ROOT / "scripts" / "results" / "retrieval_ablation.json", "w"), indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
