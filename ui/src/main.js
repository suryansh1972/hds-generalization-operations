import "./style.css";

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const COLOR = { condition: "var(--condition)", request: "var(--request)", admin: "var(--admin)", procedure: "var(--procedure)", encounter: "var(--encounter)", other: "var(--mute)" };
const MISS = {
  not_measured: "not measured",
  measured_event_not_observed: "measured · no event",
  insufficient_temporal_samples: "too few samples",
  unknown_interpretation: "unknown",
  unknown_interpretation_at_summary_point: "unknown",
  measured_outside_eligible_temporal_context: "outside window",
  feature_not_applicable: "n/a",
};

const state = { index: [], filter: "all", q: "", pid: null, tab: "motifs", physioOnly: false, cache: {} };

// ---------------------------------------------------------------- sidebar
async function init() {
  const r = await fetch("/data/index.json");
  state.index = (await r.json()).patients;
  $("#q").addEventListener("input", (e) => { state.q = e.target.value.trim().toLowerCase(); list(); });
  $("#filter").addEventListener("click", (e) => {
    const f = e.target.dataset.f; if (!f) return;
    state.filter = f;
    document.querySelectorAll("#filter button").forEach((b) => b.classList.toggle("on", b.dataset.f === f));
    list();
  });
  list();
  const first = location.hash.slice(1) || state.index.find((p) => p.coverage === "both")?.id || state.index[0].id;
  open(first);
}

function list() {
  const rows = state.index.filter((p) =>
    (!state.q || p.id.toLowerCase().includes(state.q)) &&
    (state.filter === "all" || (state.filter === "physio" ? p.coverage !== "neither" : p.coverage === "neither")));
  $("#list").innerHTML = rows.map((p) => `
    <div class="row ${p.id === state.pid ? "on" : ""}" data-id="${p.id}">
      <span class="dot ${p.coverage}"></span><span class="id">${p.id.replace("MIMIC-", "")}</span>
      <span class="n">${p.motifs}${p.anchors ? " · " + p.anchors : ""}</span>
    </div>`).join("");
  $("#list").onclick = (e) => { const r = e.target.closest(".row"); if (r) open(r.dataset.id); };
}

async function open(pid) {
  state.pid = pid; location.hash = pid; list();
  if (!state.cache[pid]) state.cache[pid] = await (await fetch(`/data/${pid}.json`)).json();
  render();
}

// ---------------------------------------------------------------- main
function render() {
  const p = state.cache[state.pid];
  const annotated = p.motifs.filter(hasValues).length;
  const motifs = state.physioOnly ? p.motifs.filter((m) => m.vars.length) : p.motifs;
  const anchors = p.anchors;
  $("#main").innerHTML = `
    <div class="head">
      <h1>${esc(p.id)}</h1>
      <div class="stat"><b>${p.motifs.length}</b><span>motifs</span></div>
      <div class="stat"><b>${annotated}</b><span>with physiology</span></div>
      <div class="stat"><b>${anchors.length}</b><span>anchor profiles</span></div>
    </div>
    <div class="bar">
      <button class="tab ${state.tab === "motifs" ? "on" : ""}" data-t="motifs">Motifs<i>${p.motifs.length}</i></button>
      <button class="tab ${state.tab === "anchors" ? "on" : ""}" data-t="anchors">Anchor profiles<i>${anchors.length}</i></button>
      ${state.tab === "motifs" ? `<label class="toggle"><input type="checkbox" id="po" ${state.physioOnly ? "checked" : ""}/>physiology only</label>` : ""}
    </div>
    ${state.tab === "motifs" ? `<div class="legend">
        <span style="--c:var(--condition)">condition</span><span style="--c:var(--request)">order</span>
        <span style="--c:var(--admin)">administration</span><span style="--c:var(--procedure)">procedure</span>
        <span style="--c:var(--encounter)">encounter</span></div>` : ""}
    <div class="grid">${state.tab === "motifs" ? motifs.map(motifCard).join("") : anchors.map(anchorCard).join("")}</div>
    ${(state.tab === "motifs" ? motifs : anchors).length ? "" : `<div class="empty">Nothing here</div>`}`;
  document.querySelectorAll(".tab").forEach((t) => (t.onclick = () => { state.tab = t.dataset.t; render(); }));
  const po = $("#po"); if (po) po.onchange = () => { state.physioOnly = po.checked; render(); };
  bindTips();
}

const hasValues = (m) => m.vars.some((v) => v.status === "observed_value");

