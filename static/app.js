/* 预制厂碳盘查前端：批次加载、勾选、自动求解、复算明细、上传换批、历史。 */
"use strict";

const state = {
  active: null,          // /api/active 返回的 batch（含 data）
  selected: new Set(),   // 勾选的配方下标
  results: null,         // /api/analyze 响应
  expanded: new Set(),   // 已展开明细的结果序号（results.results 的下标）
  analyzeSeq: 0,
  archiveCandidates: new Set(), // 年度整理：勾选的待整理核证记录下标（≤10）
  archivePlan: null,     // /api/archive/plan 响应
  archiveBusy: false,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/* ---------------- 格式化与转义 ---------------- */

function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtNum(x, digits = 4) {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  const r = Math.round(x * 10 ** digits) / 10 ** digits;
  return r.toLocaleString("zh-CN", { maximumFractionDigits: digits });
}

function fmtSmart(x, sig = 6) {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  if (x === 0) return "0";
  const a = Math.abs(x);
  if (a >= 1e6 || a < 1e-5) return x.toExponential(3);
  return String(parseFloat(x.toPrecision(sig)));
}

function fmtFactor(x) { return fmtSmart(x, 6); }

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString("zh-CN", { hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function toast(msg, type = "") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (type ? " " + type : "");
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3200);
}

function showAlert(kind, message, details = []) {
  const box = $("#alertBox");
  let html = esc(message);
  if (details && details.length) {
    html += "<ul>" + details.map(d => `<li>${esc(d)}</li>`).join("") + "</ul>";
  }
  box.className = "alert " + kind;
  box.innerHTML = html;
  box.hidden = false;
  if (kind === "success") {
    clearTimeout(showAlert._t);
    showAlert._t = setTimeout(() => { box.hidden = true; }, 9000);
  }
}
function clearAlert() { const b = $("#alertBox"); b.hidden = true; b.innerHTML = ""; }

/* ---------------- API ---------------- */

async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  let body = null;
  try { body = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok || (body && body.ok === false)) {
    const err = new Error((body && body.error && body.error.message) || `请求失败（HTTP ${res.status}）`);
    err.code = body && body.error ? body.error.code : null;
    err.details = body && body.error ? body.error.details : [];
    err.status = res.status;
    throw err;
  }
  return body;
}

/* ---------------- 批次渲染 ---------------- */

function renderBatch() {
  const b = state.active;
  if (!b) return;
  $("#batchNo").textContent = b.batch_no;
  $("#batchMeta").textContent = `${b.name} · ${fmtTime(b.created_at)}`;
  $("#resultBatch").textContent = `生效批次 ${b.batch_no}`;

  $("#summaryChips").innerHTML =
    `<span class="chip">材料 ${b.n_materials} 种</span>` +
    `<span class="chip">合格配方 ${b.n_recipes} 套</span>` +
    `<span class="chip neutral">核证参考配方 ${b.n_references} 条</span>` +
    `<span class="chip neutral">来源：${b.source === "seed" ? "内置样例" : b.source === "sample_reload" ? "样例重新载入" : "上传"}</span>`;

  const refPanel = $("#referencePanel");
  if (!b.data.references.length) {
    refPanel.innerHTML = `<div class="ref-empty">本批次未提供参考配方核证区间，可行因子仅受材料闭区间约束。</div>`;
  } else {
    refPanel.innerHTML = b.data.references.map(r => `
      <div class="ref-line">
        <span class="ref-id">${esc(r.id)}</span>
        <span>${esc(r.name)}</span>
        <span class="ref-range">核证总排放 ∈ [${fmtSmart(r.lo)}, ${fmtSmart(r.hi)}] kgCO₂e/m³</span>
      </div>`).join("");
  }

  renderRecipeTable();
  updateSelectionCount();
  renderArchiveTable();
}

/* ---------------- 年度整理归档 ---------------- */

const ARCHIVE_MAX = 10;

function renderArchiveTable() {
  const b = state.active;
  const thead = $("#archiveTable thead");
  const tbody = $("#archiveTable tbody");
  const wrap = $("#archivePlanWrap");
  if (wrap) wrap.hidden = true;
  state.archivePlan = null;
  if (!b) return;
  const refs = b.data.references || [];

  if (!refs.length) {
    thead.innerHTML = "";
    tbody.innerHTML = `<tr><td class="ref-empty">本批次没有核证参考记录，无需年度整理。</td></tr>`;
    updateArchiveCount();
    return;
  }

  thead.innerHTML = `<tr>
      <th class="col-check">待整理</th>
      <th class="recipe-cell">核证参考记录（上下限整体留/撤）</th>
      <th class="num">核证下限 L</th>
      <th class="num">核证上限 U</th>
      <th>状态</th>
    </tr>`;

  tbody.innerHTML = refs.map((r, i) => {
    const checked = state.archiveCandidates.has(i);
    const disabled = !checked && state.archiveCandidates.size >= ARCHIVE_MAX;
    return `<tr data-ref-idx="${i}" class="${checked ? "checked" : ""}">
      <td class="col-check"><input type="checkbox" class="arc-chk" data-idx="${i}"
          ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}
          aria-label="勾选 ${esc(r.name)} 为待整理记录"></td>
      <td class="recipe-cell">
        <span class="r-name">${esc(r.name)}</span>
        <span class="r-id">${esc(r.id)} · 核证记录 #${i + 1}</span>
      </td>
      <td class="num">${fmtSmart(r.lo)}</td>
      <td class="num">${fmtSmart(r.hi)}</td>
      <td class="arc-status" data-status="${i}">${checked ? "候选撤下（待试算）" : "照留新批"}</td>
    </tr>`;
  }).join("");
  updateArchiveCount();
}

