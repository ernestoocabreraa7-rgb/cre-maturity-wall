/* Maturity Wall Live: county map of US commercial real estate stress. */
(() => {
  "use strict";

  // Sequential ramp (one hue, dim -> bright on the dark surface): low stress recedes, high stress glows.
  const RAMP = ["#33302e", "#4d3529", "#6e3e2a", "#93482c", "#bb532e", "#e0623a", "#ff8c5e"];
  const NODATA = "#22252a";
  const TYPES = [["", "All"], ["OF", "Office"], ["MF", "Multifamily"], ["RT", "Retail"], ["LO", "Hotel"],
    ["IN", "Industrial"], ["MU", "Mixed use"], ["SS", "Self storage"], ["HC", "Healthcare"], ["OT", "Other"]];
  const TYPE_NAME = Object.fromEntries(TYPES);
  const TYPE_BY_NAME = Object.fromEntries(TYPES.map(([c, n]) => [n, c]));
  TYPE_BY_NAME["Manufactured housing"] = "MH"; TYPE_NAME.MH = "Manufactured housing";

  const LAYERS = [
    { id: "score", name: "Stress score (overall)", get: r => r.sc, kind: "score" },
    { id: "loans", name: "Loan risk", get: r => r.l, kind: "score" },
    { id: "banks", name: "Bank stress", get: r => r.k, kind: "score" },
    { id: "market", name: "Supply vs demand", get: r => r.m, kind: "score" },
    { id: "dist", name: "CMBS balance distressed (%)", kind: "share", typed: true,
      get: (r, t) => { const v = typed(r, t); return v && v[0] > 0 ? v[1] / v[0] : null; } },
    { id: "mat", name: "CMBS loans due in 24 months ($)", kind: "money", typed: true,
      get: (r, t) => { const v = typed(r, t); return v && v[2] > 0 ? v[2] : null; } },
    { id: "fd", name: "Fannie Mae apartment loans with DSCR under 1.0 (%)", kind: "share2", get: r => r.fd ?? null },
  ];
  const BREAKS = {
    score: { t: [40, 55, 70, 80, 90, 95], fmt: v => v, lo: "0", title: "Stress score: higher = more stressed than more US counties" },
    share: { t: [0.01, 0.03, 0.06, 0.1, 0.2, 0.35], fmt: v => pct(v, 0), lo: "0%", title: "Share of CMBS loan balance distressed" },
    share2: { t: [0.01, 0.03, 0.05, 0.1, 0.15, 0.25], fmt: v => pct(v, 0), lo: "0%", title: "Share of Fannie Mae apartment balance with DSCR under 1.0" },
    money: { t: [1e7, 5e7, 1e8, 5e8, 1e9, 5e9], fmt: v => money(v, 0), lo: "$0", title: "CMBS loan balance due within 24 months" },
  };

  const S = { layer: "score", type: "", state: "", sel: null, map: {}, detail: {}, summary: {}, events: [] };
  const $ = id => document.getElementById(id);

  function typed(r, t) {
    if (!t) return r.cb ? [r.cb, r.cd || 0, r.cm || 0] : null;
    return r.t && r.t[t] ? r.t[t] : null;
  }
  function money(v, d = 1) {
    if (v == null || isNaN(v)) return "n/a";
    const a = Math.abs(v);
    if (a >= 1e12) return "$" + (v / 1e12).toFixed(d === 0 ? 1 : d) + "T";
    if (a >= 1e9) return "$" + (v / 1e9).toFixed(a >= 1e10 ? Math.min(d, 1) : 1) + "B";
    if (a >= 1e6) return "$" + (v / 1e6).toFixed(a >= 1e8 ? 0 : d) + "M";
    if (a >= 1e3) return "$" + (v / 1e3).toFixed(0) + "K";
    return "$" + Math.round(v);
  }
  function pct(v, d = 1) {
    if (v == null || isNaN(v)) return "n/a";
    if (v > 0 && v < 0.001) return "under 0.1%";
    if (v > 0 && v * 100 < 10 && d === 0) d = 1;  // never round a real number down to "0%"
    return (v * 100).toFixed(d) + "%";
  }
  function num(v, d = 0) { return v == null || isNaN(v) ? "n/a" : Number(v).toLocaleString("en-US", { maximumFractionDigits: d, minimumFractionDigits: d }); }
  function signed(v, d = 1, suf = "%") {
    if (v == null || isNaN(v)) return "n/a";
    const r = Number(Number(v).toFixed(d));
    return (r > 0 ? "+" : r < 0 ? "-" : "") + Math.abs(r).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) + suf;
  }
  function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function title(s) { return s && s === s.toUpperCase() ? s.toLowerCase().replace(/\b\w/g, c => c.toUpperCase()) : s; }
  function colorFor(layer, v) {
    if (v == null || isNaN(v)) return NODATA;
    const t = BREAKS[layer.kind].t;
    let i = 0; while (i < t.length && v >= t[i]) i++;
    return RAMP[i];
  }
  function scoreColor(v) { return colorFor(LAYERS[0], v); }
  function curLayer() { return LAYERS.find(l => l.id === S.layer); }

  // ---------------------------------------------------------------- load
  Promise.all([
    d3.json("geo/us.topo.json"), d3.json("data/map.json"), d3.json("data/summary.json"),
    d3.json("data/events.json").catch(() => ({ events: [] })),
  ]).then(([topo, map, summary, ev]) => {
    S.map = map; S.summary = summary; S.events = ev.events || [];
    S.topo = topo;
    initControls(); drawStats(); drawMap(); drawLegend(); drawTop(); drawFeed(); drawSources();
    window.addEventListener("hashchange", fromHash);
    fromHash();
  }).catch(e => { $("map").innerHTML = `<p class="empty" style="padding:20px">Could not load the map data (${esc(e.message)}).</p>`; });

  // ---------------------------------------------------------------- header stats
  function drawStats() {
    const s = S.summary, c = s.cmbs || {};
    const items = [
      [money(c.balance), "CMBS loans tracked"],
      [money(c.distressed), "Distressed (special servicing, late, foreclosure)"],
      [money(c.maturing_24m), "Coming due within 24 months"],
    ];
    if (s.agency) items.push([money(s.agency.balance), "Fannie Mae apartment loans"]);
    items.push([num((s.bands || {}).Severe), "Counties in the top 10%"]);
    $("stats").innerHTML = items.map(([v, k]) => `<div class="stat"><div class="v">${v}</div><div class="k">${esc(k)}</div></div>`).join("");
  }
  function drawSources() {
    const s = S.summary, src = s.sources || {};
    const bits = [];
    if (s.cmbs) bits.push(`CMBS filings through ${s.cmbs.latest_filing}`);
    if (s.agency_meta) bits.push(`Fannie Mae as of ${String(s.agency_meta.as_of).slice(0, 7)}`);
    if (src["fdic/meta"]) bits.push(`FDIC call reports ${fmtYmd(src["fdic/meta"].call_report_date)}`);
    if (src["permits/meta"]) bits.push(`permits through ${fmtYm(src["permits/meta"].latest_month)}`);
    if (src["jobs/qcew_meta"]) bits.push(`jobs ${src["jobs/qcew_meta"].year} Q${src["jobs/qcew_meta"].quarter}`);
    if (src["jobs/laus_meta"]) bits.push(`unemployment ${src["jobs/laus_meta"].month}`);
    const built = s.built_at ? new Date(s.built_at) : null;
    $("sources").textContent = (built ? `Updated ${built.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}. ` : "") + "Data: " + bits.join(", ") + ".";
  }
  function fmtYmd(x) { x = String(x || ""); return x.length === 8 ? `${x.slice(0, 4)}-${x.slice(4, 6)}-${x.slice(6)}` : x; }
  function fmtYm(x) { x = String(x || ""); return x.length === 6 ? `${x.slice(0, 4)}-${x.slice(4)}` : x; }

  // ---------------------------------------------------------------- controls
  function initControls() {
    $("layer").innerHTML = LAYERS.map(l => `<option value="${l.id}">${esc(l.name)}</option>`).join("");
    $("layer").onchange = e => { S.layer = e.target.value; refresh(); };
    $("types").innerHTML = TYPES.map(([c, n]) => `<button class="chip" data-t="${c}" aria-pressed="${c === S.type}">${n}</button>`).join("");
    $("types").onclick = e => {
      const b = e.target.closest(".chip"); if (!b) return;
      S.type = b.dataset.t;
      if (S.type && !curLayer().typed) { S.layer = "dist"; $("layer").value = "dist"; }
      refresh();
      if (S.sel) showPanel(S.sel);
    };
    const states = [...new Set(Object.values(S.map).map(r => r.s))].sort();
    $("state").innerHTML += states.map(s => `<option>${s}</option>`).join("");
    $("state").onchange = e => { S.state = e.target.value; refresh(); zoomToState(S.state); };
    const opts = Object.entries(S.map).map(([f, r]) => [`${r.n}, ${r.s}`, f]).sort();
    S.byLabel = Object.fromEntries(opts);
    $("countyList").innerHTML = opts.map(([l]) => `<option value="${esc(l)}">`).join("");
    $("search").onchange = e => {
      const v = e.target.value.trim().toLowerCase();
      const hit = Object.keys(S.byLabel).find(l => l.toLowerCase() === v) || Object.keys(S.byLabel).find(l => l.toLowerCase().startsWith(v));
      if (hit) { select(S.byLabel[hit], true); e.target.value = ""; }
    };
    $("zin").onclick = () => S.svg.transition().call(S.zoom.scaleBy, 1.6);
    $("zout").onclick = () => S.svg.transition().call(S.zoom.scaleBy, 1 / 1.6);
    $("zreset").onclick = () => { S.state = ""; $("state").value = ""; refresh(); resetZoom(); };
  }
  function refresh() {
    document.querySelectorAll(".chip").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.t === S.type)));
    const l = curLayer();
    $("typeHint").textContent = S.type && !l.typed ? "(applies to CMBS layers)" : "";
    paint(); drawLegend(); drawTop();
  }

  // ---------------------------------------------------------------- map
  function drawMap() {
    const el = $("map");
    const w = el.clientWidth || 900, h = el.clientHeight || 560;
    const counties = topojson.feature(S.topo, S.topo.objects.counties);
    const nation = topojson.merge(S.topo, S.topo.objects.states.geometries);
    S.proj = d3.geoIdentity().reflectY(true).fitExtent([[16, 16], [w - 16, h - 70]], nation);
    S.path = d3.geoPath(S.proj);
    S.features = counties.features;
    const svg = d3.select(el).append("svg").attr("viewBox", `0 0 ${w} ${h}`).attr("role", "img");
    S.svg = svg; S.w = w; S.h = h;
    const g = svg.append("g");
    S.g = g;
    S.paths = g.append("g").selectAll("path").data(S.features).join("path")
      .attr("class", "county").attr("d", S.path)
      .on("mousemove", (ev, d) => showTip(ev, d.id))
      .on("mouseleave", hideTip)
      .on("click", (ev, d) => select(d.id, false));
    g.append("path").attr("class", "states")
      .attr("d", S.path(topojson.mesh(S.topo, S.topo.objects.states, (a, b) => a !== b)));
    S.zoom = d3.zoom().scaleExtent([1, 40]).translateExtent([[0, 0], [w, h]]).on("zoom", ev => g.attr("transform", ev.transform));
    svg.call(S.zoom);
    paint();
  }
  function paint() {
    const l = curLayer();
    S.paths.attr("fill", d => { const r = S.map[d.id]; return r ? colorFor(l, l.get(r, S.type)) : NODATA; })
      .classed("dim", d => S.state && S.map[d.id] && S.map[d.id].s !== S.state)
      .classed("thin", d => (l.id === "score" || l.id === "loans") && S.map[d.id] && S.map[d.id].c === "Low")
      .classed("sel", d => d.id === S.sel);
    if (S.sel) S.paths.filter(d => d.id === S.sel).raise();
  }
  function zoomTo(feats, maxK = 12) {
    if (!feats.length) return;
    const fc = { type: "FeatureCollection", features: feats };
    const [[x0, y0], [x1, y1]] = S.path.bounds(fc);
    const k = Math.min(maxK, 0.85 / Math.max((x1 - x0) / S.w, (y1 - y0) / S.h));
    const t = d3.zoomIdentity.translate(S.w / 2, S.h / 2).scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2);
    S.svg.transition().duration(650).call(S.zoom.transform, t);
  }
  function zoomToState(st) {
    if (!st) return resetZoom();
    zoomTo(S.features.filter(f => S.map[f.id] && S.map[f.id].s === st));
  }
  function resetZoom() { S.svg.transition().duration(500).call(S.zoom.transform, d3.zoomIdentity); }

  function showTip(ev, f) {
    const r = S.map[f]; if (!r) return;
    const l = curLayer();
    const rows = [["Stress score", r.sc != null ? `${Math.round(r.sc)} · ${r.b}` : "n/a"]];
    if (l.id !== "score" && l.kind === "score") rows.push([l.name, r[{ loans: "l", banks: "k", market: "m" }[l.id]] != null ? Math.round(l.get(r)) : "n/a"]);
    const tv = typed(r, S.type);
    const lbl = S.type ? TYPE_NAME[S.type] + " " : "";
    if (tv) {
      rows.push([`${lbl}CMBS loans`, money(tv[0])]);
      rows.push(["Due in 24 months", money(tv[2])]);
      rows.push(["Distressed", `${money(tv[1])} (${pct(tv[1] / tv[0], 0)})`]);
    } else rows.push([`${lbl}CMBS loans`, "none tracked"]);
    if (r.fb) rows.push(["Fannie apartment loans", money(r.fb)]);
    const tip = $("tip");
    tip.innerHTML = `<b>${esc(r.n)}, ${r.s}</b>` + rows.map(([k, v]) => `<div class="r"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join("");
    const box = $("map").getBoundingClientRect();
    let x = ev.clientX - box.left + 14, y = ev.clientY - box.top + 14;
    if (x + 270 > box.width) x -= 290;
    if (y + 150 > box.height) y -= 160;
    tip.style.left = x + "px"; tip.style.top = y + "px"; tip.style.opacity = 1;
  }
  function hideTip() { $("tip").style.opacity = 0; }

  function drawLegend() {
    const l = curLayer(), b = BREAKS[l.kind];
    const labels = [b.lo, ...b.t.map(b.fmt)];
    const ttl = l.typed && S.type ? `${b.title}: ${TYPE_NAME[S.type]}` : (l.kind === "score" && l.id !== "score" ? `${l.name} (0-100, higher = more stress)` : b.title);
    $("legend").innerHTML = `<div class="title">${esc(ttl)}</div>
      <div class="sw">${RAMP.map(c => `<div style="background:${c}"></div>`).join("")}</div>
      <div class="lb">${labels.map(x => `<span>${esc(x)}</span>`).join("")}</div>
      <div class="nd"><i></i>${l.kind === "score" ? "No data" : "No loans tracked"}${l.id === "score" || l.id === "loans" ? `<span style="margin-left:10px;opacity:.6">Faded: fewer than 5 tracked loans</span>` : ""}</div>`;
  }

  // ---------------------------------------------------------------- lists
  function drawTop() {
    const l = curLayer();
    let rows = Object.entries(S.map).filter(([, r]) => !S.state || r.s === S.state);
    if (l.kind === "score") rows = rows.filter(([, r]) => r.c !== "Low");
    else if (l.kind === "share") rows = rows.filter(([, r]) => { const v = typed(r, S.type); return v && v[3] !== undefined ? v[3] >= 5 : (r.c !== "Low"); });
    rows = rows.map(([f, r]) => [f, r, l.get(r, S.type)]).filter(x => x[2] != null).sort((a, b) => b[2] - a[2]).slice(0, 12);
    const kind = l.kind;
    $("topTitle").textContent = (kind === "money" ? "Biggest maturity walls" : kind === "score" ? "Most stressed counties" : "Highest distress") + (S.state ? ` in ${S.state}` : "") + (l.typed && S.type ? `: ${TYPE_NAME[S.type]}` : "");
    $("toplist").innerHTML = rows.map(([f, r, v]) => {
      const lab = kind === "score" ? Math.round(v) : kind === "money" ? money(v) : pct(v, 0);
      const bg = colorFor(l, v);
      const meta = r.cb ? `${money(r.cb)} CMBS` + (r.fb ? ` · ${money(r.fb)} Fannie` : "") : (r.fb ? `${money(r.fb)} Fannie` : "");
      return `<li data-f="${f}"><div><div class="nm">${esc(r.n)}, ${r.s}</div><div class="meta">${meta}</div></div><span class="pill" style="background:${bg};color:${lum(bg) > 0.4 ? "#111" : "#fff"}">${lab}</span></li>`;
    }).join("") || `<li class="empty">Nothing to rank here.</li>`;
    $("toplist").onclick = e => { const li = e.target.closest("li[data-f]"); if (li) select(li.dataset.f, true); };
  }
  function lum(hex) { const c = d3.rgb(hex); return (0.299 * c.r + 0.587 * c.g + 0.114 * c.b) / 255; }

  function drawFeed() {
    const ev = S.events;
    const today = new Date(S.summary.as_of || Date.now());
    const ago = d => (today - new Date(d)) / 864e5;
    let list = ev.filter(e => ago(e.date) <= 7), label = "New this week";
    if (list.length < 5) { list = ev.filter(e => ago(e.date) <= 45); label = "Recent loan events"; }
    $("feedTitle").textContent = label;
    $("feedNote").textContent = list.length ? "Changes spotted in the latest CMBS filings. Click one to open its county." : "No loan events yet. They appear as new monthly filings come in.";
    $("feed").innerHTML = list.slice(0, 40).map(e => {
      const neg = e.negative;
      const where = e.county || (e.counties ? `${e.counties} counties` : "");
      return `<li class="${neg ? "neg" : "pos"}" data-f="${e.fips || ""}"><div class="ev"><span class="ico">${neg ? "▲" : "●"}</span>${esc(e.type)}</div>
        <div>${esc(title(e.property) || "Unnamed property")}${e.property_type ? ` · ${esc(e.property_type)}` : ""}${e.balance ? ` · ${money(e.balance)}` : ""}</div>
        <div class="meta">${esc(where)}${e.city ? ` (${esc(title(e.city))})` : ""} · ${esc(e.date)}</div></li>`;
    }).join("");
    $("feed").onclick = e => { const li = e.target.closest("li[data-f]"); if (li && li.dataset.f) select(li.dataset.f, true); };
  }

  // ---------------------------------------------------------------- selection + panel
  function fromHash() {
    const f = (location.hash.match(/^#(\d{5})$/) || [])[1];
    if (f && S.map[f] && f !== S.sel) select(f, true, false);
  }
  function select(f, zoom, push = true) {
    S.sel = f;
    paint();
    if (push && location.hash !== "#" + f) history.replaceState(null, "", "#" + f);
    if (zoom) zoomTo(S.features.filter(x => x.id === f), 6);
    showPanel(f);
  }
  async function loadState(st) {
    if (!S.detail[st]) S.detail[st] = await d3.json(`data/detail/${st}.json`);
    return S.detail[st];
  }
  async function showPanel(f) {
    const r = S.map[f]; if (!r) return;
    $("panelEmpty").hidden = true;
    const body = $("panelBody");
    body.hidden = false;
    body.innerHTML = `<p class="empty">Loading ${esc(r.n)}…</p>`;
    let d;
    try { d = (await loadState(r.s))[f]; } catch (e) { body.innerHTML = `<p class="empty">Could not load details.</p>`; return; }
    if (S.sel !== f) return;
    body.innerHTML = panelHtml(f, r, d);
    body.querySelector(".close").onclick = () => {
      S.sel = null; paint(); body.hidden = true; $("panelEmpty").hidden = false;
      history.replaceState(null, "", location.pathname + location.search);
    };
    if (window.matchMedia("(max-width: 1250px)").matches) $("panel").scrollIntoView({ behavior: "smooth" });
  }

  function panelHtml(f, r, d) {
    const m = d.m || {}, sc = m.score || {}, cm = m.cmbs || {}, ag = m.agency || {}, bk = m.banks || {};
    const jobs = m.jobs || {}, pm = m.permits || {}, un = m.unemployment || {}, pop = m.population || {};
    const total = Object.keys(S.map).length;
    const out = [];
    out.push(`<div class="ph"><div><h2>${esc(r.n)}</h2><div class="st">${esc(r.s)}${r.p ? ` · ${num(r.p)} people` : ""}</div></div><button class="close" aria-label="Close panel">Close</button></div>`);
    if (sc.score != null) {
      out.push(`<div class="scorebox"><div class="bignum" style="color:${scoreColor(sc.score) === RAMP[0] ? "var(--ink)" : scoreColor(sc.score)}">${Math.round(sc.score)}</div>
        <div><div class="band">${esc(sc.score_band)} stress</div><div class="lbl">More stressed than ${Math.round(sc.score)}% of US counties (#${num(sc.score_rank)} of ${num(total)})</div>
        <span class="conf">${esc(sc.score_confidence)} confidence · ${num((cm.cmbs_loans || 0) + (ag.fnma_loans || 0))} tracked loans</span></div></div>`);
    }
    const drivers = sc.score_drivers || [];
    out.push(`<div class="sec"><h3>Why it scores here</h3>${drivers.length ? `<ul class="why">${drivers.map(x => `<li>${esc(x.text)} <span class="pc">(higher than ${Math.min(99, Math.round(x.pctile))}% of counties)</span></li>`).join("")}</ul>` : `<p class="empty">No single measure stands out above the 70th percentile.</p>`}
      <div class="bars" style="margin-top:10px">${[["Loan risk", sc.score_loans], ["Bank stress", sc.score_banks], ["Supply vs demand", sc.score_market]].map(([k, v]) =>
        `<div class="bar"><span>${k}</span><div class="tr"><div class="fl" style="width:${v == null ? 0 : v}%;background:${scoreColor(v)}"></div></div><span class="n">${v == null ? "n/a" : Math.round(v)}</span></div>`).join("")}</div></div>`);

    // Loans coming due
    const det = d.cmbs;
    out.push(`<div class="sec"><h3>Loans coming due</h3>`);
    if (cm.cmbs_balance) {
      const props = n => `${num(n)} ${n === 1 ? "property" : "properties"}`;
      const tr = cm.cmbs_props_trouble, wn = cm.cmbs_props_warning;
      out.push(`<div class="grid4">
        ${mini(money(cm.cmbs_balance), `in CMBS loans on ${props(cm.cmbs_properties)}`)}
        ${mini(money(cm.cmbs_bal_maturing_24m), `due within 24 months (${pct(cm.cmbs_share_maturing_24m, 0)} of it)`)}
        ${tr != null ? mini(money(cm.cmbs_bal_trouble), `in trouble now: ${props(tr)} (${pct(cm.cmbs_bal_trouble / cm.cmbs_balance, 0)})`, "s3")
                     : mini(money(cm.cmbs_bal_distressed), `distressed (${pct(cm.cmbs_share_distressed, 0)})`, "s3")}
        ${wn != null ? mini(money(cm.cmbs_bal_warning), `with warning signs: ${props(wn)} (${pct(cm.cmbs_bal_warning / cm.cmbs_balance, 0)})`, "s2")
                     : mini(cm.cmbs_wavg_dscr != null ? cm.cmbs_wavg_dscr.toFixed(2) + "x" : "n/a", "average DSCR")}</div>
        <p class="note">"In trouble now" = late 30+ days, past maturity unpaid, with the special servicer or in foreclosure. "Warning signs" = no trouble yet, but thin income (DSCR under 1.10), low or falling occupancy, or a big lease ending. Average DSCR (rent income ÷ loan payment) here: ${cm.cmbs_wavg_dscr != null ? cm.cmbs_wavg_dscr.toFixed(2) + "x" : "n/a"}; 1.0x means income just covers the payment.</p>`);
      if (det && det.wall) out.push(`<div class="wall">${wallSvg(det.wall)}</div><div class="keyrow"><span><i style="background:#5b5f66"></i>Other loans</span><span><i style="background:var(--accent)"></i>In trouble now</span></div><p class="note">How much CMBS debt comes due each year. Every loan due soon has to be refinanced or paid off; hover a bar for amounts.</p>`);
    } else out.push(`<p class="empty">No loans from public CMBS deals are tracked here.</p>`);
    if (ag.fnma_upb) {
      out.push(`<h3 style="margin-top:14px">Fannie Mae apartment loans</h3><div class="kv">
        ${kv("Balance", `${money(ag.fnma_upb)} on ${num(ag.fnma_loans)} loans (${num(ag.fnma_units)} units)`)}
        ${kv("DSCR under 1.0", pct(ag.fnma_share_dscr_below_1, 1), ag.fnma_share_dscr_below_1 > 0.1)}
        ${kv("DSCR under 1.25", pct(ag.fnma_share_dscr_below_1_25, 1))}
        ${kv("Average DSCR (latest year)", ag.fnma_wavg_dscr_latest != null ? ag.fnma_wavg_dscr_latest.toFixed(2) + "x" : "n/a")}
        ${kv("Occupancy", pct(ag.fnma_wavg_occupancy, 0))}
        ${kv("Seriously delinquent", pct(ag.fnma_share_seriously_delinquent, 1), ag.fnma_share_seriously_delinquent > 0.02)}
        ${kv("Due within 24 months", pct(ag.fnma_share_maturing_24m, 0))}</div>`);
    } else if (ag.fnma_loans_since_2000) out.push(`<p class="note">Fannie Mae: fewer than 3 active apartment loans here, so figures are not shown.</p>`);
    out.push(`</div>`);

    // Properties: warning signs first, then the biggest healthy-looking loans coming due
    let loans = d.loans || [];
    if (S.type) loans = loans.filter(x => (TYPE_BY_NAME[x.property_type] || "OT") === S.type);
    const legacy = loans.length && !loans[0].list;
    const warn = legacy ? loans : loans.filter(x => x.list === "warning");
    const due = legacy ? [] : loans.filter(x => x.list === "due");
    const tlabel = S.type ? esc(TYPE_NAME[S.type].toLowerCase()) + " " : "";
    out.push(`<div class="sec"><h3>Properties with warning signs${S.type ? `: ${esc(TYPE_NAME[S.type])}` : ""}</h3>`);
    if (warn.length) {
      out.push(loanTable(warn.slice(0, 12)));
      out.push(`<p class="note">${warn.length >= 15 ? "The 15 worst shown" : `${warn.length} ${tlabel}${warn.length === 1 ? "property" : "properties"} here`}, worst first: <span class="tag s3">red</span> = in trouble now (late, special servicer, foreclosure), <span class="tag s2">orange</span> = warning sign (DSCR under 1.10, low or falling occupancy, big lease ending, servicer advances), <span class="tag s1">gray</span> = context only.</p>`);
    } else out.push(`<p class="empty">${cm.cmbs_balance ? `No ${tlabel}CMBS property here shows a warning sign in its latest filing.` : "No CMBS properties tracked here."}</p>`);
    out.push(`</div>`);
    if (due.length) {
      out.push(`<div class="sec"><h3>Biggest loans coming due (no warning signs)</h3>${loanTable(due.slice(0, 6))}<p class="note">Loans due within 24 months that look healthy today. They still need to refinance at today's rates.</p></div>`);
    }

    // Bank stress
    out.push(`<div class="sec"><h3>Local bank stress</h3>`);
    if (Object.keys(bk).length) {
      out.push(`<div class="kv">
        ${kv("Local banks (under $100B) with branches here", num(bk.bank_local_banks))}
        ${kv("Their CRE loans vs capital (deposit-weighted)", bk.bank_local_wavg_cre_conc_pct != null ? num(bk.bank_local_wavg_cre_conc_pct) + "%" : "n/a", bk.bank_local_wavg_cre_conc_pct > 300)}
        ${kv("Local deposits at banks over the 300% line", pct(bk.bank_local_dep_share_cre_300, 0), bk.bank_local_dep_share_cre_300 > 0.25)}
        ${kv("Bank CRE loans noncurrent", pct(bk.bank_all_cre_noncurrent_rate, 2))}
        ${kv("Bank CRE loans 30-89 days past due", pct(bk.bank_all_cre_pastdue_rate, 2))}
        ${kv("Bank CRE loan growth, 1 year", signed(bk.bank_all_cre_growth_yoy != null ? bk.bank_all_cre_growth_yoy * 100 : null))}
      </div><p class="note">Estimated: each bank's CRE book is spread over counties by its branch deposits.</p>`);
    } else out.push(`<p class="empty">No FDIC bank branches matched here.</p>`);
    out.push(`</div>`);

    // Supply vs jobs
    out.push(`<div class="sec"><h3>Supply vs jobs</h3><div class="kv">
      ${kv("Apartment units permitted, last 12 months", pm.permits_12m_units_mf != null ? `${num(pm.permits_12m_units_mf)} (${pm.permits_mf_yoy != null ? signed(pm.permits_mf_yoy * 100, 0) + " vs prior year" : "n/a"})` : "n/a")}
      ${kv("Per 1,000 residents", pm.permits_mf_per_1k_pop != null ? pm.permits_mf_per_1k_pop.toFixed(1) : "n/a")}
      ${kv("Jobs, 1 year change", jobs.jobs_total_yoy_pct != null ? `${signed(jobs.jobs_total_yoy_pct)} (${signed(jobs.jobs_total_yoy_chg, 0, "")})` : "n/a", jobs.jobs_total_yoy_pct < 0)}
      ${kv("Office-using jobs, 1 year", signed(jobs.jobs_office_using_yoy_pct), jobs.jobs_office_using_yoy_pct < -2)}
      ${kv("Unemployment rate", un.unemp_rate != null ? `${un.unemp_rate.toFixed(1)}% (${signed(un.unemp_rate_yoy_chg, 1, " pts")})` : "n/a", un.unemp_rate_yoy_chg > 0.5)}
      ${kv("Population growth, 1 year", signed(pop.pop_growth_1y_pct))}
      ${kv("Net domestic migration", pop.domestic_migration_1y != null ? signed(pop.domestic_migration_1y, 0, " people") : "n/a", pop.domestic_migration_1y < 0)}
    </div></div>`);

    // Trend
    out.push(`<div class="sec"><h3>Trend</h3>`);
    if (det && (det.occ_issue != null || det.dscr_issue != null)) {
      out.push(`<div class="kv">
        ${det.occ_issue != null ? kv("Occupancy: when loans were made → now", `${pct(det.occ_issue, 0)} → ${pct(det.occ_now, 0)} ${arrow(det.occ_now - det.occ_issue)}`) : ""}
        ${det.dscr_issue != null ? kv("DSCR: when loans were made → now", `${det.dscr_issue.toFixed(2)}x → ${det.dscr_now.toFixed(2)}x ${arrow(det.dscr_now - det.dscr_issue)}`) : ""}
      </div>`);
    }
    const hs = (d.hist || {}).score || [];
    if (hs.length >= 2) out.push(`<div class="spark">${spark(hs)}</div><p class="note">Stress score by week.</p>`);
    else out.push(`<p class="note">Weekly score history started ${esc(hs[0] ? hs[0][0] : S.summary.as_of)}; the chart fills in as weeks pass.</p>`);
    out.push(`</div>`);

    // Mix
    if (det && det.types) {
      const tt = Object.entries(det.types).sort((a, b) => b[1][0] - a[1][0]);
      const max = tt[0][1][0];
      out.push(`<div class="sec"><h3>CMBS loans by property type</h3><div class="bars">${tt.map(([t, v]) =>
        `<div class="bar"><span>${esc(TYPE_NAME[t] || t)}</span><div class="tr"><div class="fl" style="width:${(100 * v[0] / max).toFixed(1)}%;background:#5b5f66"></div></div><span class="n" style="width:auto">${money(v[0], 0)}</span></div>`).join("")}</div></div>`);
    }
    out.push(`<p class="note" style="margin-top:14px">Share this county: <a href="#${f}">${esc(location.origin + location.pathname)}#${f}</a></p>`);
    return out.join("");
  }
  function loanTable(rows) {
    return `<table class="loans"><thead><tr><th>Property</th><th class="num">Loan</th><th class="num">Due</th><th class="num" title="DSCR = property income ÷ mortgage payment. Under 1.0 means income does not cover the payment.">DSCR</th><th class="num">Occ.</th></tr></thead><tbody>
      ${rows.map(x => {
        const fl = (x.flags || []).map(f => Array.isArray(f) ? f : [2, f]);
        return `<tr><td><div class="pn">${esc(title(x.property_name) || "Unnamed")}</div><div class="sub2">${esc(title(x.city) || "")} · ${esc(x.property_type || "")}${x.tenant ? ` · top tenant ${esc(title(x.tenant))}` : ""}</div>
          ${fl.length ? `<div class="tags">${fl.map(([sv, t]) => `<span class="tag s${sv}">${esc(t)}</span>`).join("")}</div>` : ""}</td>
          <td class="num">${money(x.balance)}</td><td class="num">${esc((x.maturity || "").slice(0, 7))}</td>
          <td class="num">${dscrCell(x)}</td><td class="num">${x.occupancy ? pct(x.occupancy, 0) : "n/a"}</td></tr>`;
      }).join("")}</tbody></table>`;
  }
  const DSCR_NOTE = {
    "at origination": "Only the DSCR from when the loan was made is in the filing; the servicer has not reported a newer one.",
    "loan-wide": "This property is one of several backing a single loan. The filing gives DSCR for the whole loan, not this building.",
    "negative income": "The property's latest income is below its operating costs, so there is nothing left to pay the mortgage. Servicers leave DSCR blank in that case.",
    "not reported": "The servicer has not filed financials for this property yet (common for new loans or when the borrower has not sent statements).",
  };
  function dscrCell(x) {
    const src = x.dscr_source;
    if (src === "negative income") return `<span class="dn bad" title="${esc(DSCR_NOTE[src])}">below 0</span>`;
    if (x.dscr == null) return `<span class="dn" title="${esc(DSCR_NOTE["not reported"])}">not reported</span>`;
    const v = x.dscr.toFixed(2);
    if (src === "at origination" || src === "loan-wide") return `<span class="dn" title="${esc(DSCR_NOTE[src])}">${v}<br><small>${src === "loan-wide" ? "whole loan" : "at origination"}</small></span>`;
    return v;
  }
  function mini(v, k, cls = "") { return `<div class="mini ${cls}"><div class="v">${v}</div><div class="k">${esc(k)}</div></div>`; }
  function kv(k, v, flag) { return `<span>${esc(k)}</span><span class="${flag ? "flag" : ""}">${v}</span>`; }
  function arrow(x) { return x == null || isNaN(x) || Math.abs(x) < 0.005 ? "" : x < 0 ? `<span class="down">▼</span>` : `<span class="up">▲</span>`; }

  function wallSvg(wall) {
    const keys = Object.keys(wall).filter(k => k !== "Unknown").sort((a, b) => parseInt(a) - parseInt(b));
    if (!keys.length) return "";
    const W = 400, H = 150, pad = 18, bw = (W - 10) / keys.length;
    const max = d3.max(keys, k => wall[k][0]) || 1;
    const y = v => (H - pad - 14) * v / max;
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="CMBS loan balance by maturity year">${keys.map((k, i) => {
      const [tot, dis] = wall[k], x = 5 + i * bw, w = bw - 8, hT = y(tot), hD = y(dis);
      const base = H - pad;
      const perf = hT - hD;
      return `<g><title>${k}: ${money(tot)} due, ${money(dis)} distressed</title>
        ${perf > 0 ? `<rect x="${x}" y="${base - hT}" width="${w}" height="${Math.max(perf - (hD > 0 ? 2 : 0), 0)}" rx="3" fill="#5b5f66"/>` : ""}
        ${hD > 0 ? `<rect x="${x}" y="${base - hD}" width="${w}" height="${hD}" rx="3" fill="var(--accent)"/>` : ""}
        <text class="vl" x="${x + w / 2}" y="${base - hT - 4}" text-anchor="middle">${tot > 0 ? money(tot, 0) : ""}</text>
        <text x="${x + w / 2}" y="${H - 4}" text-anchor="middle">${k.replace(" or past due", "*")}</text></g>`;
    }).join("")}</svg>${keys[0].includes("past due") ? `<p class="note">* ${esc(keys[0].replace(" or past due", ""))} includes loans already past their maturity date.</p>` : ""}`;
  }
  function spark(pts) {
    const W = 400, H = 60;
    const x = d3.scalePoint().domain(pts.map(p => p[0])).range([6, W - 6]);
    const y = d3.scaleLinear().domain([0, 100]).range([H - 6, 6]);
    const line = d3.line().x(p => x(p[0])).y(p => y(p[1]));
    return `<svg viewBox="0 0 ${W} ${H}"><path d="${line(pts)}" fill="none" stroke="var(--accent)" stroke-width="2"/></svg>`;
  }
})();
