#!/usr/bin/env python3
"""Cometaz Solana 4H — observation screener (not a buy signal, no edge claim).

Implements the 2026-12-11 design: CoinGecko onchain discovery, safety gates,
two separate tables (stable / emerging), Cometaz Rate + Relative Rate vs SOL,
Profit Fluctuation and Volume on closed 4H candles, transparent 100-point
score (trend 30 / flow 25 / liquidity 20 / holders-security 15 / risk 10).

Run:  python3 cometaz.py            -> writes results/cometaz_<ts>/{snapshot.json,report.md,chart.html}
The API key is read from .env by app.py and never written to any output.
"""
from __future__ import annotations

import json
import math
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import app

ROOT = Path(__file__).resolve().parent
WSOL = "So11111111111111111111111111111111111111112"

GATES = {
    "stable":   {"age_days": 30, "reserve": 500_000, "volume": 250_000,
                 "tx24h": 1_000, "holders": 3_000, "top10": 30.0},
    "emerging": {"age_days": 5,  "reserve": 150_000, "volume": 75_000,
                 "tx24h": 300,   "holders": 1_000, "top10": 40.0},
}
PREFERRED_QUOTES = {"SOL", "USDC", "USDT", "WSOL"}


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def normalize(payload):
    included = {i["id"]: i.get("attributes", {}) for i in payload.get("included", [])}
    out = []
    for item in payload.get("data", []):
        a, rel = item.get("attributes", {}), item.get("relationships", {})
        base_id = (rel.get("base_token", {}).get("data") or {}).get("id", "")
        quote_id = (rel.get("quote_token", {}).get("data") or {}).get("id", "")
        base, quote = included.get(base_id, {}), included.get(quote_id, {})
        tx = (a.get("transactions") or {}).get("h24") or {}
        out.append({
            "pool_address": a.get("address"),
            "token_address": base.get("address") or base_id.split("_", 1)[-1],
            "symbol": base.get("symbol") or (a.get("name", "").split("/")[0].strip()),
            "pair": a.get("name"), "quote_symbol": quote.get("symbol"),
            "dex": (rel.get("dex", {}).get("data") or {}).get("id"),
            "price_usd": app.fnum(a.get("base_token_price_usd")),
            "reserve_usd": app.fnum(a.get("reserve_in_usd")),
            "volume_24h_usd": app.fnum((a.get("volume_usd") or {}).get("h24")),
            "tx_24h": (tx.get("buys") or 0) + (tx.get("sells") or 0),
            "buys_24h": tx.get("buys"), "sells_24h": tx.get("sells"),
            "pool_created_at": a.get("pool_created_at"),
        })
    return [p for p in out if p["pool_address"] and p["price_usd"]]