function updateArchiveCount() {
  const n = state.active ? (state.active.data.references || []).length : 0;
  const el = $("#archiveSelCount");
  el.textContent = `待整理候选 ${state.archiveCandidates.size} / ${ARCHIVE_MAX} 条（共 ${n} 条核证记录）`;
}

function archiveCandidatesSorted() {
  return Array.from(state.archiveCandidates).sort((a, b) => a - b);
}

function resetArchiveSelection() {
  state.archiveCandidates = new Set();
  state.archivePlan = null;
  const wrap = $("#archivePlanWrap");
  if (wrap) { wrap.hidden = true; wrap.innerHTML = ""; }
}

async function runArchivePlan() {
  if (!state.active) return;
  const sel = archiveCandidatesSorted();
  const wrap = $("#archivePlanWrap");
  if (!sel.length) {
    showAlert("warn", "请先勾选至少 1 条待整理的核证记录（最多 10 条）。");
    return;
  }
  state.archiveBusy = true;
  wrap.hidden = false;
  wrap.innerHTML = `<div class="results-status"><span class="spinner"></span>
    正在枚举保留子集并做可行域等价 LP 校验（候选 ${sel.length} 条，最多 2^${sel.length}=${2 ** sel.length} 个子集）…</div>`;
  try {
    const plan = await apiFetch("/api/archive/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected: sel }),
    });
    // 试算期间可能已换报：源批次与当前生效批次不一致则要求重新核对。
    if (state.active && plan.source_batch_id !== state.active.batch_id) {
      wrap.hidden = true;
      showAlert("warn", `试算依据的批次已切换（当前生效 ${state.active.batch_no}），请重新勾选并试算。`);
      return;
    }
    state.archivePlan = plan;
    renderArchivePlan(plan);
  } catch (err) {
    wrap.innerHTML = `<div class="results-status" style="color:var(--danger)">试算失败：${esc(err.message)}</div>`;
  } finally {
    state.archiveBusy = false;
  }
}

