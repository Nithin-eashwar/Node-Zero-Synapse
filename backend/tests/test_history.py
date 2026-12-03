"""Git history layer: rename following, as-of cut (no future leak), co-change, blast-radius wiring."""
import os
import subprocess
from pathlib import Path

import pytest

from backend.git.git_risk_analyzer import GitRiskAnalyzer
from backend.git.history import GitHistory, load_commits, map_to_snapshot
from backend.graph.code_graph import build_dependency_graph
from backend.parsing.parser import get_all_entities, scan_repository

BASE = 1_700_000_000  # fixed timestamps so the test is deterministic


def _git(repo, *args, t=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@x", GIT_COMMITTER_NAME="a",
               GIT_COMMITTER_EMAIL="a@x")
    if t is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{t} +0000"
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _commit(repo, files, msg, t):
    for name, body in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg, t=t)


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _commit(r, {"pkg/core.py": "def run():\n    return helper()\n\ndef helper():\n    return 1\n",
                "pkg/util.py": "def u():\n    return 0\n"}, "init", BASE)
    _commit(r, {"pkg/core.py": "def run():\n    return helper() + 1\n\ndef helper():\n    return 1\n",
                "tests/test_core.py": "def test_run():\n    assert True\n"}, "add test", BASE + 100)
    _commit(r, {"pkg/core.py": "def run():\n    return helper() + 2\n\ndef helper():\n    return 1\n",
                "tests/test_core.py": "def test_run():\n    assert 1\n"}, "fix bug in run", BASE + 200)
    # rename pkg/util.py -> pkg/utils.py
    _git(r, "mv", "pkg/util.py", "pkg/utils.py")
    _git(r, "commit", "-q", "-m", "rename util", t=BASE + 300)
    _commit(r, {"pkg/utils.py": "def u():\n    return 2\n", "pkg/core.py": "def run():\n    return helper() + 3\n\ndef helper():\n    return 1\n"},
            "touch utils", BASE + 400)
    return r


def test_renames_are_followed(repo):
    h = GitHistory(load_commits(str(repo)))
    assert h.change_count["pkg/utils.py"] == 3          # init + rename + touch, all under the new name
    assert "pkg/util.py" not in h.change_count


def test_as_of_cut_ignores_later_commits(repo):
    h = GitHistory(load_commits(str(repo), until=BASE + 250), as_of=BASE + 250)
    assert h.change_count["pkg/core.py"] == 3
    assert "pkg/utils.py" not in h.change_count          # renamed only after the cut
    assert h.bugfix_count["pkg/core.py"] == 1


def test_cochange_confidence(repo):
    h = GitHistory(load_commits(str(repo)))
    partners = {f: (round(c, 2), n) for f, c, n in h.cochanged_with("pkg/core.py", min_support=1)}
    assert partners["tests/test_core.py"] == (round(2 / 4, 2), 2)   # 2 of core's 4 multi-file commits


def test_map_to_snapshot(repo):
    later = load_commits(str(repo), since=BASE + 250, follow_renames=False)
    map_to_snapshot(later)
    touched = {f for c in later for f in c.files}
    assert "pkg/util.py" in touched and "pkg/utils.py" not in touched


def test_blast_radius_reports_likely_cochanges(repo):
    ents = get_all_entities(scan_repository(str(repo), include_tests=True, verbose=False))
    g = build_dependency_graph(ents)
    analyzer = GitRiskAnalyzer(str(repo))
    run_uid = next(e["unique_id"] for e in ents if e.get("name") == "run")
    out = g.calculate_blast_radius(run_uid, git_risk_analyzer=analyzer).to_dict()
    files = {c["file"]: c for c in out["likely_cochanges"]}
    assert "tests/test_core.py" in files
    assert files["tests/test_core.py"]["in_call_graph"] is False   # coupling the call graph cannot see