class Collector:
    def __init__(self):
        self.src = app.Source("live")
        self.calls = 0
        self.errors = []
        self._lock = threading.Lock()

    def _count(self):
        with self._lock:
            self.calls += 1

    def get(self, path):
        return self.src._get(path, on_attempt=self._count)

    def discover(self):
        pools = []
        for page in range(1, 16):
            q = (f"networks=solana&reserve_in_usd_min=150000&sort=h24_volume_usd_desc"
                 f"&include=base_token,quote_token,dex,network&page={page}")
            try:
                pools += normalize(self.get(f"/onchain/pools/megafilter?{q}"))
            except Exception as exc:
                self.errors.append(f"megafilter page {page}: {exc}")
        for mint in app.WATCHLIST_MINTS:
            try:
                pools += normalize(self.get(
                    f"/onchain/networks/solana/tokens/{app.seg(mint)}/pools"
                    "?include=base_token,quote_token,dex&page=1"))
            except Exception as exc:
                self.errors.append(f"watchlist {mint[:6]}: {exc}")
        # exclude majors/stable/wrapped as base token
        pools = [p for p in pools
                 if p["token_address"] not in app.EXCLUDE_MINTS
                 and (p["reserve_usd"] or 0) < 100_000_000]  # fake-reserve guard
        # main pool per mint: liquidity + volume, preferred quote bonus
        by_mint = {}
        for p in pools:
            score = (p["reserve_usd"] or 0) + 0.5 * (p["volume_24h_usd"] or 0)
            if (p["quote_symbol"] or "").upper() in PREFERRED_QUOTES:
                score *= 1.25
            cur = by_mint.get(p["token_address"])
            if cur is None or score > cur[0]:
                total_reserve = sum(x["reserve_usd"] or 0 for x in pools
                                    if x["token_address"] == p["token_address"])
                by_mint[p["token_address"]] = (score, {**p, "total_reserve_usd": total_reserve})
        return [v[1] for v in by_mint.values()]

    def token_info(self, mint):
        try:
            d = self.get(f"/onchain/networks/solana/tokens/{app.seg(mint)}/info")
            return (d.get("data") or {}).get("attributes")
        except Exception as exc:
            self.errors.append(f"token_info {mint[:6]}: {exc}")
            return None

    def candles_4h(self, pool_address):
        d = self.get(f"/onchain/networks/solana/pools/{app.seg(pool_address)}"
                     "/ohlcv/hour?aggregate=4&limit=180&currency=usd&token=base")
        return app.parse_ohlcv(d)

    def trades_flow(self, pool_address):
        try:
            d = self.get(f"/onchain/networks/solana/pools/{pool_address}/trades")
        except Exception as exc:
            self.errors.append(f"trades {pool_address[:6]}: {exc}")
            return None
        buy = sell = largest = 0.0
        stamps = []
        for item in d.get("data", []):
            a = item.get("attributes", {})
            vol = app.fnum(a.get("volume_in_usd")) or 0.0
            largest = max(largest, vol)
            if a.get("kind") == "buy":
                buy += vol
            elif a.get("kind") == "sell":
                sell += vol
            ts = parse_ts(a.get("block_timestamp"))
            if ts:
                stamps.append(ts)
        total = buy + sell
        return {"buy_usd": round(buy), "sell_usd": round(sell),
                "net_ratio": round((buy - sell) / total, 3) if total else None,
                "largest_share": round(largest / total, 3) if total else None,
                "trades_sampled": len(d.get("data", [])),
                "window_minutes": round((max(stamps) - min(stamps)) / 60) if len(stamps) > 1 else None}


def gate_check(pool, info, group, now):
    g = GATES[group]
    fails = []
    created = parse_ts(pool.get("pool_created_at"))
    age_days = (now - created) / 86400 if created else None
    pool["age_days"] = round(age_days, 1) if age_days is not None else None
    if age_days is None or age_days < g["age_days"]:
        fails.append(f"age {pool['age_days']}d < {g['age_days']}d")
    if (pool["reserve_usd"] or 0) < g["reserve"]:
        fails.append(f"liquidity ${pool['reserve_usd'] or 0:,.0f} < ${g['reserve']:,}")
    if (pool["volume_24h_usd"] or 0) < g["volume"]:
        fails.append(f"volume24h ${pool['volume_24h_usd'] or 0:,.0f} < ${g['volume']:,}")
    if (pool["tx_24h"] or 0) < g["tx24h"]:
        fails.append(f"tx24h {pool['tx_24h']} < {g['tx24h']:,}")
    holders = top10 = None
    if info:
        h = info.get("holders") or {}
        holders = h.get("count")
        top10 = app.fnum((h.get("distribution_percentage") or {}).get("top_10"))
        if info.get("is_honeypot") is True:
            fails.append("honeypot flag")
        if info.get("mint_authority") == "yes":
            fails.append("mint authority live")
        if info.get("freeze_authority") == "yes":
            fails.append("freeze authority live")
    else:
        fails.append("token info unavailable")
    if holders is None or holders < g["holders"]:
        fails.append(f"holders {holders} < {g['holders']:,}")
    if top10 is None or top10 > g["top10"]:
        fails.append(f"top10 {top10}% > {g['top10']:.0f}%")
    pool["holders"] = holders
    pool["top10_pct"] = top10
    pool["gt_score"] = app.fnum(info.get("gt_score")) if info else None
    pool["mint_authority"] = info.get("mint_authority") if info else None
    pool["freeze_authority"] = info.get("freeze_authority") if info else None
    return fails


def ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    out = statistics.fmean(values[:period])
    for v in values[period:]:
        out = v * k + out * (1 - k)
    return out


def pct_change(series, bars):
    if len(series) <= bars or series[-1 - bars] == 0:
        return None
    return (series[-1] / series[-1 - bars] - 1) * 100


