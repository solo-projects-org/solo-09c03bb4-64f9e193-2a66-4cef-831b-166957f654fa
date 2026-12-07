"""上传 JSON 的解析、归一化与校验。

设计目标
--------
1. 严格落实业务约束：合格配方最多 80 套；每种材料有闭区间排放因子；
   参考配方有核证总排放闭区间；用量非负；区间下端 <= 上端。
2. 对常见字段命名（中英文、数组/对象、区间的多种写法）保持宽容，
   但归一化后的数据结构唯一，供优化器与页面使用。
3. 任何错误都抛出 :class:`SchemaError`，由路由层转换为 422，
   且不会改动 SQLite 中的生效批次。

归一化后的批次结构（全部 JSON 可序列化）::

    {
      "name": str,
      "materials": [{"id": str, "name": str, "lo": float, "hi": float, "unit": str}],
      "recipes":   [{"id": str, "name": str, "usage": [float, ...]}],   # 与 materials 等长、同序
      "references":[{"id": str, "name": str, "usage": [float, ...],
                     "lo": float, "hi": float}]
    }
"""

from __future__ import annotations

import json
import math
from typing import Any, Iterable

MAX_RECIPES = 80
MAX_MATERIALS = 1000
MAX_REFERENCES = 1000

# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class SchemaError(ValueError):
    """上传数据结构或取值不合法（格式错误 / 约束违反）。"""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


# ---------------------------------------------------------------------------
# 键名别名（全部按精确匹配 + 小写匹配两种方式查找）
# ---------------------------------------------------------------------------

_TOP_MATERIALS = (
    "materials", "material", "material_list", "emission_factors", "factors",
    "factor_intervals", "material_factors", "材料", "材料列表", "排放因子",
    "材料排放因子", "排放因子区间", "因子", "原材料",
)
_TOP_RECIPES = (
    "recipes", "recipe", "formulas", "formulations", "mixes", "mixtures",
    "qualified_recipes", "qualified_formulas", "qualified_mixes",
    "合格配方", "配方", "配方列表", "合格配方列表", "配比", "配合比",
)
_TOP_REFERENCES = (
    "references", "reference_recipes", "reference_formulas", "reference_mixes",
    "certified_references", "certified_recipes", "refs", "reference",
    "参考配方", "核证参考配方", "参考", "核证配方", "参考批次",
)
_TOP_NAME = ("name", "batch_name", "title", "label", "名称", "批次名称", "批次名")
_TOP_BATCH_NO = ("batch_no", "batch_number", "batch_id", "批号", "批次号", "批次编号")

_ID_KEYS = ("id", "code", "key", "material_id", "recipe_id", "ref_id",
            "material_code", "recipe_code", "编号", "代码", "材料编号",
            "配方编号", "参考配方编号", "序号")
_NAME_KEYS = ("name", "material_name", "recipe_name", "ref_name", "label",
              "title", "名称", "材料名称", "配方名称", "参考配方名称", "品名")
_UNIT_KEYS = ("unit", "emission_unit", "factor_unit", "单位", "因子单位")

_USAGE_KEYS = (
    "usage", "dosage", "dose", "quantities", "quantity", "quantities_per_m3",
    "amounts", "amount", "materials", "material_usage", "material_quantities",
    "per_m3", "per_cubic_meter", "per_cbm", "m3_usage",
    "用量", "用料", "每立方米用料", "每立方用料", "每方用量", "单位用量",
    "材料用量", "配合比用量",
)
_QTY_KEYS = ("quantity", "amount", "value", "usage", "dosage", "qty", "用量", "数量")

_FACTOR_RANGE_KEYS = (
    "factor_range", "factor_interval", "emission_factor_range",
    "emission_factor_interval", "factor_bounds", "factor", "factors",
    "emission_factor", "emission_factors", "interval", "range", "bounds",
    "factor_interval", "因子区间", "因子范围", "排放因子区间", "排放因子范围",
    "排放因子", "因子", "区间",
)
_FACTOR_LO_KEYS = (
    "factor_min", "factor_low", "factor_lower", "factor_lo", "min_factor",
    "lower_factor", "emission_factor_min", "emission_factor_low",
    "emission_factor_lower", "min", "low", "lower", "lo", "minimum",
    "因子下限", "因子最小值", "下限", "最小", "排放因子下限",
)
_FACTOR_HI_KEYS = (
    "factor_max", "factor_high", "factor_upper", "factor_hi", "max_factor",
    "upper_factor", "emission_factor_max", "emission_factor_high",
    "emission_factor_upper", "max", "high", "upper", "hi", "maximum",
    "因子上限", "因子最大值", "上限", "最大", "排放因子上限",
)

