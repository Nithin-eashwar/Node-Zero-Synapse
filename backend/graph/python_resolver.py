"""
Type- and import-aware call resolution for Python.

The name-based resolvers only see call strings like "report.to_dict". This pass reads the
source with `ast` and works out what the receiver *is* before choosing a target:

  * imports            from x.y import Foo / import x.y as z / relative imports, re-exports
  * annotations        def f(r: Report), x: Optional[Report], -> Report
  * assignments        x = Report(...), self.store = Store(...), self.store = store (annotated param)
  * return types       x = make_report()  where  def make_report() -> Report
  * class hierarchy    method lookup walks repo base classes; super().m() starts at the bases

When the receiver's type cannot be inferred the call is left unresolved rather than guessed
(optionally falling back to a conservative unique-name rule, see `fallback`).

Output: (caller_uid, callee_uid, confidence, kind) tuples. Python only; other languages keep
using the name-based resolver.
"""
from __future__ import annotations

import ast
import os
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

# Method names that builtin types also have. A call like `items.add(x)` on an unknown receiver is
# far more likely to be a set/list/dict method than the repo's own `add`, so the unique-name
# fallback never fires for these.
BUILTIN_METHOD_NAMES = {
    "add", "append", "extend", "insert", "remove", "pop", "clear", "copy", "update", "get", "items",
    "keys", "values", "setdefault", "sort", "reverse", "index", "count", "split", "join", "strip",
    "replace", "format", "startswith", "endswith", "lower", "upper", "encode", "decode", "read",
    "write", "close", "open", "find", "search", "match", "send", "run", "start", "stop", "put",
    "discard", "union", "intersection", "difference", "issubset", "exists", "resolve", "load",
    "dump", "loads", "dumps", "to_dict", "dict", "json", "parse", "next", "filter", "map", "set",
}

_WRAPPERS = {"Optional", "Type", "type", "Final", "ClassVar", "Annotated", "Awaitable", "Coroutine"}
_CONTAINERS = {"List", "list", "Sequence", "Iterable", "Iterator", "Set", "set", "FrozenSet", "frozenset",
               "Collection", "MutableSequence", "Deque", "deque", "Generator", "AbstractSet", "Tuple", "tuple"}

ClassRef = Tuple[str, str]  # (normalised file, class qualname)


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


class _Module:
    def __init__(self, path: str, tree: ast.Module, dotted: str, is_pkg: bool):
        self.path = path
        self.tree = tree
        self.dotted = dotted
        self.is_pkg = is_pkg
        self.imports: Dict[str, Tuple[str, Optional[str]]] = {}  # local -> (module, attr|None)
        self.defs: Set[str] = set()


