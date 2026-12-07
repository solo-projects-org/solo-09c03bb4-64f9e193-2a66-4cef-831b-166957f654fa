"""Flask 应用与 HTTP 路由。

页面：GET /                单页应用（勾选配方、逐套展示最小差额与复算明细、
                            年度整理核证记录归档试算与确认）
API： GET /healthz         健康检查
      GET /api/active      当前唯一生效批次（含归一化数据，供页面渲染）
      GET /api/batches     批次历史（只读）
      GET /api/batches/<id>
      GET /sample.json     内置样例 JSON（也可直接下载）
      GET /archive-sample.json   年度整理归档示例 JSON
      POST /api/upload     上传整批 JSON（application/json 或 multipart 文件）
      POST /api/load-sample     把内置样例作为新批次入库并生效
      POST /api/load-archive-sample  把归档示例作为新批次入库并生效
      POST /api/analyze    对勾选配方逐套求解最小差额
      POST /api/archive/plan    归档试算：最小保留子集（只读，不写库）
      POST /api/archive/commit  归档确认：发布归档新批（409=原批已被换掉）
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import (Flask, jsonify, render_template, request, send_file,
                   send_from_directory)

from . import db
from .services import (UploadError, commit_archive, get_active_or_raise,
                       ingest_raw, load_archive_sample_bytes,
                       load_sample_bytes, run_analysis, run_archive_plan,
                       archive_sample_path, sample_path)

BASE_DIR = Path(__file__).resolve().parent.parent


def create_app(config: dict[str, Any] | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024  # 32 MiB
    if config:
        app.config.update(config)

    # 建表（IF NOT EXISTS，多 worker 安全）；样例播种由 entrypoint / CLI 完成，
    # 这里仅在库完全为空且显式允许时兜底，避免测试/本地直接 flask run 无数据。
    db.init_schema(app.config.get("DB_PATH"))
    if app.config.get("AUTO_SEED", True):
        try:
            if db.get_active_batch(app.config.get("DB_PATH")) is None:
                from .services import bootstrap_seed
                bootstrap_seed(db_path=app.config.get("DB_PATH"))
        except Exception as exc:  # 样例缺失/损坏不应阻止应用启动，上传仍可用
            app.logger.warning("自动播种样例失败：%s", exc)

    # ------------------------------------------------------------------ 页面
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/healthz")
    def healthz():
        active = db.get_active_batch(app.config.get("DB_PATH"))
        return jsonify({"ok": True, "active_batch_no": active["batch_no"] if active else None})

    @app.get("/sample.json")
    def sample_json():
        return send_file(sample_path(), mimetype="application/json; charset=utf-8",
                         as_attachment=False, download_name="sample.json")

    @app.get("/archive-sample.json")
    def archive_sample_json():
        return send_file(archive_sample_path(),
                         mimetype="application/json; charset=utf-8",
                         as_attachment=False, download_name="archive-sample.json")

    # ------------------------------------------------------------------ API
    @app.get("/api/active")
    def api_active():
        try:
            active = get_active_or_raise(app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False, "error": {"code": exc.code,
                                                   "message": exc.message}}), exc.http_status
        return jsonify({"ok": True, "batch": _active_public(active)})

    @app.get("/api/batches")
    def api_batches():
        batches = db.list_batches(app.config.get("DB_PATH"))
        return jsonify({"ok": True, "batches": batches})

    @app.get("/api/batches/<batch_id>")
    def api_batch_detail(batch_id: str):
        batch = db.get_batch(batch_id, app.config.get("DB_PATH"))
        if batch is None:
            return jsonify({"ok": False, "error": {"code": "not_found",
                                                     "message": "批次不存在"}}), 404
        return jsonify({"ok": True, "batch": _active_public(batch)})

    @app.post("/api/upload")
    def api_upload():
        raw, filename = _read_upload_bytes()
        if raw is None:
            return jsonify({"ok": False,
                            "error": {"code": "empty_upload",
                                      "message": "未收到 JSON 内容：请上传 .json 文件或在请求体中提交 JSON。"}}), 400
        try:
            summary = ingest_raw(
                raw, source="upload", filename=filename,
                db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        active = db.get_active_batch(app.config.get("DB_PATH"))
        return jsonify({"ok": True, "batch": summary,
                        "active": _active_public(active) if active else None}), 201

    @app.post("/api/load-sample")
    def api_load_sample():
        try:
            summary = ingest_raw(
                load_sample_bytes(), source="sample_reload",
                filename="sample/sample.json",
                db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        active = db.get_active_batch(app.config.get("DB_PATH"))
        return jsonify({"ok": True, "batch": summary,
                        "active": _active_public(active) if active else None}), 201

    @app.post("/api/load-archive-sample")
    def api_load_archive_sample():
        try:
            summary = ingest_raw(
                load_archive_sample_bytes(), source="archive_sample",
                filename="sample/archive-sample.json",
                db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        active = db.get_active_batch(app.config.get("DB_PATH"))
        return jsonify({"ok": True, "batch": summary,
                        "active": _active_public(active) if active else None}), 201

    @app.post("/api/analyze")
    def api_analyze():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False,
                            "error": {"code": "bad_json",
                                      "message": "请求体必须是 JSON 对象，形如 {\"selected\": [0,1,2]}"}}), 400
        try:
            result = run_analysis(payload.get("selected"),
                                  db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        except Exception as exc:  # 求解器等意外错误：不影响批次与后续查数
            app.logger.exception("分析失败")
            return jsonify({"ok": False,
                            "error": {"code": "analysis_failed",
                                      "message": f"分析失败：{type(exc).__name__}: {exc}"}}), 500
        return jsonify({"ok": True, **result})

    # ----------------------------------------------------- 年度整理归档
    @app.post("/api/archive/plan")
    def api_archive_plan():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False,
                            "error": {"code": "bad_json",
                                      "message": "请求体必须是 JSON 对象，形如 {\"selected\": [0,1]}"}}), 400
        try:
            result = run_archive_plan(payload.get("selected"),
                                      db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        except Exception as exc:  # 求解器异常不影响生效批次
            app.logger.exception("归档试算失败")
            return jsonify({"ok": False,
                            "error": {"code": "archive_plan_failed",
                                      "message": f"归档试算失败：{type(exc).__name__}: {exc}"}}), 500
        return jsonify({"ok": True, **result})

    @app.post("/api/archive/commit")
    def api_archive_commit():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False,
                            "error": {"code": "bad_json",
                                      "message": "请求体必须是 JSON 对象"}}), 400
        try:
            result = commit_archive(payload, db_path=app.config.get("DB_PATH"))
        except UploadError as exc:
            return jsonify({"ok": False,
                            "error": {"code": exc.code, "message": exc.message,
                                       "details": exc.details}}), exc.http_status
        except Exception as exc:  # 兜底：任何意外都不改动生效批次
            app.logger.exception("归档确认失败")
            return jsonify({"ok": False,
                            "error": {"code": "archive_commit_failed",
                                      "message": f"归档确认失败：{type(exc).__name__}: {exc}"}}), 500
        active = db.get_active_batch(app.config.get("DB_PATH"))
        return jsonify({"ok": True,
                        "active": _active_public(active) if active else None,
                        **result}), 201

    # ------------------------------------------------------------- 错误处理
    @app.errorhandler(413)
    def too_large(_err):
        return jsonify({"ok": False,
                        "error": {"code": "payload_too_large",
                                  "message": "上传内容超过 32 MiB 上限。"}}), 413

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False,
                            "error": {"code": "not_found",
                                      "message": f"接口或资源不存在：{request.path}"}}), 404
        return render_template("index.html"), 404

    @app.errorhandler(500)
    def server_error(err):
        app.logger.exception("服务器内部错误：%s", err)
        return jsonify({"ok": False,
                        "error": {"code": "internal_error",
                                  "message": "服务器内部错误，请查看服务日志。"}}), 500

    return app


def _read_upload_bytes() -> tuple[bytes | None, str | None]:
    """支持 multipart 文件上传与直接 JSON 请求体。"""
    ctype = request.content_type or ""
    if "multipart/form-data" in ctype:
        f = request.files.get("file") or request.files.get("upload")
        if f is None:
            return None, None
        return f.read(), f.filename
    data = request.get_data(cache=False)
    if not data:
        return None, None
    # 若表单里带了 text 字段也兼容
    if "application/json" not in ctype and request.form.get("json"):
        return request.form["json"].encode("utf-8"), None
    return data, None


def _active_public(active: dict) -> dict:
    """返回给前端的生效批次：摘要 + 归一化数据。"""
    return {
        "batch_id": active["batch_id"],
        "batch_no": active["batch_no"],
        "name": active["name"],
        "source": active["source"],
        "created_at": active["created_at"],
        "n_materials": active["n_materials"],
        "n_recipes": active["n_recipes"],
        "n_references": active["n_references"],
        "data": active["data"],
    }


# 供 `flask --app app.web:create_app run` 使用
app = create_app()
