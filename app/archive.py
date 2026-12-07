"""年度整理：核证参考配方归档的“最小保留子集”搜索。

业务语义
========
年度整理核证档案时，盘查员从**生效批次**的参考配方核证记录中勾选最多 10 条
作为“待整理（候选撤下）”记录，未勾选的记录照留在新批。对候选记录需要选出
**数量最少的一组留下**，使新批的可行因子取值集合与原批**完全相同**；
每条记录的核证上下限作为一个整体一起留或一起撤（区间不拆开）。

数学表述
========
记因子闭区间（材料盒子）为::

    B = { f : lo_m ≤ f_m ≤ hi_m }

原批全部参考核证约束为 c_1..c_r（每条含 b_r·f ≤ U_r 与 -b_r·f ≤ -L_r 两行），
原可行域 F_0 = B ∩ {全部 c_r}。候选撤下集合 C、照留集合 K。
对某个保留子集 T ⊆ C，新批约束为 K ∪ T，新可行域::

    F(T) = B ∩ {c_r : r ∈ K ∪ T}

要求 F(T) = F_0。由于新批只少不多，恒有 F_0 ⊆ F(T)，因此只需验证每条被撤下
的约束在 F(T) 上仍然成立（被 F(T) 蕴含）：

* 上限：max_{f ∈ F(T)} b_r·f ≤ U_r
* 下限：min_{f ∈ F(T)} b_r·f ≥ L_r

全部成立则两域相等。对候选集合按保留个数从小到大枚举子集（最多 10 条，
2^10 = 1024 个子集、每个子集至多 2·10 个 LP，规模可控），第一个通过校验的
子集即“数量最少的一组留下”；同规模按候选下标字典序取第一个，结果确定可复现。

每个 LP 均复用 :mod:`app.optimizer` 的 HiGHS 求解器与材料盒子构造。
"""

from __future__ import annotations

from itertools import combinations
from typing import Any

from .optimizer import ContradictionError, OptimizeError, _factor_bounds, _solve_lp

# 可行域等价校验的数值容差：相对量级 + 绝对底线，面向 kg/m³、kgCO2e/kg 常规量级。
IMPLY_ABS_TOL = 1e-7
IMPLY_REL_TOL = 1e-9
MAX_CANDIDATES = 10


class ArchiveError(ValueError):
    """归档请求不合法（候选为空/越界/超过 10 条等）。"""


# ---------------------------------------------------------------------------
# 参考约束的 LP 行
# ---------------------------------------------------------------------------


def _ref_inequality_rows(ref: dict, n_vars: int) -> tuple[list[list[float]], list[float]]:
    """单条参考记录 → 两条 A_ub 行：b·f ≤ U 与 -b·f ≤ -L（上下限整体）。"""
    usage = [float(x) for x in ref["usage"]]
    return (
        [usage, [-u for u in usage]],
        [float(ref["hi"]), -float(ref["lo"])],
    )


def _constraint_rows(data: dict, keep_idx: list[int],
                     n_vars: int) -> tuple[list[list[float]], list[float]]:
    """材料盒子之外、由指定参考记录构成的 A_ub / b_ub。"""
    refs = data.get("references", [])
    rows: list[list[float]] = []
    rhs: list[float] = []
    for i in keep_idx:
        r_rows, r_rhs = _ref_inequality_rows(refs[i], n_vars)
        rows.extend(r_rows)
        rhs.extend(r_rhs)
    return rows, rhs


def _imply_tol(row: list[float], rhs_value: float) -> float:
    scale = max([1.0] + [abs(v) for v in row] + [abs(rhs_value)])
    return IMPLY_ABS_TOL + IMPLY_REL_TOL * scale


