#!/usr/bin/env python3
"""Long-Tail SB1 Scout — a grounded Solana research agent.

Stdlib-only prototype for the CoinGecko x Superteam "Long Tail" hackathon
(AI Agents track). It discovers Solana pools, applies a safety gate, computes
the locked sb1 pending-entry level (Bollinger lower band x 0.96, SL -1%,
TP +4%), measures gap-open risk from hourly candles, and writes a traceable
memo for every candidate. It never trades and never moves funds.

Data modes:
  * live    — CoinGecko Pro API (needs COINGECKO_API_KEY in .env / env)
  * preview — GeckoTerminal public API (CoinGecko's onchain data, keyless)
  * sample  — deterministic offline sample data, clearly labelled

Run:  python3 app.py            -> http://localhost:8787
      python3 app.py --scan     -> print one scan as JSON and exit
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import threading
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

# --- sb1 locked spec (do not tune here; see SPEC_SB1 in the research repo) ---
BB_PERIOD = 20
BB_K = 2.0
PENDING_FACTOR = 0.96      # pending buy at BB lower x 0.96
SL_FACTOR = 0.99           # -1%
TP_FACTOR = 1.04           # +4%
FEE_RATE = 0.001           # 0.10% per side

# --- agent policy (safety gate / ranking; not part of sb1) ---
MIN_RESERVE_USD = 50_000
MIN_VOLUME_24H_USD = 25_000
MAX_TOP10_PCT = 60.0
MIN_GT_SCORE = 40.0
SCAN_LIMIT = 24
# Majors / wrapped / liquid-staking / stablecoins are not the long tail, and
# their mint authority is legitimately live (bridged supply), so the safety
# gate would reject them for the wrong reason.
# Exclusion is by mint, not symbol: symbols can be spoofed or duplicated.
# Mint addresses verified against CoinGecko platforms/onchain search 2026-12-11.
EXCLUDE_MINTS = {
    "So11111111111111111111111111111111111111112",   # wSOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo",  # PYUSD
    "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh",  # wBTC (Wormhole)
    "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs",  # wETH (Wormhole)
    "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij",   # cbBTC
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",  # JitoSOL
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB",   # USD1
    "2u1tszSeqZ3qBWF3uNGPFc8TzMk2tdiwknnRMWGWjGWH",  # USDG
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So",   # mSOL
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1",   # bSOL
    "92B5Ubkm5JBVGQeEeMnrkmmL6NpAGAirUua62BWAhZyJ",  # sLUSD
    "HzwqbKZw8HxMN6bF2yFZNrht3c2iXXzpKcFu7uBEDKtr",  # EURC
    "9zNQRsGLjNKwCUU5Gq5LR8beUCPzQMVMqKAi3SSZh54u",  # FDUSD
    "HTCuXLqLsNo3tnnnbX1fBHNZWRMjMJ7ZzrkiVq77ywaX",   # TUSD
    "DaiZqErCJGz4Faic55zWHHWAd6L3KS3zkMe6ifiQ24Je",   # DAI (bridged)
}

# Established Solana tokens the agent always watches (mint addresses).
# Discovery by 24h volume alone is dominated by brand-new hype pools with
# no candle history; the watchlist guarantees candidates the sb1 signal
# can actually be computed on. Symbols verified against the API 2026-12-11.
WATCHLIST_MINTS = [
    "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",  # Bonk
    "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",  # $WIF
    "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",  # POPCAT
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",   # JUP
    "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",  # PYTH
]
CACHE_TTL_S = 60

PRO_BASE = "https://pro-api.coingecko.com/api/v3"
GT_BASE = "https://api.geckoterminal.com/api/v2"

_cache: dict = {}
_scan_locks: dict = {}
_locks_guard = threading.Lock()


def _lock_for(key):
    with _locks_guard:
        return _scan_locks.setdefault(key, threading.Lock())


def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def fnum(value, default=None):
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


_BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def seg(value: str) -> str:
    """Validate a Solana address and URL-encode it as one path segment."""
    if not value or not _BASE58.match(str(value)):
        raise ValueError(f"invalid Solana address: {value!r}")
    return urllib.parse.quote(str(value), safe="")


def fetch_json(url: str, headers: dict | None = None, timeout: int = 20,
               attempts: int = 3, on_attempt=None) -> dict:
    """GET JSON with bounded retry on 429/5xx/network errors.

    on_attempt, when given, is called once per HTTP request actually sent,
    so callers can count retries in their API-call totals.
    """
    last = None
    for attempt in range(attempts):
        if on_attempt:
            on_attempt()
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json",
                     "User-Agent": "cometaz-solana-scout/0.2", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code != 429 and exc.code < 500:
                raise
            delay = exc.headers.get("Retry-After") if exc.headers else None
            wait = min(float(delay), 10.0) if delay and delay.replace(".", "", 1).isdigit() \
                else 1.0 * (2 ** attempt)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            wait = 1.0 * (2 ** attempt)
        if attempt < attempts - 1:
            time.sleep(wait)
    raise last


def bollinger_lower(closes: list[float], period: int = BB_PERIOD, k: float = BB_K):
    """BB(period, k) lower band with population stdev (ddof=0), per sb1 spec."""
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = statistics.fmean(window)
    sd = statistics.pstdev(window)
    return {"mean": mean, "sd": sd, "lower": mean - k * sd, "upper": mean + k * sd}


def gap_stats(candles: list[dict]) -> dict:
    """How often hourly opens gap away from the previous close.

    This is the agent's honesty check: sb1 exits are judged at candle close,
    so a pool that gaps through levels often will not fill at model prices.
    """
    gaps = []
    ranges = []
    for prev, cur in zip(candles, candles[1:]):
        if prev["close"] > 0:
            gaps.append((cur["open"] / prev["close"] - 1.0) * 100.0)
        if cur["close"] > 0:
            ranges.append((cur["high"] - cur["low"]) / cur["close"] * 100.0)
    if not gaps:
        return {"samples": 0, "gap_ge_1pct": None, "gap_down_ge_1pct": None,
                "gap_ge_3pct": None, "median_range_pct": None, "worst_gap_pct": None}
    n = len(gaps)
    return {
        "samples": n,
        "gap_ge_1pct": round(100.0 * sum(1 for g in gaps if abs(g) >= 1.0) / n, 1),
        "gap_down_ge_1pct": round(100.0 * sum(1 for g in gaps if g <= -1.0) / n, 1),
        "gap_ge_3pct": round(100.0 * sum(1 for g in gaps if abs(g) >= 3.0) / n, 1),
        "median_range_pct": round(statistics.median(ranges), 2) if ranges else None,
        "worst_gap_pct": round(min(gaps), 2),
    }


def paper_plan(entry: float, capital: float) -> dict:
    """Paper-trade plan at the pending entry, model vs gap-open stress.

    Scenario maths only — not a prediction and not financial advice.
    """
    qty = capital * (1 - FEE_RATE) / entry
    def pnl(exit_price: float) -> float:
        return round(qty * exit_price * (1 - FEE_RATE) - capital, 2)
    return {
        "capital_usd": capital,
        "entry": entry,
        "stop_loss": entry * SL_FACTOR,
        "take_profit": entry * TP_FACTOR,
        "model_tp_pnl_usd": pnl(entry * TP_FACTOR),
        "model_sl_pnl_usd": pnl(entry * SL_FACTOR),
        # Stress: the exit candle opens 3% below entry, through the -1% stop.
        "gap_stress_exit": entry * 0.97,
        "gap_stress_pnl_usd": pnl(entry * 0.97),
    }


# --------------------------------------------------------------------------- #
# Candidate evaluation (pure; unit-tested)
# --------------------------------------------------------------------------- #
def evaluate(pool: dict, candles: list[dict], info: dict | None,
             capital: float = 10_000.0, now_ts: float | None = None) -> dict:
    now_ts = now_ts if now_ts is not None else time.time()
    price = pool["price_usd"]
    reasons: list[str] = []
    rejects: list[str] = []

    # --- safety gate ---
    reserve = pool.get("reserve_usd") or 0.0
    volume = pool.get("volume_24h_usd") or 0.0
    if reserve < MIN_RESERVE_USD:
        rejects.append(f"Liquidity ${reserve:,.0f} is below the ${MIN_RESERVE_USD:,} gate.")
    if volume < MIN_VOLUME_24H_USD:
        rejects.append(f"24h volume ${volume:,.0f} is below the ${MIN_VOLUME_24H_USD:,} gate.")

    gt_score = top10 = None
    mint = freeze = honeypot = None
    if info:
        gt_score = fnum(info.get("gt_score"))
        holders = info.get("holders") or {}
        dist = holders.get("distribution_percentage") or {}
        top10 = fnum(dist.get("top_10"))
        mint = info.get("mint_authority")
        freeze = info.get("freeze_authority")
        honeypot = info.get("is_honeypot")
        if honeypot is True:
            rejects.append("Token Info flags this token as a honeypot.")
        if mint == "yes":
            rejects.append("Mint authority is still live — supply can be inflated.")
        if freeze == "yes":
            rejects.append("Freeze authority is still live — wallets can be frozen.")
        if top10 is not None and top10 > MAX_TOP10_PCT:
            rejects.append(f"Top-10 holders control {top10:.1f}% (> {MAX_TOP10_PCT:.0f}% gate).")
        if gt_score is not None and gt_score < MIN_GT_SCORE:
            rejects.append(f"GT score {gt_score:.0f} is below the {MIN_GT_SCORE:.0f} gate.")
    else:
        rejects.append("Token Info unavailable — safety cannot be verified, "
                       "candidate is not ranked as gate-passed.")

    # --- sb1 signal: BB on completed hourly closes only ---
    completed = [c for c in candles if c["ts"] + 3600 <= now_ts]
    closes = [c["close"] for c in completed]
    bb = bollinger_lower(closes)
    signal = None
    distance_pct = None
    if bb and bb["lower"] <= 0:
        rejects.append("BB lower band is at/below zero — volatility is so extreme "
                       "that an sb1 pending level is not meaningful for this pool.")
    elif bb and price:
        entry = bb["lower"] * PENDING_FACTOR
        distance_pct = (price / entry - 1.0) * 100.0
        signal = {
            "bb_mean": bb["mean"], "bb_lower": bb["lower"], "bb_upper": bb["upper"],
            "pending_entry": entry,
            "stop_loss": entry * SL_FACTOR,
            "take_profit": entry * TP_FACTOR,
            "distance_to_entry_pct": round(distance_pct, 2),
            "candles_used": len(closes),
        }
        reasons.append(
            f"BB(20,2) lower from {len(closes)} completed 1H closes; sb1 pending "
            f"entry is lower x 0.96, currently {distance_pct:+.2f}% away.")
    else:
        rejects.append(f"Only {len(closes)} completed hourly closes — BB(20) needs 20.")

    gaps = gap_stats(completed)
    if gaps["gap_down_ge_1pct"] is not None:
        reasons.append(
            f"Gap check on {gaps['samples']} hourly opens: {gaps['gap_down_ge_1pct']}% "
            f"gapped down >=1% (worst {gaps['worst_gap_pct']}%), median candle range "
            f"{gaps['median_range_pct']}%. Model fills assume exits at SL/TP; "
            f"gap-opens can fill worse.")

    # --- transparent score (0-100) ---
    parts = {}
    parts["liquidity"] = min(25.0, 25.0 * math.log10(max(reserve, 1)) / 6.0) if reserve else 0.0
    parts["volume"] = min(15.0, 15.0 * math.log10(max(volume, 1)) / 6.0) if volume else 0.0
    parts["trust"] = (gt_score / 100.0 * 25.0) if gt_score is not None else 8.0
    parts["holders"] = (max(0.0, 1 - top10 / 100.0) * 15.0) if top10 is not None else 5.0
    if gaps["gap_down_ge_1pct"] is not None:
        parts["gap_risk"] = max(0.0, 20.0 * (1 - gaps["gap_down_ge_1pct"] / 40.0))
    else:
        parts["gap_risk"] = 6.0
    score = round(sum(parts.values()), 1)

    if rejects:
        decision = "REJECTED"
    elif distance_pct is not None and distance_pct <= 0:
        decision = "IN_ZONE"
        reasons.append("Price is at/below the pending entry — sb1 would be filled; "
                       "exits are judged from the second candle at close.")
    elif distance_pct is not None and distance_pct <= 3.0:
        decision = "ARMED"
        reasons.append("Price is within 3% of the pending entry — agent arms a paper watch.")
    else:
        decision = "WAIT"
        reasons.append("Price is still above the pending entry — agent waits, no chase.")

    return {
        **pool,
        "decision": decision,
        "score": score,
        "score_parts": {k: round(v, 1) for k, v in parts.items()},
        "signal": signal,
        "gap_stats": gaps,
        "safety": {"gt_score": gt_score, "top10_pct": top10,
                   "mint_authority": mint, "freeze_authority": freeze,
                   "is_honeypot": honeypot},
        "reject_reasons": rejects,
        "memo": reasons,
        "paper_plan": paper_plan(signal["pending_entry"], capital) if signal else None,
        "closes": closes[-48:],
    }


# --------------------------------------------------------------------------- #
# Data sources
# --------------------------------------------------------------------------- #
def normalize_pools(payload: dict) -> list[dict]:
    included = {item["id"]: item.get("attributes", {})
                for item in payload.get("included", [])}
    pools = []
    for item in payload.get("data", []):
        a = item.get("attributes", {})
        rel = item.get("relationships", {})
        base_id = (rel.get("base_token", {}).get("data") or {}).get("id", "")
        base = included.get(base_id, {})
        # relationship id looks like "solana_<mint>"
        mint = base.get("address") or base_id.split("_", 1)[-1]
        name = a.get("name", "")
        symbol = base.get("symbol") or name.split("/")[0].strip()
        vol = a.get("volume_usd") or {}
        pools.append({
            "pool_address": a.get("address"),
            "token_address": mint,
            "symbol": symbol,
            "name": base.get("name") or symbol,
            "pair": name,
            "dex": (rel.get("dex", {}).get("data") or {}).get("id"),
            "price_usd": fnum(a.get("base_token_price_usd")),
            "reserve_usd": fnum(a.get("reserve_in_usd")),
            "volume_24h_usd": fnum(vol.get("h24")),
            "fdv_usd": fnum(a.get("fdv_usd")),
            "change_24h_pct": fnum((a.get("price_change_percentage") or {}).get("h24")),
            "pool_created_at": a.get("pool_created_at"),
        })
    return [p for p in pools if p["pool_address"] and p["price_usd"]]


def parse_ohlcv(payload: dict) -> list[dict]:
    rows = ((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    candles = [{"ts": int(r[0]), "open": float(r[1]), "high": float(r[2]),
                "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
               for r in rows if len(r) >= 6]
    return sorted(candles, key=lambda c: c["ts"])


class Source:
    """One interface over CoinGecko Pro (key) and GeckoTerminal public (keyless)."""

    def __init__(self, mode: str):
        self.mode = mode
        self.errors: list[str] = []
        self.key = os.environ.get("COINGECKO_API_KEY", "").strip()
        if mode == "live" and not self.key:
            raise RuntimeError("COINGECKO_API_KEY is not set — claim the hackathon "
                               "Analyst key and put it in .env (never commit it).")

    @property
    def label(self) -> str:
        return ("CoinGecko Pro API (Analyst key)" if self.mode == "live"
                else "GeckoTerminal public API — CoinGecko onchain data (preview)")

    def _get(self, path: str, on_attempt=None) -> dict:
        if self.mode == "live":
            return fetch_json(f"{PRO_BASE}{path}", {"x-cg-pro-api-key": self.key},
                              on_attempt=on_attempt)
        return fetch_json(f"{GT_BASE}{path}", on_attempt=on_attempt)

    def discover(self) -> list[dict]:
        pools: list[dict] = []
        if self.mode == "live":
            for page in range(1, 9):
                q = urllib.parse.urlencode({
                    "networks": "solana",
                    "reserve_in_usd_min": MIN_RESERVE_USD,
                    "volume_24h_usd_min": MIN_VOLUME_24H_USD,
                    "sort": "h24_volume_usd_desc",
                    "include": "base_token,quote_token,dex,network",
                    "page": page,
                })
                try:
                    pools += normalize_pools(self._get(f"/onchain/pools/megafilter?{q}"))
                except Exception as exc:
                    self.errors.append(f"megafilter page {page}: {exc}")
        else:
            for page in (1, 2):
                try:
                    payload = self._get("/networks/solana/trending_pools"
                                        f"?include=base_token,quote_token,dex&page={page}")
                    pools += normalize_pools(payload)
                except Exception as exc:
                    self.errors.append(f"trending page {page}: {exc}")
        pools = [p for p in pools
                 if (p["reserve_usd"] or 0) >= MIN_RESERVE_USD
                 and (p["volume_24h_usd"] or 0) >= MIN_VOLUME_24H_USD
                 and p["token_address"] not in EXCLUDE_MINTS]
        pools.sort(key=lambda p: p["volume_24h_usd"] or 0, reverse=True)
        # watchlist first (guaranteed history), then discovery by volume;
        # one pool per token
        seen, unique = set(), []
        for p in self.watchlist_pools() + pools:
            if p["token_address"] not in seen:
                seen.add(p["token_address"])
                unique.append(p)
        return unique[:SCAN_LIMIT]

    def watchlist_pools(self) -> list[dict]:
        prefix = "/onchain" if self.mode == "live" else ""
        out = []
        for mint in WATCHLIST_MINTS:
            try:
                payload = self._get(
                    f"{prefix}/networks/solana/tokens/{seg(mint)}/pools"
                    "?include=base_token,quote_token,dex&page=1")
                pools = [p for p in normalize_pools(payload)
                         if (p["reserve_usd"] or 0) >= MIN_RESERVE_USD]
                if pools:
                    out.append(max(pools, key=lambda p: p["reserve_usd"] or 0))
            except Exception:
                continue
        return out

    def candles(self, pool_address: str) -> list[dict]:
        prefix = "/onchain" if self.mode == "live" else ""
        payload = self._get(f"{prefix}/networks/solana/pools/{seg(pool_address)}"
                            f"/ohlcv/hour?aggregate=1&limit=168&currency=usd&token=base")
        return parse_ohlcv(payload)

    def token_info(self, token_address: str) -> dict | None:
        prefix = "/onchain" if self.mode == "live" else ""
        try:
            payload = self._get(f"{prefix}/networks/solana/tokens/{seg(token_address)}/info")
            return (payload.get("data") or {}).get("attributes")
        except Exception:
            return None


def sample_scan(capital: float) -> dict:
    """Deterministic offline sample so the UI/tests run without network."""
    import random
    rng = random.Random(20261211)
    now = int(time.time() // 3600 * 3600)
    candidates = []
    specs = [("SAMPLE-A", 1.20, 850_000, 420_000, 78, 24.0, -0.004),
             ("SAMPLE-B", 0.042, 260_000, 180_000, 64, 38.0, -0.010),
             ("SAMPLE-C", 3.85, 1_900_000, 950_000, 88, 18.0, 0.002),
             ("SAMPLE-D", 0.0075, 38_000, 90_000, 52, 71.0, -0.016)]
    for symbol, start, reserve, volume, gt, top10, drift in specs:
        price, candles = start, []
        for i in range(120):
            open_ = price
            close = max(open_ * (1 + drift + rng.gauss(0, 0.012)), 1e-9)
            candles.append({"ts": now - (120 - i) * 3600, "open": open_,
                            "high": max(open_, close) * 1.006,
                            "low": min(open_, close) * 0.994,
                            "close": close, "volume": volume / 24})
            price = close
        pool = {"pool_address": f"sample-{symbol}", "token_address": f"sample-{symbol}",
                "symbol": symbol, "name": f"{symbol} (offline sample)",
                "pair": f"{symbol} / SOL", "dex": "sample",
                "price_usd": price, "reserve_usd": reserve,
                "volume_24h_usd": volume, "fdv_usd": reserve * 4,
                "change_24h_pct": round(drift * 2400, 2), "pool_created_at": None}
        info = {"gt_score": gt, "mint_authority": "no", "freeze_authority": "no",
                "is_honeypot": False,
                "holders": {"distribution_percentage": {"top_10": str(top10)}}}
        candidates.append(evaluate(pool, candles, info, capital, now_ts=now + 3600))
    return {"mode": "sample", "source": "Offline sample data (not market data)",
            "generated_at": now, "candidates": rank(candidates)}


def rank(candidates: list[dict]) -> list[dict]:
    order = {"IN_ZONE": 0, "ARMED": 1, "WAIT": 2, "REJECTED": 3}
    return sorted(candidates,
                  key=lambda c: (order.get(c["decision"], 9), -c["score"]))


def scan(mode: str, capital: float = 10_000.0) -> dict:
    if mode == "sample":
        return sample_scan(capital)
    cache_key = (mode, capital)
    with _lock_for(cache_key):  # single-flight: concurrent requests share one scan
        hit = _cache.get(cache_key)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
        return _scan_uncached(mode, capital, cache_key)


def _scan_uncached(mode, capital, cache_key):
    src = Source(mode)
    pools = src.discover()

    errors = list(src.errors)

    def work(pool):
        try:
            candles = src.candles(pool["pool_address"])
        except Exception as exc:
            errors.append(f"candles {pool.get('symbol')}: {exc}")
            out = evaluate(pool, [], None, capital)
            out["reject_reasons"].append(f"Candle fetch failed: {exc}")
            return out
        info = src.token_info(pool["token_address"])
        return evaluate(pool, candles, info, capital)

    with ThreadPoolExecutor(max_workers=8) as ex:
        candidates = list(ex.map(work, pools))
    result = {"mode": mode, "source": src.label, "errors": errors,
              "generated_at": int(time.time()), "candidates": rank(candidates)}
    _cache[cache_key] = (time.time(), result)
    return result


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt, *args):  # keep the demo console clean
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/scan":
            qs = urllib.parse.parse_qs(parsed.query)
            mode = (qs.get("mode") or ["preview"])[0]
            if mode not in ("preview", "live", "sample"):
                return self._json({"error": "mode must be preview, live or sample"}, 400)
            capital = fnum((qs.get("capital") or ["10000"])[0], 10_000.0)
            capital = min(max(capital or 10_000.0, 10.0), 10_000_000.0)
            try:
                return self._json(scan(mode, capital))
            except Exception as exc:  # surface the real failure, never fake data
                return self._json({"error": str(exc), "mode": mode}, 502)
        if parsed.path == "/api/cometaz":
            try:
                import cometaz as cometaz_mod
                with _lock_for("cometaz"):
                    cached = _cache.get("cometaz")
                    if cached and time.time() - cached[0] < 900:
                        return self._json(cached[1])
                    snapshot = cometaz_mod.run_snapshot()
                    _cache["cometaz"] = (time.time(), snapshot)
                    return self._json(snapshot)
            except Exception as exc:
                return self._json({"error": str(exc)}, 502)
        if parsed.path == "/api/health":
            return self._json({"ok": True,
                               "has_coingecko_key": bool(os.environ.get("COINGECKO_API_KEY"))})
        if parsed.path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    if "--scan" in sys.argv:
        mode = "live" if os.environ.get("COINGECKO_API_KEY") else "preview"
        print(json.dumps(scan(mode), indent=2))
        return
    port = int(os.environ.get("PORT", "8787"))
    print(f"Long-Tail SB1 Scout -> http://localhost:{port}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