function motifCard(m) {
  const roles = m.nodes.filter((n) => n.kind !== "encounter");
  return `<div class="card">
    <div class="top">
      ${graph(m)}
      <div class="roles">
        ${roles.map((n) => `<div class="role ${n.anchor ? "anchor" : ""}" title="${esc(n.label)}"><span class="k" style="background:${COLOR[n.kind]}"></span>${esc(n.label)}</div>`).join("")}
        <div class="tags"><span class="tag ${m.kg}">${m.kg.replace(/_/g, " ").replace(" only", "")}</span></div>
      </div>
    </div>
    ${physio(m.vars, m.ctxOnly)}
    <div class="meta">${m.id} · ${m.pattern}</div>
  </div>`;
}

function anchorCard(a) {
  return `<div class="card">
    <div class="roles"><div class="role anchor"><span class="k" style="background:var(--condition)"></span>${esc(a.label)}</div>
      <div class="tags">${a.category.map((c) => `<span class="tag">${c.replace(/_/g, " ")}</span>`).join("")}<span class="tag">not a motif</span></div></div>
    ${physio(a.vars, a.ctxOnly)}
    <div class="meta">${a.id} · enc ${a.encounter.slice(0, 8)}</div>
  </div>`;
}

function physio(vars, ctxOnly) {
  if (!vars.length) return `<div class="none">No supported physiology · ${ctxOnly} contextual features</div>`;
  return `<div class="physio">${vars.map((v) => `
    <div class="var">
      <div class="name"><b>${esc(v.obs)}</b><small>${esc(v.type)}</small></div>
      <div class="src">${v.why.map((w) => `<span class="k">${esc(w.anchor)}</span> · ${esc(w.state)} · lift ${w.lift} · q ${w.q}${w.by ? " · BY" : ""}`).join("<br>")}
        ${v.scope === "exploratory_context_application" ? " · exploratory" : ""}</div>
      <div class="pills">${v.values.length ? v.values.map((x) => pill(x)).join("") : `<span class="miss">${MISS[v.status] || v.status}</span>`}</div>
    </div>`).join("")}</div>`;
}

function pill(x) {
  const parts = x.v.split(" -> ");
  const dots = parts.map((s) => `<span class="s ${s}"></span>`).join(parts.length > 1 ? "→" : "");
  const tip = `${x.v}\n${x.t0} → ${x.t1}\n${x.ctx.replace("_", " ")} · ${x.obs} obs${x.match ? "\nmatches evidence" : ""}`;
  return `<span class="pill ${x.match ? "match" : ""}" data-tip="${esc(tip)}">${dots}${esc(parts.length > 1 ? "" : x.v)}</span>`;
}

// ---------------------------------------------------------------- tiny graph
function graph(m) {
  const W = 150, H = 130, cx = W / 2, cy = H / 2;
  const enc = m.nodes.filter((n) => n.kind === "encounter");
  const rest = m.nodes.filter((n) => n.kind !== "encounter");
  const pos = {};
  enc.forEach((n, i) => (pos[n.i] = [cx + (i - (enc.length - 1) / 2) * 26, cy]));
  const R = enc.length ? 48 : 40;
  rest.forEach((n, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / rest.length;
    pos[n.i] = [cx + R * Math.cos(a) * 1.15, cy + R * Math.sin(a)];
  });
  const lines = m.edges.filter(([s, , t]) => pos[s] && pos[t]).map(([s, p, t]) =>
    `<line x1="${pos[s][0]}" y1="${pos[s][1]}" x2="${pos[t][0]}" y2="${pos[t][1]}" stroke="#d6d3d1" stroke-width="1.2" ${p === "request" ? 'stroke-dasharray="3 3"' : ""}><title>${p}</title></line>`).join("");
  const dots = m.nodes.filter((n) => pos[n.i]).map((n) => {
    const [x, y] = pos[n.i];
    const r = n.kind === "encounter" ? 5 : 7;
    return `<g data-tip="${esc(n.label + (n.time ? "\n" + n.time : "") + (n.anchor ? "\nanchor" : ""))}">
      ${n.anchor ? `<circle cx="${x}" cy="${y}" r="${r + 3.5}" fill="none" stroke="${COLOR[n.kind]}" stroke-opacity=".35" stroke-width="1.5"/>` : ""}
      <circle cx="${x}" cy="${y}" r="${r}" fill="${COLOR[n.kind]}"/></g>`;
  }).join("");
  return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${lines}${dots}</svg>`;
}

// ---------------------------------------------------------------- tooltip
function bindTips() {
  const tip = $("#tip");
  document.querySelectorAll("[data-tip]").forEach((el) => {
    el.onmouseenter = () => { tip.textContent = el.dataset.tip; tip.style.opacity = 1; };
    el.onmousemove = (e) => { tip.style.left = e.clientX + 12 + "px"; tip.style.top = e.clientY + 12 + "px"; };
    el.onmouseleave = () => (tip.style.opacity = 0);
  });
}

init();
