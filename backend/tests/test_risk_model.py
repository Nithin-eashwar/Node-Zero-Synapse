"""Bug likelihood (size percentile) and change warnings."""
from backend.graph.code_graph import build_dependency_graph
from backend.graph.risk_model import BugLikelihoodModel, change_warnings, level_for


def fn(name, loc, file="m.py", calls=(), parent=None):
    uid = f"{file}:{parent + '.' if parent else ''}{name}"
    return {"type": "function", "name": name, "unique_id": uid, "file": file, "parent_class": parent,
            "calls": list(calls), "complexity": {"lines_of_code": loc, "cyclomatic": 1}}


def test_percentile_is_a_rank_within_the_repo():
    ents = [fn(f"f{i}", loc) for i, loc in enumerate([1, 2, 3, 4, 100])]
    m = BugLikelihoodModel(ents)
    assert m.percentile("m.py:f4") == 0.9          # largest of 5 (mid-rank)
    assert m.percentile("m.py:f0") == 0.1
    assert m.assess("m.py:f4")["level"] == "HIGH"
    assert m.assess("m.py:f0")["level"] == "LOW"
    assert m.percentile("missing") is None


def test_class_takes_level_of_largest_method():
    ents = [fn("small", 2, parent="C"), fn("big", 500, parent="C"), *[fn(f"g{i}", 3) for i in range(20)],
            {"type": "class", "name": "C", "unique_id": "m.py:C", "file": "m.py"}]
    m = BugLikelihoodModel(ents)
    assert m.level_of("m.py:C") == level_for(m.percentile("m.py:C.big"))


def test_blast_radius_uses_bug_likelihood_and_separate_warnings():
    ents = [fn("core", 200), *[fn(f"caller{i}", 5, calls=["core"]) for i in range(12)]]
    out = build_dependency_graph(ents).calculate_blast_radius("m.py:core").to_dict()
    assert out["risk_basis"] == "bug_likelihood_size_percentile"
    assert out["bug_likelihood"]["lines_of_code"] == 200
    assert out["risk_level"] == out["bug_likelihood"]["level"]
    codes = {w["code"] for w in out["warnings"]}
    assert "many_dependents" in codes
    # warnings are facts, not folded into the score
    assert out["risk_score"] == out["bug_likelihood"]["percentile"]


def test_single_owner_and_hidden_cochange_warnings():
    w = change_warnings(dependents=0, tests_reaching=0, tests_indexed=False, authors=1,
                        likely_cochanges=[{"file": "docs/x.md", "confidence": 0.5, "in_call_graph": False}],
                        centrality=0.0)
    codes = {x["code"] for x in w}
    assert codes == {"single_owner", "usually_changes_with"}   # no test warning when tests weren't indexed


def test_matching_test_file_listed_first_even_without_git():
    ents = [fn("parse", 10, file="pkg/parser.py"), fn("test_parse", 5, file="tests/test_parser.py", calls=["parse"])]
    out = build_dependency_graph(ents).calculate_blast_radius("pkg/parser.py:parse").to_dict()
    assert out["likely_cochanges"][0]["file"] == "tests/test_parser.py"
    assert out["likely_cochanges"][0]["reason"] == "matching test file name"


def test_blast_radius_follows_constructors_and_overrides():
    ents = [
        {"type": "class", "name": "Base", "unique_id": "m.py:Base", "file": "m.py", "bases": []},
        {"type": "class", "name": "Sub", "unique_id": "m.py:Sub", "file": "m.py", "bases": ["Base"]},
        fn("run", 5, parent="Base"), fn("run", 5, parent="Sub"), fn("__init__", 5, parent="Sub"),
        fn("make", 5, file="app.py", calls=["Sub"]),           # instantiation -> edge to the class
        fn("go", 5, file="app.py", calls=["Base.run"]),         # call to the base method
    ]
    g = build_dependency_graph(ents, resolver="scoped")
    init = g.calculate_blast_radius("m.py:Sub.__init__")
    assert "app.py:make" in init.direct_callers + init.indirect_callers
    override = g.calculate_blast_radius("m.py:Sub.run")
    assert "app.py:go" in override.direct_callers + override.indirect_callers
    g.dispatch_aware = False
    assert "app.py:make" not in g.calculate_blast_radius("m.py:Sub.__init__").indirect_callers
