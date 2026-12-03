"""
Git-backed risk factor analyzer.

Provides real change frequency and bus factor metrics by querying
git history. Used by CodeGraph._calculate_enhanced_risk_factors()
to replace placeholder values with actual data.

This is a lightweight, synchronous analyzer (unlike SmartBlameAnalyzer
which is async and designed for the API). It caches results per-repo
to avoid repeated git operations.
"""

import os
import subprocess
from collections import defaultdict
from typing import Dict, Optional, Tuple
from dataclasses import dataclass, field


@dataclass
class FileRiskMetrics:
    """Git-derived risk metrics for a single file."""
    change_count: int = 0          # Total commits touching this file
    unique_authors: int = 0        # Number of distinct contributors
    author_names: list = field(default_factory=list)  # List of author names
    days_since_last_change: int = 0  # Recency
    recent_change_ratio: float = 0.0  # Fraction of changes in last 90 days


class GitRiskAnalyzer:
    """
    Analyzes git history to produce real risk metrics.
    
    Caches all results after first scan so CodeGraph can query
    per-entity without repeated git operations.
    """

    def __init__(self, repo_path: str, as_of: Optional[int] = None, max_commits: int = 500,
                 history=None):
        """
        Args:
            repo_path: repository (any path inside it)
            as_of: unix time to analyse "as of". Commits after it are ignored and recency is
                measured from it, so past snapshots can be scored without seeing the future.
                Default: now / latest commit.
            max_commits: most recent commits considered (original behaviour: 500)
            history: optional pre-loaded backend.git.history.GitHistory (tests / evaluation)
        """
        self._repo_path = repo_path
        self._as_of = as_of
        self._max_commits = max_commits
        self._history = history
        self._file_metrics: Dict[str, FileRiskMetrics] = {}
        self._max_change_count = 1  # For normalization
        self._analyzed = False

    def analyze(self) -> None:
        """
        Build file-level risk metrics from git history (one `git log` call, see backend/git/history.py).
        Runs once; later lookups are instant.
        """
        if self._analyzed:
            return
        from datetime import datetime, timezone
        from backend.git.history import load_commits

        commits = self._history.commits if self._history is not None else None
        if commits is None:
            try:
                top = subprocess.run(["git", "-C", self._repo_path, "rev-parse", "--show-toplevel"],
                                     capture_output=True, text=True, check=True).stdout.strip()
                commits = load_commits(top, until=self._as_of)
            except Exception as e:
                print(f"[GitRisk] No usable git history at {self._repo_path}: {e}")
                self._analyzed = True
                return
        from backend.git.history import GitHistory
        # co-change uses the full history up to as_of (more pairs = more reliable confidence)
        self._cochange = self._history if self._history is not None else GitHistory(commits, as_of=self._as_of)
        commits = commits[-self._max_commits:] if self._max_commits else commits
        now = self._as_of if self._as_of is not None else int(datetime.now(timezone.utc).timestamp())
        ninety_days_ago = now - 90 * 86400

        per_file: Dict[str, list] = defaultdict(list)
        for c in commits:
            for f in set(c.files):
                per_file[f].append(c)
        for file_path, cs in per_file.items():
            latest = max(c.time for c in cs)
            self._file_metrics[file_path] = FileRiskMetrics(
                change_count=len(cs),
                unique_authors=len({c.author for c in cs}),
                author_names=sorted({c.author for c in cs}),
                days_since_last_change=max(0, (now - latest) // 86400),
                recent_change_ratio=sum(1 for c in cs if c.time > ninety_days_ago) / len(cs),
            )
        if self._file_metrics:
            self._max_change_count = max(m.change_count for m in self._file_metrics.values())
        self._analyzed = True
        print(f"[GitRisk] Analyzed {len(self._file_metrics)} files from {len(commits)} commits")

    def get_change_frequency_risk(self, file_path: str) -> float:
        """
        Get change frequency risk for a file (0.0 = stable, 1.0 = volatile).
        
        Based on:
        - Total commit count relative to max in repo
        - Recency of changes (recent = higher risk)
        """
        self.analyze()

        # Normalize file path for matching
        metrics = self._find_metrics(file_path)
        if not metrics:
            return 0.3  # Default: mildly risky when unknown

        # Normalize change count against most-changed file
        frequency_score = min(metrics.change_count / max(self._max_change_count, 1), 1.0)

        # Weight recent changes more heavily
        recency_score = metrics.recent_change_ratio

        # Combine: 60% frequency, 40% recency
        return min(frequency_score * 0.6 + recency_score * 0.4, 1.0)

    def get_bus_factor_risk(self, file_path: str) -> float:
        """
        Get bus factor risk for a file (0.0 = well-distributed, 1.0 = single-author).
        
        Based on number of unique contributors:
        - 1 author  → 1.0 (critical risk)
        - 2 authors → 0.7
        - 3 authors → 0.4
        - 4+ authors → 0.1 (well-distributed)
        """
        self.analyze()

        metrics = self._find_metrics(file_path)
        if not metrics:
            return 0.5  # Default: medium risk when unknown

        authors = metrics.unique_authors
        if authors <= 1:
            return 1.0
        elif authors == 2:
            return 0.7
        elif authors == 3:
            return 0.4
        elif authors == 4:
            return 0.2
        else:
            return 0.1

    def cochanged_with(self, file_path: str, top: int = 10, min_support: int = 2):
        """Files that historically changed in the same commits: [(file, confidence, support)].
        Evaluated on flask/requests/click history: see docs/eval/change_impact.md."""
        self.analyze()
        hist = getattr(self, "_cochange", None)
        if hist is None:
            return []
        key = self._find_key(file_path, hist.cochange_commits)
        return hist.cochanged_with(key, min_support=min_support, top=top) if key else []

    @staticmethod
    def _find_key(file_path: str, keys) -> Optional[str]:
        normalized = file_path.replace("\\", "/")
        if normalized in keys:
            return normalized
        best = None
        for key in keys:
            if normalized.endswith("/" + key) and (best is None or len(key) > len(best)):
                best = key
        return best

    def get_file_summary(self, file_path: str) -> Optional[Dict]:
        """Get a human-readable summary of git risk for a file."""
        self.analyze()
        metrics = self._find_metrics(file_path)
        if not metrics:
            return None

        return {
            "total_commits": metrics.change_count,
            "unique_authors": metrics.unique_authors,
            "authors": metrics.author_names,
            "days_since_last_change": metrics.days_since_last_change,
            "recent_change_ratio": round(metrics.recent_change_ratio, 2),
            "change_frequency_risk": round(self.get_change_frequency_risk(file_path), 2),
            "bus_factor_risk": round(self.get_bus_factor_risk(file_path), 2),
        }

    def _find_metrics(self, file_path: str) -> Optional[FileRiskMetrics]:
        """Find metrics for a file. Git paths are repo-relative; entity paths are often absolute,
        so match on a whole path-segment suffix. (The old basename fallback was removed: it gave
        every __init__.py the history of whichever __init__.py came first.)"""
        normalized = file_path.replace("\\", "/")
        if normalized in self._file_metrics:
            return self._file_metrics[normalized]
        best = None
        for key, metrics in self._file_metrics.items():
            if normalized.endswith("/" + key) or key.endswith("/" + normalized):
                if best is None or len(key) > len(best[0]):
                    best = (key, metrics)
        return best[1] if best else None


# ─────────────────────────────────────────────
# Module-level cache
# ─────────────────────────────────────────────

_cached_analyzers: Dict[str, GitRiskAnalyzer] = {}


def get_git_risk_analyzer(repo_path: str) -> GitRiskAnalyzer:
    """
    Get or create a cached GitRiskAnalyzer for a repo.
    
    Results are cached so the first call scans git history,
    and all subsequent calls are instant lookups.
    """
    abs_path = os.path.abspath(repo_path)
    if abs_path not in _cached_analyzers:
        analyzer = GitRiskAnalyzer(abs_path)
        analyzer.analyze()
        _cached_analyzers[abs_path] = analyzer
    return _cached_analyzers[abs_path]
