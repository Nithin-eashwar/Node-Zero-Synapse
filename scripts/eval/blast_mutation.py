"""
Does blast radius predict what BREAKS? Ground truth from mutation testing.

For a sample of library functions we "knock out" one function at a time (insert
`raise RuntimeError` as its first statement), run the project's full test suite, and record which
tests fail. A good blast radius for that function should list exactly those tests.

Predictors
  blast_typed / blast_legacy   tests among the transitive callers of the function (Synapse blast radius)
  name_match (file level)      tests/test_<module>.py for the function's module
  cochange (file level)        test files that historically change with the function's file (top 5)
  all_tests (file level)       every test file (recall 1 by construction, shows the precision floor)

Metrics per mutant with at least one failing test, then averaged:
  test-function level: recall, precision     test-file level: recall, precision
Mutants whose knockout fails no test are counted separately (untested code); for them any
predicted test is a false alarm.

Usage:
  python scripts/eval/blast_mutation.py <worktree> <python_with_pytest> --pkg src/click --n 120
"""
import argparse
import ast
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.git.history import GitHistory, load_commits  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.graph.relationships import RelationType  # noqa: E402
from backend.parsing.parser import get_all_entities, scan_repository  # noqa: E402

FAILED_RE = re.compile(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$")


def rel(p, root):
    return os.path.relpath(os.path.abspath(p), root).replace("\\", "/")


def is_test_file(f):
    return f.startswith("tests/") or "/tests/" in f or os.path.basename(f).startswith("test_")


def run_tests(wt, py, timeout):
    t = time.time()
    p = subprocess.run([py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=no", "-rfE", "-n", "8", "tests"],
                       cwd=wt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    failed = set()
    for line in p.stdout.splitlines():
        m = FAILED_RE.match(line.strip())
        if m:
            failed.add(m.group(1))
    return failed, round(time.time() - t, 1), p.stdout.strip().splitlines()[-1:] if p.stdout else []


def nodeid_to_key(nodeid):
    """tests/test_x.py::TestA::test_b[param] -> ('tests/test_x.py', 'TestA.test_b')"""
    parts = nodeid.split("::")
    f = parts[0].replace("\\", "/")
    names = [re.sub(r"\[.*\]$", "", x) for x in parts[1:]]
    return f, ".".join(names)


def mutate(source: str, lineno: int):
    """Insert `raise RuntimeError` as the first statement of the def starting at `lineno`."""
    tree = ast.parse(source)
    target = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno == lineno:
            target = node
            break
    if target is None:
        return None
    body = target.body
    first = body[0]
    if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant) and isinstance(first.value.value, str):
        if len(body) == 1:
            return None  # docstring-only stub
        insert_after = first.end_lineno
        indent_src = body[1]
    else:
        insert_after = target.body[0].lineno - 1
        indent_src = first
    if all(isinstance(s, (ast.Pass, ast.Expr)) and not isinstance(getattr(s, "value", None), ast.Call) for s in body):
        return None  # `...` / pass stubs (overloads, protocols)
    lines = source.splitlines(keepends=True)
    if indent_src.lineno - 1 >= len(lines):
        return None
    indent = re.match(r"\s*", lines[indent_src.lineno - 1]).group(0)
    if indent_src.lineno == target.lineno:  # one-line def: `def f(): return x`
        return None
    lines.insert(insert_after, f"{indent}raise RuntimeError('synapse-mutant')\n")
    return "".join(lines)


class Graph:
    """Uses the product's own traversal (CodeGraph._collect_upstream), so the product is what gets measured."""

    def __init__(self, ents, wt, resolver, dispatch=False):
        self.g = build_dependency_graph(ents, resolver=resolver)
        self.dispatch = dispatch
        self.key = {e["unique_id"]: (rel(e["file"], wt), f"{e['parent_class']}.{e['name']}" if e.get("parent_class") else e["name"])
                    for e in ents if e.get("unique_id")}

    def tests_reaching(self, uid):
        seen = set()
        self.g._collect_upstream(uid, seen, dispatch=self.dispatch)
        return {self.key[v] for v in seen if v != uid and v in self.key and is_test_file(self.key[v][0])}


def pr(pred, truth):
    tp = len(pred & truth)
    return {"recall": tp / len(truth) if truth else None, "precision": tp / len(pred) if pred else None,
            "predicted": len(pred), "truth": len(truth)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("worktree")
    ap.add_argument("python")
    ap.add_argument("--pkg", default="src/click")
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--out", default=str(ROOT / "scripts" / "results" / "blast_mutation.json"))
    ap.add_argument("--rescore", action="store_true", help="recompute predictions from stored failing tests, run no tests")
    args = ap.parse_args()
    wt = Path(args.worktree).resolve()

    ents = [e for e in get_all_entities(scan_repository(str(wt), include_tests=True, verbose=False))
            if str(e.get("file", "")).endswith(".py")]
    graphs = {"typed": Graph(ents, wt, "typed"), "legacy": Graph(ents, wt, "legacy"),
              "typed_dispatch": Graph(ents, wt, "typed", dispatch=True)}
    hist = GitHistory(load_commits(str(wt)))
    test_files = sorted({rel(e["file"], wt) for e in ents if is_test_file(rel(e["file"], wt))})

    out_path = Path(args.out)
    done = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {"mutants": []}
    done_ids = {m["uid"] for m in done["mutants"]}

    if args.rescore:
        by_uid = {e["unique_id"]: e for e in ents}
        new = []
        for m in done["mutants"]:
            if "failed_nodeids" not in m or m["uid"] not in by_uid:
                continue
            new.append(score_mutant(by_uid[m["uid"]], m["failed_nodeids"], graphs, hist, test_files, wt, m["seconds"]))
        done["mutants"] = new
        out_path.write_text(json.dumps(done, indent=1), encoding="utf-8")
        print(f"rescored {len(new)} mutants")
        return

    baseline_failed, secs, tail = run_tests(wt, args.python, args.timeout)
    print(f"baseline: {len(baseline_failed)} failing, {secs}s, {tail}", flush=True)

    cands = [e for e in ents if e.get("type") == "function" and rel(e["file"], wt).startswith(args.pkg + "/")
             and isinstance(e.get("range"), (list, tuple))]
    cands.sort(key=lambda e: e["unique_id"])
    random.Random(args.seed).shuffle(cands)

    n_done = len(done["mutants"])
    for e in cands:
        if n_done >= args.n:
            break
        if e["unique_id"] in done_ids:
            continue
        path = Path(e["file"])
        src = path.read_text(encoding="utf-8")
        mutated = mutate(src, e["range"][0])
        if mutated is None:
            continue
        try:
            path.write_text(mutated, encoding="utf-8")
            failed, secs, tail = run_tests(wt, args.python, args.timeout)
        except subprocess.TimeoutExpired:
            failed, secs, tail = None, args.timeout, ["timeout"]
        finally:
            path.write_text(src, encoding="utf-8")
        if failed is None:
            continue
        failed -= baseline_failed
        res = score_mutant(e, sorted(failed), graphs, hist, test_files, wt, secs)
        done["mutants"].append(res)
        done_ids.add(e["unique_id"])
        n_done += 1
        out_path.write_text(json.dumps(done, indent=1), encoding="utf-8")
        bt = res["levels"]["blast_typed"]["tests"]
        print(f"[{n_done}/{args.n}] {res['file']}:{e['name']} failing={res['failing_tests']} blast_typed pred={bt['predicted']} "
              f"recall={bt['recall']} ({secs}s)", flush=True)
    # restore check
    dirty = subprocess.run(["git", "-C", str(wt), "status", "--porcelain", "--", args.pkg], capture_output=True, text=True).stdout
    print("worktree clean:" , not dirty.strip())


def score_mutant(e, failed_nodeids, graphs, hist, test_files, wt, secs):
    if True:
        truth = {nodeid_to_key(n) for n in failed_nodeids}
        truth_files = {f for f, _ in truth}
        f_rel = rel(e["file"], wt)
        module = os.path.splitext(os.path.basename(f_rel))[0].lstrip("_")
        res = {"uid": e["unique_id"], "file": f_rel, "func": e["name"], "failing_tests": len(truth),
               "failed_nodeids": failed_nodeids, "seconds": secs, "levels": {}}
        for r, g in graphs.items():
            pred = g.tests_reaching(e["unique_id"])
            res["levels"][f"blast_{r}"] = {"tests": pr(pred, truth), "files": pr({f for f, _ in pred}, truth_files)}
        name_files = {t for t in test_files if os.path.basename(t) == f"test_{module}.py"}
        co_files = {f for f, _c, _n in hist.cochanged_with(f_rel, min_support=1) if is_test_file(f)}
        co_top = set(sorted(co_files, key=lambda f: -dict((a, c) for a, c, _ in hist.cochanged_with(f_rel, min_support=1)).get(f, 0))[:5])
        res["levels"]["name_match"] = {"files": pr(name_files, truth_files)}
        res["levels"]["cochange"] = {"files": pr(co_top, truth_files)}
        res["levels"]["all_tests"] = {"files": pr(set(test_files), truth_files)}
        return res


if __name__ == "__main__":
    main()