_CERT_RANGE_KEYS = (
    "certified_range", "certified_interval", "certified_total_range",
    "certified_total_interval", "certified_emission_range",
    "certified_emission_interval", "certified", "certified_total",
    "certified_total_emission", "certified_emission", "certified_bounds",
    "total_range", "total_interval", "total_emission_range",
    "total_emission_interval", "emission_range", "emission_interval",
    "total_interval_range", "carbon_range", "carbon_interval",
    "核证区间", "核证总排放区间", "核证总排放", "核证排放区间",
    "核证排放", "核证总排放量区间", "总排放区间", "总排放闭区间",
    "认证区间", "认证总排放区间",
)
_CERT_LO_KEYS = (
    "certified_min", "certified_low", "certified_lower", "certified_lo",
    "certified_total_min", "certified_total_low", "certified_total_lower",
    "total_min", "total_low", "total_lower", "total_lo",
    "emission_min", "emission_low", "emission_lower", "emission_lo",
    "certified_lower_bound", "lower_bound", "min", "low", "lower", "lo",
    "核证下限", "核证最小值", "核证总排放下限", "总排放下限", "下限",
)
_CERT_HI_KEYS = (
    "certified_max", "certified_high", "certified_upper", "certified_hi",
    "certified_total_max", "certified_total_high", "certified_total_upper",
    "total_max", "total_high", "total_upper", "total_hi",
    "emission_max", "emission_high", "emission_upper", "emission_hi",
    "certified_upper_bound", "upper_bound", "max", "high", "upper", "hi",
    "核证上限", "核证最大值", "核证总排放上限", "总排放上限", "上限",
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _key_norm(k: Any) -> str:
    return str(k).strip().lower()


def _pick(obj: dict, keys: Iterable[str], default: Any = None) -> Any:
    """按别名取字段：先精确匹配，再忽略大小写/首尾空格匹配。"""
    for k in keys:
        if k in obj:
            return obj[k]
    wanted = {_key_norm(k) for k in keys}
    for k, v in obj.items():
        if _key_norm(k) in wanted:
            return v
    return default


def _as_number(v: Any, what: str, *, non_negative: bool = False) -> float:
    if isinstance(v, bool):
        raise SchemaError(f"字段「{what}」不能是布尔值")
    if isinstance(v, (int, float)):
        num = float(v)
    elif isinstance(v, str):
        s = v.strip().replace(",", "")
        if not s:
            raise SchemaError(f"字段「{what}」为空，无法解析为数值")
        try:
            num = float(s)
        except ValueError as exc:
            raise SchemaError(f"字段「{what}」不是合法数值：{v!r}") from exc
    else:
        raise SchemaError(f"字段「{what}」应为数值，实际为 {type(v).__name__}")
    if not math.isfinite(num):
        raise SchemaError(f"字段「{what}」必须是有限数值，得到 {v!r}")
    if non_negative and num < 0:
        raise SchemaError(f"字段「{what}」不能为负数：{num}")
    return num


def _as_id(v: Any, fallback: str) -> str:
    if v is None:
        return fallback
    s = str(v).strip()
    return s or fallback


def _interval_from_pair_or_obj(value: Any, lo_keys, hi_keys, what: str,
                               parent: dict | None = None) -> tuple[float, float]:
    """从 [lo, hi] / {min,max} / 单值 或同级的 lo/hi 别名中提取闭区间。"""
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise SchemaError(f"「{what}」区间必须是 [下限, 上限] 两个数，得到 {value!r}")
        lo = _as_number(value[0], f"{what}下限")
        hi = _as_number(value[1], f"{what}上限")
    elif isinstance(value, dict):
        lo = _pick(value, lo_keys, default=None)
        hi = _pick(value, hi_keys, default=None)
        if lo is None or hi is None:
            raise SchemaError(f"「{what}」区间对象必须同时包含上下限：{value!r}")
        lo = _as_number(lo, f"{what}下限")
        hi = _as_number(hi, f"{what}上限")
    elif isinstance(value, (int, float, str)) and not isinstance(value, bool):
        # 允许把闭区间退化为点值（上下限相同）。
        x = _as_number(value, what)
        lo = hi = x
    elif value is None and parent is not None:
        lo = _pick(parent, lo_keys, default=None)
        hi = _pick(parent, hi_keys, default=None)
        if lo is None or hi is None:
            raise SchemaError(f"缺少「{what}」区间")
        lo = _as_number(lo, f"{what}下限")
        hi = _as_number(hi, f"{what}上限")
    else:
        raise SchemaError(f"「{what}」区间格式无法识别：{value!r}")
    if lo > hi:
        raise SchemaError(f"「{what}」区间下限 {lo} 大于上限 {hi}（闭区间要求下限≤上限）")
    return lo, hi


# ---------------------------------------------------------------------------
# 材料解析
# ---------------------------------------------------------------------------


def _parse_materials(raw: Any, errors: list[str]) -> list[dict]:
    materials: list[dict] = []

    # 形式一：{材料id: [lo, hi]} 或 {材料id: {min,max}}
    if isinstance(raw, dict) and all(not isinstance(v, (dict, list)) or
                                     (isinstance(v, list) and len(v) == 2) or
                                     isinstance(v, dict) for v in raw.values()):
        # 若 dict 的值本身是材料对象列表语义不适用；这里按 id->区间 映射处理。
        # 但也要排除 {name: ...} 这类单条材料对象（由调用方先判 list）。
        for idx, (mid, val) in enumerate(raw.items()):
            if isinstance(val, (int, float, str)) and not isinstance(val, bool):
                # {id: 单因子}
                lo = hi = _as_number(val, f"材料 {mid} 因子")
            else:
                try:
                    lo, hi = _interval_from_pair_or_obj(
                        val, _FACTOR_LO_KEYS, _FACTOR_HI_KEYS, f"材料 {mid} 因子区间")
                except SchemaError as exc:
                    errors.append(exc.message)
                    continue
            materials.append({
                "id": _as_id(mid, f"m{idx}"),
                "name": str(mid).strip(),
                "lo": lo, "hi": hi, "unit": "kgCO2e/单位",
            })
        return materials

    if not isinstance(raw, list):
        raise SchemaError("材料排放因子必须是数组（或 材料->区间 的对象映射）")

    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        ctx = f"第 {idx + 1} 种材料"
        if not isinstance(item, dict):
            raise SchemaError(f"{ctx} 必须是对象，得到 {type(item).__name__}")
        mid = _as_id(_pick(item, _ID_KEYS), f"m{idx}")
        if mid in seen_ids:
            raise SchemaError(f"材料编号重复：{mid}")
        seen_ids.add(mid)
        name = _as_id(_pick(item, _NAME_KEYS), mid)
        unit = str(_pick(item, _UNIT_KEYS, "kgCO2e/单位") or "kgCO2e/单位")

        range_value = _pick(item, _FACTOR_RANGE_KEYS, default=None)
        try:
            if range_value is not None:
                lo, hi = _interval_from_pair_or_obj(
                    range_value, _FACTOR_LO_KEYS, _FACTOR_HI_KEYS,
                    f"{name}({mid}) 排放因子区间", parent=item)
            else:
                lo, hi = _interval_from_pair_or_obj(
                    None, _FACTOR_LO_KEYS, _FACTOR_HI_KEYS,
                    f"{name}({mid}) 排放因子区间", parent=item)
        except SchemaError as exc:
            errors.append(exc.message)
            continue
        materials.append({"id": mid, "name": name, "lo": lo, "hi": hi, "unit": unit})

    if errors:
        raise SchemaError("材料排放因子区间存在问题", details=errors)
    if not materials:
        raise SchemaError("至少需要 1 种材料的排放因子闭区间")
    if len(materials) > MAX_MATERIALS:
        raise SchemaError(f"材料数量超过上限 {MAX_MATERIALS} 种")
    return materials


# ---------------------------------------------------------------------------
# 用量解析
# ---------------------------------------------------------------------------


def _resolve_usage(raw_usage: Any, materials: list[dict], what: str,
                   errors: list[str]) -> list[float]:
    m_ids = [m["id"] for m in materials]
    m_names = [m["name"] for m in materials]
    by_id = {m["id"]: m for m in materials}
    by_name = {m["name"]: m for m in materials}
    by_norm_name = {_key_norm(m["name"]): m for m in materials}
    by_norm_id = {_key_norm(m["id"]): m for m in materials}

    usage = [0.0] * len(materials)

    # 形式 A：与材料同序的数值数组
    if isinstance(raw_usage, list) and raw_usage and all(
            isinstance(x, (int, float, str)) and not isinstance(x, bool) for x in raw_usage):
        if len(raw_usage) != len(materials):
            raise SchemaError(
                f"{what} 的用量数组长度为 {len(raw_usage)}，"
                f"但材料有 {len(materials)} 种（数组需与材料顺序一一对应）")
        for i, x in enumerate(raw_usage):
            usage[i] = _as_number(x, f"{what} 对 {materials[i]['name']} 的用量",
                                   non_negative=True)
        return usage

    # 形式 B：[{"material": id/name, "quantity": x}, ...]
    if isinstance(raw_usage, list) and raw_usage and all(isinstance(x, dict) for x in raw_usage):
        for idx, row in enumerate(raw_usage):
            ref = _pick(row, _ID_KEYS + ("material", "material_id", "material_name",
                                         "材料", "材料编号", "材料名称"), default=None)
            qv = _pick(row, _QTY_KEYS, default=None)
            if ref is None or qv is None:
                raise SchemaError(f"{what} 用量明细第 {idx + 1} 行缺少材料或用量：{row!r}")
            mat = (by_id.get(str(ref)) or by_name.get(str(ref))
                   or by_norm_id.get(_key_norm(ref)) or by_norm_name.get(_key_norm(ref)))
            if mat is None:
                raise SchemaError(f"{what} 用量引用了未声明的材料：{ref!r}")
            usage[m_ids.index(mat["id"])] = _as_number(
                qv, f"{what} 对 {mat['name']} 的用量", non_negative=True)
        return usage

    # 形式 C：{材料 id/名称: 用量}
    if isinstance(raw_usage, dict):
        if not raw_usage:
            raise SchemaError(f"{what} 用量为空对象")
        for k, v in raw_usage.items():
            key = str(k)
            mat = (by_id.get(key) or by_name.get(key)
                   or by_norm_id.get(_key_norm(key)) or by_norm_name.get(_key_norm(key)))
            if mat is None:
                raise SchemaError(
                    f"{what} 用量中出现未在材料表声明的材料键：{key!r}；"
                    f"已声明材料：{', '.join(m_ids)}")
            usage[m_ids.index(mat["id"])] = _as_number(
                v, f"{what} 对 {mat['name']} 的用量", non_negative=True)
        return usage

    raise SchemaError(
        f"{what} 的每立方米用料格式无法识别：需为与材料同序的数组、"
        f"{{材料: 用量}} 对象或用量明细数组")


# ---------------------------------------------------------------------------
# 配方 / 参考配方解析
# ---------------------------------------------------------------------------


def _parse_recipe_list(raw_list: Any, materials: list[dict], kind: str,
                       cap: int | None) -> list[dict]:
    """kind: 'recipe' | 'reference'。"""
    label = "合格配方" if kind == "recipe" else "参考配方"
    if raw_list is None:
        if kind == "reference":
            return []  # 参考配方允许为空（此时仅因子区间约束可行域）
        raise SchemaError("缺少合格配方列表（recipes / 合格配方）")
    if not isinstance(raw_list, list):
        raise SchemaError(f"{label}必须是数组")
    if len(raw_list) == 0:
        if kind == "recipe":
            raise SchemaError("至少需要 1 套合格配方")
        return []
    if cap is not None and len(raw_list) > cap:
        raise SchemaError(f"{label}最多 {cap} 套，当前上传了 {len(raw_list)} 套")

    out: list[dict] = []
    seen: set[str] = set()
    errors: list[str] = []
    for idx, item in enumerate(raw_list):
        ctx = f"{label}第 {idx + 1} 套"
        if not isinstance(item, dict):
            raise SchemaError(f"{ctx}必须是对象，得到 {type(item).__name__}")
        rid = _as_id(_pick(item, _ID_KEYS), f"{'r' if kind == 'recipe' else 'ref'}{idx}")
        if rid in seen:
            raise SchemaError(f"{label}编号重复：{rid}")
        seen.add(rid)
        rname = _as_id(_pick(item, _NAME_KEYS), rid)

        usage_raw = _pick(item, _USAGE_KEYS, default=None)
        if usage_raw is None:
            raise SchemaError(f"{ctx}（{rname}）缺少每立方米用料（usage / 用量）")
        try:
            usage = _resolve_usage(usage_raw, materials, f"{ctx}（{rname}）", errors)
        except SchemaError as exc:
            errors.append(exc.message)
            continue

        entry: dict[str, Any] = {"id": rid, "name": rname, "usage": usage}

        if kind == "reference":
            cert_raw = _pick(item, _CERT_RANGE_KEYS, default=None)
            try:
                if cert_raw is not None:
                    lo, hi = _interval_from_pair_or_obj(
                        cert_raw, _CERT_LO_KEYS, _CERT_HI_KEYS,
                        f"参考配方 {rname} 核证总排放区间", parent=item)
                else:
                    lo, hi = _interval_from_pair_or_obj(
                        None, _CERT_LO_KEYS, _CERT_HI_KEYS,
                        f"参考配方 {rname} 核证总排放区间", parent=item)
            except SchemaError as exc:
                errors.append(exc.message)
                continue
            entry["lo"] = lo
            entry["hi"] = hi

        out.append(entry)

    if errors:
        raise SchemaError(f"{label}数据存在问题", details=errors)
    return out


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def parse_json_bytes(raw: bytes | str) -> dict:
    """解析 JSON 字节/文本并返回归一化批次 dict。"""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SchemaError("JSON 必须是 UTF-8 编码文本") from exc
    else:
        text = raw
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SchemaError(f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}") from exc
    if not isinstance(obj, dict):
        raise SchemaError("顶层 JSON 必须是对象")
    return parse_batch(obj)


def parse_batch(obj: dict) -> dict:
    """把原始 JSON 对象归一化为内部批次结构。"""
    # 允许把整包数据放在 data / batch / payload 信封里。
    envelope = _pick(obj, ("data", "batch", "payload", "dataset", "数据", "批次数据"),
                     default=None)
    if isinstance(envelope, dict) and any(
            _pick(envelope, k, default=None) is not None
            for k in (_TOP_MATERIALS + _TOP_RECIPES + _TOP_REFERENCES)):
        obj = envelope

    name = str(_pick(obj, _TOP_NAME, default="") or "").strip() or "未命名核算批次"
    client_batch_no = _pick(obj, _TOP_BATCH_NO, default=None)
    if client_batch_no is not None:
        name = f"{name}（外部批号 {client_batch_no}）" if name != "未命名核算批次" \
            else f"外部批号 {client_batch_no}"

    materials_raw = _pick(obj, _TOP_MATERIALS, default=None)
    if materials_raw is None:
        raise SchemaError(
            "缺少材料排放因子闭区间：请提供 materials 数组，"
            "每项含 id/name 与 factor_min/factor_max（或 factor:[lo,hi]）")
    materials = _parse_materials(materials_raw, [])

    recipes_raw = _pick(obj, _TOP_RECIPES, default=None)
    recipes = _parse_recipe_list(recipes_raw, materials, "recipe", MAX_RECIPES)

    refs_raw = _pick(obj, _TOP_REFERENCES, default=[])
    references = _parse_recipe_list(refs_raw if refs_raw is not None else [],
                                    materials, "reference", MAX_REFERENCES)

    return {
        "name": name,
        "materials": materials,
        "recipes": recipes,
        "references": references,
    }


def emission(usage: list[float], factors: list[float]) -> float:
    """总排放 = Σ 用量 × 因子。"""
    return sum(u * f for u, f in zip(usage, factors))
