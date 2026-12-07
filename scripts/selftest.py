#!/usr/bin/env python3
"""关键功能自测：解析容错 / LP 数学正确性 / 矛盾与保存失败保旧批次 / HTTP 全链路。

用法：
    python3 scripts/selftest.py
退出码 0 表示全部通过。仅依赖 requirements.txt 中的 Flask/scipy（标准库 sqlite3）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db  # noqa: E402
from app.optimizer import ContradictionError, analyze_selection, assert_feasible, solve_recipe_gap  # noqa: E402
from app.schema import SchemaError, parse_batch, parse_json_bytes  # noqa: E402
from app.services import UploadError, bootstrap_seed, ingest_raw, run_analysis  # noqa: E402
from app.web import create_app  # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL  {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def approx(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


# ---------------------------------------------------------------------------
# 1. 样例解析与基本结构
# ---------------------------------------------------------------------------

def test_sample_parse() -> dict:
    section("1. 内置样例解析")
    raw = (ROOT / "sample" / "sample.json").read_bytes()
    d = parse_json_bytes(raw)
    check("样例含 7 种材料", len(d["materials"]) == 7, str(len(d["materials"])))
    check("样例含 8 套合格配方（≤80）", len(d["recipes"]) == 8, str(len(d["recipes"])))
    check("样例含 2 条参考配方", len(d["references"]) == 2, str(len(d["references"])))
    m = len(d["materials"])
    check("每套配方用量长度与材料数一致",
          all(len(r["usage"]) == m for r in d["recipes"]))
    check("每条参考用量长度与材料数一致",
          all(len(r["usage"]) == m for r in d["references"]))
    check("所有因子区间下端≤上端",
          all(x["lo"] <= x["hi"] for x in d["materials"]))
    check("所有核证区间下端≤上端",
          all(r["lo"] <= r["hi"] for r in d["references"]))
    check("用量均非负", all(u >= 0 for r in d["recipes"] for u in r["usage"]))
    assert_feasible(d)  # 不应抛 ContradictionError
    check("样例可行因子域非空", True)
    return d


# ---------------------------------------------------------------------------
# 2. 别名/多写法容错
# ---------------------------------------------------------------------------

def test_alias_parser() -> None:
    section("2. 字段别名与多种区间/用量写法")
    obj = {
        "批次名称": "别名测试",
        "材料": [
            {"材料编号": "m1", "材料名称": "甲", "factor": [0.5, 1.5]},
            {"材料编号": "m2", "材料名称": "乙", "factor_range": {"min": 0.2, "max": 0.8}},
            {"id": "m3", "name": "丙", "factor_min": 1.0, "factor_max": 2.0},
        ],
        "合格配方": [
            {"配方编号": "P1", "配方名称": "套1", "用料": [10, 20, 0]},
            {"配方编号": "P2", "配方名称": "套2", "用量": {"m1": 5, "乙": 25, "m3": 1}},
            {"id": "P3", "name": "套3",
             "usage": [{"material": "m1", "quantity": 1}, {"material": "m2", "quantity": 2},
                       {"material": "m3", "quantity": 3}]},
        ],
        "参考配方": [
            {"参考配方编号": "Q1", "名称": "参1", "用料": [1, 1, 1], "核证区间": [1, 3]},
        ],
    }
    d = parse_batch(obj)
    check("中文键顶层识别", d["name"].startswith("别名测试"), d["name"])
    check("数组区间解析", approx(d["materials"][0]["lo"], 0.5) and approx(d["materials"][0]["hi"], 1.5))
    check("对象区间解析", approx(d["materials"][1]["lo"], 0.2) and approx(d["materials"][1]["hi"], 0.8))
    check("独立上下限键解析", approx(d["materials"][2]["lo"], 1.0) and approx(d["materials"][2]["hi"], 2.0))
    check("数组用量对齐", d["recipes"][0]["usage"] == [10.0, 20.0, 0.0])
    check("字典用量按 id/名称混合解析", d["recipes"][1]["usage"] == [5.0, 25.0, 1.0],
          str(d["recipes"][1]["usage"]))
    check("明细数组用量解析", d["recipes"][2]["usage"] == [1.0, 2.0, 3.0])
    check("中文核证区间解析", approx(d["references"][0]["lo"], 1.0) and approx(d["references"][0]["hi"], 3.0))

    # 错误数据
    try:
        parse_batch({"materials": [{"id": "a", "factor_min": 2, "factor_max": 1}],
                     "recipes": [{"id": "r", "usage": [1]}]})
        check("反向区间应报错", False)
    except SchemaError:
        check("反向区间应报错", True)

    try:
        parse_batch({"materials": [{"id": "a", "factor_min": 0, "factor_max": 1}],
                     "recipes": [{"id": "r", "usage": [1] * 0}]})
        check("空用量/缺用料应报错", False)
    except SchemaError:
        check("缺用料应报错", True)

    too_many = {
        "materials": [{"id": "m", "factor_min": 0, "factor_max": 1}],
        "recipes": [{"id": f"r{i}", "usage": [1]} for i in range(81)],
    }
    try:
        parse_batch(too_many)
        check("超过 80 套应拒绝", False)
    except SchemaError as e:
        check("超过 80 套应拒绝", "80" in e.message, e.message)

    try:
        parse_json_bytes("{not json")
        check("非法 JSON 应抛 SchemaError", False)
    except SchemaError:
        check("非法 JSON 应抛 SchemaError", True)


# ---------------------------------------------------------------------------
# 3. 手工可解案例：精确验证 LP 数学
# ---------------------------------------------------------------------------

HAND_CASE = {
    "name": "手工两材料案例",
    "materials": [
        {"id": "f1", "name": "因子1", "factor_min": 1.0, "factor_max": 3.0},
        {"id": "f2", "name": "因子2", "factor_min": 2.0, "factor_max": 4.0},
    ],
    "recipes": [
        {"id": "A", "name": "A(1,0)", "usage": [1, 0]},
        {"id": "B", "name": "B(0,1)", "usage": [0, 1]},
        {"id": "C", "name": "C(1,1)", "usage": [1, 1]},
    ],
    "references": [
        {"id": "REF-SUM4", "name": "强制 f1+f2=4", "usage": [1, 1],
         "certified_min": 4.0, "certified_max": 4.0},
    ],
}


def test_hand_case_math() -> None:
    section("3. 手工案例 LP 精确值（f1∈[1,3], f2∈[2,4], f1+f2=4）")
    d = parse_batch(HAND_CASE)
    assert_feasible(d)
    sel = [0, 1, 2]

    rA = solve_recipe_gap(d, 0, sel)
    rB = solve_recipe_gap(d, 1, sel)
    rC = solve_recipe_gap(d, 2, sel)

    # 解析结论：
    #  A: gap = f1 - min(f1,f2)，在 f1≤f2 的线段上可取 0
    #  B: gap = f2 - min(f1,f2)，在 f2≤f1（即 f1≥2）可取 0
    #  C: gap = f1+f2 - min(f1,f2) = max(f1,f2)，在线段 f1+f2=4 上最小为 2（f1=f2=2）
    check("A 的最小差额 = 0（可并列最低）", approx(rA["gap"], 0, 1e-7), f"gap={rA['gap']}")
    check("B 的最小差额 = 0（可并列最低）", approx(rB["gap"], 0, 1e-7), f"gap={rB['gap']}")
    check("C 的最小差额 = 2.0", approx(rC["gap"], 2.0, 1e-6), f"gap={rC['gap']} lp={rC['optimal_gap']}")
    check("C 的最优因子为 (2,2)",
          approx(rC["factors"][0], 2.0, 1e-6) and approx(rC["factors"][1], 2.0, 1e-6),
          str(rC["factors"]))
    check("C 解下排放 A=2,B=2,C=4",
          all(approx(v, e, 1e-6) for v, e in zip(rC["emissions"], [2.0, 2.0, 4.0])),
          str(rC["emissions"]))
    check("C 解下最低排放=2 且 A/B 并列最低",
          approx(rC["min_emission"], 2.0, 1e-6) and set(rC["min_positions"]) == {0, 1},
          str(rC["min_positions"]))
    check("C 标记为非零差额", rC["tie"] is False)
    check("A/B 标记为零差额 tie", rA["tie"] and rB["tie"])

    # 自洽性：报告的因子必须落在区间与参考约束内，且排放可由因子×用量复算
    for r in (rA, rB, rC):
        f = r["factors"]
        ok_bounds = all(c["within"] for c in r["factor_checks"])
        ok_refs = all(c["satisfied"] for c in r["reference_checks"])
        check(f"目标{r['target_id']} 因子满足全部区间", ok_bounds)
        check(f"目标{r['target_id']} 满足参考核证区间", ok_refs,
              str([(c["id"], c["value"]) for c in r["reference_checks"]]))
        recomputed = [sum(d["recipes"][j]["usage"][k] * f[k] for k in range(2))
                      for j in sel]
        check(f"目标{r['target_id']} 排放与因子复算一致",
              all(approx(a, b, 1e-8) for a, b in zip(recomputed, r["emissions"])))
        g = r["target_emission"] - r["min_emission"]
        check(f"目标{r['target_id']} 差额=目标排放-最低排放", approx(g, r["gap"], 1e-8))

    # 全选分析入口结构
    ana = analyze_selection(d, sel)
    check("analyze_selection 返回 3 套结果", len(ana["results"]) == 3)


def test_contradiction() -> None:
    section("4. 矛盾数据识别（可行域为空）")
    bad = json.loads(json.dumps(HAND_CASE))
    bad["references"][0]["certified_min"] = 10.0
    bad["references"][0]["certified_max"] = 12.0  # f1+f2 最大仅 7
    d = parse_batch(bad)
    try:
        assert_feasible(d)
        check("矛盾参考区间应抛 ContradictionError", False)
    except ContradictionError:
        check("矛盾参考区间应抛 ContradictionError", True)
    try:
        ingest_raw(json.dumps(bad), source="test")  # 默认库！仅验证异常类型
        check("ingest 矛盾数据应抛 UploadError(contradiction)", False)
    except UploadError as e:
        check("ingest 矛盾数据应抛 UploadError(contradiction)", e.code == "contradiction", e.code)


# ---------------------------------------------------------------------------
# 5. SQLite + Flask 全链路（临时库）
# ---------------------------------------------------------------------------

def test_http_and_persistence() -> None:
    section("5. Flask 路由 + SQLite 批次语义（临时库）")
    tmpdir = tempfile.mkdtemp(prefix="carbon-selftest-")
    db_path = Path(tmpdir) / "test-carbon.db"
    app = create_app({"DB_PATH": str(db_path), "AUTO_SEED": False, "TESTING": True})
    client = app.test_client()

    # 初始化并播种样例
    active = bootstrap_seed(db_path=db_path)
    check("样例播种批号 SAMPLE-0001", active["batch_no"] == "SAMPLE-0001", active["batch_no"])

    resp = client.get("/healthz")
    check("GET /healthz 200", resp.status_code == 200 and resp.get_json()["ok"] is True,
          f"{resp.status_code} {resp.data[:120]!r}")
    check("healthz 显示生效批号", resp.get_json()["active_batch_no"] == "SAMPLE-0001")

    resp = client.get("/api/active")
    check("GET /api/active 200", resp.status_code == 200)
    body = resp.get_json()
    check("active 返回样例数据", body["ok"] and body["batch"]["batch_no"] == "SAMPLE-0001"
          and body["batch"]["n_recipes"] == 8)

    resp = client.get("/")
    check("GET / 渲染页面 200 且含标题", resp.status_code == 200 and "最小碳排差额" in resp.get_data(as_text=True))
    resp = client.get("/static/app.js")
    check("静态 app.js 可访问", resp.status_code == 200 and b"runAnalysis" in resp.data)
    resp = client.get("/sample.json")
    check("/sample.json 可下载", resp.status_code == 200 and json.loads(resp.data)["materials"])

    # 分析全部 8 套
    resp = client.post("/api/analyze", json={"selected": [0, 1, 2, 3, 4, 5, 6, 7]})
    check("POST /api/analyze 200", resp.status_code == 200, f"{resp.status_code} {resp.data[:300]!r}")
    ana = resp.get_json()
    check("分析回显批次号", ana["batch_no"] == "SAMPLE-0001")
    check("返回 8 套结果", len(ana["results"]) == 8)
    check("返回 selected_recipes 清单", len(ana["selected_recipes"]) == 8)
    for r in ana["results"]:
        check(f"结果#{r['target_index']} 差额非负且自洽",
              r["gap"] >= -1e-9 and approx(r["gap"], r["target_emission"] - r["min_emission"], 1e-7),
              f"gap={r['gap']}")
        check(f"结果#{r['target_index']} 因子/排放/贡献维度正确",
              len(r["factors"]) == 7 and len(r["emissions"]) == 8
              and len(r["contributions"]) == 8 and all(len(c) == 7 for c in r["contributions"]))
        check(f"结果#{r['target_index']} 参考约束全部满足",
              all(c["satisfied"] for c in r["reference_checks"]),
              str([(c["id"], c["value"], c["min"], c["max"]) for c in r["reference_checks"] if not c["satisfied"]]))
        # 独立复算：用响应里的因子与 active 数据重算
        active_data = client.get("/api/active").get_json()["batch"]["data"]
        rec = active_data["recipes"][r["target_index"]]
        recomputed = sum(u * f for u, f in zip(rec["usage"], r["factors"]))
        check(f"结果#{r['target_index']} 目标排放可独立复算", approx(recomputed, r["target_emission"], 1e-6),
              f"{recomputed} vs {r['target_emission']}")
    tie_ids = [r["target_index"] for r in ana["results"] if r["tie"]]
    check("全选样例时至少最低配方 R-C25-02(#7) 差额为 0", 7 in tie_ids, str(tie_ids))

    # 勾选子集：只选 4 套，结果数与顺序
    resp = client.post("/api/analyze", json={"selected": ["R-C40-01", 4, 5]})
    check("混合 id/下标选择 2 套（去重）", resp.status_code == 200 and len(resp.get_json()["results"]) == 2,
          f"{resp.status_code} {resp.data[:200]!r}")

    # 非法选择
    resp = client.post("/api/analyze", json={"selected": []})
    check("空选择 → 400", resp.status_code == 400 and resp.get_json()["error"]["code"] == "bad_selection")
    resp = client.post("/api/analyze", json={"selected": [99]})
    check("越界选择 → 400", resp.status_code == 400)
    resp = client.post("/api/analyze", data="not json", content_type="application/json")
    check("非 JSON 请求体 → 400", resp.status_code == 400)

    # 矛盾上传：原批次保留
    bad = json.dumps({
        "materials": [{"id": "m", "factor_min": 0, "factor_max": 1}],
        "recipes": [{"id": "r1", "usage": [1]}, {"id": "r2", "usage": [2]}],
        "references": [{"id": "q", "usage": [1], "certified_min": 99, "certified_max": 100}],
    }).encode()
    resp = client.post("/api/upload", data=bad, content_type="application/json")
    check("矛盾上传 → 422 contradiction",
          resp.status_code == 422 and resp.get_json()["error"]["code"] == "contradiction",
          f"{resp.status_code} {resp.data[:200]!r}")
    active_now = client.get("/api/active").get_json()["batch"]
    check("矛盾后生效批次仍是 SAMPLE-0001", active_now["batch_no"] == "SAMPLE-0001", active_now["batch_no"])

    # 格式错误上传
    resp = client.post("/api/upload", data=b"{bad json", content_type="application/json")
    check("坏 JSON 上传 → 422", resp.status_code == 422 and resp.get_json()["error"]["code"] == "invalid_data")
    resp = client.post("/api/upload", data=b"", content_type="application/json")
    check("空上传 → 400", resp.status_code == 400)
    check("坏数据后生效批次仍不变",
          client.get("/api/active").get_json()["batch"]["batch_no"] == "SAMPLE-0001")

    # multipart 文件上传手工案例 → 新批次生效
    hand_bytes = json.dumps(HAND_CASE).encode()
    resp = client.post(
        "/api/upload",
        data={"file": (io_bytes(hand_bytes), "hand-case.json")},
        content_type="multipart/form-data",
    )
    check("multipart 上传 → 201", resp.status_code == 201, f"{resp.status_code} {resp.data[:300]!r}")
    up = resp.get_json()
    new_no = up["batch"]["batch_no"]
    check("新批次号形如 BYYYYMMDD-####", new_no.startswith("B") and len(new_no) >= 13, new_no)
    check("上传响应 active 指向新批次", up["active"]["batch_no"] == new_no)
    active_now = client.get("/api/active").get_json()["batch"]
    check("生效批次已切换为新批次", active_now["batch_no"] == new_no)

    # 在新批次上分析手工案例，验证端到端数值
    resp = client.post("/api/analyze", json={"selected": [0, 1, 2]})
    ana2 = resp.get_json()
    check("新批次分析回显新批号", ana2["batch_no"] == new_no)
    by_target = {r["target_index"]: r for r in ana2["results"]}
    check("端到端 C 差额=2", approx(by_target[2]["gap"], 2.0, 1e-6), str(by_target[2]["gap"]))
    check("端到端 A/B 差额=0", approx(by_target[0]["gap"], 0, 1e-7) and approx(by_target[1]["gap"], 0, 1e-7))

    # 批次历史
    resp = client.get("/api/batches")
    batches = resp.get_json()["batches"]
    check("历史至少 2 个批次（样例+手工）", len(batches) >= 2, str(len(batches)))
    active_flags = [b for b in batches if b["is_active"]]
    check("恰好 1 个生效批次", len(active_flags) == 1 and active_flags[0]["batch_no"] == new_no)

    # 保存失败模拟：patch 保存函数抛错 → 500 且原批次保留
    import app.web as web_mod
    orig_save = db.save_new_batch

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("simulated disk I/O failure")

    web_mod.db.save_new_batch = boom  # services 通过 app.db 模块属性查找
    try:
        resp = client.post("/api/upload", data=json.dumps(HAND_CASE).encode(),
                          content_type="application/json")
        check("保存失败 → 500 save_failed",
              resp.status_code == 500 and resp.get_json()["error"]["code"] == "save_failed",
              f"{resp.status_code} {resp.data[:200]!r}")
        active_after_fail = client.get("/api/active").get_json()["batch"]
        check("保存失败后沿用原批次", active_after_fail["batch_no"] == new_no,
              active_after_fail["batch_no"])
    finally:
        web_mod.db.save_new_batch = orig_save

    # 失败记录已写入 upload_attempts
    conn = db.connect(db_path)
    try:
        n_fail = conn.execute("SELECT COUNT(*) c FROM upload_attempts WHERE ok=0").fetchone()["c"]
        n_ok = conn.execute("SELECT COUNT(*) c FROM upload_attempts WHERE ok=1").fetchone()["c"]
    finally:
        conn.close()
    check("上传尝试审计记录存在失败条目", n_fail >= 3, f"fail={n_fail}")
    check("上传尝试审计记录存在成功条目", n_ok >= 2, f"ok={n_ok}")

    return str(db_path)


def io_bytes(b: bytes):
    import io
    return io.BytesIO(b)


# ---------------------------------------------------------------------------
# 6. 并发换报与查数
# ---------------------------------------------------------------------------

def test_concurrency() -> None:
    section("6. 并发：换报期间持续查数")
    tmpdir = tempfile.mkdtemp(prefix="carbon-conc-")
    db_path = Path(tmpdir) / "c.db"
    bootstrap_seed(db_path=db_path)
    # 以 8 套样例为基底做微小区间扰动，保证换批后读线程的 8 个下标始终合法。
    sample_obj = json.loads((ROOT / "sample" / "sample.json").read_text(encoding="utf-8"))
    errors: list[Exception] = []
    stop = threading.Event()

    def reader():
        try:
            for _ in range(40):
                if stop.is_set():
                    break
                res = run_analysis([0, 1, 2, 3, 4, 5, 6, 7], db_path=db_path)
                assert len(res["results"]) == 8
                for r in res["results"]:
                    assert r["gap"] >= -1e-9
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def writer():
        try:
            for k in range(6):
                case = json.loads(json.dumps(sample_obj))
                case["materials"][0]["factor_min"] = 0.70 + 0.001 * k  # 仍可行
                ingest_raw(json.dumps(case, ensure_ascii=False),
                           source="concurrency", db_path=db_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(3)] + [threading.Thread(target=writer)]
    for t in threads: t.start()
    for t in threads: t.join(timeout=120)
    stop.set()
    check("并发读写无异常", not errors, repr(errors[:2]))
    batches = db.list_batches(db_path)
    check("并发后批次全部落库且恰好一个生效",
          len(batches) >= 7 and sum(1 for b in batches if b["is_active"]) == 1,
          f"batches={len(batches)}")


# ---------------------------------------------------------------------------
# 7. JS 语法检查（若 node 可用）
# ---------------------------------------------------------------------------

def test_js_syntax() -> None:
    section("7. 前端 JS 语法")
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        print("  SKIP  node 不可用，跳过 node --check")
        return
    p = subprocess.run([node, "--check", str(ROOT / "static" / "app.js")],
                       capture_output=True, text=True)
    check("node --check static/app.js", p.returncode == 0, p.stderr.strip())


def main() -> int:
    print(f"项目根目录：{ROOT}")
    try:
        test_sample_parse()
        test_alias_parser()
        test_hand_case_math()
        test_contradiction()
        test_http_and_persistence()
        test_concurrency()
        test_js_syntax()
    except Exception:
        global FAIL
        FAIL += 1
        FAILURES.append("未捕获异常:\n" + traceback.format_exc())
        print("\n!!! 自测抛出未捕获异常：")
        traceback.print_exc()

    print("\n" + "=" * 60)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAIL:
        print("失败明细：")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("全部自测通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
