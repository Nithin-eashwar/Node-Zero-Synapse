"""
P6: does graph context improve the AI's ANSWERS? (not retrieval ranking)

Repos: flask, requests, click (held out; src/<pkg>). Ground truth from jedi (independent static
analysis, scripts/eval/callgraph_accuracy.oracle_edges), not from Synapse's graph.

Question types (15 per repo each, seeded sample):
  callers  "Which functions in this codebase call `X`?"                gold: jedi callers of X
  callees  "Which functions or classes from this codebase does `X` call?" gold: jedi callees of X
  lookup   "Which function ...<first docstring sentence of X>...?"      gold: X   (control)

Conditions (same retrieval, same intent prompt, same LLM; only graph context differs):
  none        no context at all
  code        Synapse hybrid retrieval context, graph_context = ""
  graph       + Synapse graph context (GraphContextBuilder.get_query_context on expanded entities)
  routed      graph if ROUTE_RE matches the question, else code (no extra LLM calls)

Grading: the answer must end with "ANSWER: a, b, c". Names compared on the last dotted component.
Per question precision / recall / F1; lookup also top1 (first name == gold).
Raw answers are saved so grading can be changed without re-asking.

  python scripts/eval/answer_quality.py                 # build questions + ask + grade
  python scripts/eval/answer_quality.py --grade-only
"""
import argparse
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "eval"))

REPOS = {"flask": "flask", "requests": "requests", "click": "click"}
EVAL = Path(os.environ.get("SYNAPSE_EVAL_DIR", str(ROOT.parent / "synapse-eval"))) / "repos"  # clones of flask/requests/click
OUT = ROOT / "scripts" / "results" / "answer_quality.json"
PER_TYPE = 15
# Decided before running: structural wording -> use graph context.
ROUTE_RE = re.compile(r"\b(call(s|ed|er|ers|ing)?|callees?|invok\w*|uses|used by|depend\w*|affect\w*|impact|break\w*|blast)\b", re.I)
SUFFIX = {
    "list": "\n\nEnd your reply with one line `ANSWER: ` followed by a comma-separated list of the function/class "
            "names (Class.method for methods), or `ANSWER: none` if you cannot tell.",
    "one": "\n\nEnd your reply with one line `ANSWER: ` followed by the single best function name "
           "(Class.method for methods).",
}


def short(name: str) -> str:
    name = name.strip().strip("`'\"*() ").split("(")[0]
    name = name.split(":")[-1].split("/")[-1]
    return name.split(".")[-1].lower()


def qual(e):
    p = e.get("parent_class")
    return f"{p}.{e['name']}" if p and e.get("is_method") else e["name"]


def first_sentence(doc: str) -> str:
    doc = " ".join((doc or "").split())
    m = re.match(r"(.+?[.!?])(\s|$)", doc)
    return (m.group(1) if m else doc)[:220]


def build_questions(rng):
    from backend.parsing.parser import get_all_entities, scan_repository
    from callgraph_accuracy import oracle_edges
    qs, ents_by_repo = [], {}
    for repo, pkg in REPOS.items():
        src = EVAL / repo / "src"
        ents = [e for e in get_all_entities(scan_repository(str(src / pkg), verbose=False)) if e.get("unique_id")]
        ents_by_repo[repo] = ents
        by_uid = {e["unique_id"]: e for e in ents}
        edges, _ = oracle_edges(ents, src)
        callers, callees = defaultdict(set), defaultdict(set)
        for a, b in edges:
            callers[b].add(a)
            callees[a].add(b)
        funcs = [e for e in ents if e.get("type") == "function" and not e["name"].startswith("__")]
        rel = lambda e: os.path.relpath(e["file"], src).replace("\\", "/")
        # names that are unique, so the question is unambiguous
        name_count = defaultdict(int)
        for e in ents:
            name_count[qual(e)] += 1
        pick = lambda pool: rng.sample(sorted(pool, key=lambda e: e["unique_id"]), min(PER_TYPE, len(pool)))
        pool = [e for e in funcs if 2 <= len(callers[e["unique_id"]]) <= 8 and name_count[qual(e)] == 1]
        for e in pick(pool):
            qs.append({"repo": repo, "type": "callers", "fmt": "list", "target": e["unique_id"],
                       "question": f"Which functions in this codebase call `{qual(e)}` (defined in {rel(e)})?",
                       "gold": sorted(qual(by_uid[u]) for u in callers[e["unique_id"]])})
        pool = [e for e in funcs if 3 <= len(callees[e["unique_id"]]) <= 8 and name_count[qual(e)] == 1]
        for e in pick(pool):
            qs.append({"repo": repo, "type": "callees", "fmt": "list", "target": e["unique_id"],
                       "question": f"Which functions or classes from this codebase does `{qual(e)}` (in {rel(e)}) call?",
                       "gold": sorted(qual(by_uid[u]) for u in callees[e["unique_id"]])})
        pool = []
        for e in funcs:
            s = first_sentence(e.get("docstring"))
            if len(s.split()) >= 6 and e["name"].lower() not in s.lower() and name_count[qual(e)] == 1:
                pool.append(e)
        for e in pick(pool):
            s = first_sentence(e["docstring"]).rstrip(".")
            qs.append({"repo": repo, "type": "lookup", "fmt": "one", "target": e["unique_id"],
                       "question": f"Which function in this codebase does the following: \"{s}\"?",
                       "gold": [qual(e)]})
    return qs, ents_by_repo


