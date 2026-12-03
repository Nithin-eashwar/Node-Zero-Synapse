# Call-graph accuracy (P1)

Script: `scripts/eval/callgraph_accuracy.py`. Raw results: `scripts/results/callgraph_*.json`.

**Reference:** jedi static analysis resolves every call site inside a function to its definition.
Only in-repo targets count (stdlib and third-party calls are excluded on both sides).
Edges are deduplicated at entity level (caller entity -> callee entity), and callers are attributed
to the innermost Synapse entity containing the call, so only *resolution* is compared.

**Corpora:** Synapse `backend/` (the resolver was developed while inspecting its misses, so treat it as
the dev set) and three untouched external repos: flask @49943b5a, requests @3c7baaa0, click @08b803c (`src/` only).

| Repo | Resolver | Precision | Recall | F1 | Edges predicted | Reference edges |
|---|---|---|---|---|---|---|
| synapse | scoped | 0.925 | 0.918 | 0.921 | 519 | 523 |
| synapse | typed | 0.994 | 0.947 | 0.970 | 498 | 523 |
| synapse | typed-strict | 1.000 | 0.923 | 0.960 | 483 | 523 |
| flask | legacy | 0.654 | 0.900 | 0.758 | 263 | 191 |
| flask | scoped | 0.772 | 0.833 | 0.801 | 206 | 191 |
| flask | typed | 0.972 | 0.921 | 0.946 | 181 | 191 |
| flask | typed-strict | 0.988 | 0.853 | 0.916 | 165 | 191 |
| requests | legacy | 0.720 | 0.900 | 0.800 | 286 | 229 |
| requests | scoped | 0.921 | 0.860 | 0.889 | 214 | 229 |
| requests | typed | 0.987 | 0.983 | 0.985 | 228 | 229 |
| requests | typed-strict | 1.000 | 0.978 | 0.989 | 224 | 229 |
| click | legacy | 0.764 | 0.862 | 0.810 | 563 | 499 |
| click | scoped | 0.937 | 0.800 | 0.863 | 426 | 499 |
| click | typed | 0.983 | 0.922 | 0.951 | 468 | 499 |
| click | typed-strict | 0.998 | 0.882 | 0.936 | 441 | 499 |

Resolvers:
- **legacy**: original Synapse behaviour, link a call to the first entity with the same name.
- **scoped**: self/cls methods, same-file names, qualifier-matched names, unique names; ambiguous calls dropped.
- **typed** (default): reads the source with `ast`; follows imports (incl. function-local and relative),
  annotations (Optional/Union/containers), `self.x = Foo()`, module globals, return types, base classes, super().
  Unknown receivers fall back to a unique repo-wide method name unless the name is a common builtin method.
- **typed-strict**: typed without the fallback.

Caveats:
- jedi is a strong static resolver, not ground truth. Samples of typed "false positives" were real calls through
  untyped parameters that jedi itself could not resolve, so precision here is a lower bound.
- Dynamic dispatch (e.g. flask's `current_app` proxy) is invisible to both.
- Python only. The Java and C++ parsers are not measured.
