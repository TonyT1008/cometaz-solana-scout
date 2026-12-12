"use strict";
const $ = (id) => document.getElementById(id);
const fmtUsd = (v) => v == null ? "—" :
  "$" + Number(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
const fmtPrice = (v) => v == null ? "—" :
  "$" + Number(v).toPrecision(5).replace(/\.?0+$/, "");
const fmtPct = (v) => v == null ? "—" : Number(v).toFixed(1) + "%";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function drawChart(canvas, closes, entry) {
  if (!closes || closes.length < 2) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const all = entry ? [...closes, entry] : closes;
  const min = Math.min(...all), max = Math.max(...all), span = (max - min) || 1;
  const x = (i) => 4 + (w - 8) * i / (closes.length - 1);
  const y = (v) => 6 + (h - 12) * (1 - (v - min) / span);
  if (entry) {
    ctx.strokeStyle = "#ffb454"; ctx.setLineDash([5, 4]); ctx.beginPath();
    ctx.moveTo(0, y(entry)); ctx.lineTo(w, y(entry)); ctx.stroke(); ctx.setLineDash([]);
  }
  ctx.strokeStyle = "#14f195"; ctx.lineWidth = 2; ctx.beginPath();
  closes.forEach((v, i) => i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v)));
  ctx.stroke();
}

function card(c) {
  const s = c.signal || {}, g = c.gap_stats || {}, sf = c.safety || {}, p = c.paper_plan || {};
  const solscan = c.token_address && !c.token_address.startsWith("sample-")
    ? ` · <a href="https://solscan.io/token/${esc(c.token_address)}" target="_blank" rel="noopener">Solscan</a>` : "";
  return `<article class="card">
    <span class="score" title="Transparent agent score, 0-100">${c.score}</span>
    <h2>${esc(c.symbol)} <span class="badge ${esc(c.decision)}">${esc(c.decision.replace("_", " "))}</span></h2>
    <p class="pair">${esc(c.pair)} · ${esc(c.dex || "")}${solscan}<br>${esc(c.token_address)}</p>
    <canvas></canvas>
    <table>
      <tr><td>Price</td><td>${fmtPrice(c.price_usd)} (${fmtPct(c.change_24h_pct)} 24h)</td></tr>
      <tr><td>Liquidity / 24h volume</td><td>${fmtUsd(c.reserve_usd)} / ${fmtUsd(c.volume_24h_usd)}</td></tr>
      <tr><td>sb1 pending entry</td><td>${fmtPrice(s.pending_entry)} (${s.distance_to_entry_pct ?? "—"}% away)</td></tr>
      <tr><td>Stop / target</td><td>${fmtPrice(s.stop_loss)} / ${fmtPrice(s.take_profit)}</td></tr>
      <tr><td>GT score / top-10 holders</td><td>${sf.gt_score ?? "—"} / ${fmtPct(sf.top10_pct)}</td></tr>
      <tr><td>Mint / freeze authority</td><td>${esc(sf.mint_authority ?? "unknown")} / ${esc(sf.freeze_authority ?? "unknown")}</td></tr>
      <tr><td>Down-gaps &ge;1% (hourly)</td><td>${fmtPct(g.gap_down_ge_1pct)} of ${g.samples ?? 0} opens</td></tr>
      <tr><td>Paper plan on ${fmtUsd(p.capital_usd)}</td>
          <td>TP ${fmtUsd(p.model_tp_pnl_usd)} · SL ${fmtUsd(p.model_sl_pnl_usd)} · gap stress ${fmtUsd(p.gap_stress_pnl_usd)}</td></tr>
    </table>
    ${c.reject_reasons.length ? `<ul class="reject">${c.reject_reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
    <ul class="memo">${c.memo.map(m => `<li>${esc(m)}</li>`).join("")}</ul>
  </article>`;
}

async function runScan() {
  const btn = $("scan");
  btn.disabled = true;
  $("status").textContent = "Agent is scanning Solana pools…";
  try {
    const mode = $("mode").value, capital = $("capital").value || 10000;
    const res = await fetch(`/api/scan?mode=${mode}&capital=${capital}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    $("source").textContent =
      `Source: ${data.source} · ${new Date(data.generated_at * 1000).toLocaleString()} · ` +
      `${data.candidates.length} candidates after the safety gate`;
    $("cometaz").innerHTML = "";
    $("results").innerHTML = `<div class="grid">${data.candidates.map(card).join("")}</div>`;
    document.querySelectorAll(".card canvas").forEach((canvas, i) =>
      drawChart(canvas, data.candidates[i].closes,
                data.candidates[i].signal?.pending_entry));
    $("status").textContent = "Scan complete.";
  } catch (err) {
    $("results").innerHTML = `<p class="error">Scan failed: ${esc(err.message)}<br>
      Nothing was fabricated — check the API key / network, or use the offline sample.</p>`;
    $("status").textContent = "";
  } finally {
    btn.disabled = false;
  }
}