def _row_holds_on_domain(row: list[float], rhs_value: float,
                         base_rows: list[list[float]], base_rhs: list[float],
                         bounds: list[tuple[float, float]], *, maximize: bool) -> dict[str, Any]:
    """校验单行 row·f ≤ rhs_value 在给定可行域上是否恒成立。

    maximize=True 求 max(row·f)；False 求 min(row·f)（下限行本身已带负号，
    调用方统一以“row·f ≤ rhs”形式传入）。
    返回极值点、极值与是否成立。
    """
    c = [(-v if maximize else v) for v in row]
    res = _solve_lp(c, base_rows, base_rhs, bounds)
    if not res.success or res.x is None:
        if getattr(res, "status", None) == 2:
            # 保留约束自身构成空域：原批已知可行，只可能是保留子集选择异常。
            raise ContradictionError("保留约束构成的可行域为空，无法完成归档校验")
        raise OptimizeError(f"归档蕴含校验求解失败：{res.message}")
    extreme = float(sum(row[k] * float(res.x[k]) for k in range(len(row))))
    tol = _imply_tol(row, rhs_value)
    holds = extreme <= rhs_value + tol
    return {"extreme": extreme, "rhs": rhs_value, "slack": rhs_value - extreme,
            "holds": bool(holds), "probe_factors": [float(x) for x in res.x]}


def _removed_ref_holds(data: dict, ref_idx: int,
                       base_rows: list[list[float]], base_rhs: list[float],
                       bounds: list[tuple[float, float]]) -> dict[str, Any]:
    """校验一条被撤下的参考记录（上下限一起）在保留域上是否仍被蕴含。"""
    ref = data["references"][ref_idx]
    n_vars = len(bounds)
    (up_row, lo_row), (up_rhs, lo_rhs) = _ref_inequality_rows(ref, n_vars)

    # 上限：max b·f ≤ U
    up = _row_holds_on_domain(up_row, up_rhs, base_rows, base_rhs, bounds,
                              maximize=True)
    # 下限行 -b·f ≤ -L：max(-b·f) ≤ -L  ⇔  min(b·f) ≥ L
    lo = _row_holds_on_domain(lo_row, lo_rhs, base_rows, base_rhs, bounds,
                              maximize=True)
    usage = [float(x) for x in ref["usage"]]
    min_value = -lo["extreme"]
    max_value = up["extreme"]
    return {
        "index": ref_idx,
        "id": ref["id"],
        "name": ref["name"],
        "lo": float(ref["lo"]),
        "hi": float(ref["hi"]),
        "min_on_kept_domain": float(min_value),
        "max_on_kept_domain": float(max_value),
        "upper_holds": up["holds"],
        "lower_holds": lo["holds"],
        "holds": bool(up["holds"] and lo["holds"]),
        "upper_slack": float(up["slack"]),
        "lower_slack": float(lo["slack"]),
        # 用于页面展示的一组见证因子：若不成立，给出违反最明显一侧的极值点。
        "probe_factors": (up["probe_factors"] if not up["holds"]
                          else lo["probe_factors"]),
        "usage": usage,
    }


# ---------------------------------------------------------------------------
# 候选归一化与最小保留子集搜索
# ---------------------------------------------------------------------------


def normalize_candidates(data: dict, selected: Any) -> list[int]:
    """把请求中的候选下标（序号或参考 id 混合）归一化为去重升序列表。"""
    if not isinstance(selected, list) or not selected:
        raise ArchiveError("请至少勾选 1 条待整理的核证记录（selected 为非空数组）。")
    refs = data.get("references", [])
    n = len(refs)
    if n == 0:
        raise ArchiveError("当前批次没有参考配方核证记录，无法整理归档。")
    id_to_idx = {r["id"]: i for i, r in enumerate(refs)}
    out: list[int] = []
    seen: set[int] = set()
    for item in selected:
        idx: int | None = None
        if isinstance(item, bool):
            raise ArchiveError("勾选序号不能是布尔值。")
        if isinstance(item, int):
            idx = item
        elif isinstance(item, str) and item.strip().lstrip("-").isdigit():
            idx = int(item.strip())
        elif isinstance(item, str):
            idx = id_to_idx.get(item)
            if idx is None:
                raise ArchiveError(f"勾选了不存在的核证记录编号：{item!r}")
        else:
            raise ArchiveError(f"勾选标识无法识别：{item!r}")
        if idx is None or not (0 <= idx < n):
            raise ArchiveError(f"核证记录序号 {item!r} 超出范围 0..{n - 1}。")
        if idx not in seen:
            seen.add(idx)
            out.append(idx)
    if len(out) > MAX_CANDIDATES:
        raise ArchiveError(
            f"待整理记录最多勾选 {MAX_CANDIDATES} 条，当前勾选了 {len(out)} 条；"
            "未勾选的记录会照留在新批。")
    return sorted(out)


