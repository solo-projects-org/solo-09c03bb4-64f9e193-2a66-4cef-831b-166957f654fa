"""碳因子可行域与“最小差额”线性规划。

数学模型
========

材料 m 的排放因子记为 f_m，闭区间约束 f_m ∈ [lo_m, hi_m]，所有配方共用。
参考配方 r 的用料向量为 b_r，核证总排放闭区间 [L_r, U_r] 给出额外约束::

    L_r <= Σ_m b_{r,m} f_m <= U_r

于是可行因子集合为::

    F = { f : lo_m ≤ f_m ≤ hi_m,  L_r ≤ b_r·f ≤ U_r }

对勾选的入选配方集合 S，目标配方 i ∈ S 在某组因子下相对入选配方最低排放的
差额为::

    gap_i(f) = E_i(f) - min_{j∈S} E_j(f),   E_k(f) = Σ_m a_{k,m} f_m

“可能达到的最小差额”即 min_{f∈F} gap_i(f)。引入辅助变量 δ 后等价于 LP::

    min δ
    s.t. δ ≥ E_i(f) - E_j(f)          对所有 j ∈ S
         f ∈ F（因子区间 + 参考核证区间）
         δ ≥ 0

δ* = 0 表示存在一组可行因子使 i 与最低排放并列（允许并列）。

每个目标配方独立求解一次，得到各自的最优因子向量 f*；页面据此复算
各入选配方在该组因子下的排放。
"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy.optimize import linprog

TIE_ABS_TOL = 1e-6
TIE_REL_TOL = 1e-9


class OptimizeError(RuntimeError):
    """求解器异常（非数据矛盾）。"""


class ContradictionError(ValueError):
    """因子区间与参考配方核证区间共同构成的可行域为空（数据矛盾）。"""


# ---------------------------------------------------------------------------
# 约束矩阵构造
# ---------------------------------------------------------------------------


def _factor_bounds(data: dict) -> list[tuple[float | None, float | None]]:
    return [(float(m["lo"]), float(m["hi"])) for m in data["materials"]]


def _reference_rows(data: dict, n_vars: int, delta_col: int | None = None
                    ) -> tuple[list[list[float]], list[float]]:
    """参考配方核证区间 → A_ub x ≤ b_ub 行（每条区间拆成上下两行）。"""
    rows: list[list[float]] = []
    rhs: list[float] = []
    for ref in data.get("references", []):
        usage = [float(x) for x in ref["usage"]]
        upper_row = usage + ([0.0] if delta_col is not None else [])
        lower_row = [-u for u in usage] + ([0.0] if delta_col is not None else [])
        rows.append(upper_row)
        rhs.append(float(ref["hi"]))
        rows.append(lower_row)
        rhs.append(-float(ref["lo"]))
    return rows, rhs


def _solve_lp(c, a_ub, b_ub, bounds):
    """调用 HiGHS；紧容差失败时退回默认容差再试一次。"""
    a = np.asarray(a_ub, dtype=float) if a_ub else None
    b = np.asarray(b_ub, dtype=float) if b_ub else None
    try:
        return linprog(
            np.asarray(c, dtype=float),
            A_ub=a, b_ub=b, bounds=bounds, method="highs",
            options={"presolve": True,
                     "primal_feasibility_tolerance": 1e-9,
                     "dual_feasibility_tolerance": 1e-9},
        )
    except (ValueError, RuntimeError):
        return linprog(
            np.asarray(c, dtype=float),
            A_ub=a, b_ub=b, bounds=bounds, method="highs",
            options={"presolve": True},
        )


# ---------------------------------------------------------------------------
# 可行域检查（上传时的“矛盾”判定）
# ---------------------------------------------------------------------------


def check_feasible(data: dict) -> dict[str, Any]:
    """检查 F 是否非空。

    返回 ``{"feasible": bool, "message": str}``；求解器本身报错抛
    :class:`OptimizeError`（区别于数据矛盾）。
    """
    m = len(data["materials"])
    bounds = _factor_bounds(data)
    rows, rhs = _reference_rows(data, m)

    res = _solve_lp([0.0] * m, rows, rhs, bounds)
    if res.success and res.x is not None:
        return {"feasible": True, "message": "因子区间与参考核证区间相容",
                "probe_factors": [float(x) for x in res.x]}
    # HiGHS status 2 = infeasible
    if getattr(res, "status", None) == 2 or "infeasible" in str(getattr(res, "message", "")).lower():
        return {"feasible": False,
                "message": "材料因子闭区间与所有参考配方核证总排放闭区间"
                           "无法同时满足（可行因子集合为空）"}
    raise OptimizeError(f"可行域检查求解失败：{res.message}")


def assert_feasible(data: dict) -> None:
    info = check_feasible(data)
    if not info["feasible"]:
        raise ContradictionError(info["message"])


# ---------------------------------------------------------------------------
# 单套配方的最小差额
# ---------------------------------------------------------------------------


def _tie_tolerance(scale: float) -> float:
    return TIE_ABS_TOL + TIE_REL_TOL * max(0.0, abs(scale))


def solve_recipe_gap(data: dict, target_idx: int,
                     selected_idx: list[int]) -> dict[str, Any]:
    """计算目标配方 ``target_idx`` 相对入选集合 ``selected_idx`` 的最小差额。

    返回可直接用于页面展示与复算的完整结果字典。
    """
    materials = data["materials"]
    recipes = data["recipes"]
    m = len(materials)
    n = len(recipes)

    if not isinstance(selected_idx, list) or not selected_idx:
        raise ValueError("入选配方集合不能为空")
    if not (0 <= target_idx < n):
        raise IndexError(f"目标配方序号越界：{target_idx}")
    for j in selected_idx:
        if not (0 <= int(j) < n):
            raise IndexError(f"入选配方序号越界：{j}")

    sel = [int(j) for j in selected_idx]
    ai = [float(x) for x in recipes[target_idx]["usage"]]

    # 变量顺序：f_0..f_{m-1}, δ
    n_vars = m + 1
    bounds: list[tuple[float | None, float | None]] = _factor_bounds(data)
    bounds.append((0.0, None))  # δ ≥ 0

    rows, rhs = _reference_rows(data, n_vars, delta_col=n_vars - 1)

    # 差额约束：δ - (E_i - E_j) ≥ 0  =>  (a_i - a_j)·f - δ ≤ 0
    for j in sel:
        aj = [float(x) for x in recipes[j]["usage"]]
        row = [ai[k] - aj[k] for k in range(m)] + [-1.0]
        rows.append(row)
        rhs.append(0.0)

    c = [0.0] * m + [1.0]
    res = _solve_lp(c, rows, rhs, bounds)
    if not res.success or res.x is None:
        if getattr(res, "status", None) == 2:
            # 理论上上传时已做可行域检查；走到这里说明数据状态异常。
            raise ContradictionError("差额优化模型不可行：因子可行域为空")
        raise OptimizeError(f"配方 {recipes[target_idx]['name']} 的差额求解失败：{res.message}")

    f = [float(x) for x in res.x[:m]]
    delta_lp = float(res.x[m])
    if delta_lp < 0.0 and delta_lp > -1e-7:
        delta_lp = 0.0  # 数值噪声

    # 用返回的因子向量直接复算，保证页面上“因子—排放—差额”完全自洽。
    emissions = [sum(float(recipes[j]["usage"][k]) * f[k] for k in range(m))
                 for j in sel]
    target_emission = emissions[sel.index(target_idx)] if target_idx in sel \
        else sum(ai[k] * f[k] for k in range(m))
    min_emission = min(emissions)
    gap = target_emission - min_emission
    if gap < 0.0 and gap > -1e-7 * max(1.0, abs(target_emission)):
        gap = 0.0
    if gap < 0.0:
        # 目标不在入选集合时才可能为负；本应用始终在集合内，出现则按数值异常处理。
        gap = max(gap, delta_lp, 0.0)

    scale = max(abs(target_emission), abs(min_emission), 1.0)
    tie = abs(gap) <= _tie_tolerance(scale)

    min_positions = [k for k, e in enumerate(emissions)
                     if abs(e - min_emission) <= _tie_tolerance(scale)]

    # 每种入选配方在该组因子下的逐项贡献（用量 × 因子），供人工复算。
    contributions = []
    for j in sel:
        usage = [float(x) for x in recipes[j]["usage"]]
        contributions.append([usage[k] * f[k] for k in range(m)])

    # 参考核证区间在该因子解下的满足情况。
    reference_checks = []
    for ref in data.get("references", []):
        value = sum(float(ref["usage"][k]) * f[k] for k in range(m))
        lo, hi = float(ref["lo"]), float(ref["hi"])
        tol = 1e-7 * max(1.0, abs(lo), abs(hi), abs(value))
        reference_checks.append({
            "id": ref["id"], "name": ref["name"],
            "value": value, "min": lo, "max": hi,
            "satisfied": (value >= lo - tol) and (value <= hi + tol),
        })

    factor_checks = []
    for k, mat in enumerate(materials):
        lo, hi = float(mat["lo"]), float(mat["hi"])
        tol = 1e-8 * max(1.0, abs(lo), abs(hi), abs(f[k]))
        factor_checks.append({
            "id": mat["id"], "name": mat["name"], "unit": mat.get("unit", ""),
            "min": lo, "max": hi, "value": f[k],
            "within": (f[k] >= lo - tol) and (f[k] <= hi + tol),
        })

    return {
        "target_index": target_idx,
        "target_id": recipes[target_idx]["id"],
        "target_name": recipes[target_idx]["name"],
        "gap": float(gap),
        "optimal_gap": float(max(0.0, delta_lp)),
        "tie": bool(tie),
        "factors": f,
        "factor_checks": factor_checks,
        "selected": sel,
        "emissions": emissions,
        "contributions": contributions,
        "min_emission": float(min_emission),
        "target_emission": float(target_emission),
        "min_positions": min_positions,
        "reference_checks": reference_checks,
        "solver": "scipy.optimize.linprog(HiGHS)",
    }


def analyze_selection(data: dict, selected_idx: list[int]) -> dict[str, Any]:
    """对入选集合中的每一套配方各求一次最小差额。"""
    sel = [int(j) for j in selected_idx]
    results = [solve_recipe_gap(data, i, sel) for i in sel]
    return {"selected": sel, "results": results}
