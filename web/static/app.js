/* eslint-disable no-console */
const $ = (id) => document.getElementById(id);

function fmtNum(x, digits = 4) {
  if (x === null || x === undefined || Number.isNaN(x)) return "N/A";
  const n = Number(x);
  if (!Number.isFinite(n)) return "N/A";
  return n.toFixed(digits);
}

function fmtSigned(x, digits = 2, suffix = "") {
  if (x === null || x === undefined || Number.isNaN(x)) return "N/A";
  const n = Number(x);
  if (!Number.isFinite(n)) return "N/A";
  const s = n >= 0 ? "+" : "";
  return `${s}${n.toFixed(digits)}${suffix}`;
}

function cnUnit(x) {
  if (x === null || x === undefined || Number.isNaN(x)) return "N/A";
  const n = Number(x);
  if (!Number.isFinite(n)) return "N/A";
  const a = Math.abs(n);
  if (a >= 1e8) return (n / 1e8).toFixed(2) + "亿";
  if (a >= 1e4) return (n / 1e4).toFixed(2) + "万";
  if (Math.abs(n - Math.round(n)) < 1e-9) return String(Math.round(n));
  return n.toFixed(2);
}

function valClass(x) {
  const n = Number(x);
  if (!Number.isFinite(n)) return "val--muted";
  if (n > 0) return "val--pos";
  if (n < 0) return "val--neg";
  return "val--muted";
}

function sparkPath(points, w = 128, h = 22, pad = 2) {
  if (!points || points.length < 2) return { line: "", baseY: null };
  const ys = points.map((p) => Number(p)).filter((p) => Number.isFinite(p));
  if (ys.length < 2) return { line: "", baseY: null };
  const min = Math.min(...ys);
  const max = Math.max(...ys);
  const span = Math.max(1e-9, max - min);
  const n = ys.length;
  const xStep = (w - pad * 2) / (n - 1);
  const toY = (v) => {
    const t = (v - min) / span;
    return (h - pad) - t * (h - pad * 2);
  };
  const d = ys
    .map((v, i) => `${i === 0 ? "M" : "L"} ${(pad + i * xStep).toFixed(2)} ${toY(v).toFixed(2)}`)
    .join(" ");
  const base = toY(0);
  return { line: d, baseY: base };
}

function el(tag, attrs = {}, text = null) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("data-")) node.setAttribute(k, v);
    else node[k] = v;
  }
  if (text !== null) node.textContent = text;
  return node;
}

const state = {
  cfg: null,
  rows: new Map(), // symbol -> <tr>
  lastTick: null,
  warnLog: [],
};

function setConn(ok, text) {
  const dot = $("connDot");
  const t = $("connText");
  if (!dot || !t) return;
  dot.classList.remove("dot--idle", "dot--ok", "dot--bad");
  dot.classList.add(ok ? "dot--ok" : "dot--bad");
  t.textContent = text;
}

function syncControls(cfg) {
  $("symbols").value = cfg.symbols || "";
  $("threshold").value = cfg.threshold ?? 0.8;
  $("interval").value = cfg.interval ?? 60;
  $("window").value = cfg.window ?? 20;
  $("source").value = cfg.source ?? "auto";
}

function applyFiltersAndVisibility() {
  const q = ($("search").value || "").trim().toLowerCase();
  const onlyAlerts = $("onlyAlerts").checked;
  for (const [sym, tr] of state.rows.entries()) {
    const name = tr.getAttribute("data-name") || "";
    const isAlert = tr.classList.contains("row--alert");
    const hay = (sym + " " + name).toLowerCase();
    let show = true;
    if (q && !hay.includes(q)) show = false;
    if (onlyAlerts && !isAlert) show = false;
    tr.style.display = show ? "" : "none";
  }
}

