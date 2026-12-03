"""Call resolution: qualifier-aware, ambiguity-safe (the 'three functions named charge' case)."""
from backend.graph.code_graph import build_dependency_graph


def fn(name, file, calls=(), parent=None):
    uid = f"{file}:{parent + '.' if parent else ''}{name}"
    return {"type": "function", "name": name, "unique_id": uid, "file": file,
            "parent_class": parent, "calls": list(calls)}


def edges(g):
    return {(r.source, r.target) for r in g.relationships}


DATA = [
    fn("charge", "payment.py"),
    fn("charge", "refund.py"),
    fn("charge", "wallet.py"),
    fn("checkout", "shop.py", calls=["validate", "payment.charge"]),
    fn("validate", "shop.py"),
    fn("settle", "refund.py", calls=["charge"]),             # same-file bare call
    fn("mystery", "shop.py", calls=["obj.charge"]),          # unknown receiver, 3 candidates
    fn("save", "a.py", parent="A"),
    fn("save", "b.py", parent="B"),
    fn("run", "a.py", calls=["self.save"], parent="A"),      # must hit A.save, not B.save
]


def test_qualifier_selects_the_right_charge():
    e = edges(build_dependency_graph(DATA))
    assert ("shop.py:checkout", "payment.py:charge") in e
    assert ("shop.py:checkout", "refund.py:charge") not in e
    assert ("shop.py:checkout", "wallet.py:charge") not in e


def test_same_file_bare_call_wins():
    e = edges(build_dependency_graph(DATA))
    assert ("refund.py:settle", "refund.py:charge") in e
    assert ("refund.py:settle", "payment.py:charge") not in e


def test_unknown_receiver_with_many_candidates_adds_no_edge():
    g = build_dependency_graph(DATA)
    assert not any(src == "shop.py:mystery" for src, _ in edges(g))
    assert g.resolution_stats["ambiguous_dropped"] >= 1


def test_self_call_resolves_within_class():
    e = edges(build_dependency_graph(DATA))
    assert ("a.py:A.run", "a.py:A.save") in e or any(s.endswith("run") and t == "a.py:A.save" for s, t in e)
    assert not any(t == "b.py:B.save" for _, t in e)


def test_deep_chain_has_no_recursion_error():
    data = [fn(f"f{i}", "m.py", calls=[f"f{i+1}"] if i < 3000 else []) for i in range(3001)]
    g = build_dependency_graph(data)
    assert g.calculate_blast_radius("m.py:f3000").blast_radius == 3000


def test_centrality_is_cached_between_requests():
    g = build_dependency_graph(DATA)
    g.calculate_blast_radius("payment.py:charge")
    cache = g._centrality_cache
    g.calculate_blast_radius("shop.py:validate")
    assert g._centrality_cache is cache
