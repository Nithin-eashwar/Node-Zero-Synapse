"""
Risk, split into two things that answer different questions (see docs/eval/risk_score.md).

1. Bug likelihood: how likely this function is to need a bug fix, relative to the rest of the repo.
   Evaluated on flask/requests/click history (3571 function-snapshots, strict time split):
   function size ranked future bug-fix locations best (leave-one-repo-out AUC 0.69 / 0.74 / 0.81),
   and nothing we tried added to it: complexity, centrality, file churn and per-function edit/fix
   history were all absorbed by size. The previous 6-factor weighted score scored 0.66 / 0.64 / 0.71.
   So the score is the function's size percentile within its repo. It is a ranking, not a
   probability: "top 10% of functions" is meaningful, "0.83 chance of a bug" would not be.

2. Change warnings: facts a reviewer should know before editing (many dependents, no test reaches
   it, one owner, files that usually change with it). They are NOT added into a score: two of them
   (single owner, untested) turned out to point the wrong way as bug predictors, because the
   well-tested, many-author code is the core code that gets the most fixes. They are still real
   knowledge and safety gaps, so they are shown, just not summed.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Dict, List, Optional

VALIDATION = {
    "basis": "function size (lines of code) percentile within the repository",
    "evaluated_on": "flask, requests, click; 3571 function-snapshots; leave-one-repo-out",
    "auc_held_out": {"click": 0.690, "flask": 0.736, "requests": 0.814},
    "previous_score_auc_held_out": {"click": 0.664, "flask": 0.638, "requests": 0.708},
    "details": "docs/eval/risk_score.md",
}

# Percentile bands. Declared thresholds, not calibrated probabilities.
LEVELS = [(0.95, "CRITICAL"), (0.85, "HIGH"), (0.60, "MEDIUM"), (0.0, "LOW")]


def level_for(percentile: float) -> str:
    for threshold, name in LEVELS:
        if percentile >= threshold:
            return name
    return "LOW"


class BugLikelihoodModel:
    """Size-percentile ranking over all functions in the loaded repo."""

    def __init__(self, entities: List[Dict]):
        self.loc: Dict[str, int] = {}
        for e in entities:
            if e.get("type") != "function":
                continue
            uid = e.get("unique_id") or e.get("name")
            loc = _loc_of(e)
            if uid and loc is not None:
                self.loc[uid] = loc
        self._sorted = sorted(self.loc.values())
        # classes inherit the level of their largest method
        class_uid = {(e.get("file"), e.get("name")): (e.get("unique_id") or e.get("name"))
                     for e in entities if e.get("type") == "class"}
        self._class_methods: Dict[str, List[str]] = {}
        for e in entities:
            if e.get("type") == "function" and e.get("parent_class"):
                cu = class_uid.get((e.get("file"), e.get("parent_class")))
                uid = e.get("unique_id") or e.get("name")
                if cu and uid in self.loc:
                    self._class_methods.setdefault(cu, []).append(uid)

    def percentile(self, uid: str) -> Optional[float]:
        loc = self.loc.get(uid)
        if loc is None or not self._sorted:
            return None
        n = len(self._sorted)
        below = bisect_left(self._sorted, loc)
        ties = bisect_right(self._sorted, loc) - below
        return (below + 0.5 * ties) / n  # mid-rank percentile

    def level_of(self, uid: str) -> Optional[str]:
        """Level for a function, or for a class (its largest method). None if unknown."""
        p = self.percentile(uid)
        if p is None and uid in self._class_methods:
            p = max(self.percentile(m) or 0.0 for m in self._class_methods[uid])
        return level_for(p) if p is not None else None

    def assess(self, uid: str) -> Optional[Dict]:
        p = self.percentile(uid)
        if p is None:
            return None
        return {
            "percentile": round(p, 3),
            "level": level_for(p),
            "lines_of_code": self.loc[uid],
            "explanation": f"Larger than {round(p * 100)}% of functions in this repo; in our evaluation, "
                           f"function size was the strongest predictor of where bug fixes land.",
            "validation": VALIDATION,
        }


def _loc_of(entity: Dict) -> Optional[int]:
    cx = entity.get("complexity")
    if isinstance(cx, dict) and cx.get("lines_of_code"):
        return int(cx["lines_of_code"])
    rng = entity.get("range")
    if isinstance(rng, (list, tuple)) and len(rng) == 2 and all(isinstance(x, int) for x in rng):
        return rng[1] - rng[0] + 1
    return None


def change_warnings(*, dependents: int, tests_reaching: int, tests_indexed: bool,
                    authors: Optional[int], likely_cochanges: List[Dict],
                    centrality: float) -> List[Dict]:
    """Plain facts for a reviewer. Never combined into a number."""
    out: List[Dict] = []
    if dependents >= 10:
        out.append({"code": "many_dependents", "severity": "high" if dependents >= 30 else "medium",
                    "message": f"{dependents} functions call this directly or indirectly; a behaviour change can break them."})
    if tests_indexed and tests_reaching == 0:
        out.append({"code": "no_test_reaches", "severity": "medium",
                    "message": "No test function reaches this code through the call graph; add or locate a test before changing it."})
    if authors is not None and authors <= 1:
        out.append({"code": "single_owner", "severity": "low",
                    "message": "Only one person has changed this file; get a second reviewer who knows it."})
    hidden = [c for c in likely_cochanges if not c.get("in_call_graph") and (c.get("confidence") or 0) >= 0.3]
    if hidden:
        top = hidden[0]
        out.append({"code": "usually_changes_with", "severity": "medium",
                    "message": f"Usually changes together with {top['file']} "
                               f"({round(top['confidence'] * 100)}% of the time), which the call graph does not connect.",
                    "files": [c["file"] for c in hidden[:5]]})
    if centrality >= 0.6:
        out.append({"code": "chokepoint", "severity": "low",
                    "message": "Many call paths run through this function (high betweenness)."})
    return out
