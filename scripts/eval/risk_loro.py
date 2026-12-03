"""Leave-one-repo-out check for a revised risk score: fit on two repos, test on the third."""
import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[2]
R = json.loads((ROOT / "scripts" / "results" / "risk_validation.json").read_text(encoding="utf-8"))
SIX = ["complexity_risk", "centrality_risk", "test_coverage_risk", "dependency_risk",
       "change_frequency_risk", "bus_factor_risk"]
MODELS = {
    "refit_six_factors": SIX,
    "size_complexity_history": ["log_loc", "complexity_risk", "change_frequency_risk", "log_past_bugfix", "centrality_risk"],
    "all_features": SIX + ["log_loc", "log_churn", "authors", "log_past_bugfix"],
    "size_plus_function_history": ["log_loc", "complexity_risk", "log_past_func_changes", "log_past_func_bugfix"],
    "function_history_only": ["log_past_func_changes", "log_past_func_bugfix"],
}


def prank(v):
    v = np.asarray(v, dtype=float)
    return v.argsort().argsort() / max(len(v) - 1, 1)


def main():
    label = "y_bugfix"
    repos = sorted({r["repo"] for r in R})
    out = {}
    for held in repos:
        train = [x for r in R if r["repo"] != held for x in r["rows"]]
        test_splits = [r for r in R if r["repo"] == held and sum(x[label] for x in r["rows"]) > 0]
        res = {}
        for name, cols in MODELS.items():
            m = make_pipeline(StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=2000))
            m.fit(np.array([[x[c] for c in cols] for x in train]), np.array([x[label] for x in train]))
            ys, ss = [], []
            for r in test_splits:
                ys.append(np.array([x[label] for x in r["rows"]]))
                ss.append(prank(m.predict_proba(np.array([[x[c] for c in cols] for x in r["rows"]]))[:, 1]))
            res[name] = round(roc_auc_score(np.concatenate(ys), np.concatenate(ss)), 3)
            if name in ("size_complexity_history", "size_plus_function_history"):
                res[name + "_coef"] = {c: round(float(v), 3) for c, v in zip(cols, m[-1].coef_[0])}
        for base in ("synapse_risk", "loc"):
            ys = np.concatenate([[x[label] for x in r["rows"]] for r in test_splits])
            ss = np.concatenate([prank([x[base] for x in r["rows"]]) for r in test_splits])
            res[base] = round(roc_auc_score(ys, ss), 3)
        out[held] = res
        print(held, json.dumps(res))
    (ROOT / "scripts" / "results" / "risk_loro.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
