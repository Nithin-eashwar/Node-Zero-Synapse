"""
Change-impact evaluation on real git history (time split, no leakage).

Question: when a developer changes file F, which other files will they ALSO have to change?
Ground truth comes from git (the other files changed in the same commit), not from the graph,
so a graph-based predictor cannot grade itself.

Protocol per repo and split date T:
  * snapshot  = last commit at or before T (checked out as a git worktree)
  * Synapse graph is built from the snapshot; co-change and popularity use commits <= T only
  * test set  = non-merge commits in (T, T + window] touching 2..30 .py files that existed at T
               (paths mapped back through later renames); each changed file is used once as the
               seed, the rest of the commit is the target set
  * metrics   = recall@5, recall@10, MRR, coverage; averaged per commit, then over commits

Predictors (each returns a ranked list of other files):
  popular        files with most changes before T                        (baseline)
  same_dir       files in the seed's directory, by past changes          (baseline)
  blast_legacy   Synapse's blast radius (transitive callers) with the original name-match resolver
  blast_typed    same, with the typed resolver
  graph_typed    callers + callees within 2 hops (typed), closer first
  cochange       P(file changes | seed changes), from commits before T
  hybrid         reciprocal-rank fusion of cochange and graph_typed, then popular as filler
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.git.history import GitHistory, load_commits, map_to_snapshot  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402
from backend.graph.relationships import RelationType  # noqa: E402
from backend.parsing.parser import get_all_entities, scan_repository  # noqa: E402

DAY = 86400
WORKTREES = Path(os.environ.get("SYNAPSE_EVAL_WORKTREES", str(Path(__file__).resolve().parents[3] / "synapse-eval" / "worktrees")))


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout.strip()


def snapshot(repo: Path, until: int) -> Path:
    sha = git(repo, "rev-list", "-1", f"--before={until}", "HEAD")
    wt = WORKTREES / f"{repo.name}@{sha[:10]}"
    if not wt.exists():
        WORKTREES.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "--detach", "-f", str(wt), sha)
    return wt


def rel(path: str, root: Path) -> str:
    return os.path.relpath(os.path.abspath(path), root).replace("\\", "/")


class SnapshotGraph:
    """Entity call graph of a snapshot, projected to files."""

    def __init__(self, wt: Path, resolver: str):
        ents = [e for e in get_all_entities(scan_repository(str(wt), include_tests=True, verbose=False))
                if str(e.get("file", "")).endswith(".py")]
        g = build_dependency_graph(ents, resolver=resolver)
        self.file_of = {e["unique_id"]: rel(e["file"], wt) for e in ents if e.get("unique_id")}
        self.entities_in = defaultdict(set)
        for uid, f in self.file_of.items():
            self.entities_in[f].add(uid)
        self.callers = defaultdict(set)
        self.callees = defaultdict(set)
        for r in g.relationships:
            if r.rel_type == RelationType.CALLS and r.source in self.file_of and r.target in self.file_of:
                self.callees[r.source].add(r.target)
                self.callers[r.target].add(r.source)
        self.stats = g.resolution_stats

    def _bfs(self, seed_file, nbrs, max_depth=None):
        dist = {}
        q = deque((u, 0) for u in self.entities_in.get(seed_file, ()))
        seen = set(self.entities_in.get(seed_file, ()))
        while q:
            u, d = q.popleft()
            if max_depth is not None and d >= max_depth:
                continue
            for v in nbrs(u):
                if v not in seen:
                    seen.add(v)
                    q.append((v, d + 1))
                    f = self.file_of[v]
                    if f != seed_file:
                        dist.setdefault(f, d + 1)
        return dist

    def blast(self, seed_file):
        """Synapse blast radius: transitive callers of everything in the file, nearest first."""
        return self._bfs(seed_file, lambda u: self.callers.get(u, ()))

    def neighbourhood(self, seed_file, depth=2):
        score = Counter()
        for dist in (self._bfs(seed_file, lambda u: self.callers.get(u, ()), depth),
                     self._bfs(seed_file, lambda u: self.callees.get(u, ()), depth)):
            for f, d in dist.items():
                score[f] += 1.0 / d
        return score


def ranked(scores: dict, tiebreak: Counter, exclude: str, higher_better=True):
    sign = -1 if higher_better else 1
    return [f for f in sorted(scores, key=lambda f: (sign * scores[f], -tiebreak.get(f, 0), f)) if f != exclude]


def rrf(lists, k=60):
    s = Counter()
    for lst in lists:
        for i, f in enumerate(lst):
            s[f] += 1.0 / (k + i + 1)
    return [f for f, _ in sorted(s.items(), key=lambda t: (-t[1], t[0]))]


def metrics(pred, targets):
    hits = [i for i, f in enumerate(pred) if f in targets]
    return {"r5": len([i for i in hits if i < 5]) / len(targets),
            "r10": len([i for i in hits if i < 10]) / len(targets),
            "mrr": 1.0 / (hits[0] + 1) if hits else 0.0,
            "covered": 1.0 if pred else 0.0}


def evaluate_split(repo: Path, cut: int, window_days: int, max_files: int):
    t0 = time.time()
    wt = snapshot(repo, cut)
    train_commits = load_commits(str(repo), until=cut)
    train = GitHistory(train_commits, as_of=cut)
    train_decay = GitHistory(train_commits, as_of=cut, half_life_days=365)
    later = load_commits(str(repo), since=cut + 1, until=cut + window_days * DAY, follow_renames=False)
    map_to_snapshot(later)
    snap_files = {f for f in git(wt, "ls-files").splitlines() if f.endswith(".py")}
    graphs = {r: SnapshotGraph(wt, r) for r in ("legacy", "typed")}
    pop = train.change_count
    popular = [f for f, _ in sorted(pop.items(), key=lambda t: (-t[1], t[0])) if f in snap_files]
    popular += sorted(snap_files - set(popular))

    def predict(seed):
        out = {"popular": [f for f in popular if f != seed]}
        d = os.path.dirname(seed)
        out["same_dir"] = [f for f in popular if f != seed and os.path.dirname(f) == d]
        for r, g in graphs.items():
            out[f"blast_{r}"] = ranked(g.blast(seed), pop, seed, higher_better=False)
        out["graph_typed"] = ranked(graphs["typed"].neighbourhood(seed), pop, seed)
        co = {f: c for f, c, _n in train.cochanged_with(seed, min_support=1) if f in snap_files}
        out["cochange"] = ranked(co, pop, seed)
        fused = rrf([out["cochange"], out["graph_typed"]])
        out["hybrid"] = fused + [f for f in out["popular"] if f not in set(fused)]

        def chain(*lists):
            seen, res = set(), []
            for lst in lists:
                for f in lst:
                    if f not in seen and f != seed:
                        seen.add(f)
                        res.append(f)
            return res

        # --- variants declared before looking at results -------------------------------
        out["v0_cochange_popular"] = chain(out["cochange"], out["popular"])  # control: same filler as variants
        co_d = {f: c for f, c, _n in train_decay.cochanged_with(seed, min_support=0) if f in snap_files}
        out["v1_cochange_decayed"] = chain(ranked(co_d, pop, seed), out["popular"])
        thin = train.cochange_commits.get(seed, 0) < 3
        out["v2_graph_when_thin"] = chain(out["graph_typed"] if thin else out["cochange"], out["cochange"], out["popular"])
        stem = os.path.splitext(os.path.basename(seed))[0].lstrip("_")
        named = sorted(f for f in snap_files if os.path.basename(f) == f"test_{stem}.py")
        out["v3_test_name_first"] = chain(named, out["cochange"], out["popular"])
        out["v4_cochange_graph_popular"] = chain(out["cochange"], out["graph_typed"], out["popular"])
        return out

    per_commit = defaultdict(list)
    n_commits = 0
    for c in later:
        files = sorted({f for f in c.files if f in snap_files})
        if not (2 <= len(files) <= max_files):
            continue
        n_commits += 1
        rows = defaultdict(list)
        for seed in files:
            targets = set(files) - {seed}
            for name, pred in predict(seed).items():
                rows[name].append(metrics(pred, targets))
        for name, ms in rows.items():
            per_commit[name].append({k: statistics.mean(m[k] for m in ms) for k in ms[0]})
    summary = {name: {k: round(statistics.mean(m[k] for m in ms), 4) for k in ms[0]}
               for name, ms in per_commit.items()}
    return {
        "repo": repo.name,
        "cut": datetime.fromtimestamp(cut, timezone.utc).date().isoformat(),
        "snapshot": wt.name,
        "train_commits": len(train.commits),
        "test_commits": n_commits,
        "snapshot_py_files": len(snap_files),
        "graph_stats": {r: g.stats for r, g in graphs.items()},
        "summary": summary,
        "per_commit": dict(per_commit),
        "seconds": round(time.time() - t0, 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--cuts-years-ago", default="4,2", help="split points, years before the latest commit")
    ap.add_argument("--window-days", type=int, default=730)
    ap.add_argument("--max-files", type=int, default=30)
    ap.add_argument("--out", default=str(ROOT / "scripts" / "results" / "change_impact.json"))
    args = ap.parse_args()
    results = []
    for r in args.repos:
        repo = Path(r).resolve()
        head = int(git(repo, "log", "-1", "--format=%ct"))
        for y in [float(x) for x in args.cuts_years_ago.split(",")]:
            res = evaluate_split(repo, int(head - y * 365 * DAY), args.window_days, args.max_files)
            results.append(res)
            print(json.dumps({k: res[k] for k in ("repo", "cut", "train_commits", "test_commits", "summary", "seconds")}, indent=1), flush=True)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
