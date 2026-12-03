import sys, cProfile, pstats, io, time
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from backend.parsing.parser import scan_repository, get_all_entities
from backend.graph.code_graph import build_dependency_graph
ents = get_all_entities(scan_repository("backend", verbose=False))
pr = cProfile.Profile(); t=time.time(); pr.enable(); build_dependency_graph(ents); pr.disable(); print("BUILD", round(time.time()-t,1))
s = io.StringIO(); pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(14); print(s.getvalue()[-2600:])
