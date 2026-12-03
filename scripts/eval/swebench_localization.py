"""
Held-out retrieval benchmark: SWE-bench Lite file localization.

Each instance is a real GitHub issue; the gold answer is the (single) source file its fix edited.
Query = the issue text. We index the repo at the issue's base commit and ask each retriever to
rank files. Nobody on this project wrote these questions or answers.

Retrievers (entity-level rankings are turned into file rankings by first occurrence):
  file_bm25        BM25 over whole files (the classic SWE-bench sparse baseline)
  bm25_desc        Synapse lexical index, description-only documents (old behaviour)
  bm25_code        same, documents include the code body (backend/ai/code_text.py)
  vec_desc         Synapse embeddings (all-mpnet-base-v2), description-only
  vec_code         embeddings with code body
  hybrid_code      Synapse RRF fusion of bm25_code + vec_code
  hybrid_rerank    + Synapse lexical reranker
  hybrid_graph     hybrid_code fused with call-graph neighbours of its top 5 entities

Metrics: Acc@1, Acc@5, Acc@10 (gold file in top k) and MRR.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.ai import code_text  # noqa: E402
from backend.ai.base_store import BaseVectorStore  # noqa: E402
from backend.ai.retrieval_orchestrator import LocalLexicalIndex, RetrievalCandidate, RetrievalOrchestrator, _tokenize  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.graph.relationships import RelationType  # noqa: E402
from backend.parsing.parser import get_all_entities, scan_repository  # noqa: E402

EVAL = Path(os.environ.get("SYNAPSE_EVAL_DIR", str(ROOT.parent / "synapse-eval")))  # Kaggle: /kaggle/temp/eval
SUBSET = ["pytest-dev/pytest", "sphinx-doc/sphinx", "astropy/astropy", "psf/requests", "pylint-dev/pylint",
          "pydata/xarray", "mwaskom/seaborn", "pallets/flask"]
DEPTH = 300


class _Docs(BaseVectorStore):
    """Use Synapse's document builder without a vector database."""

    def add_nodes(self, nodes, embeddings):  # pragma: no cover
        raise NotImplementedError

    def search(self, query_embedding, n_results=5):  # pragma: no cover
        raise NotImplementedError

    def delete_collection(self):  # pragma: no cover
        raise NotImplementedError


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout.strip()


def rel(p, root):
    return os.path.relpath(os.path.abspath(p), root).replace("\\", "/")


def gold_file(patch):
    m = re.findall(r"^diff --git a/(\S+)", patch, re.M)
    return m[0] if m else None


def files_from(entity_order, ents, wt):
    seen, out = set(), []
    for i in entity_order:
        f = rel(ents[i]["file"], wt)
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def metrics(ranked, gold):
    try:
        r = ranked.index(gold) + 1
    except ValueError:
        r = None
    return {"acc1": int(r == 1), "acc5": int(r is not None and r <= 5), "acc10": int(r is not None and r <= 10),
            "mrr": 1.0 / r if r else 0.0, "rank": r}


def cands(order, ents, docs, kind):
    out = []
    for rank, i in enumerate(order, start=1):
        e = ents[i]
        c = RetrievalCandidate(id=str(i), unique_id=str(i), name=e.get("name", ""), file=e.get("file", ""),
                               source_type=kind, document=docs[i], metadata={"type": e.get("type")})
        if kind == "semantic":
            c.semantic_rank = rank
        else:
            c.lexical_rank = rank
        out.append(c)
    return out