function renderArchivePlan(plan) {
  const wrap = $("#archivePlanWrap");
  const removedChecks = plan.removed_checks || [];
  const checkRows = removedChecks.length
    ? removedChecks.map(c => `
      <tr>
        <td><b>${esc(c.id)}</b><div class="factor-range">${esc(c.name)} · #${c.index + 1}</div></td>
        <td class="num">[${fmtSmart(c.lo)}, ${fmtSmart(c.hi)}]</td>
        <td class="num">[${fmtSmart(c.min_on_kept_domain)}, ${fmtSmart(c.max_on_kept_domain)}]</td>
        <td>${c.holds ? '<span class="ok">✓ 仍被蕴含</span>' : '<span class="bad">✗ 会改变可行域</span>'}</td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="factor-range">本次没有撤下任何候选记录（全部候选均为不可撤约束，已全部保留）。</td></tr>`;

  wrap.innerHTML = `
    <div class="plan-summary">
      <span class="badge tie">可行域与原批完全相同：${plan.equivalent ? "是" : "否"}</span>
      <span class="chip neutral">候选 ${plan.n_candidates ?? plan.candidates.length} 条</span>
      <span class="chip">保留 ${plan.kept_records.length} 条（其中候选留 ${plan.n_kept_from_candidates} 条）</span>
      <span class="chip neutral">撤下 ${plan.removed_records.length} 条</span>
      <span class="chip neutral">枚举子集 ${plan.subsets_checked} 个 · LP ${plan.lp_solves} 次 · ${fmtNum(plan.elapsed_ms, 1)} ms</span>
    </div>
    <div class="plan-columns">
      <div class="plan-block plan-keep">
        <h4>保留项（随原材料、原配方发布到新批，${plan.kept_records.length} 条）</h4>
        <ul class="plan-list">
          ${plan.kept_records.map(r => `<li><span class="ok">留</span> <b>${esc(r.id)}</b>
            <span class="factor-range">${esc(r.name)}</span>
            <span class="factor-range">[${fmtSmart(r.lo)}, ${fmtSmart(r.hi)}]</span></li>`).join("")}
        </ul>
      </div>
      <div class="plan-block plan-remove">
        <h4>撤下项（留在旧批，${plan.removed_records.length} 条）</h4>
        <ul class="plan-list">
          ${plan.removed_records.length
            ? plan.removed_records.map(r => `<li><span class="bad">撤</span> <b>${esc(r.id)}</b>
                <span class="factor-range">${esc(r.name)}</span>
                <span class="factor-range">[${fmtSmart(r.lo)}, ${fmtSmart(r.hi)}]</span></li>`).join("")
            : `<li class="factor-range">无撤下项。</li>`}
        </ul>
      </div>
    </div>
    <details class="plan-checks" ${removedChecks.length ? "" : "hidden"}>
      <summary>撤下记录的可行域蕴含校验（在保留域上的极值仍落在各自核证闭区间内）</summary>
      <div class="table-scroll">
        <table class="mini-table">
          <thead><tr><th>撤下记录</th><th>原核证闭区间</th><th>保留域上的取值范围</th><th>结论</th></tr></thead>
          <tbody>${checkRows}</tbody>
        </table>
      </div>
    </details>
    <div class="plan-actions">
      <button class="btn btn-primary" id="btnOpenArchiveConfirm">确认发布归档新批</button>
      <span class="toolbar-hint">确认后用原材料、原配方与保留记录发布新批；发布失败则沿用当时的生效批次。</span>
    </div>`;
}

function openArchiveConfirm() {
  const plan = state.archivePlan;
  if (!plan) { showAlert("warn", "请先试算归档方案。"); return; }
  const body = $("#archiveModalBody");
  body.innerHTML = `
    <p>将基于原批 <b>${esc(plan.source_batch_no)}</b> 发布归档新批：</p>
    <ul class="plan-list">
      <li>原材料（${state.active.n_materials} 种）与合格配方（${state.active.n_recipes} 套）<b>原样保留</b>；</li>
      <li>核证参考记录保留 <b>${plan.kept_records.length}</b> 条、撤下 <b>${plan.removed_records.length}</b> 条（撤下项留在旧批）；</li>
      <li>已通过 LP 校验：新批允许的整组材料因子取值与原批<b>完全相同</b>；</li>
      <li>发布在单个 SQLite 事务内完成；若保存失败，自动沿用当时的生效批次。</li>
    </ul>
    <div class="plan-keep mini-note">保留：${plan.kept_records.map(r => esc(r.id)).join("、") || "（无）"}</div>
    <div class="plan-remove mini-note">撤下：${plan.removed_records.map(r => esc(r.id)).join("、") || "（无）"}</div>
    <label class="archive-name-label" for="archiveNameInput">新批名称（可选）</label>
    <input type="text" id="archiveNameInput" class="archive-name-input"
           placeholder="默认：原批名 + “（年度整理归档）”" maxlength="120">`;
  $("#archiveModal").hidden = false;
}

function closeArchiveConfirm() { $("#archiveModal").hidden = true; }

async function confirmArchive() {
  const plan = state.archivePlan;
  if (!plan || state.archiveBusy) return;
  const name = ($("#archiveNameInput")?.value || "").trim();
  const btn = $("#btnArchiveConfirm");
  btn.disabled = true;
  state.archiveBusy = true;
  try {
    const body = await apiFetch("/api/archive/commit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_batch_id: plan.source_batch_id,
        selected: archiveCandidatesSorted(),
        name: name || undefined,
      }),
    });
    closeArchiveConfirm();
    showAlert("success",
      `归档新批已发布并生效：${body.batch.batch_no}（保留 ${body.kept_records.length} 条、撤下 ${body.removed_records.length} 条核证记录）；原批 ${body.source_batch_no} 已归档保留。`);
    await refreshActive({ selectAll: true });
    toast(`已切换到归档新批 ${body.batch.batch_no}`, "success");
  } catch (err) {
    if (err.code === "batch_changed") {
      closeArchiveConfirm();
      showAlert("warn", `${err.message} 请重新核对生效批次后再试算。`);
      await refreshActive({ selectAll: false });
    } else if (err.code === "save_failed") {
      showAlert("error", `${err.message} 当前继续沿用原生效批次。`);
    } else {
      showAlert("error", `归档确认失败：${err.message}`, err.details || []);
    }
  } finally {
    btn.disabled = false;
    state.archiveBusy = false;
  }
}

async function loadArchiveSample() {
  clearAlert();
  toast("正在载入归档示例批次（6 条核证参考）…");
  try {
    const body = await apiFetch("/api/load-archive-sample", { method: "POST" });
    applyActive(body.active, { selectAll: true });
    showAlert("success",
      `归档示例已作为新批 ${body.batch.batch_no} 入库并生效。可在“年度整理”区勾选 REF-C、REF-D、REF-E、REF-F 试算。`);
    runAnalysis();
    toast(`归档示例批次 ${body.batch.batch_no} 已生效`, "success");
  } catch (err) {
    showAlert("error", `归档示例载入失败，原批次继续使用：${err.message}`, err.details || []);
  }
}

