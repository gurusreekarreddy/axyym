"""Deterministic Python stats sandbox: pandas/SciPy/statsmodels only.

Zero exec() on raw LLM output. All code is parameterized templates.
30s subprocess cap. CSV limits: 50,000 rows / 10 MB max.
"""

import os
import sys
import json
import hashlib
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

MAX_ROWS = int(os.getenv("MAX_CSV_ROWS", "50000"))
MAX_MB = int(os.getenv("MAX_CSV_MB", "10"))
TIMEOUT_SECONDS = int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "30"))


def hash_csv(file_path: str) -> str:
    """SHA-256 hash of the raw CSV file for immutability lock."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def read_csv_resilient(file_path: str, **kwargs):
    """Read a CSV trying common encodings, then a forgiving parser fallback."""
    last_error = None
    for enc in ("utf-8", "utf-8-sig", "cp1252", "latin1"):
        try:
            return pd.read_csv(file_path, encoding=enc, **kwargs)
        except (UnicodeDecodeError, UnicodeError, pd.errors.ParserError) as e:
            last_error = e
            continue
    fallback = dict(kwargs)
    fallback.update(encoding="utf-8-sig", sep=None, engine="python", on_bad_lines="skip")
    try:
        return pd.read_csv(file_path, **fallback)
    except Exception:
        if last_error is not None:
            raise last_error
        raise


# Helper injected into every stats subprocess (templates call _read_csv_resilient)
_READ_CSV_HELPER = '''
def _read_csv_resilient(path):
    _last = None
    for _enc in ("utf-8", "utf-8-sig", "cp1252", "latin1"):
        try:
            return pd.read_csv(path, encoding=_enc)
        except Exception as _e:
            _last = _e
            continue
    try:
        return pd.read_csv(path, encoding="utf-8-sig", sep=None, engine="python", on_bad_lines="skip")
    except Exception:
        raise _last
'''


def validate_csv(file_path: str) -> Dict[str, Any]:
    """Validate CSV size and return schema info. Raises ValueError on violation."""
    df = read_csv_resilient(file_path, nrows=0)  # header only
    if len(df.columns) == 0:
        raise ValueError("CSV has no columns")

    # Count rows efficiently
    row_count = 0
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        next(f)  # skip header
        for _ in f:
            row_count += 1

    if row_count > MAX_ROWS:
        raise ValueError(
            f"CSV exceeds {MAX_ROWS:,} rows (found {row_count:,})"
        )

    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    if file_size_mb > MAX_MB:
        raise ValueError(
            f"CSV exceeds {MAX_MB} MB (found {file_size_mb:.1f} MB)"
        )

    return {
        "columns": df.columns.tolist(),
        "dtypes": {c: str(t) for c, t in df.dtypes.items()},
        "rows": row_count,
    }


def run_stats(script_code: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Execute parameterized stats code in a subprocess with timeout.

    The script_code must print a JSON object to stdout.
    Zero exec() — code is passed as-is to a subprocess python -c call.
    """
    # Serialize params as a Python literal (JSON null/true/false are invalid Python)
    params_json = repr(params)

    full_script = f"""
import json
import sys
import pandas as pd
import numpy as np
import statsmodels.api as sm
from scipy import stats

params = {params_json}
{_READ_CSV_HELPER}

{script_code}
"""

    try:
        proc = subprocess.run(
            [sys.executable, "-c", full_script],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )

        if proc.returncode != 0:
            return {
                "status": "error",
                "message": proc.stderr.strip()[-400:] or "Unknown stats error",
            }

        # Parse JSON from stdout
        stdout = proc.stdout.strip()
        # Find the last JSON object in output (in case of debug prints)
        start = stdout.find("{")
        end = stdout.rfind("}")
        if start == -1 or end == -1:
            return {
                "status": "error",
                "message": "No JSON output from stats script",
            }

        return json.loads(stdout[start : end + 1])

    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "message": f"Stats timeout after {TIMEOUT_SECONDS}s",
        }
    except json.JSONDecodeError as e:
        return {
            "status": "error",
            "message": f"Invalid JSON from stats script: {str(e)[:200]}",
        }
    except Exception as e:
        return {
            "status": "error",
            "message": str(e)[:500],
        }


# ---------------------------------------------------------------------------
# Parameterized stats templates (frontend mockup: OLS + BH-FDR + Z-confounder)
# ---------------------------------------------------------------------------

_DESCRIPTIVE_SCRIPT = r"""
df = _read_csv_resilient(params["csv_path"])
def clean(x):
    try:
        v = float(x)
    except Exception:
        return 0.0
    return 0.0 if np.isnan(v) else v
numeric_df = df.apply(pd.to_numeric, errors="coerce")
numeric_cols = [c for c in df.columns if numeric_df[c].notna().any()]
stats = {}
for c in df.columns:
    s = numeric_df[c].dropna() if c in numeric_cols else pd.Series(dtype=float)
    if len(s):
        stats[c] = {"mean": clean(s.mean()), "std": clean(s.std()), "min": clean(s.min()), "max": clean(s.max()), "missing_count": int(df[c].isna().sum())}
    else:
        stats[c] = {"mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0, "missing_count": int(df[c].isna().sum())}
corr = {}
if numeric_cols:
    m = numeric_df[numeric_cols].corr(numeric_only=True)
    for a in numeric_cols:
        corr[a] = {b: clean(m.loc[a, b]) for b in numeric_cols}
result = {"status": "ok", "column_stats": stats, "shape": {"rows": int(len(df)), "cols": int(len(df.columns))}, "columns": df.columns.tolist(), "numeric_columns": numeric_cols, "missingness": {c: int(df[c].isna().sum()) for c in df.columns}, "correlations": corr}
print(json.dumps(result))
"""