class MemStore:
    """In-memory vector store with Synapse's document builder (no ChromaDB)."""

    def __init__(self, embedder):
        from backend.ai.base_store import BaseVectorStore
        self.embedder = embedder
        self.base = BaseVectorStore
        self.docs, self.metas, self.mat = [], [], None

    def build_document(self, n):
        return self.base.build_document(self, n)

    def build_unique_id(self, n):
        return self.base.build_unique_id(self, n)

    def build_metadata(self, n, uid):
        return self.base.build_metadata(self, n, uid)

    def index(self, nodes):
        self.docs = [self.build_document(n) for n in nodes]
        self.metas = []
        for n in nodes:
            uid = self.build_unique_id(n)
            m = self.build_metadata(n, uid)
            m.setdefault("unique_id", uid)
            self.metas.append(m)
        v = np.asarray(self.embedder.embed_nodes(nodes), dtype="float32")
        self.mat = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

    def search(self, q, n_results=5):
        q = np.asarray(q, dtype="float32")
        q = q / max(np.linalg.norm(q), 1e-12)
        sims = self.mat @ q
        idx = np.argsort(-sims, kind="stable")[:n_results]
        return {"documents": [[self.docs[i] for i in idx]], "metadatas": [[self.metas[i] for i in idx]],
                "distances": [[float(1 - sims[i]) for i in idx]]}


class Contexts:
    """Reproduces RAGPipeline.ask() context assembly, with graph context switchable."""

    def __init__(self, ents, embedder):
        from backend.ai.retrieval_orchestrator import RetrievalOrchestrator, EntityResolver, ContextBudgetManager
        from backend.ai.graph_context import GraphContextBuilder
        from backend.graph.code_graph import build_dependency_graph
        self.embedder = embedder
        self.store = MemStore(embedder)
        self.store.index(ents)
        self.retrieval = RetrievalOrchestrator(self.store)
        self.retrieval.index_nodes(ents)
        self.resolver = EntityResolver(ents)
        g = build_dependency_graph(ents)
        self.gstore = g.store
        self.graph_ctx = GraphContextBuilder(g.store, ents)
        self.budget = ContextBudgetManager(token_budget=int(os.getenv("SYNAPSE_RAG_TOKEN_BUDGET", "1700")))

    def build(self, query):
        from backend.ai.prompts import get_prompt_for_query
        prompt, intent = get_prompt_for_query(query)
        cands, _ = self.retrieval.search(query=query, query_embedding=self.embedder.embed_text(query),
                                         intent=intent.value, use_hybrid=True, use_reranker=False)
        names = self.resolver.resolve(query, cands, prefer_rerank=False)
        expanded = self.resolver.expand_for_intent(entity_ids=names, graph_store=self.gstore,
                                                   intent=intent.value, enabled=True)
        gctx = self.graph_ctx.get_query_context(expanded)
        if len(gctx) > 1500:
            gctx = gctx[:1500] + "\n... (truncated for brevity)"
        summary = self.graph_ctx.get_graph_summary()
        out = {}
        for cond, g in (("code", ""), ("graph", gctx)):
            packed, _ev, _t = self.budget.pack(intent=intent.value, candidates=cands, graph_context=g, feature_data="")
            out[cond] = {"feature_data": "", "graph_context": g, "code_context": packed, "graph_summary": summary}
        return prompt, intent.value, out, [c.unique_id for c in cands[:5]]