def run_instance(row, embedder, builder):
    repo = EVAL / "repos" / row["repo"].split("/")[1]
    # One fixed checkout path per repo: embedding text contains the file path, so a per-instance path
    # would make every entity look new and defeat the embedding cache.
    wt = EVAL / "worktrees" / "swe" / row["repo"].split("/")[1]
    if not wt.exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "--detach", "-f", str(wt), row["base_commit"])
    try:
        t0 = time.time()
        ents = [e for e in get_all_entities(scan_repository(str(wt), verbose=False))
                if str(e.get("file", "")).endswith(".py") and e.get("name")]
        gold = gold_file(row["patch"])
        indexed_files = sorted({rel(e["file"], wt) for e in ents})
        res = {"instance_id": row["instance_id"], "repo": row["repo"], "gold": gold, "entities": len(ents),
               "files": len(indexed_files), "gold_indexed": gold in indexed_files, "results": {}}
        if not res["gold_indexed"]:
            return res
        query = row["problem_statement"]
        rankings = {}

        # file-level BM25 baseline over whole files
        from rank_bm25 import BM25Okapi
        texts = []
        for f in indexed_files:
            try:
                texts.append(_tokenize((wt / f).read_text(encoding="utf-8", errors="replace")))
            except OSError:
                texts.append([])
        scores = BM25Okapi(texts).get_scores(_tokenize(query))
        rankings["file_bm25"] = [indexed_files[i] for i in np.argsort(-scores, kind="stable")]

        q_emb = embedder.model.encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
        orders = {}
        for mode in ("desc", "code"):
            os.environ["SYNAPSE_INDEX_CODE"] = "1" if mode == "code" else "0"
            code_text.clear_cache()
            docs = [builder.build_document(e) for e in ents]
            lex = LocalLexicalIndex()
            lex.index([{"document": d} for d in docs])
            bm = [i for i, _s in lex.search(query, n_results=DEPTH)]
            # content-addressed cache (backend/ai/embeddings.py): entities unchanged between issues of
            # the same repo are not re-embedded. Same vectors; normalised here as before.
            embs = np.asarray(embedder.embed_texts([embedder._build_rich_representation(e) for e in ents]), dtype="float32")
            embs /= np.maximum(np.linalg.norm(embs, axis=1, keepdims=True), 1e-12)
            res.setdefault("embed_cache", {})[mode] = dict(embedder.last_cache_stats)
            vec = list(np.argsort(-(embs @ q_emb), kind="stable")[:DEPTH])
            orders[mode] = (bm, vec, docs)
            rankings[f"bm25_{mode}"] = files_from(bm, ents, wt)
            rankings[f"vec_{mode}"] = files_from(vec, ents, wt)
        os.environ["SYNAPSE_INDEX_CODE"] = "1"

        bm, vec, docs = orders["code"]
        fused = RetrievalOrchestrator._fuse_rrf(cands(vec, ents, docs, "semantic"), cands(bm, ents, docs, "lexical"))
        rankings["hybrid_code"] = files_from([int(c.unique_id) for c in fused], ents, wt)
        reranked = RetrievalOrchestrator._rerank(query, list(fused))
        rankings["hybrid_rerank"] = files_from([int(c.unique_id) for c in reranked], ents, wt)

        g = build_dependency_graph(ents)
        idx_of = {e.get("unique_id"): i for i, e in enumerate(ents)}
        neigh = []
        for c in fused[:5]:
            uid = ents[int(c.unique_id)].get("unique_id")
            for n in list(g.store.predecessors(uid)) + list(g.store.successors(uid)):
                if n in idx_of:
                    neigh.append(idx_of[n])
        graph_files = files_from(neigh, ents, wt)
        score = Counter()
        for lst in (rankings["hybrid_code"], graph_files):
            for r_, f in enumerate(lst):
                score[f] += 1.0 / (60 + r_ + 1)
        rankings["hybrid_graph"] = [f for f, _ in sorted(score.items(), key=lambda t: (-t[1], t[0]))]

        res["results"] = {k: metrics(v, gold) for k, v in rankings.items()}
        res["seconds"] = round(time.time() - t0, 1)
        return res
    finally:
        try:
            git(repo, "worktree", "remove", "--force", str(wt))
        except Exception:
            pass


def main():
    os.environ.setdefault("SYNAPSE_EMBED_CACHE_DIR", str(EVAL / "embed_cache"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default=str(EVAL / "swebench" / "lite_test.parquet"))
    ap.add_argument("--out", default=str(ROOT / "scripts" / "results" / "swebench_localization.json"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    df = pd.read_parquet(args.parquet)
    df = df[df.repo.isin(SUBSET)].sort_values("instance_id")
    if args.limit:
        df = df.head(args.limit)
    out_path = Path(args.out)
    done = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else []
    done_ids = {d["instance_id"] for d in done}
    from backend.ai.embeddings import CodeEmbedder
    embedder, builder = CodeEmbedder(), _Docs()
    for _, row in df.iterrows():
        if row["instance_id"] in done_ids:
            continue
        try:
            res = run_instance(row, embedder, builder)
        except Exception as e:  # keep going; record the failure
            res = {"instance_id": row["instance_id"], "repo": row["repo"], "error": repr(e)[:300], "results": {}}
        done.append(res)
        out_path.write_text(json.dumps(done, indent=1), encoding="utf-8")
        brief = {k: v["rank"] for k, v in res.get("results", {}).items()}
        print(f"[{len(done)}/{len(df)}] {res['instance_id']} gold_indexed={res.get('gold_indexed')} "
              f"ents={res.get('entities')} {res.get('seconds')}s ranks={brief} {res.get('error', '')}", flush=True)


if __name__ == "__main__":
    main()