def plan_archive(data: dict, candidate_idx: list[int]) -> dict[str, Any]:
    """在候选撤下集合中搜索数量最少的保留子集，使可行域与原批完全相同。

    返回试算方案（不写库）：保留/撤下清单、逐条蕴含校验、LP 次数与耗时。
    """
    candidates = sorted(int(i) for i in candidate_idx)
    refs = data.get("references", [])
    if not candidates:
        raise ArchiveError("待整理候选记录不能为空。")
    if len(candidates) > MAX_CANDIDATES:
        raise ArchiveError(f"待整理记录最多 {MAX_CANDIDATES} 条。")
    for i in candidates:
        if not (0 <= i < len(refs)):
            raise ArchiveError(f"核证记录序号越界：{i}")

    n_vars = len(data["materials"])
    bounds = _factor_bounds(data)
    candidate_set = set(candidates)
    stay_idx = [i for i in range(len(refs)) if i not in candidate_set]  # 照留记录

    import time
    started = time.perf_counter()
    lp_count = 0
    subsets_checked = 0
    chosen_keep: list[int] | None = None
    chosen_checks: list[dict[str, Any]] = []

    # 按保留个数 0..|C| 枚举；同规模 combinations 按下标字典序，首个可行即最优。
    for keep_n in range(len(candidates) + 1):
        for keep_combo in combinations(candidates, keep_n):
            subsets_checked += 1
            keep_list = stay_idx + list(keep_combo)
            base_rows, base_rhs = _constraint_rows(data, keep_list, n_vars)
            removed = [i for i in candidates if i not in keep_combo]
            checks: list[dict[str, Any]] = []
            all_hold = True
            for ri in removed:
                chk = _removed_ref_holds(data, ri, base_rows, base_rhs, bounds)
                lp_count += 2
                checks.append(chk)
                if not chk["holds"]:
                    all_hold = False
                    break  # 该子集已不可行，提前剪枝，继续下一个子集
            if all_hold:
                chosen_keep = list(keep_combo)
                chosen_checks = checks
                break
        if chosen_keep is not None:
            break

    if chosen_keep is None:  # 理论上不会发生：保留全部候选时两域必然相同
        raise ContradictionError("归档搜索未能找到保持可行域不变的保留子集")

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    kept_global = stay_idx + chosen_keep
    removed_global = [i for i in candidates if i not in chosen_keep]

    return {
        "candidate_indices": candidates,
        "stay_indices": stay_idx,
        "keep_indices": kept_global,
        "remove_indices": removed_global,
        "kept_candidate_indices": chosen_keep,
        "n_candidates": len(candidates),
        "n_kept_total": len(kept_global),
        "n_removed": len(removed_global),
        "n_kept_from_candidates": len(chosen_keep),
        "equivalent": True,
        "subsets_checked": subsets_checked,
        "lp_solves": lp_count,
        "elapsed_ms": round(elapsed_ms, 3),
        "removed_checks": chosen_checks,
    }


def build_archived_data(data: dict, keep_idx: list[int],
                        new_name: str | None = None) -> dict[str, Any]:
    """用原材料、原配方与保留参考记录构造新批 payload（深拷贝，不改原批）。"""
    keep_sorted = sorted(set(int(i) for i in keep_idx))
    refs = data.get("references", [])
    for i in keep_sorted:
        if not (0 <= i < len(refs)):
            raise ArchiveError(f"保留参考序号越界：{i}")
    name = (new_name or "").strip() or f"{data.get('name', '未命名核算批次')}（年度整理归档）"
    return {
        "name": name,
        "materials": [dict(m) for m in data["materials"]],
        "recipes": [dict(r) for r in data["recipes"]],
        "references": [dict(refs[i]) for i in keep_sorted],
    }
