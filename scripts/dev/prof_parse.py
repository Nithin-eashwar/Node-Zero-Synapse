import sys, cProfile, pstats, io, time
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from backend.parsing.parser import scan_repository, get_all_entities
pr = cProfile.Profile(); t=time.time(); pr.enable(); ents = get_all_entities(scan_repository(sys.argv[1], verbose=False)); pr.disable()
print("parse", round(time.time()-t,1), "s", len(ents))
s = io.StringIO(); pstats.Stats(pr, stream=s).sort_stats("tottime").print_stats(14); print(s.getvalue()[-2600:])
