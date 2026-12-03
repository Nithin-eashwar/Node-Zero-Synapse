import os, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["CHROMA_DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="syn_diag_"), "db")
from backend.parsing.parser import scan_repository, get_all_entities
from backend.graph.code_graph import build_dependency_graph
from backend.ai.store import ChromaVectorStore
from backend.ai.retrieval_orchestrator import RetrievalOrchestrator

ents = get_all_entities(scan_repository(str(ROOT / "backend")))
g = build_dependency_graph(ents)
store = ChromaVectorStore(collection_name="diag")
orch = RetrievalOrchestrator(store)
orch.index_nodes(ents)
graph_ids = set(g.store.get_all_nodes())
print("entities", len(ents), "graph nodes", len(graph_ids), "edges", g.store.number_of_edges())
raw_ids = [e.get("unique_id") for e in ents]
print("raw unique_id sample:", raw_ids[:2])
idx_ids = [d["unique_id"] for d in orch._documents]
print("index unique_id sample:", idx_ids[:2])
print("indexed ids found in graph:", sum(i in graph_ids for i in idx_ids), "/", len(idx_ids))
deg = [(n, g.store.in_degree(n) + g.store.out_degree(n)) for n in graph_ids]
print("nodes with degree>0:", sum(1 for _, d in deg if d > 0), "max degree", max(d for _, d in deg))
bad = [i for i in idx_ids if i not in graph_ids][:3]
print("unmatched examples:", bad)