function renderRecipeTable() {
  const d = state.active.data;
  const thead = $("#recipeTable thead");
  const tbody = $("#recipeTable tbody");

  thead.innerHTML = `<tr>
      <th class="col-check"><input type="checkbox" id="chkAll" title="全选/清空"></th>
      <th class="recipe-cell">配方（每立方米用料）</th>
      ${d.materials.map(m => `
        <th>
          <span class="mat-name" title="${esc(m.name)}">${esc(m.name)}</span>
          <span class="mat-range">${esc(m.id)} · [${fmtFactor(m.lo)}, ${fmtFactor(m.hi)}]</span>
        </th>`).join("")}
    </tr>`;

  tbody.innerHTML = d.recipes.map((r, i) => {
    const checked = state.selected.has(i);
    return `<tr data-idx="${i}" class="${checked ? "checked" : ""}">
      <td class="col-check"><input type="checkbox" class="row-chk" data-idx="${i}" ${checked ? "checked" : ""} aria-label="勾选 ${esc(r.name)}"></td>
      <td class="recipe-cell">
        <span class="r-name">${esc(r.name)}</span>
        <span class="r-id">${esc(r.id)} · #${i + 1}</span>
      </td>
      ${r.usage.map((u, k) => `<td class="${u === 0 ? "cell-zero" : ""}" title="${esc(d.materials[k].name)}：${fmtSmart(u)}">${Number.isInteger(u) ? u.toLocaleString("zh-CN") : fmtNum(u, 4)}</td>`).join("")}
    </tr>`;
  }).join("");

  syncChkAll();
}

function syncChkAll() {
  const all = $("#chkAll");
  if (!all || !state.active) return;
  const n = state.active.data.recipes.length;
  const sel = state.selected.size;
  all.checked = sel === n && n > 0;
  all.indeterminate = sel > 0 && sel < n;
}

function updateSelectionCount() {
  $("#selCount").textContent = `已选 ${state.selected.size} / ${state.active ? state.active.data.recipes.length : 0} 套`;
}

function selectedSorted() {
  return Array.from(state.selected).sort((a, b) => a - b);
}

function applyActive(batch, { selectAll = false } = {}) {
  state.active = batch;
  state.selected = new Set();
  state.results = null;
  state.expanded = new Set();
  resetArchiveSelection();
  if (selectAll && batch) {
    batch.data.recipes.forEach((_, i) => state.selected.add(i));
  }
  renderBatch();
  renderResultsPlaceholder();
}

/* ---------------- 求解与结果渲染 ---------------- */

function renderResultsPlaceholder() {
  const status = $("#resultsStatus");
  const table = $("#resultTable");
  table.hidden = true;
  $("#resultTbody").innerHTML = "";
  $("#btnExport").disabled = true;
  if (!state.active) { status.textContent = "正在加载生效批次…"; return; }
  if (state.selected.size === 0) {
    status.innerHTML = `<span>请在上方勾选至少 1 套配方，系统将逐套计算它与入选配方最低排放之间的最小可达差额。</span>`;
  } else {
    status.textContent = `已勾选 ${state.selected.size} 套，等待计算…`;
  }
}

let analyzeTimer = null;
function scheduleAnalyze(delay = 280) {
  clearTimeout(analyzeTimer);
  analyzeTimer = setTimeout(runAnalysis, delay);
}

async function runAnalysis() {
  if (!state.active) return;
  const sel = selectedSorted();
  const status = $("#resultsStatus");
  const table = $("#resultTable");
  $("#btnExport").disabled = true;

  if (sel.length === 0) {
    state.results = null;
    renderResultsPlaceholder();
    return;
  }

  const seq = ++state.analyzeSeq;
  status.innerHTML = `<span class="spinner"></span>正在对 ${sel.length} 套入选配方分别求解线性规划（因子区间 + 参考核证区间）…`;
  table.hidden = true;

  try {
    const data = await apiFetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected: sel }),
    });
    if (seq !== state.analyzeSeq) return; // 已有更新的请求
    state.results = data;
    $("#resultBatch").textContent = `生效批次 ${data.batch_no}`;
    // 若服务端生效批次与页面不一致（例如他处完成了整批换报），以服务端为准：
    // 重新拉取批次并全选计算（refreshActive 会自行触发一次分析）。
    if (state.active && data.batch_id !== state.active.batch_id) {
      showAlert("warn", `检测到生效批次已在他处切换为 ${data.batch_no}，页面已同步到最新批次并重新计算。`);
      await refreshActive({ selectAll: true });
      return;
    }
    renderResults();
  } catch (err) {
    if (seq !== state.analyzeSeq) return;
    status.innerHTML = `<span style="color:var(--danger)">计算失败：${esc(err.message)}</span>` +
      (err.details && err.details.length ? `<ul>${err.details.map(d => `<li>${esc(d)}</li>`).join("")}</ul>` : "");
  }
}

