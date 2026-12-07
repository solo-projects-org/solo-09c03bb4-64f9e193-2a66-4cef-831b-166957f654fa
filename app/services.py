"""业务编排：上传换批、样例种子、查询分析。

路由层只做 HTTP 编解码，所有规则集中在这里，便于自测脚本直接调用。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import db
from .archive import ArchiveError, build_archived_data, normalize_candidates, plan_archive
from .optimizer import ContradictionError, analyze_selection, assert_feasible
from .schema import SchemaError, parse_json_bytes


class UploadError(Exception):
    def __init__(self, code: str, message: str, details: list[str] | None = None,
                 http_status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []
        self.http_status = http_status


def sample_path() -> Path:
    return db.SAMPLE_PATH


def archive_sample_path() -> Path:
    return db.ARCHIVE_SAMPLE_PATH


def load_sample_bytes() -> bytes:
    return sample_path().read_bytes()


def load_archive_sample_bytes() -> bytes:
    return archive_sample_path().read_bytes()


def ingest_raw(raw: bytes | str, *, source: str = "upload",
                filename: str | None = None,
                db_path: Path | str | None = None,
                fixed_batch_no: str | None = None) -> dict[str, Any]:
    """完整走一遍“解析 → 矛盾判定 → 事务保存并切换生效批次”。

    任何失败都不会切换生效批次：
      * SchemaError / ContradictionError → 422（数据本身问题）；
      * sqlite 保存异常 → 500（保存失败，事务已回滚，原批次保留）。
    """
    try:
        data = parse_json_bytes(raw)
    except SchemaError as exc:
        db.record_attempt(ok=False, source=source, code="schema",
                         reason=f"{exc.message}; {' | '.join(exc.details)}",
                         db_path=db_path)
        raise UploadError("invalid_data", exc.message, exc.details, 422) from exc

    try:
        assert_feasible(data)
    except ContradictionError as exc:
        db.record_attempt(ok=False, source=source, code="contradiction",
                         reason=str(exc), db_path=db_path)
        raise UploadError("contradiction", str(exc), [], 422) from exc

    raw_text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    try:
        summary = db.save_new_batch(
            data, raw_text=raw_text, source=source,
            batch_no=fixed_batch_no, db_path=db_path)
    except Exception as exc:  # 保存失败：事务回滚，原生效批次不动
        db.record_attempt(ok=False, source=source, code="save_failed",
                         reason=f"{type(exc).__name__}: {exc}", db_path=db_path)
        raise UploadError("save_failed",
                          f"批次保存失败，已沿用原生效批次：{type(exc).__name__}: {exc}",
                          [], 500) from exc

    db.record_attempt(ok=True, source=source, code="ok",
                     reason=filename or "", batch_id=summary["batch_id"],
                     db_path=db_path)
    return summary


def bootstrap_seed(*, db_path: Path | str | None = None,
                   force: bool = False) -> dict[str, Any] | None:
    """首次启动时把内置样例作为唯一生效批次入库（幂等）。

    若已有生效批次则什么都不做；``force=True`` 时再入库一个样例批次并切换。
    """
    db.init_schema(db_path)
    active = db.get_active_batch(db_path)
    if active is not None and not force:
        return active
    raw = load_sample_bytes()
    # 种子使用固定批号，便于文档/演示识别；重复引导时靠 active 存在性避免重复。
    return ingest_raw(raw, source="seed", filename="sample/sample.json",
                      db_path=db_path, fixed_batch_no="SAMPLE-0001")


def get_active_or_raise(db_path: Path | str | None = None) -> dict[str, Any]:
    active = db.get_active_batch(db_path)
    if active is None:
        raise UploadError("no_active_batch",
                          "数据库中还没有生效批次，请先上传 JSON 或载入内置样例。",
                          [], 503)
    return active


def resolve_selection(data: dict, selected: Any) -> list[int]:
    """把请求中的 selected（序号或配方 id 混合）归一化为去重升序的下标列表。"""
    if not isinstance(selected, list) or not selected:
        raise UploadError("bad_selection",
                          "请至少勾选 1 套配方（selected 为非空数组）。", [], 400)
    n = len(data["recipes"])
    ids = [r["id"] for r in data["recipes"]]
    id_to_idx = {rid: i for i, rid in enumerate(ids)}
    out: list[int] = []
    seen: set[int] = set()
    for item in selected:
        idx: int | None = None
        if isinstance(item, bool):
            raise UploadError("bad_selection", "勾选序号不能是布尔值。", [], 400)
        if isinstance(item, int):
            idx = item
        elif isinstance(item, str) and item.strip().lstrip("-").isdigit():
            idx = int(item.strip())
        elif isinstance(item, str):
            idx = id_to_idx.get(item)
            if idx is None:
                raise UploadError("bad_selection", f"勾选了不存在的配方编号：{item!r}",
                                  [], 400)
        else:
            raise UploadError("bad_selection",
                              f"勾选标识无法识别：{item!r}", [], 400)
        if idx is None or not (0 <= idx < n):
            raise UploadError("bad_selection",
                              f"配方序号 {item!r} 超出范围 0..{n - 1}。", [], 400)
        if idx not in seen:
            seen.add(idx)
            out.append(idx)
    return sorted(out)


def run_analysis(selected: Any, *, db_path: Path | str | None = None) -> dict[str, Any]:
    active = get_active_or_raise(db_path)
    data = active["data"]
    sel = resolve_selection(data, selected)
    analysis = analyze_selection(data, sel)
    selected_recipes = [
        {"index": i, "id": data["recipes"][i]["id"], "name": data["recipes"][i]["name"]}
        for i in sel
    ]
    return {
        "batch_id": active["batch_id"],
        "batch_no": active["batch_no"],
        "batch_name": active["name"],
        "created_at": active["created_at"],
        "counts": {
            "materials": active["n_materials"],
            "recipes": active["n_recipes"],
            "references": active["n_references"],
        },
        "selected_recipes": selected_recipes,
        **analysis,
    }


# ---------------------------------------------------------------------------
# 年度整理：核证参考记录归档（试算 + 确认发布）
# ---------------------------------------------------------------------------


def _ref_brief(data: dict, idx: int) -> dict[str, Any]:
    ref = data["references"][idx]
    return {"index": idx, "id": ref["id"], "name": ref["name"],
            "lo": float(ref["lo"]), "hi": float(ref["hi"])}


def run_archive_plan(selected: Any, *,
                     db_path: Path | str | None = None) -> dict[str, Any]:
    """对生效批次做归档试算（只读，不写库）：返回最小保留方案与撤下蕴含校验。"""
    active = get_active_or_raise(db_path)
    data = active["data"]
    try:
        candidates = normalize_candidates(data, selected)
    except ArchiveError as exc:
        raise UploadError("bad_archive_selection", str(exc), [], 400) from exc

    try:
        plan = plan_archive(data, candidates)
    except ArchiveError as exc:
        raise UploadError("bad_archive_selection", str(exc), [], 400) from exc

    refs = data["references"]
    return {
        "source_batch_id": active["batch_id"],
        "source_batch_no": active["batch_no"],
        "source_batch_name": active["name"],
        "counts": {
            "materials": active["n_materials"],
            "recipes": active["n_recipes"],
            "references": active["n_references"],
        },
        "max_candidates": 10,
        "candidates": [_ref_brief(data, i) for i in plan["candidate_indices"]],
        "stay_records": [_ref_brief(data, i) for i in plan["stay_indices"]],
        "kept_records": [_ref_brief(data, i) for i in plan["keep_indices"]],
        "removed_records": [_ref_brief(data, i) for i in plan["remove_indices"]],
        "removed_checks": plan["removed_checks"],
        "n_kept_from_candidates": plan["n_kept_from_candidates"],
        "n_removed": plan["n_removed"],
        "equivalent": plan["equivalent"],
        "subsets_checked": plan["subsets_checked"],
        "lp_solves": plan["lp_solves"],
        "elapsed_ms": plan["elapsed_ms"],
    }


def commit_archive(payload: Any, *,
                   db_path: Path | str | None = None) -> dict[str, Any]:
    """确认归档：用原材料、原配方与保留参考记录发布新批并切换生效指针。

    并发换报保护：请求必须携带试算时的源批次 id；若生效批次已被换掉，
    返回 409 ``batch_changed`` 提示重新核对，不写任何数据。
    保存失败时事务回滚，沿用当时的生效批次。
    """
    if not isinstance(payload, dict):
        raise UploadError("bad_json", "请求体必须是 JSON 对象。", [], 400)

    active = get_active_or_raise(db_path)
    source_id = payload.get("source_batch_id")
    if not isinstance(source_id, str) or not source_id.strip():
        raise UploadError("bad_archive_request",
                          "缺少 source_batch_id：请先在网页完成归档试算再确认。", [], 400)
    if source_id != active["batch_id"]:
        raise UploadError(
            "batch_changed",
            f"试算依据的原批已被换掉：试算批次 {source_id}，"
            f"当前生效批次 {active['batch_no']}（{active['batch_id']}）。请重新核对后再试算归档。",
            [], 409)

    data = active["data"]
    try:
        candidates = normalize_candidates(data, payload.get("selected"))
        plan = plan_archive(data, candidates)
    except ArchiveError as exc:
        raise UploadError("bad_archive_selection", str(exc), [], 400) from exc

    # 再次以 LP 确认新批可行域与原批相同（防止试算与确认之间数据被异常改动）。
    new_data = build_archived_data(data, plan["keep_indices"],
                                   new_name=str(payload.get("name") or "").strip() or None)
    try:
        assert_feasible(new_data)
    except ContradictionError as exc:
        raise UploadError("contradiction", str(exc), [], 422) from exc

    raw_text = json.dumps(new_data, ensure_ascii=False)
    try:
        summary = db.save_new_batch(
            new_data, raw_text=raw_text, source="archive",
            db_path=db_path)
    except Exception as exc:  # 事务回滚，原生效批次不动
        db.record_attempt(ok=False, source="archive", code="save_failed",
                          reason=f"{type(exc).__name__}: {exc}", db_path=db_path)
        raise UploadError(
            "save_failed",
            f"归档新批保存失败，已沿用当时的生效批次 {active['batch_no']}："
            f"{type(exc).__name__}: {exc}", [], 500) from exc

    db.record_attempt(ok=True, source="archive", code="ok",
                      reason=f"{active['batch_no']} -> {summary['batch_no']} "
                             f"remove={plan['n_removed']}",
                      batch_id=summary["batch_id"], db_path=db_path)
    latest = db.get_active_batch(db_path)
    return {
        "source_batch_id": active["batch_id"],
        "source_batch_no": active["batch_no"],
        "batch": summary,
        "active": _active_summary(latest) if latest else None,
        "kept_indices": plan["keep_indices"],
        "removed_indices": plan["remove_indices"],
        "kept_records": [_ref_brief(data, i) for i in plan["keep_indices"]],
        "removed_records": [_ref_brief(data, i) for i in plan["remove_indices"]],
        "equivalent": plan["equivalent"],
    }


def _active_summary(batch: dict) -> dict[str, Any]:
    return {
        "batch_id": batch["batch_id"],
        "batch_no": batch["batch_no"],
        "name": batch["name"],
        "source": batch["source"],
        "created_at": batch["created_at"],
        "n_materials": batch["n_materials"],
        "n_recipes": batch["n_recipes"],
        "n_references": batch["n_references"],
    }