function renderSpark(points) {
  const svg = el("svg", { class: "spark", viewBox: "0 0 128 22", xmlns: "http://www.w3.org/2000/svg" });
  const { line, baseY } = sparkPath(points, 128, 22, 2);
  if (baseY != null) {
    svg.appendChild(el("path", { class: "base", d: `M 1 ${baseY.toFixed(2)} L 127 ${baseY.toFixed(2)}` }));
  }
  if (line) {
    svg.appendChild(el("path", { d: line }));
  }
  return svg;
}

function buildRow(row) {
  const tr = el("tr", { class: "", "data-symbol": row.symbol, "data-name": row.name || "" });

  const tdSym = el("td", { class: "c-sym" });
  tdSym.appendChild(el("span", { class: "pill" }, row.symbol));
  tr.appendChild(tdSym);

  tr.appendChild(el("td", { class: "c-name" }, row.name || "—"));
  tr.appendChild(el("td", { class: "c-num" }, row.price == null ? "N/A" : fmtNum(row.price, 4)));
  tr.appendChild(el("td", { class: "c-num" }, row.nav == null ? "N/A" : fmtNum(row.nav, 4)));
  tr.appendChild(el("td", { class: "c-num" }, row.gap == null ? "N/A" : fmtSigned(row.gap, 4)));

  const premTd = el("td", { class: "c-num c-prem" });
  premTd.textContent = row.premium_pct == null ? "N/A" : fmtSigned(row.premium_pct, 2, "%");
  premTd.classList.add(valClass(row.premium_pct));
  tr.appendChild(premTd);

  const m = row.metrics || {};
  const dPrem = el("td", { class: "c-num c-adv", "data-col": "adv" }, m.prem_delta_pp == null ? "—" : fmtSigned(m.prem_delta_pp, 2, "pp"));
  dPrem.classList.add(valClass(m.prem_delta_pp));
  tr.appendChild(dPrem);

  const z = el("td", { class: "c-num c-adv", "data-col": "adv" }, m.z == null ? "—" : fmtSigned(m.z, 2));
  z.classList.add(valClass(m.z));
  tr.appendChild(z);

  tr.appendChild(el("td", { class: "c-num c-adv", "data-col": "adv" }, m.rank == null ? "—" : Math.round(Number(m.rank)) + "%"));

  const sprPct = el("td", { class: "c-num c-adv", "data-col": "adv" }, m.spread_pct == null ? "—" : fmtSigned(m.spread_pct, 2, "%"));
  sprPct.classList.add(valClass(m.spread_pct));
  tr.appendChild(sprPct);

  const amt = row.liq && row.liq.amount != null ? cnUnit(row.liq.amount) : "—";
  tr.appendChild(el("td", { class: "c-num c-adv", "data-col": "adv" }, amt));

  const sparkTd = el("td", { class: "c-spark" });
  sparkTd.appendChild(renderSpark(row.spark || []));
  tr.appendChild(sparkTd);

  tr.appendChild(el("td", { class: "c-src" }, row.source || "—"));
  tr.appendChild(el("td", { class: "c-upd" }, row.updated_at || "—"));
  return tr;
}

