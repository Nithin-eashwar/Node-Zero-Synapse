"""Summarise blast_mutation_*.json: recall/precision per predictor + paired bootstrap (dispatch vs plain)."""
import json
import random
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    return json.loads((ROOT / "scripts" / "results" / f"blast_mutation_{name}.json").read_text(encoding="utf-8"))["mutants"]


def summarise(muts):
    tested = [m for m in muts if m["failing_tests"] > 0]
    untested = [m for m in muts if m["failing_tests"] == 0]
    rows = {}
    for lvl in ("blast_legacy", "blast_typed", "blast_typed_dispatch", "name_match", "cochange", "all_tests"):
        for unit in ("tests", "files"):
            rs = [m["levels"][lvl][unit] for m in tested if lvl in m["levels"] and unit in m["levels"][lvl]]
            if not rs:
                continue
            prec = [r["precision"] for r in rs if r["precision"] is not None]
            rows[f"{lvl}/{unit}"] = {
                "recall": round(st.mean(r["recall"] for r in rs), 3),
                "precision_when_predicting": round(st.mean(prec), 3) if prec else None,
                "empty_share": round(sum(r["predicted"] == 0 for r in rs) / len(rs), 3),
                "median_predicted": st.median(r["predicted"] for r in rs),
            }
    false_alarm = {lvl: sum(1 for m in untested if lvl in m["levels"] and m["levels"][lvl]["tests"]["predicted"] > 0)
                   for lvl in ("blast_legacy", "blast_typed", "blast_typed_dispatch")}
    return {"mutants": len(muts), "with_failing_tests": len(tested), "no_test_fails": len(untested),
            "median_failing_tests": st.median(m["failing_tests"] for m in tested) if tested else 0,
            "table": rows, "untested_but_tests_predicted": false_alarm}


def paired(muts, a, b, unit, metric, seed=0):
    tested = [m for m in muts if m["failing_tests"] > 0 and a in m["levels"] and b in m["levels"]]
    d = [(m["levels"][a][unit][metric] or 0) - (m["levels"][b][unit][metric] or 0) for m in tested]
    rng, n = random.Random(seed), len(d)
    bs = sorted(sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(2000))
    return [round(sum(d) / n, 3), round(bs[50], 3), round(bs[1949], 3)]


def main(names):
    out = {}
    for name in names:
        muts = load(name)
        s = summarise(muts)
        s["dispatch_minus_typed"] = {f"{u}_{m}": paired(muts, "blast_typed_dispatch", "blast_typed", u, m)
                                     for u in ("tests", "files") for m in ("recall", "precision")}
        out[name] = s
        print(f"== {name}: {s['mutants']} mutants, {s['with_failing_tests']} break tests, median {s['median_failing_tests']} failing")
        for k, v in s["table"].items():
            print(f"   {k:30} {v}")
        print("   untested but tests predicted:", s["untested_but_tests_predicted"])
        print("   dispatch - typed:", s["dispatch_minus_typed"])
    (ROOT / "scripts" / "results" / "blast_mutation_summary.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:] or ["click", "flask"])
