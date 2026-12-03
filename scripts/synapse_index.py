"""
Headless indexer: parse any repository into a Synapse graph without starting the API.

  python scripts/synapse_index.py <repo_path> [--out graph.json] [--include-tests] [--stats]

Writes the entity list (the same format the API loads via SYNAPSE_GRAPH_FILE) and prints
graph and call-resolution statistics. Used by the evaluation scripts on external repos.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.parsing.parser import scan_repository, get_all_entities  # noqa: E402
from backend.graph.code_graph import build_dependency_graph  # noqa: E402


def index_repo(repo: str, include_tests: bool = False):
    t0 = time.time()
    entities = get_all_entities(scan_repository(repo, include_tests=include_tests, verbose=False))
    t_parse = time.time() - t0
    graph = build_dependency_graph(entities)
    stats = {
        "repo": str(Path(repo).resolve()),
        "entities": len(entities),
        "functions": sum(1 for e in entities if e.get("type") == "function"),
        "classes": sum(1 for e in entities if e.get("type") == "class"),
        "files": len({e.get("file") for e in entities}),
        "nodes": graph.store.number_of_nodes(),
        "edges": graph.store.number_of_edges(),
        "call_resolution": getattr(graph, "resolution_stats", None),
        "parse_seconds": round(t_parse, 2),
        "total_seconds": round(time.time() - t0, 2),
    }
    return entities, graph, stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo")
    ap.add_argument("--out", help="write entity JSON here")
    ap.add_argument("--include-tests", action="store_true")
    args = ap.parse_args()
    entities, _graph, stats = index_repo(args.repo, args.include_tests)
    if args.out:
        Path(args.out).write_text(json.dumps(entities), encoding="utf-8")
        stats["out"] = str(Path(args.out).resolve())
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
