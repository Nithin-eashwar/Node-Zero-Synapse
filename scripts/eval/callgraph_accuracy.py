"""
Call-graph accuracy: how many of Synapse's CALLS edges are real, and how many real calls it finds.

Reference ("oracle"): jedi static analysis. For every call site in a function, jedi resolves the
called name to its definition (following imports). Calls that land outside the repo (stdlib,
third-party) are ignored on both sides, so we measure in-repo call edges only.

Edges are compared at entity level: (caller entity, callee entity), deduplicated. Callers are
attributed to the innermost Synapse entity whose line range contains the call, so both sides use
the same entity set and only *resolution* is being measured, not parsing.

Caveat: jedi is a strong static resolver, not ground truth (dynamic dispatch, monkeypatching and
duck typing can fool it). Disagreements are sampled to a file for manual inspection.

Usage:
  python scripts/eval/callgraph_accuracy.py <repo_or_src_dir> [--resolvers legacy,scoped] [--out results.json]
"""
import argparse
import ast
import json
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import jedi  # noqa: E402

from backend.parsing.parser import scan_repository, get_all_entities  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.graph.relationships import RelationType  # noqa: E402


def norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


class EntityIndex:
    """Find the innermost Synapse entity containing a (file, line)."""

    def __init__(self, entities):
        self.by_file = defaultdict(list)
        for e in entities:
            rng = e.get("range")
            if e.get("file") and isinstance(rng, (list, tuple)) and len(rng) == 2:
                self.by_file[norm(e["file"])].append((rng[0], rng[1], e))
        for lst in self.by_file.values():
            lst.sort(key=lambda t: (t[1] - t[0]))  # smallest span first = innermost

    def containing(self, file, line, types=("function", "class"), name=None):
        for start, end, e in self.by_file.get(norm(file), []):
            if start <= line <= end and e.get("type") in types and (name is None or e.get("name") == name):
                return e
        return None


def call_sites(tree):
    """Yield (line, col) of the called *name* for every call, 1-based line / 0-based col (jedi)."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Name):
            yield f.lineno, f.col_offset, f.id
        elif isinstance(f, ast.Attribute) and f.end_lineno is not None:
            # position of the attribute name itself (end of the expression minus its length)
            yield f.end_lineno, f.end_col_offset - len(f.attr), f.attr


def oracle_edges(entities, repo_root):
    idx = EntityIndex(entities)
    files = sorted({e["file"] for e in entities if e.get("file", "").endswith(".py")})
    project = jedi.Project(path=str(repo_root), added_sys_path=[str(repo_root)])
    repo_norm = norm(repo_root)
    edges, sites, resolved_in_repo, external = set(), 0, 0, 0
    for path in files:
        try:
            code = Path(path).read_text(encoding="utf-8")
            tree = ast.parse(code)
        except Exception:
            continue
        script = jedi.Script(code, path=path, project=project)
        for line, col, name in call_sites(tree):
            caller = idx.containing(path, line, types=("function",))
            if caller is None:
                continue  # module-level call; Synapse has no entity for it
            sites += 1
            try:
                defs = script.goto(line, col, follow_imports=True)
            except Exception:
                defs = []
            hit = None
            for d in defs:
                mp = d.module_path
                if not mp or not norm(str(mp)).startswith(repo_norm) or d.line is None:
                    continue
                if d.type not in ("function", "class"):
                    continue
                hit = idx.containing(str(mp), d.line, name=d.name)
                if hit:
                    break
            if hit:
                resolved_in_repo += 1
                if hit.get("unique_id") != caller.get("unique_id"):
                    edges.add((caller["unique_id"], hit["unique_id"]))
            elif defs:
                external += 1
    return edges, {"call_sites_in_functions": sites, "oracle_in_repo": resolved_in_repo,
                   "oracle_external_or_other": external}


def synapse_edges(entities, resolver):
    g = build_dependency_graph(entities, resolver=resolver)
    ids = {e.get("unique_id") for e in entities}
    out = set()
    for rel in g.relationships:
        if rel.rel_type == RelationType.CALLS and rel.target in ids and rel.source != rel.target:
            out.add((rel.source, rel.target))
    return out, getattr(g, "resolution_stats", {})


def prf(pred, gold):
    tp = len(pred & gold)
    p = tp / len(pred) if pred else 0.0
    r = tp / len(gold) if gold else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4),
            "tp": tp, "predicted": len(pred), "oracle": len(gold)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", help="directory to index (e.g. a repo's src/ folder)")
    ap.add_argument("--project-root", help="root for import resolution (default: repo)")
    ap.add_argument("--resolvers", default="legacy,scoped")
    ap.add_argument("--out")
    ap.add_argument("--samples", type=int, default=25)
    args = ap.parse_args()

    t0 = time.time()
    entities = get_all_entities(scan_repository(args.repo, verbose=False))
    entities = [e for e in entities if str(e.get("file", "")).endswith(".py")]
    gold, ostats = oracle_edges(entities, Path(args.project_root or args.repo).resolve())
    result = {"repo": str(Path(args.repo).resolve()), "entities": len(entities),
              "oracle": {**ostats, "edges": len(gold)}, "resolvers": {}}
    rng = random.Random(0)
    for r in [x.strip() for x in args.resolvers.split(",") if x.strip()]:
        pred, rstats = synapse_edges(entities, r)
        result["resolvers"][r] = {**prf(pred, gold), "resolution_stats": rstats,
                                  "false_positive_samples": rng.sample(sorted(pred - gold), min(args.samples, len(pred - gold))),
                                  "missed_samples": rng.sample(sorted(gold - pred), min(args.samples, len(gold - pred)))}
    result["seconds"] = round(time.time() - t0, 1)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    summary = {k: {m: v[m] for m in ("precision", "recall", "f1", "tp", "predicted", "oracle")}
               for k, v in result["resolvers"].items()}
    print(json.dumps({"repo": result["repo"], "entities": result["entities"], "oracle": result["oracle"],
                      "summary": summary, "seconds": result["seconds"]}, indent=2))


if __name__ == "__main__":
    main()