function updateRow(tr, row, threshold) {
  tr.setAttribute("data-name", row.name || "");
  const tds = tr.children;

  tds[1].textContent = row.name || "—";
  tds[2].textContent = row.price == null ? "N/A" : fmtNum(row.price, 4);
  tds[3].textContent = row.nav == null ? "N/A" : fmtNum(row.nav, 4);
  tds[4].textContent = row.gap == null ? "N/A" : fmtSigned(row.gap, 4);

  tds[5].textContent = row.premium_pct == null ? "N/A" : fmtSigned(row.premium_pct, 2, "%");
  tds[5].classList.remove("val--pos", "val--neg", "val--muted");
  tds[5].classList.add(valClass(row.premium_pct));

  const m = row.metrics || {};
  const dPrem = tds[6];
  dPrem.textContent = m.prem_delta_pp == null ? "—" : fmtSigned(m.prem_delta_pp, 2, "pp");
  dPrem.classList.remove("val--pos", "val--neg", "val--muted");
  dPrem.classList.add(valClass(m.prem_delta_pp));

  const z = tds[7];
  z.textContent = m.z == null ? "—" : fmtSigned(m.z, 2);
  z.classList.remove("val--pos", "val--neg", "val--muted");
  z.classList.add(valClass(m.z));

  tds[8].textContent = m.rank == null ? "—" : Math.round(Number(m.rank)) + "%";

  const spr = tds[9];
  spr.textContent = m.spread_pct == null ? "—" : fmtSigned(m.spread_pct, 2, "%");
  spr.classList.remove("val--pos", "val--neg", "val--muted");
  spr.classList.add(valClass(m.spread_pct));

  const amt = row.liq && row.liq.amount != null ? cnUnit(row.liq.amount) : "—";
  tds[10].textContent = amt;

  const sparkTd = tds[11];
  sparkTd.innerHTML = "";
  sparkTd.appendChild(renderSpark(row.spark || []));

  tds[12].textContent = row.source || "—";
  tds[13].textContent = row.updated_at || "—";

  const alert = row.premium_pct != null && Number(row.premium_pct) > Number(threshold);
  tr.classList.toggle("row--alert", alert);

  tr.classList.remove("row--flash");
  // Force reflow to restart animation
  void tr.offsetWidth;
  tr.classList.add("row--flash");
}

function renderAlerts(alerts) {
  const box = $("alertList");
  box.innerHTML = "";
  if (!alerts || alerts.length === 0) {
    box.appendChild(el("div", { class: "val--muted" }, "No alerts"));
    return;
  }
  for (const a of alerts) {
    const item = el("div", { class: "tray__item" });
    const left = el("div", { class: "tray__left" });
    left.appendChild(el("div", { class: "tray__sym" }, a.symbol));
    left.appendChild(el("div", { class: "tray__name" }, a.name || "—"));
    const prem = el("div", { class: "tray__prem val--pos" }, fmtSigned(a.premium_pct, 2, "%"));
    item.appendChild(left);
    item.appendChild(prem);
    item.addEventListener("click", () => {
      const tr = state.rows.get(a.symbol);
      if (tr) tr.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    box.appendChild(item);
  }
}

function appendWarnings(ts, warns) {
  const log = $("warnLog");
  if (!warns || warns.length === 0) return;
  for (const w of warns) {
    state.warnLog.push(`[${ts}] ${w}`);
  }
  state.warnLog = state.warnLog.slice(-60);
  log.textContent = state.warnLog.join("\n");
  $("warnCount").textContent = String(warns.length);
}

async function apiGetConfig() {
  const r = await fetch("/api/config");
  if (!r.ok) throw new Error("config fetch failed");
  return await r.json();
}

async function apiSetConfig(cfg) {
  const r = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cfg),
  });
  if (!r.ok) throw new Error("config update failed");
  return await r.json();
}

async function apiRefresh() {
  await fetch("/api/refresh", { method: "POST" });
}

function bindUI() {
  $("advanced").addEventListener("change", () => {
    document.body.classList.toggle("advanced-off", !$("advanced").checked);
  });
  $("onlyAlerts").addEventListener("change", applyFiltersAndVisibility);
  $("search").addEventListener("input", applyFiltersAndVisibility);

  $("applyBtn").addEventListener("click", async () => {
    const cfg = {
      symbols: $("symbols").value,
      threshold: Number($("threshold").value),
      interval: Number($("interval").value),
      window: Number($("window").value),
      source: $("source").value,
    };
    try {
      const newCfg = await apiSetConfig(cfg);
      state.cfg = newCfg;
      syncControls(newCfg);
      await apiRefresh();
    } catch (e) {
      console.error(e);
    }
  });

  $("refreshBtn").addEventListener("click", async () => {
    try {
      await apiRefresh();
    } catch (e) {
      console.error(e);
    }
  });

  $("pauseBtn").addEventListener("click", async () => {
    const enabled = state.cfg ? Boolean(state.cfg.enabled) : true;
    try {
      const newCfg = await apiSetConfig({ enabled: !enabled });
      state.cfg = newCfg;
      $("pauseBtn").textContent = newCfg.enabled ? "Pause" : "Resume";
      await apiRefresh();
    } catch (e) {
      console.error(e);
    }
  });
}

