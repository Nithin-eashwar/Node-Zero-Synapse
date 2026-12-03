"""
Does Synapse's risk score predict where bugs get fixed next?

Protocol per repo and cut date T (same snapshots as change_impact.py):
  * score every function in non-test source files at the snapshot with Synapse's risk model,
    using only git history up to T (GitRiskAnalyzer(as_of=T))
  * label = a bug-fix commit (subject matches fix/bug/issue/#123 ...) in (T, T + window] edited
    lines inside that function. Changed lines are mapped to functions in the fix commit's PARENT
    version of the file, then matched to the snapshot by (path through renames, qualified name).
    A second label "changed at all" is reported too.
  * Function level, because a library has only ~15-30 source files: file-level AUCs swing wildly.
  * metrics: ROC AUC, average precision (AP), precision in the top 10% of files

Compared against:
  churn          number of past commits touching the file (the classic defect predictor)
  loc            lines of code
  each factor    Synapse's six risk factors on their own
  refit_6        Synapse's six factors with weights re-fitted by logistic regression on the
                 PREVIOUS cut of the same repo (labels from that earlier window only)
  refit_ext      six factors + churn/LOC/authors/past bug-fixes, same training protocol

Caveat: "bug-fix commit" is a keyword heuristic on commit subjects, and a fix touches the file
that was fixed, not necessarily the file that introduced the bug (SZZ-style attribution is
out of scope). Labels are noisy, equally so for every predictor.
"""
import argparse
import ast
import json
import re
import math
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "eval"))

from change_impact import DAY, git, rel, snapshot  # noqa: E402
from backend.git.git_risk_analyzer import GitRiskAnalyzer  # noqa: E402
from backend.git.history import GitHistory, load_commits, map_to_snapshot  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.parsing.parser import get_all_entities, scan_repository  # noqa: E402

FACTORS = ["complexity_risk", "centrality_risk", "test_coverage_risk", "dependency_risk",
           "change_frequency_risk", "bus_factor_risk"]
EXTRA = ["log_churn", "log_loc", "authors", "log_past_bugfix"]
# Label hygiene, fixed before looking at the filtered results: ignore sweeping commits.
MAX_LABEL_FILES = 10
MAX_LABEL_FUNCS = 50


