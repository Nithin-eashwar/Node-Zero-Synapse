import sys, time, cProfile, pstats, io
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from backend.parsing.parser import scan_repository, get_all_entities
from backend.graph.code_graph import build_dependency_graph
repo = sys.argv[1]
t=time.time(); ents = get_all_entities(scan_repository(repo, verbose=False)); print("parse", round(time.time()-t,1), "s", len(ents), "entities")
pr = cProfile.Profile(); t=time.time(); pr.enable(); g = build_dependency_graph(ents); pr.disable(); print("build", round(time.time()-t,1), "s", g.store.number_of_edges(), "edges")
s = io.StringIO(); pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(18); print(s.getvalue()[-3500:])