function startClock() {
  const tick = () => {
    const now = new Date();
    // Asia/Shanghai is UTC+8; compute without Intl.
    const utcMs = now.getTime() + now.getTimezoneOffset() * 60000;
    const shMs = utcMs + 8 * 3600000;
    const sh = new Date(shMs);
    const hh = String(sh.getHours()).padStart(2, "0");
    const mm = String(sh.getMinutes()).padStart(2, "0");
    const ss = String(sh.getSeconds()).padStart(2, "0");
    $("clock").textContent = `${hh}:${mm}:${ss}`;
  };
  tick();
  setInterval(tick, 250);
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  setConn(false, "Connecting");

  ws.onopen = () => setConn(true, "Live");
  ws.onclose = () => setConn(false, "Disconnected");
  ws.onerror = () => setConn(false, "Error");

  ws.onmessage = (ev) => {
    let msg = null;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (!msg || !msg.type) return;

    if (msg.type === "hello") {
      state.cfg = msg.config;
      syncControls(msg.config);
      $("pauseBtn").textContent = msg.config.enabled ? "Pause" : "Resume";
      return;
    }

    if (msg.type === "status") {
      state.cfg = msg.config;
      $("pauseBtn").textContent = msg.enabled ? "Pause" : "Resume";
      return;
    }

    if (msg.type === "error") {
      appendWarnings(msg.ts || "", [msg.error || "unknown error"]);
      return;
    }

    if (msg.type !== "tick") return;

    $("lastTick").textContent = msg.ts || "";

    if (Array.isArray(msg.warnings) && msg.warnings.length) {
      appendWarnings(msg.ts || "", msg.warnings);
    } else {
      $("warnCount").textContent = "0";
    }

    const threshold = msg.config ? msg.config.threshold : ($("threshold").value || 0.8);

    const tbody = $("tbody");
    const seen = new Set();
    for (const row of msg.rows || []) {
      const sym = row.symbol;
      if (!sym) continue;
      seen.add(sym);
      let tr = state.rows.get(sym);
      if (!tr) {
        tr = buildRow(row);
        state.rows.set(sym, tr);
        tbody.appendChild(tr);
        tr.classList.toggle("row--alert", row.premium_pct != null && Number(row.premium_pct) > Number(threshold));
      } else {
        updateRow(tr, row, threshold);
      }
    }

    for (const [sym, tr] of Array.from(state.rows.entries())) {
      if (!seen.has(sym)) {
        tr.remove();
        state.rows.delete(sym);
      }
    }

    // Pin alerts to top while preserving the watchlist order from the server.
    const orderedSyms = (msg.rows || []).map((r) => r.symbol).filter((s) => Boolean(s));
    const alertSyms = [];
    const restSyms = [];
    for (const sym of orderedSyms) {
      const tr = state.rows.get(sym);
      if (!tr) continue;
      if (tr.classList.contains("row--alert")) alertSyms.push(sym);
      else restSyms.push(sym);
    }
    for (const sym of alertSyms.concat(restSyms)) {
      const tr = state.rows.get(sym);
      if (tr) tbody.appendChild(tr);
    }

    renderAlerts(msg.alerts || []);
    applyFiltersAndVisibility();
  };

  setInterval(() => {
    if (ws.readyState === WebSocket.OPEN) ws.send("ping");
  }, 15000);
}

async function init() {
  bindUI();
  startClock();

  try {
    const cfg = await apiGetConfig();
    state.cfg = cfg;
    syncControls(cfg);
    $("pauseBtn").textContent = cfg.enabled ? "Pause" : "Resume";
  } catch (e) {
    console.error(e);
  }

  connectWS();
}

init();