function renderResults() {
  const data = state.results;
  const status = $("#resultsStatus");
  const table = $("#resultTable");
  if (!data || !data.results.length) { renderResultsPlaceholder(); return; }

  const nTie = data.results.filter(r => r.tie).length;
  status.innerHTML = `批次 <b>${esc(data.batch_no)}</b> · 共 ${data.results.length} 套结果；
    其中 <b style="color:var(--ok)">${nTie}</b> 套最小差额为 0（可在某组可行因子下达到最低排放，允许并列）。
    每套使用各自最优因子，明细含当时全部入选配方排放与逐项贡献。`;

  // 按差额升序展示（稳定），序号即排名；数据下标 k 用于取结果。
  const order = data.results.map((r, k) => ({ r, k }))
    .sort((a, b) => (a.r.gap - b.r.gap) || (a.k - b.k));

  const recipes = state.active.data.recipes;
  const tbody = $("#resultTbody");
  tbody.innerHTML = order.map(({ r, k }, rankIdx) => {
    const target = recipes[r.target_index];
    const gapCls = r.tie ? "zero" : "pos";
    const badge = r.tie
      ? `<span class="badge tie">差额为 0 · 可并列最低</span>`
      : `<span class="badge gap">最小差额 ${fmtNum(r.gap, 4)}</span>`;
    const expanded = state.expanded.has(k);
    return `
      <tr class="sum-row" data-k="${k}">
        <td class="col-rank">${rankIdx + 1}</td>
        <td>
          <div style="font-weight:700">${esc(r.target_name)}</div>
          <div style="font-family:var(--mono);font-size:11px;color:var(--muted)">${esc(r.target_id)} · 配方 #${r.target_index + 1}</div>
        </td>
        <td class="num"><span class="gap-value ${gapCls}">${fmtNum(r.gap, 4)}</span><span class="gap-unit">kgCO₂e/m³</span></td>
        <td>${badge}</td>
        <td class="col-actions">
          <button class="row-toggle ${expanded ? "open" : ""}" data-toggle="${k}" aria-expanded="${expanded}">
            <span class="chev">▶</span>${expanded ? "收起明细" : "复算明细"}
          </button>
        </td>
      </tr>
      <tr class="detail-row" id="detail-row-${k}" ${expanded ? "" : "hidden"}>
        <td colspan="5"><div class="detail-wrap" id="detail-wrap-${k}">${expanded ? buildDetail(r, k) : ""}</div></td>
      </tr>`;
  }).join("");

  table.hidden = false;
  $("#btnExport").disabled = false;
  const expandAllBtn = $("#btnExpandAll");
  if (expandAllBtn) {
    expandAllBtn.textContent = state.expanded.size === data.results.length ? "全部收起明细" : "全部展开明细";
  }
}

function selectedRecipeInfo(idx) {
  const sr = state.results && state.results.selected_recipes ? state.results.selected_recipes.find(x => x.index === idx) : null;
  if (sr) return { id: sr.id, name: sr.name };
  const rec = state.active.data.recipes[idx];
  return { id: rec.id, name: rec.name };
}

function buildDetail(r, k) {
  const d = state.active.data;

  const factorRows = r.factor_checks.map(c => `
    <tr>
      <td>${esc(c.name)}<div class="factor-range">${esc(c.id)}${c.unit ? " · " + esc(c.unit) : ""}</div></td>
      <td class="factor-range">[${fmtFactor(c.min)}, ${fmtFactor(c.max)}]</td>
      <td class="factor-chosen">${fmtFactor(c.value)} ${c.within ? "✓" : "⚠"}</td>
    </tr>`).join("");

  const emissionRows = r.selected.map((idx, k) => {
    const rec = selectedRecipeInfo(idx);
    const isTarget = idx === r.target_index;
    const isMin = r.min_positions.includes(k);
    const cls = (isTarget ? "is-target " : "") + (isMin ? "is-min" : "");
    const tags = [];
    if (isTarget) tags.push("目标");
    if (isMin) tags.push("最低");
    return `<tr class="${cls.trim()}">
      <td>${esc(rec.name)} <span class="factor-range">${esc(rec.id)}</span> ${tags.map(t => `<span class="badge min-tag" style="margin-left:4px">${t}</span>`).join("")}</td>
      <td class="num">${fmtNum(r.emissions[k], 4)}</td>
    </tr>`;
  }).join("");

  const refRows = r.reference_checks.length
    ? r.reference_checks.map(c => `
        <div>${c.satisfied ? '<span class="ok">✓ 满足</span>' : '<span class="bad">✗ 违反</span>'}
          <span class="ref-id">${esc(c.id)}</span> ${esc(c.name)}：
          复算总排放 <b>${fmtNum(c.value, 3)}</b> ∈ [${fmtSmart(c.min)}, ${fmtSmart(c.max)}]</div>`).join("")
    : `<div class="factor-range">本批次无参考配方约束。</div>`;

  const contribHead = `<tr><th>配方 ＼ 材料</th>${d.materials.map(m => `<th title="${esc(m.name)}">${esc(m.id)}</th>`).join("")}<th>合计</th></tr>`;
  const contribBody = r.selected.map((idx, k) => {
    const rec = selectedRecipeInfo(idx);
    return `<tr>
      <td>${esc(rec.id)}</td>
      ${r.contributions[k].map(v => `<td>${fmtSmart(v, 5)}</td>`).join("")}
      <td><b>${fmtNum(r.emissions[k], 4)}</b></td>
    </tr>`;
  }).join("");

  return `
    <div class="detail-grid">
      <div class="detail-block">
        <h4>① 达到最小差额的一组因子（各材料共用）</h4>
        <div class="table-scroll" style="max-height:340px">
          <table class="mini-table">
            <thead><tr><th>材料</th><th>闭区间</th><th>选取因子 f*</th></tr></thead>
            <tbody>${factorRows}</tbody>
          </table>
        </div>
        <div class="ref-checks">${refRows}</div>
      </div>
      <div class="detail-block">
        <h4>② 该因子下各入选配方的总排放（E = Σ 用量×因子）</h4>
        <div class="table-scroll" style="max-height:340px">
          <table class="mini-table">
            <thead><tr><th>入选配方</th><th>总排放 kgCO₂e/m³</th></tr></thead>
            <tbody>${emissionRows}</tbody>
          </table>
        </div>
        <p class="detail-note">目标配方 ${esc(r.target_name)} 的差额 = ${fmtNum(r.target_emission, 4)} − 最低 ${fmtNum(r.min_emission, 4)} =
          <b style="color:${r.tie ? "var(--ok)" : "var(--accent)"}">${fmtNum(r.gap, 6)}</b>。
          求解器最优值 δ*=${fmtNum(r.optimal_gap, 6)}（${esc(r.solver)}）。</p>
        <div class="contrib-toggle">
          <button class="row-toggle" data-contrib="${r.target_index}-${Math.random().toString(36).slice(2, 7)}">
            <span class="chev">▶</span>展开逐项贡献（复算明细）
          </button>
          <div class="contrib-table-wrap" hidden>
            <table class="mini-table">
              <thead>${contribHead}</thead>
              <tbody>${contribBody}</tbody>
            </table>
          </div>
        </div>
        <div class="detail-actions">
          <button class="btn btn-small btn-primary" data-copy="${k ?? state.results.results.indexOf(r)}">复制该套复算 JSON</button>
        </div>
      </div>
    </div>`;
}

