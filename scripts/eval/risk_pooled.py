"""Pool risk_validation.json across splits: per-split percentile ranks, stratified bootstrap CIs."""
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

ROOT = Path(__file__).resolve().parents[2]
R = json.loads((ROOT / "scripts" / "results" / "risk_validation.json").read_text(encoding="utf-8"))
KEYS = ["synapse_risk", "churn", "loc", "complexity_risk", "centrality_risk", "test_coverage_risk",
        "dependency_risk", "change_frequency_risk", "bus_factor_risk",
        "log_past_func_changes", "log_past_func_bugfix"]


def prank(v, seed):
    v = np.asarray(v, dtype=float) + np.random.RandomState(seed).rand(len(v)) * 1e-9  # random tie-break
    return v.argsort().argsort() / max(len(v) - 1, 1)


def pooled(label, keys, splits):
    ys, feats = [], {k: [] for k in keys}
    for i, r in enumerate(splits):
        y = np.array([x[label] for x in r["rows"]])
        if y.sum() == 0:
            continue
        ys.append(y)
        for k in keys:
            feats[k].append(prank([x[k] for x in r["rows"]], i))
    sizes = [len(y) for y in ys]
    offs = np.cumsum([0] + sizes[:-1])
    Y = np.concatenate(ys)
    rng = np.random.RandomState(1)
    boots = [np.concatenate([o + rng.randint(0, n, n) for o, n in zip(offs, sizes)]) for _ in range(1000)]
    out = {}
    for k in keys:
        S = np.concatenate(feats[k])
        b = [roc_auc_score(Y[i], S[i]) for i in boots]
        out[k] = {"auc": round(roc_auc_score(Y, S), 3), "lo": round(np.percentile(b, 2.5), 3),
                  "hi": round(np.percentile(b, 97.5), 3), "ap": round(average_precision_score(Y, S), 3)}
    diffs = {}
    S_syn, S_loc, S_churn = (np.concatenate(feats[k]) for k in ("synapse_risk", "loc", "churn"))
    for name, A, B in (("synapse_minus_loc", S_syn, S_loc), ("synapse_minus_churn", S_syn, S_churn)):
        d = [roc_auc_score(Y[i], A[i]) - roc_auc_score(Y[i], B[i]) for i in boots]
        diffs[name] = [round(float(np.mean(d)), 3), round(np.percentile(d, 2.5), 3), round(np.percentile(d, 97.5), 3)]
    return out, diffs, int(Y.sum()), len(Y)


def main():
    print("per split (bug-fix label): functions / positives / AUC synapse, loc, churn, refit_6, refit_ext")
    for r in R:
        m = r["metrics"]["y_bugfix"]
        g = lambda k: (m.get(k) or {}).get("auc", "-")  # noqa: E731
        print(f"  {r['repo']:8} {r['cut_years_ago']:.0f}y  {r['functions']:4} {r['positives_bugfix']:3}   "
              f"{g('synapse_risk')}  {g('loc')}  {g('churn')}  {g('refit_6')}  {g('refit_ext')}")
    result = {}
    for label in ("y_bugfix", "y_changed"):
        out, diffs, pos, n = pooled(label, KEYS, R)
        result[label] = {"positives": pos, "functions": n, "auc": out, "paired_diff_auc": diffs}
        print(f"\nPOOLED {label}: {pos} positives / {n} functions")
        for k, v in sorted(out.items(), key=lambda t: -t[1]["auc"]):
            print(f"  {k:22} AUC {v['auc']}  [{v['lo']}, {v['hi']}]  AP {v['ap']}")
        print("  paired AUC differences:", diffs)
    tc = sorted({round(x["test_coverage_risk"], 3) for r in R for x in r["rows"]})
    print("\ntest_coverage_risk distinct values:", tc[:8], "count", len(tc))
    result["test_coverage_risk_distinct"] = tc
    refits = {}
    for tag in ("synapse_risk", "refit_6", "refit_ext", "loc"):
        vals = [r["metrics"]["y_bugfix"].get(tag, {}) or {} for r in R if r["metrics"]["y_bugfix"].get("refit_6")]
        refits[tag] = round(float(np.mean([v["auc"] for v in vals if v])), 3) if vals else None
    print("mean per-split AUC on splits with a refit model:", refits)
    result["refit_mean_auc"] = refits
    (ROOT / "scripts" / "results" / "risk_pooled.json").write_text(json.dumps(result, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
