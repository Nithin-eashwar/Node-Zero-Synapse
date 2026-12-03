"""
Git history layer: per-file change stats, author spread, bug-fix commits and co-change.

One `git log` subprocess (no per-commit diffing), so a few thousand commits load in about a second.
Everything can be cut at a point in time (`until`), which is what makes time-split evaluation
honest: risk and co-change computed "as of" a date never see later commits.

Co-change: two files that keep being modified in the same commit are coupled even when no call
edge connects them (config + code, a function + its tests, two implementations of one protocol).
"""
from __future__ import annotations

import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

BUGFIX_RE = re.compile(r"\b(fix(e[sd])?|bug|issue|regression|crash|error|broken|patch)\b|#\d+", re.I)
_SEP = "\x1f"
_REC = "\x1e"


@dataclass
class Commit:
    sha: str
    time: int  # unix seconds (committer time)
    author: str
    subject: str
    files: List[str] = field(default_factory=list)
    renames: List[Tuple[str, str]] = field(default_factory=list)  # (old, new), as recorded in this commit

    @property
    def is_bugfix(self) -> bool:
        return bool(BUGFIX_RE.search(self.subject))


def load_commits(repo: str, until: Optional[int] = None, since: Optional[int] = None,
                 suffixes: Sequence[str] = (".py",), rev: str = "HEAD",
                 follow_renames: bool = True) -> List[Commit]:
    """Non-merge commits reachable from `rev`, oldest first, files filtered by suffix.

    With follow_renames, every file path is rewritten to its name in the NEWEST loaded commit,
    so a file's whole history stays under one key across moves (e.g. requests/ -> src/requests/)."""
    cmd = ["git", "-C", repo, "log", rev, "--no-merges", "--name-status", "-M",
           f"--format={_REC}%H{_SEP}%ct{_SEP}%ae{_SEP}%s"]
    if until is not None:
        cmd.append(f"--until={until}")
    if since is not None:
        cmd.append(f"--since={since}")
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    commits: List[Commit] = []
    for block in out.split(_REC):
        block = block.strip("\n")
        if not block:
            continue
        header, _, body = block.partition("\n")
        parts = header.split(_SEP)
        if len(parts) < 4:
            continue
        sha, ct, author, subject = parts[0], int(parts[1]), parts[2], _SEP.join(parts[3:])
        # --until/--since filter on commit date with day granularity quirks: enforce exactly
        if until is not None and ct > until:
            continue
        if since is not None and ct < since:
            continue
        files, renames = [], []
        for line in body.splitlines():
            cols = line.strip().split("\t")
            if len(cols) < 2:
                continue
            status = cols[0]
            if status.startswith(("R", "C")) and len(cols) >= 3:
                old, new = cols[1], cols[2]
                if status.startswith("R"):
                    renames.append((old, new))
                path = new
            else:
                path = cols[-1]
            if path.endswith(tuple(suffixes)):
                files.append(path)
        commits.append(Commit(sha, ct, author.lower(), subject, files, renames))
    # git log is newest first: walk it that way, mapping historical names to the newest name
    if follow_renames:
        alias: Dict[str, str] = {}
        for c in commits:
            c.files = [alias.get(f, f) for f in c.files]
            for old, new in c.renames:
                alias[old] = alias.get(new, new)
    commits.reverse()
    return commits


def map_to_snapshot(commits_after: Sequence[Commit]) -> None:
    """Rewrite, in place, file paths of commits made AFTER a snapshot (oldest first, loaded with
    follow_renames=False) to the path each file had at the snapshot. Files created after the
    snapshot keep their own path (they did not exist there)."""
    to_snap: Dict[str, str] = {}
    for c in commits_after:
        for old, new in c.renames:
            to_snap[new] = to_snap.get(old, old)
        c.files = [to_snap.get(f, f) for f in c.files]


class GitHistory:
    """Aggregates over a list of commits (typically everything up to a cutoff)."""

    def __init__(self, commits: List[Commit], as_of: Optional[int] = None, max_files_per_commit: int = 30,
                 half_life_days: Optional[float] = None):
        """half_life_days: if set, co-change counts are time-decayed (a commit that old counts half)."""
        self.commits = commits
        self.as_of = as_of if as_of is not None else (commits[-1].time if commits else int(datetime.now(timezone.utc).timestamp()))
        self.max_files = max_files_per_commit
        self.change_count: Counter = Counter()
        self.bugfix_count: Counter = Counter()
        self.authors: Dict[str, Set[str]] = defaultdict(set)
        self.last_change: Dict[str, int] = {}
        self.times: Dict[str, List[int]] = defaultdict(list)
        self.pair: Counter = Counter()          # (a, b) with a < b -> commits touching both (decayed if half-life)
        self.cochange_commits: Counter = Counter()  # file -> commits counted for co-change
        self.half_life_days = half_life_days
        for c in commits:
            fs = sorted(set(c.files))
            for f in fs:
                self.change_count[f] += 1
                self.authors[f].add(c.author)
                self.last_change[f] = max(self.last_change.get(f, 0), c.time)
                self.times[f].append(c.time)
                if c.is_bugfix:
                    self.bugfix_count[f] += 1
            # very large commits (reformatting, renames, vendoring) carry no coupling signal
            if 2 <= len(fs) <= self.max_files:
                w = 1.0 if not half_life_days else 0.5 ** (max(0, self.as_of - c.time) / (half_life_days * 86400))
                for f in fs:
                    self.cochange_commits[f] += w
                for i in range(len(fs)):
                    for j in range(i + 1, len(fs)):
                        self.pair[(fs[i], fs[j])] += w
        self._neighbors: Dict[str, Counter] = defaultdict(Counter)
        for (a, b), n in self.pair.items():
            self._neighbors[a][b] = n
            self._neighbors[b][a] = n

    @classmethod
    def from_repo(cls, repo: str, until: Optional[int] = None, **kw) -> "GitHistory":
        return cls(load_commits(repo, until=until), as_of=until, **kw)

    # --- co-change -----------------------------------------------------------------
    def cochanged_with(self, path: str, min_support: int = 2, top: Optional[int] = None) -> List[Tuple[str, float, int]]:
        """Files that changed together with `path`: (file, confidence P(file | path), support), best first."""
        base = self.cochange_commits.get(path, 0)
        if not base:
            return []
        rows = [(f, n / base, n) for f, n in self._neighbors.get(path, {}).items() if n >= min_support]
        rows.sort(key=lambda r: (-r[1], -r[2], r[0]))
        return rows[:top] if top else rows

    # --- per-file risk signals --------------------------------------------------------
    def recent_ratio(self, path: str, days: int = 90) -> float:
        ts = self.times.get(path) or []
        if not ts:
            return 0.0
        cutoff = self.as_of - days * 86400
        return sum(1 for t in ts if t > cutoff) / len(ts)

    def days_since_change(self, path: str) -> Optional[int]:
        t = self.last_change.get(path)
        return None if t is None else max(0, (self.as_of - t) // 86400)

    def files(self) -> Iterable[str]:
        return self.change_count.keys()
