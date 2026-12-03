"""
Source-code snippets for retrieval documents.

The search index used to hold only a description of each entity (signature, docstring, parameter
names, called names). Questions about behaviour ("why does X raise when Y") are answered by the
code itself, so the body is now appended, truncated to keep embeddings within the model window.

Controlled by SYNAPSE_INDEX_CODE (default on; "0" restores description-only documents).
See docs/eval/retrieval.md for the measurement.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Dict, List, Optional

MAX_LINES = int(os.environ.get("SYNAPSE_CODE_MAX_LINES", "60"))
MAX_CHARS = int(os.environ.get("SYNAPSE_CODE_MAX_CHARS", "2000"))


def code_enabled() -> bool:
    return os.environ.get("SYNAPSE_INDEX_CODE", "1").lower() not in ("0", "false", "no")


@lru_cache(maxsize=512)
def _lines(path: str) -> Optional[List[str]]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def code_snippet(node: Dict, max_lines: int = MAX_LINES, max_chars: int = MAX_CHARS) -> str:
    """Body of the entity from its file and line range ('' when unavailable)."""
    if node.get("source"):
        text = str(node["source"])
    else:
        rng = node.get("range")
        path = node.get("file")
        if not path or not isinstance(rng, (list, tuple)) or len(rng) != 2:
            return ""
        lines = _lines(os.path.abspath(path))
        if not lines:
            return ""
        start, end = max(1, int(rng[0])), int(rng[1])
        text = "\n".join(lines[start - 1:min(end, start - 1 + max_lines)])
    return text[:max_chars]


def clear_cache() -> None:
    _lines.cache_clear()