def score_candidate(pool, candles, sol_closes_by_ts, now, bars_per_day=6):
    """candles: token 4H; returns metrics + score parts, closed candles only."""
    bar_seconds = 86400 // bars_per_day
    closed = [c for c in candles if c["ts"] + bar_seconds <= now]
    aligned = [(c, sol_closes_by_ts[c["ts"]]) for c in closed
               if c["ts"] in sol_closes_by_ts and sol_closes_by_ts[c["ts"]] > 0]
    if len(aligned) < 7 * bars_per_day:  # need at least 7 days to score honestly
        return None, f"only {len(aligned)} aligned closed candles (<{7 * bars_per_day})"
    closes = [c["close"] for c, _ in aligned]
    rel = [c["close"] / s for c, s in aligned]
    volumes = [c["volume"] for c, _ in aligned]
    pf = [(closes[i] / closes[i - 1] - 1) * 100 for i in range(1, len(closes))]
    rel_changes = {f"{h}h": pct_change(rel, h * bars_per_day // 24) for h in (24, 72, 168, 336)}
    e20, e50 = ema(closes, 20), ema(closes, 50)
    window = closes[-14 * bars_per_day:]
    peak, max_dd = window[0], 0.0
    for v in window:
        peak = max(peak, v)
        max_dd = min(max_dd, (v / peak - 1) * 100)
    dist_high = (closes[-1] / max(window) - 1) * 100
    pf_pos_12 = sum(1 for x in pf[-2 * bars_per_day:] if x > 0)
    atr_pct = statistics.fmean(
        [(c["high"] - c["low"]) / c["close"] * 100 for c, _ in aligned[-7 * bars_per_day:]])
    pf_sd = statistics.pstdev(pf[-7 * bars_per_day:])
    vol_24h = sum(volumes[-bars_per_day:])
    daily_sums = [sum(volumes[i:i + bars_per_day]) for i in range(0, len(volumes) - bars_per_day + 1, bars_per_day)]
    vol_ratio = vol_24h / statistics.median(daily_sums) if daily_sums and statistics.median(daily_sums) else None
    buys, sells = pool.get("buys_24h") or 0, pool.get("sells_24h") or 0
    buy_ratio = buys / (buys + sells) if buys + sells else None
    flow = pool.get("trades_flow") or {}

    # --- trend 30 ---
    trend = 0.0
    for key, weight in (("24h", 4), ("72h", 6), ("168h", 8), ("336h", 6)):
        v = rel_changes[key]
        if v is not None:
            trend += weight * clamp(0.5 + v / 40, 0, 1)
    if e20 and closes[-1] > e20:
        trend += 2
    if e20 and e50 and e20 > e50:
        trend += 2
    trend += 2 * (pf_pos_12 / (2 * bars_per_day))
    trend = clamp(trend, 0, 30)

    # --- flow 25 ---
    flow_pts = 0.0
    if vol_ratio is not None:
        flow_pts += 10 * clamp(math.log2(max(vol_ratio, 0.01)) / 2 + 0.5, 0, 1)
    if buy_ratio is not None:
        flow_pts += 7 * clamp((buy_ratio - 0.35) / 0.3, 0, 1)
    if flow.get("net_ratio") is not None:
        flow_pts += 5 * clamp(0.5 + flow["net_ratio"], 0, 1)
    if flow.get("largest_share") is not None:
        flow_pts += 3 * clamp(1 - flow["largest_share"] / 0.5, 0, 1)
    flow_pts = clamp(flow_pts, 0, 25)

    # --- liquidity 20 ---
    reserve = pool["reserve_usd"] or 0
    liq = 10 * clamp(math.log10(max(reserve, 1)) / 7, 0, 1)
    vol_liq = (pool["volume_24h_usd"] or 0) / reserve if reserve else 0
    liq += 10 * clamp(1 - abs(math.log10(max(vol_liq, 1e-4)) + 0.5) / 1.5, 0, 1)
    liq = clamp(liq, 0, 20)

    # --- holders/security 15 (gates already passed) ---
    sec = 0.0
    if pool.get("holders"):
        sec += 5 * clamp(math.log10(pool["holders"]) / 5, 0, 1)
    if pool.get("top10_pct") is not None:
        sec += 6 * clamp(1 - pool["top10_pct"] / 50, 0, 1)
    if pool.get("gt_score") is not None:
        sec += 4 * clamp(pool["gt_score"] / 100, 0, 1)
    sec = clamp(sec, 0, 15)

    # --- volatility risk 10 ---
    risk = 5 * clamp(1 - atr_pct / 12, 0, 1) + 3 * clamp(1 - pf_sd / 10, 0, 1)
    if e20:
        stretch = (closes[-1] / e20 - 1) * 100
        risk += 2 * clamp(1 - max(stretch, 0) / 30, 0, 1)
    risk = clamp(risk, 0, 10)

    parts = {"trend": round(trend, 1), "flow": round(flow_pts, 1),
             "liquidity": round(liq, 1), "holders_security": round(sec, 1),
             "volatility_risk": round(risk, 1)}
    total = round(sum(parts.values()), 1)
    metrics = {
        "candles_4h_closed": len(aligned),
        "rel_rate_change_pct": {k: (round(v, 2) if v is not None else None)
                                for k, v in rel_changes.items()},
        "pf_last_pct": round(pf[-1], 2), "pf_positive_last12": pf_pos_12,
        "ema20_above_ema50": bool(e20 and e50 and e20 > e50),
        "price_above_ema20": bool(e20 and closes[-1] > e20),
        "max_drawdown_14d_pct": round(max_dd, 2),
        "distance_to_14d_high_pct": round(dist_high, 2),
        "atr_pct_4h": round(atr_pct, 2), "pf_sd_pct": round(pf_sd, 2),
        "volume_ratio_vs_median_day": round(vol_ratio, 2) if vol_ratio else None,
        "buy_count_ratio_24h": round(buy_ratio, 3) if buy_ratio is not None else None,
        "rel_series": [round(r / rel[-14 * bars_per_day] if len(rel) >= 14 * bars_per_day else r / rel[0], 4)
                       for r in rel[-14 * bars_per_day:]],
        "rate_series": [round(c / closes[-14 * bars_per_day] if len(closes) >= 14 * bars_per_day else c / closes[0], 4)
                        for c in closes[-14 * bars_per_day:]],
        "series_ts": [c["ts"] for c, _ in aligned][-14 * bars_per_day:],
    }
    return {"score": total, "score_parts": parts, "metrics": metrics}, None


def grade(score):
    return "A" if score >= 75 else "B" if score >= 60 else "C"


def run_snapshot():
    now = time.time()
    col = Collector()
    universe = col.discover()
    # preliminary filter before spending token-info calls
    prelim = [p for p in universe
              if (p["reserve_usd"] or 0) >= 100_000
              and (p["volume_24h_usd"] or 0) >= 50_000]
    prelim.sort(key=lambda p: p["volume_24h_usd"] or 0, reverse=True)
    prelim = prelim[:80]

    with ThreadPoolExecutor(max_workers=8) as ex:
        infos = list(ex.map(lambda p: col.token_info(p["token_address"]), prelim))

    tables = {"stable": [], "emerging": []}
    rejected, meme_watch = [], []
    for pool, info in zip(prelim, infos):
        stable_fails = gate_check(pool, info, "stable", now)
        emerging_fails = gate_check(pool, info, "emerging", now)
        if not stable_fails:
            pool["group"], pool["gate_fails"] = "stable", []
            tables["stable"].append(pool)
        elif not emerging_fails:
            pool["group"], pool["gate_fails"] = "emerging", []
            tables["emerging"].append(pool)
        else:
            pool["group"] = None
            pool["gate_fails"] = emerging_fails
            if (pool.get("age_days") or 0) < GATES["emerging"]["age_days"]:
                meme_watch.append(pool)
            else:
                rejected.append(pool)

    # SOL benchmark candles (top-reserve wSOL pool)
    def benchmark_unavailable(reason):
        col.errors.append(reason)
        return {
            "generated_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
            "source": "CoinGecko Pro API onchain (Analyst key, server-side only)",
            "api_calls": col.calls, "errors": col.errors,
            "universe_mints": len(universe), "preliminary": len(prelim),
            "sol_benchmark_pool": None, "sol_rate_series": [],
            "stable": [], "emerging": [],
            "rejected": rejected, "meme_watch": meme_watch,
            "note": "SOL benchmark unavailable; scoring skipped this snapshot.",
        }

    try:
        sol_pools = normalize(col.get(
            f"/onchain/networks/solana/tokens/{app.seg(WSOL)}/pools"
            "?include=base_token,quote_token,dex&page=1"))
    except Exception as exc:
        return benchmark_unavailable(f"SOL benchmark pool fetch failed: {exc}")
    sol_pools = [p for p in sol_pools
                 if p["token_address"] == WSOL
                 and (p["reserve_usd"] or 0) < 100_000_000]
    if not sol_pools:
        return benchmark_unavailable("SOL benchmark pool not found")
    sol_pool = max(sol_pools, key=lambda p: p["reserve_usd"] or 0)
    try:
        sol_candles = col.candles_4h(sol_pool["pool_address"])
    except Exception as exc:
        return benchmark_unavailable(f"SOL benchmark candles failed: {exc}")
    sol_by_ts = {c["ts"]: c["close"] for c in sol_candles if c["ts"] + 4 * 3600 <= now}
    sol_closed = [c for c in sol_candles if c["ts"] + 4 * 3600 <= now]
    sol_series = [round(c["close"] / sol_closed[-84]["close"], 4)
                  for c in sol_closed[-84:]] if len(sol_closed) >= 84 else []

    candidates = tables["stable"] + tables["emerging"]
    def enrich(pool):
        pool["trades_flow"] = col.trades_flow(pool["pool_address"])
        try:
            candles = col.candles_4h(pool["pool_address"])
        except Exception as exc:
            col.errors.append(f"candles {pool['symbol']}: {exc}")
            pool["grade"] = "Reject"
            pool["gate_fails"] = [f"candles unavailable: {exc}"]
            return pool
        scored, err = score_candidate(pool, candles, sol_by_ts, now)
        if scored is None:
            pool["grade"] = "Reject"
            pool["gate_fails"] = [err]
        else:
            pool.update(scored)
            pool["grade"] = grade(scored["score"])
        return pool
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(enrich, candidates))

    for group in tables:
        tables[group] = [p for p in tables[group] if p.get("grade") != "Reject"]
        tables[group].sort(key=lambda p: -(p.get("score") or 0))
    scored_rejects = [p for p in candidates if p.get("grade") == "Reject"]

    snapshot = {
        "generated_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "source": "CoinGecko Pro API onchain (Analyst key, server-side only)",
        "api_calls": col.calls, "errors": col.errors,
        "universe_mints": len(universe), "preliminary": len(prelim),
        "sol_benchmark_pool": sol_pool["pair"], "sol_rate_series": sol_series,
        "stable": tables["stable"], "emerging": tables["emerging"],
        "rejected": rejected + scored_rejects, "meme_watch": meme_watch,
        "note": "Observation screener only. Not a buy signal; no edge claimed. "
                "Scores use closed 4H candles only. Pool age proxies token age. "
                "Top-10 holder % may include pool/treasury wallets (not excluded).",
    }
    return snapshot


def fmt(v, suffix=""):
    return "—" if v is None else f"{v:,.2f}{suffix}" if isinstance(v, float) else f"{v:,}{suffix}"


def table_md(rows):
    if not rows:
        return "_Không có ứng viên qua cổng._\n"
    lines = ["| Hạng | Coin | Điểm | Giá | Thanh khoản | Vol 24h | Rel 24h | Rel 7d | PF cuối | Holder | Top10 | Lý do / rủi ro |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for p in rows:
        m = p["metrics"]
        rel = m["rel_rate_change_pct"]
        reasons = []
        if p["metrics"]["ema20_above_ema50"]:
            reasons.append("EMA20>EMA50")
        if (m["volume_ratio_vs_median_day"] or 0) > 1.5:
            reasons.append(f"volume x{m['volume_ratio_vs_median_day']}")
        if m["distance_to_14d_high_pct"] > -5:
            reasons.append("gần đỉnh 14d (kéo giãn)")
        if m["atr_pct_4h"] > 6:
            reasons.append(f"ATR cao {m['atr_pct_4h']}%")
        lines.append(
            f"| {p['grade']} | {p['symbol']} | {p['score']} | ${p['price_usd']:.6g} "
            f"| ${p['reserve_usd']:,.0f} | ${p['volume_24h_usd']:,.0f} "
            f"| {fmt(rel['24h'],'%')} | {fmt(rel['168h'],'%')} | {m['pf_last_pct']}% "
            f"| {p['holders']:,} | {p['top10_pct']}% | {'; '.join(reasons) or '—'} |")
    return "\n".join(lines) + "\n"


def write_outputs(snapshot):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "results" / f"cometaz_{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "snapshot.json").write_text(json.dumps(snapshot, indent=2))
    rej = snapshot["rejected"]
    report = f"""# Cometaz Solana 4H — snapshot {snapshot['generated_at_utc']}

Bộ lọc quan sát, không phải tín hiệu mua, chưa có bằng chứng edge.
Universe: {snapshot['universe_mints']} mint → vòng lọc đầu {snapshot['preliminary']} → \
ổn định {len(snapshot['stable'])}, mới nổi {len(snapshot['emerging'])}, \
loại {len(rej)}, mới/meme cảnh báo phụ {len(snapshot['meme_watch'])}.
API calls: {snapshot['api_calls']}. Benchmark: {snapshot['sol_benchmark_pool']}.
Chấm điểm chỉ bằng nến 4H đã đóng; tuổi pool thay tuổi token; top-10 holder
chưa loại ví pool/treasury nên có thể bị thổi phồng.

## Bảng ổn định (≥30 ngày, thanh khoản ≥$500k)

{table_md(snapshot['stable'])}
## Bảng mới nổi (≥5 ngày, thanh khoản ≥$150k)

{table_md(snapshot['emerging'])}
## Bị loại (Reject) — lý do cổng an toàn

"""
    for p in sorted(rej, key=lambda x: -(x["volume_24h_usd"] or 0))[:25]:
        report += f"- **{p['symbol']}** ({p['pair']}): {'; '.join(p['gate_fails'])}\n"
    if snapshot["errors"]:
        report += "\n## Lỗi endpoint\n\n" + "\n".join(f"- {e}" for e in snapshot["errors"]) + "\n"
    (out / "report.md").write_text(report)

    top = (snapshot["stable"] + snapshot["emerging"])[:5]
    chart_data = {"SOL": snapshot["sol_rate_series"]}
    for p in top:
        chart_data[p["symbol"]] = p["metrics"]["rel_series"]
    safe_json = (json.dumps(chart_data)
                 .replace("<", "\\u003c").replace(">", "\\u003e")
                 .replace("&", "\\u0026"))
    html = CHART_HTML.replace("__DATA__", safe_json)
    (out / "chart.html").write_text(html)
    return out


CHART_HTML = """<!doctype html><meta charset="utf-8">
<title>Cometaz Solana 4H — Relative Rate vs SOL</title>
<body style="background:#0b0f14;color:#e8eef4;font-family:system-ui;margin:24px">
<h1>Cometaz Solana 4H</h1>
<p>Relative Rate (token/SOL, normalized to 1 at window start, 14 days of closed 4H candles).
SOL line is its own Rate. Observation only — not a buy signal. Data by CoinGecko API.</p>
<canvas id="c" width="1100" height="520" style="width:100%;background:#131a22;border-radius:12px"></canvas>
<p id="legend"></p>
<script>
const data = __DATA__;
const colors = ["#93a5b5","#14f195","#ffb454","#6bcbff","#ff6b6b","#c792ea"];
const ctx = document.getElementById("c").getContext("2d");
const all = Object.values(data).flat();
const min = Math.min(...all), max = Math.max(...all);
Object.entries(data).forEach(([name, series], i) => {
  ctx.strokeStyle = colors[i % colors.length]; ctx.lineWidth = name === "SOL" ? 1.5 : 2.5;
  ctx.beginPath();
  series.forEach((v, j) => {
    const x = 30 + 1040 * j / (series.length - 1);
    const y = 490 - 460 * (v - min) / ((max - min) || 1);
    j ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.stroke();
  const span = document.createElement("span");
  span.style.color = colors[i % colors.length];
  span.textContent = `■ ${name} (${series[series.length-1]})  `;
  document.getElementById("legend").appendChild(span);
});
</script></body>
"""


def main():
    snapshot = run_snapshot()
    out = write_outputs(snapshot)
    print(f"stable={len(snapshot['stable'])} emerging={len(snapshot['emerging'])} "
          f"rejected={len(snapshot['rejected'])} meme={len(snapshot['meme_watch'])} "
          f"calls={snapshot['api_calls']} -> {out}")


if __name__ == "__main__":
    main()
