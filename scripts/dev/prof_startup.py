import time,sys,os
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
os.environ["SYNAPSE_DISABLE_AI"]="1"
t=time.time(); import scripts.graphrag_eval; print("graphrag_eval import",round(time.time()-t,1))
import backend.api.main as m
t=time.time(); import json; d=json.load(open(m.INPUT_FILE)); print("load json",round(time.time()-t,1), len(d))
t=time.time(); g=m.build_dependency_graph(d); print("build graph",round(time.time()-t,1))
print("inferred repo", m._infer_repo_path_from_raw_data(d))
from backend.git.git_risk_analyzer import get_git_risk_analyzer
t=time.time(); a=get_git_risk_analyzer(m._infer_repo_path_from_raw_data(d) or m.REPO_PATH); print("git risk",round(time.time()-t,1))