def ask_all(qs, ents_by_repo):
    from backend.ai.embeddings import CodeEmbedder
    from backend.ai.llm_factory import create_llm
    llm = create_llm(temperature=0.0, provider="nvidia")
    assert llm is not None, "NVIDIA LLM not available"
    embedder = CodeEmbedder()
    jobs = []
    for repo in REPOS:
        ctx = Contexts(ents_by_repo[repo], embedder)
        for q in [q for q in qs if q["repo"] == repo]:
            prompt, intent, inputs, top = ctx.build(q["question"])
            q["intent"], q["top_retrieved"] = intent, top
            q["routed_graph"] = bool(ROUTE_RE.search(q["question"]))
            q["graph_context_chars"] = len(inputs["graph"]["graph_context"])
            full_q = q["question"] + SUFFIX[q["fmt"]]
            for cond in ("code", "graph"):
                jobs.append((q, cond, lambda p=prompt, i=inputs[cond], fq=full_q: (p | llm).invoke({**i, "question": fq}).content))
            jobs.append((q, "none", lambda fq=full_q: llm.invoke(
                "You are an expert on the open-source Python project being asked about.\n\nQuestion: " + fq).content))
        print(f"[{repo}] contexts built", flush=True)

    def run(job):
        q, cond, fn = job
        for attempt in range(4):
            try:
                t = time.time()
                txt = fn()
                return q, cond, txt, round(time.time() - t, 2)
            except Exception as e:  # rate limit / transient
                err = repr(e)[:200]
                time.sleep(5 * (attempt + 1))
        return q, cond, "ERROR " + err, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, (q, cond, txt, secs) in enumerate(ex.map(run, jobs), 1):
            q.setdefault("answers", {})[cond] = {"text": txt, "seconds": secs}
            if i % 40 == 0:
                print(f"  {i}/{len(jobs)} answers", flush=True)
                OUT.write_text(json.dumps(qs, indent=1), encoding="utf-8")
    OUT.write_text(json.dumps(qs, indent=1), encoding="utf-8")


def parse_answer(txt):
    m = list(re.finditer(r"ANSWER:\s*(.+)", txt or "", re.I))
    if not m:
        return None
    body = m[-1].group(1).strip()
    if body.lower().startswith("none"):
        return []
    return [s for s in (short(x) for x in re.split(r",|;|\band\b", body)) if s]


def grade(qs):
    rows = []
    for q in qs:
        gold = {short(g) for g in q["gold"]}
        for cond in ("none", "code", "graph", "routed"):
            src = cond if cond != "routed" else ("graph" if q.get("routed_graph") else "code")
            a = q.get("answers", {}).get(src)
            if not a:
                continue
            pred = parse_answer(a["text"])
            ps = set(pred or [])
            tp = len(ps & gold)
            p = tp / len(ps) if ps else 0.0
            r = tp / len(gold) if gold else 0.0
            f = 2 * p * r / (p + r) if p + r else 0.0
            rows.append({"repo": q["repo"], "type": q["type"], "cond": cond, "p": p, "r": r, "f1": f,
                         "top1": int(bool(pred) and pred[0] in gold), "parsed": pred is not None,
                         "id": q["target"]})
    return rows


def summarize(rows):
    def boot(a, b, typ, key="f1", n=4000):
        ra = {(x["id"]): x[key] for x in rows if x["cond"] == a and (typ is None or x["type"] == typ)}
        rb = {(x["id"]): x[key] for x in rows if x["cond"] == b and (typ is None or x["type"] == typ)}
        ids = sorted(set(ra) & set(rb))
        d = [ra[i] - rb[i] for i in ids]
        R = random.Random(0)
        bs = sorted(sum(d[R.randrange(len(d))] for _ in d) / len(d) for _ in range(n))
        return round(sum(d) / len(d), 3), [round(bs[int(.025 * n)], 3), round(bs[int(.975 * n)], 3)], len(d)
    table = {}
    for typ in ("callers", "callees", "lookup", None):
        for cond in ("none", "code", "graph", "routed"):
            sel = [x for x in rows if x["cond"] == cond and (typ is None or x["type"] == typ)]
            if sel:
                table[f"{typ or 'all'}/{cond}"] = {k: round(sum(x[k] for x in sel) / len(sel), 3)
                                                   for k in ("p", "r", "f1", "top1", "parsed")} | {"n": len(sel)}
    diffs = {f"{typ or 'all'}: {a}-{b}": boot(a, b, typ) for typ in ("callers", "callees", "lookup", None)
             for a, b in (("graph", "code"), ("routed", "code"), ("code", "none"))}
    diffs["lookup top1: graph-code"] = boot("graph", "code", "lookup", "top1")
    return table, diffs


def main():
    import dotenv
    dotenv.load_dotenv(ROOT / ".env")  # NVIDIA_API_KEY (never printed)
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade-only", action="store_true")
    args = ap.parse_args()
    if not args.grade_only:
        qs, ents = build_questions(random.Random(0))
        print("questions:", len(qs), {t: sum(q["type"] == t for q in qs) for t in ("callers", "callees", "lookup")},
              "routed to graph:", sum(bool(ROUTE_RE.search(q["question"])) for q in qs), flush=True)
        ask_all(qs, ents)
    qs = json.loads(OUT.read_text(encoding="utf-8"))
    table, diffs = summarize(grade(qs))
    res = {"table": table, "diffs_f1_mean_ci_n": diffs,
           "routing": {t: sum(q["routed_graph"] for q in qs if q["type"] == t) for t in ("callers", "callees", "lookup")},
           "errors": sum(1 for q in qs for a in q.get("answers", {}).values() if a["text"].startswith("ERROR"))}
    (ROOT / "scripts" / "results" / "answer_quality_summary.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
