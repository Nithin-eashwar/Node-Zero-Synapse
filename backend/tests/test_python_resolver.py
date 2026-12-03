"""Typed (import/type-aware) Python call resolution on the fixture repo."""
import textwrap
from pathlib import Path

from backend.graph.code_graph import build_dependency_graph
from backend.graph.relationships import RelationType
from backend.parsing.parser import get_all_entities, scan_repository

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_repo"


def _edges(entities, resolver):
    g = build_dependency_graph(entities, resolver=resolver)
    short = lambda uid: uid.replace("\\", "/").split("/app/", 1)[-1]  # noqa: E731
    return {(short(r.source), short(r.target)) for r in g.relationships if r.rel_type == RelationType.CALLS}


def _fixture_entities():
    return get_all_entities(scan_repository(str(FIXTURE), verbose=False))


def test_typed_resolves_imports_instantiation_and_methods():
    edges = _edges(_fixture_entities(), "typed")
    assert ("api/server.py:handle_order", "core/service.py:OrderService") in edges       # imported class
    assert ("api/server.py:handle_order", "core/service.py:OrderService.place") in edges  # svc = OrderService()
    assert ("core/service.py:OrderService.place", "util/helpers.py:validate") in edges    # from-import
    assert ("core/service.py:OrderService.place", "core/models.py:Order.save") in edges   # order = Order(...)
    assert ("core/models.py:Order.save", "core/models.py:persist") in edges               # same module
    assert ("util/helpers.py:validate", "util/helpers.py:normalize") in edges


def test_typed_strict_never_links_builtin_method_on_unknown_receiver(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "graph.py").write_text(textwrap.dedent('''
        class Graph:
            def add(self, x):
                return x
    '''))
    (pkg / "use.py").write_text(textwrap.dedent('''
        def collect(items):
            seen = set()
            for i in items:
                seen.add(i)          # a set, not Graph.add
            return seen
    '''))
    entities = get_all_entities(scan_repository(str(tmp_path), verbose=False))
    for resolver in ("typed", "typed-strict"):
        edges = _edges(entities, resolver)
        assert not any(dst.endswith("Graph.add") for _src, dst in edges), resolver
    # the original name-matching resolver does link it (this is the false positive being fixed)
    legacy = _edges(entities, "legacy")
    assert any(dst.endswith("Graph.add") for _src, dst in legacy)


def test_annotations_and_container_elements(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "models.py").write_text(textwrap.dedent('''
        from typing import List, Optional

        class Item:
            def to_dict(self):
                return {}

        class Other:
            def to_dict(self):
                return {}

        class Basket:
            items: List[Item]

            def dump(self):
                return [i.to_dict() for i in self.items]

        def render(item: Optional[Item]):
            return item.to_dict()
    '''))
    entities = get_all_entities(scan_repository(str(tmp_path), verbose=False))
    edges = _edges(entities, "typed-strict")
    assert any(s.endswith("Basket.dump") and d.endswith("Item.to_dict") for s, d in edges)
    assert any(s.endswith("render") and d.endswith("Item.to_dict") for s, d in edges)
    assert not any(d.endswith("Other.to_dict") for _s, d in edges)