function buildCopyPayload(r) {
  const d = state.active.data;
  return {
    batch_no: state.results.batch_no,
    batch_id: state.results.batch_id,
    target: { index: r.target_index, id: r.target_id, name: r.target_name },
    min_gap: r.gap,
    optimal_gap_lp: r.optimal_gap,
    zero_gap_can_tie_minimum: r.tie,
    factors: r.factor_checks.map(c => ({
      material_id: c.id, material_name: c.name, unit: c.unit,
      interval_closed: [c.min, c.max], factor_chosen: c.value,
    })),
    selected_recipes_emissions: r.selected.map((idx, k) => {
      const info = selectedRecipeInfo(idx);
      return {
        index: idx, id: info.id, name: info.name,
        emission: r.emissions[k], is_target: idx === r.target_index,
        is_minimum: r.min_positions.includes(k),
        contributions_by_material: d.materials.map((m, mi) => ({
          material_id: m.id, contribution: r.contributions[k][mi],
        })),
      };
    }),
    reference_constraint_checks: r.reference_checks,
    recompute_formula: "emission = sum(usage_per_m3[material] * factor[material])",
    solver: r.solver,
  };
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("复算 JSON 已复制到剪贴板", "success");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("复算 JSON 已复制", "success"); }
    catch { toast("复制失败，请使用“导出结果 JSON”", "error"); }
    ta.remove();
  }
}

function exportResults() {
  if (!state.results) return;
  const payload = {
    exported_at: new Date().toISOString(),
    batch_no: state.results.batch_no,
    batch_id: state.results.batch_id,
    model: "min over feasible factors of (E_target - min_{selected} E); LP via scipy HiGHS",
    results: state.results.results.map(buildCopyPayload),
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = `gap-results-${state.results.batch_no}.json`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  toast("结果 JSON 已导出", "success");
}

/* ---------------- 批次上传 / 历史 ---------------- */

async function refreshActive(opts = {}) {
  const body = await apiFetch("/api/active");
  applyActive(body.batch, { selectAll: opts.selectAll !== false });
  if (opts.selectAll !== false) runAnalysis();
}

async function uploadFile(file) {
  if (!file) return;
  if (!/\.json$/i.test(file.name) && file.type && !/json/i.test(file.type)) {
    showAlert("error", `请上传 JSON 文件（收到：${file.name || file.type}）`);
    return;
  }
  clearAlert();
  const fd = new FormData();
  fd.append("file", file, file.name);
  toast(`正在上传并校验 ${file.name} …`);
  try {
    const body = await apiFetch("/api/upload", { method: "POST", body: fd });
    applyActive(body.active, { selectAll: true });
    showAlert("success", `上传成功：新生效批次 ${body.batch.batch_no}（${body.batch.n_recipes} 套配方）。已切换并自动全选计算；原批次已归档保留。`);
    runAnalysis();
    toast(`已切换到批次 ${body.batch.batch_no}`, "success");
  } catch (err) {
    showAlert("error", `上传被拒绝，原生效批次 ${state.active ? state.active.batch_no : "—"} 继续使用：${err.message}`, err.details);
    toast("上传失败，沿用原批次", "error");
  } finally {
    $("#fileInput").value = "";
  }
}

async function loadSample() {
  clearAlert();
  toast("正在载入内置样例批次…");
  try {
    const body = await apiFetch("/api/load-sample", { method: "POST" });
    applyActive(body.active, { selectAll: true });
    showAlert("success", `内置样例已作为新批次 ${body.batch.batch_no} 入库并生效，已自动全选计算。`);
    runAnalysis();
    toast(`样例批次 ${body.batch.batch_no} 已生效`, "success");
  } catch (err) {
    showAlert("error", `样例载入失败，原批次继续使用：${err.message}`, err.details);
  }
}

async function uploadPasted() {
  const text = $("#pasteArea").value.trim();
  if (!text) { showAlert("warn", "请先粘贴 JSON 内容。"); return; }
  clearAlert();
  try {
    const body = await apiFetch("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json;charset=utf-8" },
      body: text,
    });
    applyActive(body.active, { selectAll: true });
    showAlert("success", `粘贴的 JSON 已保存为生效批次 ${body.batch.batch_no}。`);
    runAnalysis();
  } catch (err) {
    showAlert("error", `JSON 被拒绝，原生效批次 ${state.active ? state.active.batch_no : "—"} 继续使用：${err.message}`, err.details);
  }
}