def is_source(path: str) -> bool:
    p = path.lower()
    parts = p.split("/")
    if any(x in ("tests", "test", "docs", "examples", "example", "scripts", "benchmarks") for x in parts[:-1]):
        return False
    name = parts[-1]
    return not (name.startswith("test_") or name.endswith("_test.py") or name in ("setup.py", "conf.py", "conftest.py"))


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def function_spans(source: str):
    """[(start, end, qualname)] for top-level functions and methods (nested defs belong to their parent)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.lineno, node.end_lineno, node.name))
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((sub.lineno, sub.end_lineno, f"{node.name}.{sub.name}"))
    return out


def touched_functions(repo: Path, commit) -> set:
    """{(old_path, qualname)} whose lines (in the parent version) this commit modified."""
    try:
        diff = git(repo, "diff", "-U0", "-M", f"{commit.sha}^", commit.sha, "--", "*.py")
    except Exception:
        return set()  # root commit
    hunks = {}
    old = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            old = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("@@") and old:
            m = _HUNK.match(line)
            if m:
                a, b = int(m.group(1)), int(m.group(2) or 1)
                lines = range(a, a + b) if b > 0 else range(a, a + 2)  # pure insertion: lines around it
                hunks.setdefault(old, set()).update(lines)
    out = set()
    for path, lines in hunks.items():
        try:
            src = git(repo, "show", f"{commit.sha}^:{path}")
        except Exception:
            continue
        for start, end, q in function_spans(src):
            if any(start <= ln <= end for ln in lines):
                out.add((path, q))
    return out


def window_labels(repo: Path, cut: int, window_days: int):
    later = load_commits(str(repo), since=cut + 1, until=cut + window_days * DAY, follow_renames=False)
    to_snap = {}
    fixed, changed = set(), set()
    skipped = 0
    for c in later:  # oldest first; rename map is applied with the state BEFORE this commit
        touched = touched_functions(repo, c) if c.files and len(set(c.files)) <= MAX_LABEL_FILES else set()
        if len(set(c.files)) > MAX_LABEL_FILES or len(touched) > MAX_LABEL_FUNCS:
            # sweeping commits (reformatting, typing/lint passes) say nothing about where bugs live
            skipped += 1
            touched = set()
        for path, q in touched:
            key = (to_snap.get(path, path), q)
            changed.add(key)
            if c.is_bugfix:
                fixed.add(key)
        for o, n in c.renames:
            to_snap[n] = to_snap.get(o, o)
    return fixed, changed, len(later) - skipped


def past_function_stats(repo: Path, cut: int, days: int):
    """Per-function history BEFORE the cut: {(path_at_cut, qualname): [changes, bugfix_changes]}.
    Touched functions are read from each commit's parent version and carried forward through later
    renames to their path at the cut. Sweeping commits are skipped, as for the labels."""
    commits = load_commits(str(repo), since=cut - days * DAY, until=cut, follow_renames=False)
    alias, stats = {}, defaultdict(lambda: [0, 0])
    for c in reversed(commits):  # newest first
        for o, n in c.renames:
            alias[o] = alias.get(n, n)
        if not c.files or len(set(c.files)) > MAX_LABEL_FILES:
            continue
        touched = touched_functions(repo, c)
        if len(touched) > MAX_LABEL_FUNCS:
            continue
        for path, q in touched:
            key = (alias.get(path, path), q)
            stats[key][0] += 1
            stats[key][1] += int(c.is_bugfix)
    return stats


def function_rows(repo: Path, cut: int, window_days: int):
    wt = snapshot(repo, cut)
    hist = GitHistory(load_commits(str(repo), until=cut), as_of=cut)
    analyzer = GitRiskAnalyzer(str(wt), as_of=cut, history=hist)  # original formula, 500 latest commits
    ents = [e for e in get_all_entities(scan_repository(str(wt), include_tests=True, verbose=False))
            if str(e.get("file", "")).endswith(".py")]
    graph = build_dependency_graph(ents)  # default (typed) resolver
    complexity = {e["unique_id"]: e["complexity"] for e in ents if e.get("unique_id") and e.get("complexity")}
    fixed, changed, n_later = window_labels(repo, cut, window_days)
    past = past_function_stats(repo, cut, window_days)

    rows = []
    for e in ents:
        if e.get("type") != "function":
            continue
        f = rel(e["file"], wt)
        if not is_source(f):
            continue
        q = f"{e['parent_class']}.{e['name']}" if e.get("parent_class") else e["name"]
        ia = graph.calculate_blast_radius(e["unique_id"], complexity, git_risk_analyzer=analyzer)
        cx = e.get("complexity") or {}
        row = {"file": f, "func": q, "synapse_risk": ia.risk_score,
               "churn": hist.change_count.get(f, 0), "loc": cx.get("lines_of_code", 0) or 0,
               "log_churn": math.log1p(hist.change_count.get(f, 0)),
               "log_loc": math.log1p(cx.get("lines_of_code", 0) or 0),
               "authors": len(hist.authors.get(f, ())),
               "log_past_bugfix": math.log1p(hist.bugfix_count.get(f, 0)),
               "log_past_func_changes": math.log1p(past.get((f, q), (0, 0))[0]),
               "log_past_func_bugfix": math.log1p(past.get((f, q), (0, 0))[1]),
               "y_bugfix": int((f, q) in fixed), "y_changed": int((f, q) in changed)}
        for k in FACTORS:
            row[k] = getattr(ia.risk_factors, k)
        rows.append(row)
    return rows, n_later


def score(y, s):
    y, s = np.asarray(y), np.asarray(s, dtype=float)
    if y.sum() == 0 or y.sum() == len(y):
        return None
    k = max(1, int(round(0.1 * len(y))))
    top = np.argsort(-s, kind="stable")[:k]
    return {"auc": round(float(roc_auc_score(y, s)), 4), "ap": round(float(average_precision_score(y, s)), 4),
            "p_at_10pct": round(float(y[top].mean()), 4), "base_rate": round(float(y.mean()), 4)}


def fit(rows_train, cols, label):
    X = np.array([[r[c] for c in cols] for r in rows_train], dtype=float)
    y = np.array([r[label] for r in rows_train])
    if y.sum() == 0 or y.sum() == len(y):
        return None
    m = make_pipeline(StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=1000))
    m.fit(X, y)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--cuts-years-ago", default="8,6,4,2")
    ap.add_argument("--window-days", type=int, default=730)
    ap.add_argument("--out", default=str(ROOT / "scripts" / "results" / "risk_validation.json"))
    args = ap.parse_args()
    out = []
    for r in args.repos:
        repo = Path(r).resolve()
        head = int(git(repo, "log", "-1", "--format=%ct"))
        prev = None
        for y in sorted([float(x) for x in args.cuts_years_ago.split(",")], reverse=True):
            t0 = time.time()
            cut = int(head - y * 365 * DAY)
            rows, n_later = function_rows(repo, cut, args.window_days)
            res = {"repo": repo.name, "cut_years_ago": y, "functions": len(rows), "window_commits": n_later,
                   "positives_bugfix": sum(r["y_bugfix"] for r in rows),
                   "positives_changed": sum(r["y_changed"] for r in rows), "metrics": {}}
            for label in ("y_bugfix", "y_changed"):
                ys = [row[label] for row in rows]
                m = {name: score(ys, [row[name] for row in rows])
                     for name in ["synapse_risk", "churn", "loc", *FACTORS]}
                if prev:
                    for tag, cols in (("refit_6", FACTORS), ("refit_ext", FACTORS + EXTRA)):
                        model = fit(prev, cols, label)
                        if model is not None:
                            X = np.array([[row[c] for c in cols] for row in rows], dtype=float)
                            m[tag] = score(ys, model.predict_proba(X)[:, 1])
                            if tag == "refit_6":
                                coef = model[-1].coef_[0]
                                m["refit_6_coefficients"] = {c: round(float(v), 3) for c, v in zip(cols, coef)}
                res["metrics"][label] = m
            res["seconds"] = round(time.time() - t0, 1)
            out.append(res)
            res["rows"] = rows
            print(json.dumps({"repo": res["repo"], "cut_years_ago": y, "functions": res["functions"],
                              "pos_bugfix": res["positives_bugfix"],
                              "bugfix": {k: (v or {}).get("auc") for k, v in res["metrics"]["y_bugfix"].items()
                                         if isinstance(v, dict) and "auc" in (v or {})}}), flush=True)
            prev = rows
    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