class PythonCallResolver:
    def __init__(self, entities: List[Dict], fallback: bool = True):
        self.fallback = fallback
        self.entities = [e for e in entities if str(e.get("file", "")).endswith(".py")]
        self.stats = defaultdict(int)
        # entity lookups
        self.uid_by_qual: Dict[Tuple[str, str], str] = {}
        self.class_bases: Dict[ClassRef, List[str]] = {}
        self.by_name: Dict[str, List[Dict]] = defaultdict(list)
        self.ranges: Dict[str, List[Tuple[int, int, Dict]]] = defaultdict(list)
        for e in self.entities:
            f = _norm(e["file"])
            name = e.get("name")
            if not name:
                continue
            qual = f"{e['parent_class']}.{name}" if e.get("parent_class") and e.get("type") == "function" else name
            self.uid_by_qual.setdefault((f, qual), e.get("unique_id"))
            self.by_name[name].append(e)
            if e.get("type") == "class":
                self.class_bases[(f, name)] = list(e.get("bases") or [])
            rng = e.get("range")
            if isinstance(rng, (list, tuple)) and len(rng) == 2 and e.get("type") == "function":
                self.ranges[f].append((rng[0], rng[1], e))
        for lst in self.ranges.values():
            lst.sort(key=lambda t: t[1] - t[0])
        self.modules: Dict[str, _Module] = {}
        self.module_by_dotted: Dict[str, str] = {}
        self._load_modules({_norm(e["file"]) for e in self.entities})
        self._attr_types: Dict[ClassRef, Dict[str, ClassRef]] = {}
        self._attr_elem_types: Dict[ClassRef, Dict[str, ClassRef]] = {}
        self._global_types: Dict[str, Dict[str, ClassRef]] = {}
        self._local_imports: Dict[str, Tuple[str, Optional[str]]] = {}  # set per function
        self._local_elems: Dict[str, ClassRef] = {}
        self._walk_cache: Dict[int, list] = {}
        self._func_nodes: Dict[Tuple[str, str], ast.AST] = {}
        for m in self.modules.values():
            self._index_defs(m)
        for m in self.modules.values():
            self._collect_attr_types(m)

    def _walk(self, node) -> list:
        """ast.walk(node) as a list, computed once per function node (the resolver used to walk
        each function 3-4 times; this was ~2/3 of graph build time on large repos)."""
        key = id(node)
        nodes = self._walk_cache.get(key)
        if nodes is None:
            nodes = list(ast.walk(node))
            self._walk_cache[key] = nodes
        return nodes

    # ------------------------------------------------------------------ modules / imports
    def _load_modules(self, files: Iterable[str]):
        files = sorted(files)
        for f in files:
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
            except Exception:
                continue
            parts = f.replace("\\", "/").split("/")
            is_pkg = parts[-1] == "__init__.py"
            stem_parts = parts[:-1] if is_pkg else parts[:-1] + [parts[-1][:-3]]
            # register every suffix as a possible dotted name: a/b/c.py -> c, b.c, a.b.c ...
            dotted_full = ".".join(stem_parts)
            mod = _Module(f, tree, dotted_full, is_pkg)
            self.modules[f] = mod
            for i in range(len(stem_parts)):
                key = ".".join(stem_parts[i:]).lower()
                # prefer the shortest path for a given suffix only if unique; collisions -> keep first
                self.module_by_dotted.setdefault(key, f)
        for mod in self.modules.values():
            self._collect_imports(mod)

    def _find_module(self, dotted: str) -> Optional[str]:
        return self.module_by_dotted.get(dotted.lower()) if dotted else None

    def _abs_module(self, mod: _Module, level: int, name: Optional[str]) -> str:
        if level == 0:
            return name or ""
        base = mod.dotted.split(".")
        if not mod.is_pkg:
            base = base[:-1]
        if level > 1:
            base = base[: len(base) - (level - 1)]
        return ".".join(base + ([name] if name else []))

    def _collect_imports(self, mod: _Module):
        for node in mod.tree.body if isinstance(mod.tree, ast.Module) else []:
            for n in ([node] if not isinstance(node, (ast.If, ast.Try)) else list(ast.walk(node))):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        if a.asname:
                            mod.imports[a.asname] = (a.name, None)
                        else:
                            mod.imports[a.name.split(".")[0]] = (a.name.split(".")[0], None)
                elif isinstance(n, ast.ImportFrom):
                    src = self._abs_module(mod, n.level or 0, n.module)
                    for a in n.names:
                        mod.imports[a.asname or a.name] = (src, a.name)

    def _index_defs(self, mod: _Module):
        f = mod.path
        for node in mod.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                mod.defs.add(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._func_nodes[(f, node.name)] = node
            elif isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self._func_nodes[(f, f"{node.name}.{sub.name}")] = sub

    # ------------------------------------------------------------------ symbol resolution
    def resolve_global(self, file: str, name: str, depth: int = 0):
        """-> ('class', ClassRef) | ('func', (file, qual)) | ('module', file) | None"""
        if depth > 4:
            return None
        mod = self.modules.get(file)
        if mod is None:
            return None
        if (file, name) in self.class_bases:
            return ("class", (file, name))
        if (file, name) in self.uid_by_qual and name in mod.defs:
            return ("func", (file, name))
        imports = mod.imports
        if depth == 0 and self._local_imports and name in self._local_imports:
            imports = self._local_imports
        if name in imports:
            src, attr = imports[name]
            if attr is None:
                mf = self._find_module(src)
                return ("module", mf) if mf else None
            sub = self._find_module(f"{src}.{attr}")  # from pkg import submodule
            mf = self._find_module(src)
            if mf and mf != file:
                hit = self.resolve_global(mf, attr, depth + 1)
                if hit:
                    return hit
            if sub:
                return ("module", sub)
        return None

    def _module_attr(self, mfile: str, attr: str):
        hit = self.resolve_global(mfile, attr)
        if hit:
            return hit
        mod = self.modules.get(mfile)
        if mod is not None:  # package attribute that is a submodule: pkg.sub
            sub = self._find_module(f"{mod.dotted}.{attr}")
            if sub:
                return ("module", sub)
        return None

    # ------------------------------------------------------------------ types
    def _type_from_annotation(self, file: str, ann) -> Optional[ClassRef]:
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(ann, ast.Subscript):
            outer = ann.value.attr if isinstance(ann.value, ast.Attribute) else getattr(ann.value, "id", "")
            if outer in _WRAPPERS:
                inner = ann.slice
                if isinstance(inner, ast.Tuple) and inner.elts:
                    inner = inner.elts[0]
                return self._type_from_annotation(file, inner)
            if outer == "Union":
                inner = ann.slice
                elts = inner.elts if isinstance(inner, ast.Tuple) else [inner]
                types = {self._type_from_annotation(file, e) for e in elts}
                types.discard(None)
                return types.pop() if len(types) == 1 else None
            return None
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):  # X | None
            types = {self._type_from_annotation(file, ann.left), self._type_from_annotation(file, ann.right)}
            types.discard(None)
            return types.pop() if len(types) == 1 else None
        hit = self._resolve_expr_symbol(file, ann)
        return hit[1] if hit and hit[0] == "class" else None

    def _resolve_expr_symbol(self, file: str, expr):
        """Resolve a Name / dotted Attribute chain at module scope."""
        if isinstance(expr, ast.Name):
            return self.resolve_global(file, expr.id)
        if isinstance(expr, ast.Attribute):
            base = self._resolve_expr_symbol(file, expr.value)
            if base and base[0] == "module":
                return self._module_attr(base[1], expr.attr)
            if base and base[0] == "class":
                return ("method_of", base[1], expr.attr)
        return None

    def _elem_type(self, file: str, ann) -> Optional[ClassRef]:
        """Element type of a container annotation: List[X] / Iterable[X] / Tuple[X, ...] -> X."""
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return None
        if not isinstance(ann, ast.Subscript):
            return None
        outer = ann.value.attr if isinstance(ann.value, ast.Attribute) else getattr(ann.value, "id", "")
        if outer in _WRAPPERS:
            inner = ann.slice
            return self._elem_type(file, inner.elts[0] if isinstance(inner, ast.Tuple) and inner.elts else inner)
        if outer in _CONTAINERS:
            inner = ann.slice
            if isinstance(inner, ast.Tuple):
                elts = [e for e in inner.elts if not (isinstance(e, ast.Constant) and e.value is Ellipsis)]
                types = {self._type_from_annotation(file, e) for e in elts}
                types.discard(None)
                return types.pop() if len(types) == 1 else None
            return self._type_from_annotation(file, inner)
        return None

    def _return_type(self, target) -> Optional[ClassRef]:
        if not target:
            return None
        if target[0] == "class":
            return target[1]
        if target[0] == "func":
            node = self._func_nodes.get(target[1])
            if node is not None:
                return self._type_from_annotation(target[1][0], node.returns)
        return None

    def _collect_attr_types(self, mod: _Module):
        f = mod.path
        # module-level variables: x = Foo() / x: Optional[Foo] = None
        gtypes: Dict[str, ClassRef] = {}
        for stmt in mod.tree.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                t = self._type_from_annotation(f, stmt.annotation)
                if t:
                    gtypes[stmt.target.id] = t
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                t = self._infer_simple(f, stmt.value, {})
                if t:
                    gtypes.setdefault(stmt.targets[0].id, t)
        self._global_types[f] = gtypes
        for cls in [n for n in mod.tree.body if isinstance(n, ast.ClassDef)]:
            ref = (f, cls.name)
            types: Dict[str, ClassRef] = {}
            elems: Dict[str, ClassRef] = {}
            for stmt in cls.body:  # class-level annotations (dataclasses, attrs)
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    t = self._type_from_annotation(f, stmt.annotation)
                    if t:
                        types[stmt.target.id] = t
                    et = self._elem_type(f, stmt.annotation)
                    if et:
                        elems[stmt.target.id] = et
            for meth in [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                params = self._param_types(f, meth)
                for node in self._walk(meth):
                    tgt, val, ann = None, None, None
                    if isinstance(node, ast.Assign) and len(node.targets) == 1:
                        tgt, val = node.targets[0], node.value
                    elif isinstance(node, ast.AnnAssign):
                        tgt, val, ann = node.target, node.value, node.annotation
                    if not (isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id == "self"):
                        continue
                    t = self._type_from_annotation(f, ann) if ann is not None else None
                    if t is None and val is not None:
                        t = self._infer_simple(f, val, params)
                    if t:
                        types.setdefault(tgt.attr, t)
                    if ann is not None:
                        et = self._elem_type(f, ann)
                        if et:
                            elems.setdefault(tgt.attr, et)
            self._attr_types[ref] = types
            self._attr_elem_types[ref] = elems

    def _param_types(self, file: str, fn) -> Dict[str, ClassRef]:
        out = {}
        a = fn.args
        for arg in a.posonlyargs + a.args + a.kwonlyargs:
            t = self._type_from_annotation(file, arg.annotation)
            if t:
                out[arg.arg] = t
        return out

    def _infer_simple(self, file: str, val, local: Dict[str, ClassRef]) -> Optional[ClassRef]:
        if isinstance(val, ast.Name) and val.id in local:
            return local[val.id]
        if isinstance(val, ast.Call):
            return self._return_type(self._resolve_expr_symbol(file, val.func))
        if isinstance(val, ast.BoolOp):  # x = a or Default()
            for v in val.values:
                t = self._infer_simple(file, v, local)
                if t:
                    return t
        return None

    def _bases(self, ref: ClassRef) -> List[ClassRef]:
        out = []
        for b in self.class_bases.get(ref, []):
            expr = None
            try:
                expr = ast.parse(b, mode="eval").body
            except SyntaxError:
                continue
            hit = self._resolve_expr_symbol(ref[0], expr)
            if hit and hit[0] == "class":
                out.append(hit[1])
        return out

    def find_method(self, ref: ClassRef, name: str, skip_self: bool = False) -> Optional[str]:
        seen, queue = set(), ([b for b in self._bases(ref)] if skip_self else [ref])
        while queue:
            c = queue.pop(0)
            if c in seen:
                continue
            seen.add(c)
            uid = self.uid_by_qual.get((c[0], f"{c[1]}.{name}"))
            if uid:
                return uid
            queue.extend(self._bases(c))
        return None

    # ------------------------------------------------------------------ per-function pass
    def _caller(self, file: str, line: int) -> Optional[Dict]:
        for start, end, e in self.ranges.get(file, []):
            if start <= line <= end:
                return e
        return None

    def _iter_elem(self, file, it, local, cls) -> Optional[ClassRef]:
        """Element type of an iterable expression, from annotations of params/attributes."""
        if isinstance(it, ast.Name) and it.id in self._local_elems:
            return self._local_elems[it.id]
        if isinstance(it, ast.Attribute) and isinstance(it.value, ast.Name) and it.value.id == "self" and cls:
            for c in [cls] + self._bases(cls):
                t = self._attr_elem_types.get(c, {}).get(it.attr)
                if t:
                    return t
        if isinstance(it, ast.Call):  # for x in make_items() -> List[X]
            tgt = self._call_target(file, it, local, cls)
            if tgt and tgt[0] == "func":
                node = self._func_nodes.get(tgt[1])
                if node is not None:
                    return self._elem_type(tgt[1][0], getattr(node, "returns", None))
        return None

    def _local_types(self, file: str, fn, cls: Optional[ClassRef]) -> Dict[str, ClassRef]:
        # imports inside the function body (common for lazy imports)
        self._local_imports = {}
        mod = self.modules.get(file)
        for node in self._walk(fn):
            if isinstance(node, ast.Import):
                for a in node.names:
                    key = a.asname or a.name.split(".")[0]
                    self._local_imports[key] = (a.name if a.asname else a.name.split(".")[0], None)
            elif isinstance(node, ast.ImportFrom) and mod is not None:
                src = self._abs_module(mod, node.level or 0, node.module)
                for a in node.names:
                    self._local_imports[a.asname or a.name] = (src, a.name)
        local = dict(self._global_types.get(file, {}))
        local.update(self._param_types(file, fn))
        self._local_elems = {}
        a = fn.args
        for arg in a.posonlyargs + a.args + a.kwonlyargs:
            et = self._elem_type(file, arg.annotation)
            if et:
                self._local_elems[arg.arg] = et
        conflicts: Set[str] = set()
        for node in self._walk(fn):
            if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)) and isinstance(node.target, ast.Name):
                et = self._iter_elem(file, node.iter, local, cls)
                if et:
                    if node.target.id in local and local[node.target.id] != et:
                        conflicts.add(node.target.id)
                    local[node.target.id] = et
                continue
            tgt, val, ann = None, None, None
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                tgt, val = node.targets[0].id, node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                tgt, val, ann = node.target.id, node.value, node.annotation
            elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
                tgt, val = node.optional_vars.id, node.context_expr
            if tgt is None:
                continue
            t = self._type_from_annotation(file, ann) if ann is not None else None
            if t is None and val is not None:
                t = self._infer_receiver(file, val, local, cls)
            if ann is not None:
                et = self._elem_type(file, ann)
                if et:
                    self._local_elems[tgt] = et
            if t is None:
                continue
            if tgt in local and local[tgt] != t:
                conflicts.add(tgt)
            local[tgt] = t
        for c in conflicts:  # flow-insensitive: a name bound to two types is unknown
            local.pop(c, None)
        return local

    def _infer_receiver(self, file, expr, local, cls) -> Optional[ClassRef]:
        if isinstance(expr, ast.Name):
            if expr.id in ("self", "cls") and cls:
                return cls
            if expr.id in local:
                return local[expr.id]
            return None
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id == "self" and cls:
            for c in [cls] + self._bases(cls):
                t = self._attr_types.get(c, {}).get(expr.attr)
                if t:
                    return t
            return None
        if isinstance(expr, ast.Call):
            return self._return_type(self._call_target(file, expr, local, cls))
        return None

    def _call_target(self, file, call: ast.Call, local, cls):
        f = call.func
        if isinstance(f, ast.Name):
            if f.id in local and f.id not in self._local_imports:
                return None  # calling a local variable (callable object) - unknown
            return self.resolve_global(file, f.id)
        if not isinstance(f, ast.Attribute):
            return None
        # super().m()
        if isinstance(f.value, ast.Call) and isinstance(f.value.func, ast.Name) and f.value.func.id == "super" and cls:
            uid = self.find_method(cls, f.attr, skip_self=True)
            return ("uid", uid) if uid else None
        sym = None
        if isinstance(f.value, (ast.Name, ast.Attribute)) and not (
                isinstance(f.value, ast.Name) and (f.value.id in local or f.value.id in ("self", "cls"))):
            sym = self._resolve_expr_symbol(file, f.value)
        if sym and sym[0] == "module":
            return self._module_attr(sym[1], f.attr)
        if sym and sym[0] == "class":  # Class.method(...) / Class.staticmethod()
            uid = self.find_method(sym[1], f.attr)
            return ("uid", uid) if uid else None
        recv = self._infer_receiver(file, f.value, local, cls)
        if recv:
            uid = self.find_method(recv, f.attr)
            return ("uid", uid) if uid else ("known_type_miss", None)
        return None

    def _to_uid(self, target) -> Optional[str]:
        if not target:
            return None
        if target[0] == "uid":
            return target[1]
        if target[0] == "class":
            return self.uid_by_qual.get(target[1])
        if target[0] == "func":
            return self.uid_by_qual.get(target[1])
        return None

    def _fallback(self, call: ast.Call, caller: Dict) -> Optional[str]:
        """Conservative: a method name unique in the repo and not a common builtin-method name."""
        f = call.func
        name = f.attr if isinstance(f, ast.Attribute) else None
        if not name or name in BUILTIN_METHOD_NAMES or name.startswith("__"):
            return None
        cands = [e for e in self.by_name.get(name, []) if e.get("type") == "function"]
        return cands[0].get("unique_id") if len(cands) == 1 else None

    def resolve_all(self) -> List[Tuple[str, str, float, str]]:
        edges = []
        for f, mod in self.modules.items():
            for top in mod.tree.body:
                if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self._resolve_fn(f, top, None, edges)
                elif isinstance(top, ast.ClassDef):
                    ref = (f, top.name)
                    for sub in top.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            self._resolve_fn(f, sub, ref, edges)
        return edges

    def _resolve_fn(self, file, fn, cls, edges):
        local = self._local_types(file, fn, cls)
        try:
            return self._resolve_calls(file, fn, cls, edges, local)
        finally:
            self._local_imports = {}
            self._local_elems = {}

    def _resolve_calls(self, file, fn, cls, edges, local):
        for node in self._walk(fn):
            if not isinstance(node, ast.Call):
                continue
            caller = self._caller(file, node.lineno)
            if caller is None:
                continue
            self.stats["call_sites"] += 1
            target = self._call_target(file, node, local, cls)
            uid = self._to_uid(target)
            if uid:
                self.stats["typed"] += 1
                if uid != caller.get("unique_id"):
                    edges.append((caller["unique_id"], uid, 1.0, "typed"))
                continue
            if target and target[0] == "known_type_miss":
                self.stats["known_type_external_method"] += 1
                continue
            if target and target[0] == "module":
                continue
            if self.fallback:
                uid = self._fallback(node, caller)
                if uid:
                    self.stats["fallback_unique_name"] += 1
                    if uid != caller.get("unique_id"):
                        edges.append((caller["unique_id"], uid, 0.6, "unique_name"))
                    continue
            self.stats["unresolved"] += 1
        return edges


def resolve_python_calls(entities: List[Dict], fallback: bool = True):
    """-> (edges, stats, handled_files). Files whose source could not be read or parsed are not in
    handled_files; the caller should resolve those entities with the name-based resolver."""
    r = PythonCallResolver(entities, fallback=fallback)
    return r.resolve_all(), dict(r.stats), set(r.modules)
