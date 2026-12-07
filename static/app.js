/* 预制厂碳盘查前端：批次加载、勾选、自动求解、复算明细、上传换批、历史。 */
"use strict";

const state = {
  active: null,          // /api/active 返回的 batch（含 data）
  selected: new Set(),   // 勾选的配方下标
  results: null,         // /api/analyze 响应
  expanded: new Set(),   // 已展开明细的结果序号（results.results 的下标）
  analyzeSeq: 0,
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
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#historyModal").hidden) closeHistory(); });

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
