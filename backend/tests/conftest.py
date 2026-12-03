"""
Shared test setup. Runs before any test module is imported, so the API app
starts against a small, known fixture repo instead of whatever repo was last uploaded.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURE_REPO = Path(__file__).resolve().parent / "fixtures" / "sample_repo"

os.environ.setdefault("SYNAPSE_DISABLE_AI", "1")
os.environ["SYNAPSE_GIT_RISK_WARMUP"] = "0"


def _build_fixture_graph() -> str:
    from backend.parsing.parser import scan_repository, get_all_entities

    entities = get_all_entities(scan_repository(str(FIXTURE_REPO)))
    out = Path(tempfile.mkdtemp(prefix="synapse_test_")) / "repo_graph.json"
    out.write_text(json.dumps(entities), encoding="utf-8")
    return str(out)


os.environ["SYNAPSE_GRAPH_FILE"] = _build_fixture_graph()