async function openHistory() {
  $("#historyModal").hidden = false;
  $("#historyTbody").innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:24px">加载中…</td></tr>`;
  try {
    const body = await apiFetch("/api/batches");
    $("#historyTbody").innerHTML = body.batches.map(b => `
      <tr>
        <td style="font-family:var(--mono);font-weight:700">${esc(b.batch_no)}</td>
        <td class="name-cell">${esc(b.name)}</td>
        <td style="font-family:var(--mono);font-size:11.5px">${esc(fmtTime(b.created_at))}</td>
        <td class="num">${b.n_recipes}</td>
        <td class="num">${b.n_materials}</td>
        <td class="num">${b.n_references}</td>
        <td>${esc(b.source)}</td>
        <td>${b.is_active ? '<span class="status-pill active">● 生效中</span>' : '<span class="status-pill old">历史</span>'}</td>
      </tr>`).join("") || `<tr><td colspan="8" style="text-align:center;color:var(--muted)">暂无批次</td></tr>`;
  } catch (err) {
    $("#historyTbody").innerHTML = `<tr><td colspan="8" style="color:var(--danger)">加载失败：${esc(err.message)}</td></tr>`;
  }
}
function closeHistory() { $("#historyModal").hidden = true; }

/* ---------------- 事件绑定 ---------------- */