$("wallet").addEventListener("click", async () => {
  const provider = window.solana;
  if (!provider?.isPhantom) {
    $("status").textContent = "Phantom wallet not detected — install it to connect (read-only).";
    return;
  }
  try {
    const resp = await provider.connect();
    const key = resp.publicKey.toString();
    $("wallet").textContent = `Wallet ${key.slice(0, 4)}…${key.slice(-4)}`;
    $("status").textContent = "Wallet connected read-only. The agent never signs or sends transactions.";
  } catch {
    $("status").textContent = "Wallet connection was declined.";
  }
});
// ---- Cometaz Solana Scout: two-table ranking --------------------------- //
function cometazTable(title, rows) {
  if (!rows.length) return `<h2>${title}</h2><p>No candidate passed the safety gate.</p>`;
  const body = rows.map(p => {
    const rel = p.metrics.rel_rate_change_pct;
    return `<tr><td><strong>${esc(p.grade)}</strong></td><td>${esc(p.symbol)}</td>
      <td>${p.score}</td><td>$${Number(p.price_usd).toPrecision(4)}</td>
      <td>$${Math.round(p.reserve_usd).toLocaleString()}</td>
      <td>$${Math.round(p.volume_24h_usd).toLocaleString()}</td>
      <td>${rel["24h"] ?? "—"}%</td><td>${rel["168h"] ?? "—"}%</td>
      <td>${p.metrics.pf_last_pct}%</td><td>${p.holders.toLocaleString()}</td>
      <td>${p.top10_pct}%</td>
      <td><a href="https://solscan.io/token/${esc(p.token_address)}" target="_blank" rel="noopener">Solscan</a></td></tr>`;
  }).join("");
  return `<h2>${title}</h2><table><thead><tr><th>Grade</th><th>Coin</th><th>Score</th>
    <th>Price</th><th>Liquidity</th><th>Vol 24h</th><th>Rel 24h</th><th>Rel 7d</th>
    <th>PF last</th><th>Holders</th><th>Top10</th><th></th></tr></thead>
    <tbody>${body}</tbody></table>`;
}

async function runCometaz() {
  const btn = $("scan");
  btn.disabled = true;
  $("status").textContent = "Cometaz agent is scanning Solana pools (CoinGecko onchain)…";
  try {
    const res = await fetch("/api/cometaz");
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);
    $("source").textContent =
      `Source: ${d.source} · ${new Date(d.generated_at_utc).toLocaleString()} · ` +
      `${d.universe_mints} mints screened · ${d.api_calls} API calls · benchmark ${d.sol_benchmark_pool}`;
    $("results").innerHTML = "";
    $("cometaz").innerHTML =
      cometazTable("Stable table (≥30 days, liquidity ≥$500k)", d.stable) +
      cometazTable("Emerging table (≥5 days, liquidity ≥$150k)", d.emerging) +
      `<p class="source">${d.rejected.length} rejected by the safety gate · ` +
      `${d.meme_watch.length} new/meme on watch only. ${esc(d.note)}</p>`;
    $("status").textContent = "Cometaz scan complete.";
  } catch (err) {
    $("cometaz").innerHTML = `<p class="error">Cometaz scan failed: ${esc(err.message)}<br>
      Nothing was fabricated — the live table needs a CoinGecko Analyst key in .env.</p>`;
    $("status").textContent = "";
  } finally {
    btn.disabled = false;
  }
}
// Single dispatcher: first load and button use the same routing, and
// switching modes clears the other flow's results.
function dispatch() {
  $("results").innerHTML = "";
  $("cometaz").innerHTML = "";
  if ($("mode").value === "live") runCometaz(); else runScan();
}
$("scan").addEventListener("click", dispatch);
$("mode").addEventListener("change", dispatch);
dispatch();
