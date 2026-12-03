import sys, json, time
root, repo, out = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
from backend.parsing.parser import scan_repository, get_all_entities
from backend.graph.code_graph import build_dependency_graph
ents = get_all_entities(scan_repository(repo, verbose=False))
t = time.time(); g = build_dependency_graph(ents); dt = time.time() - t
json.dump(sorted([r.source, r.target, r.rel_type.value] for r in g.relationships), open(out, "w"))
print(root.rsplit("/",1)[-1], "build", round(dt, 2), "s", len(g.relationships), "relationships")