_OLS_SCRIPT = r"""
df = _read_csv_resilient(params["csv_path"])
dep = params["dependent_var"]
indep = params["independent_var"]
covs = [c for c in (params.get("confounders") or []) if c not in (dep, indep)]
cols = [dep, indep] + covs
# Categorical predictors (e.g. treatment A/B) are deterministically encoded
# (alphabetical categories -> 0..k-1); the dependent variable must be numeric.
raw = df[cols].copy()
sub = pd.DataFrame(index=raw.index)
encoding = {}
for c in cols:
    num = pd.to_numeric(raw[c], errors="coerce")
    if c != dep and num.notna().sum() == 0 and raw[c].notna().any():
        cats = sorted(raw[c].dropna().unique().astype(str))
        mapping = {cat: i for i, cat in enumerate(cats)}
        sub[c] = raw[c].astype(str).map(mapping).astype(float)
        encoding[c] = mapping
    else:
        sub[c] = num
sub = sub.dropna()
if len(sub) < 5 or sub[dep].nunique() < 2:
    print(json.dumps({"status": "error", "message": f"Insufficient numeric data for OLS (dependent={dep}, independent={indep}): {len(sub)} usable rows."}))
    raise SystemExit(0)
def fit(xs):
    y = sub[dep].astype(float)
    X = sm.add_constant(sub[xs].astype(float), has_constant="add")
    model = sm.OLS(y, X).fit()
    ci = model.conf_int()
    norm_p = None
    try:
        if 3 <= len(model.resid) <= 5000:
            norm_p = float(stats.shapiro(model.resid).pvalue)
    except Exception:
        norm_p = None
    return {"coefficient": float(model.params[indep]), "p_value": float(model.pvalues[indep]), "ci": [float(ci.loc[indep, 0]), float(ci.loc[indep, 1])], "r_squared": float(model.rsquared), "n": int(model.nobs), "residual_normal_p": norm_p, "params": {str(k): float(v) for k, v in model.params.items()}, "pvalues": {str(k): float(v) for k, v in model.pvalues.items()}}
base = fit([indep])
adjusted = fit([indep] + covs) if covs else None
conf = []
if adjusted:
    for c in covs:
        conf.append({"name": c, "coefficient": adjusted["params"].get(c), "p_value": adjusted["pvalues"].get(c)})
result = {"status": "ok", "test_name": "ols", "dependent_var": dep, "independent_vars": [indep], "confounder_vars": covs, "encoding": encoding, "coefficient": base["coefficient"], "p_value": base["p_value"], "ci": base["ci"], "r_squared": base["r_squared"], "n": base["n"], "assumptions": {"residual_normal_p": base["residual_normal_p"], "passed": bool(base["residual_normal_p"] is None or base["residual_normal_p"] > 0.05)}, "base_model": base, "adjusted_model": adjusted, "confounders": conf}
print(json.dumps(result))
"""

_STRATIFIED_SCRIPT = r"""
df = _read_csv_resilient(params["csv_path"])
dep = params["dependent_var"]
indep = params["independent_var"]
strat = params["stratum_col"]
bins = params["bins"]
def fit_simple(sub):
    if len(sub) < 10 or sub[indep].nunique() < 2:
        return None
    y = sub[dep].astype(float)
    X = sm.add_constant(sub[[indep]].astype(float), has_constant="add")
    model = sm.OLS(y, X).fit()
    ci = model.conf_int()
    return {"coefficient": float(model.params[indep]), "p_value": float(model.pvalues[indep]), "ci": [float(ci.loc[indep, 0]), float(ci.loc[indep, 1])], "r_squared": float(model.rsquared), "n": int(model.nobs)}
overall_sub = df[[dep, indep]].apply(pd.to_numeric, errors="coerce").dropna()
overall = fit_simple(overall_sub)
cohorts = []
s_all = pd.to_numeric(df[strat], errors="coerce")
for label, lo, hi in bins:
    mask = (s_all >= lo) & (s_all <= hi) if hi is not None else (s_all >= lo)
    sub = df.loc[mask, [dep, indep]].apply(pd.to_numeric, errors="coerce").dropna()
    f = fit_simple(sub)
    cohorts.append({"label": label, "n": int(len(sub)), **(f or {"coefficient": None, "p_value": None, "ci": [None, None]})})
result = {"status": "ok", "dependent_var": dep, "independent_var": indep, "stratum_col": strat, "overall": overall, "cohorts": cohorts}
print(json.dumps(result))
"""


def run_descriptive_stats(csv_path: str) -> Dict[str, Any]:
    return run_stats(_DESCRIPTIVE_SCRIPT, {"csv_path": str(csv_path)})


def run_ols(
    csv_path: str,
    dependent_var: str,
    independent_var: str,
    confounders=None,
) -> Dict[str, Any]:
    return run_stats(
        _OLS_SCRIPT,
        {
            "csv_path": str(csv_path),
            "dependent_var": dependent_var,
            "independent_var": independent_var,
            "confounders": list(confounders or []),
        },
    )


def run_stratified_ols(
    csv_path: str,
    dependent_var: str,
    independent_var: str,
    stratum_col: str,
    bins,
) -> Dict[str, Any]:
    return run_stats(
        _STRATIFIED_SCRIPT,
        {
            "csv_path": str(csv_path),
            "dependent_var": dependent_var,
            "independent_var": independent_var,
            "stratum_col": stratum_col,
            "bins": bins,
        },
    )