function bindEvents() {
  $("#btnUpload").addEventListener("click", () => $("#fileInput").click());
  $("#dropPick").addEventListener("click", e => { e.stopPropagation(); $("#fileInput").click(); });
  $("#fileInput").addEventListener("change", e => uploadFile(e.target.files[0]));

  const dz = $("#dropzone");
  dz.addEventListener("click", () => $("#fileInput").click());
  dz.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#fileInput").click(); } });
  ["dragenter", "dragover"].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add("dragover"); }));
  ["dragleave", "drop"].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove("dragover"); }));
  dz.addEventListener("drop", e => { const f = e.dataTransfer.files && e.dataTransfer.files[0]; if (f) uploadFile(f); });

  $("#btnLoadSample").addEventListener("click", loadSample);
  $("#btnLoadArchiveSample").addEventListener("click", loadArchiveSample);
  $("#btnPasteUpload").addEventListener("click", uploadPasted);
  $("#btnFillSample").addEventListener("click", async () => {
    try {
      const txt = await (await fetch("/sample.json")).text();
      $("#pasteArea").value = txt;
    } catch { toast("样例读取失败", "error"); }
  });

  $("#btnHistory").addEventListener("click", openHistory);
  $("#btnCloseHistory").addEventListener("click", closeHistory);
  $("#historyModal").addEventListener("click", e => { if (e.target === $("#historyModal")) closeHistory(); });
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape") return;
    if (!$("#archiveModal").hidden) { closeArchiveConfirm(); return; }
    if (!$("#historyModal").hidden) closeHistory();
  });

  // 配方表勾选（事件委托）
  $("#recipeTable tbody").addEventListener("change", e => {
    const chk = e.target.closest(".row-chk");
    if (!chk) return;
    const idx = Number(chk.dataset.idx);
    if (chk.checked) state.selected.add(idx); else state.selected.delete(idx);
    chk.closest("tr").classList.toggle("checked", chk.checked);
    updateSelectionCount(); syncChkAll(); scheduleAnalyze();
  });
  $("#recipeTable tbody").addEventListener("click", e => {
    if (e.target.closest("input")) return;
    const tr = e.target.closest("tr[data-idx]");
    if (!tr) return;
    const chk = $(".row-chk", tr);
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event("change", { bubbles: true }));
  });
  // 全选框位于动态渲染的 thead 中，委托到静态存在的 thead
  $("#recipeTable thead").addEventListener("change", e => {
    if (e.target.id !== "chkAll") return;
    const n = state.active.data.recipes.length;
    state.selected = new Set(e.target.checked ? Array.from({ length: n }, (_, i) => i) : []);
    renderRecipeTable(); updateSelectionCount(); scheduleAnalyze();
  });
  $("#btnSelectAll").addEventListener("click", () => {
    state.selected = new Set(state.active.data.recipes.map((_, i) => i));
    renderRecipeTable(); updateSelectionCount(); scheduleAnalyze();
  });
  $("#btnClear").addEventListener("click", () => {
    state.selected = new Set();
    renderRecipeTable(); updateSelectionCount(); scheduleAnalyze();
  });
  $("#btnAnalyze").addEventListener("click", runAnalysis);

  // 结果表：展开/收起、复制、贡献展开（事件委托）
  $("#resultTbody").addEventListener("click", async e => {
    const copyBtn = e.target.closest("[data-copy]");
    if (copyBtn) {
      const k = Number(copyBtn.dataset.copy);
      await copyText(JSON.stringify(buildCopyPayload(state.results.results[k]), null, 2));
      return;
    }
    const contribBtn = e.target.closest("[data-contrib]");
    if (contribBtn) {
      const wrap = contribBtn.nextElementSibling;
      const hidden = wrap.hidden;
      wrap.hidden = !hidden;
      contribBtn.classList.toggle("open", hidden);
      return;
    }
    const toggle = e.target.closest("[data-toggle]");
    if (toggle) {
      const k = Number(toggle.dataset.toggle);
      toggleDetail(k);
    }
  });

  $("#btnExpandAll").addEventListener("click", () => {
    if (!state.results) return;
    const allOpen = state.expanded.size === state.results.results.length;
    state.expanded = new Set(allOpen ? [] : state.results.results.map((_, k) => k));
    renderResults();
    $("#btnExpandAll").textContent = allOpen ? "全部展开明细" : "全部收起明细";
  });
  $("#btnExport").addEventListener("click", exportResults);

  // 年度整理：候选勾选（事件委托，含 10 条上限）
  $("#archiveTable tbody").addEventListener("change", e => {
    const chk = e.target.closest(".arc-chk");
    if (!chk || !state.active) return;
    const idx = Number(chk.dataset.idx);
    if (chk.checked) {
      if (state.archiveCandidates.size >= ARCHIVE_MAX) {
        chk.checked = false;
        toast(`待整理记录最多勾选 ${ARCHIVE_MAX} 条`, "error");
        return;
      }
      state.archiveCandidates.add(idx);
    } else {
      state.archiveCandidates.delete(idx);
    }
    renderArchiveTable();
  });
  $("#archiveTable tbody").addEventListener("click", e => {
    if (e.target.closest("input")) return;
    const tr = e.target.closest("tr[data-ref-idx]");
    if (!tr) return;
    const chk = $(".arc-chk", tr);
    if (chk.disabled) { toast(`待整理记录最多勾选 ${ARCHIVE_MAX} 条`, "error"); return; }
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event("change", { bubbles: true }));
  });
  $("#btnArchiveSelectAll").addEventListener("click", () => {
    const refs = state.active ? (state.active.data.references || []) : [];
    if (refs.length > ARCHIVE_MAX) {
      showAlert("warn", `核证记录共 ${refs.length} 条，待整理候选最多 ${ARCHIVE_MAX} 条，请手动勾选。`);
      return;
    }
    state.archiveCandidates = new Set(refs.map((_, i) => i));
    renderArchiveTable();
  });
  $("#btnArchiveClear").addEventListener("click", () => {
    resetArchiveSelection();
    renderArchiveTable();
  });
  $("#btnArchivePlan").addEventListener("click", runArchivePlan);
  $("#archivePlanWrap").addEventListener("click", e => {
    if (e.target.closest("#btnOpenArchiveConfirm")) openArchiveConfirm();
  });
  $("#btnCloseArchive").addEventListener("click", closeArchiveConfirm);
  $("#btnArchiveCancel").addEventListener("click", closeArchiveConfirm);
  $("#archiveModal").addEventListener("click", e => {
    if (e.target === $("#archiveModal")) closeArchiveConfirm();
  });
  $("#btnArchiveConfirm").addEventListener("click", confirmArchive);
}

function toggleDetail(k) {
  const row = $(`#detail-row-${k}`);
  const wrap = $(`#detail-wrap-${k}`);
  const btn = $(`[data-toggle="${k}"]`);
  if (!row) return;
  const willOpen = row.hidden;
  if (willOpen) {
    if (!wrap.innerHTML.trim()) wrap.innerHTML = buildDetail(state.results.results[k], k);
    row.hidden = false;
    state.expanded.add(k);
  } else {
    row.hidden = true;
    state.expanded.delete(k);
  }
  if (btn) {
    btn.classList.toggle("open", willOpen);
    btn.setAttribute("aria-expanded", String(willOpen));
    btn.innerHTML = `<span class="chev">▶</span>${willOpen ? "收起明细" : "复算明细"}`;
  }
  const expandAllBtn = $("#btnExpandAll");
  if (expandAllBtn && state.results) {
    expandAllBtn.textContent = state.expanded.size === state.results.results.length ? "全部收起明细" : "全部展开明细";
  }
}

/* ---------------- 启动 ---------------- */

async function init() {
  bindEvents();
  try {
    await refreshActive({ selectAll: true });
  } catch (err) {
    $("#batchNo").textContent = "无生效批次";
    $("#batchMeta").textContent = "";
    $("#resultsStatus").innerHTML =
      `<span style="color:var(--danger)">无法加载生效批次：${esc(err.message)}。可上传 JSON 或点击“载入内置样例”。</span>`;
    showAlert("error", `启动时未取得生效批次：${err.message}`);
  }
}

document.addEventListener("DOMContentLoaded", init);
