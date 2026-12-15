# Cometaz Solana Scout

An autonomous **scout for Solana's long tail**, built for the CoinGecko ×
Superteam **Long Tail** hackathon (AI Agents track).

**Live app (auto-scans every hour):**

- **Stable / Emerging** — https://solscout.dpdns.org/stable-emerging
- **Early Watch** — https://solscout.dpdns.org/early

The live site runs on a Cloudflare Worker that re-scans Solana pools
every hour, shows a countdown to the next scan (Los Angeles time), and
publishes a log-scale Relative Rate chart vs SOL plus the tables
below. Each row shows the token's mint address (shortened) linking to
DexScreener for independent verification.

Thousands of Solana pools compete for attention; most are unsafe or
untradeable. This agent screens them automatically:

1. **Discovers** Solana pools with CoinGecko onchain data (megafilter,
   liquidity floor, volume-ranked), deduplicates by mint and picks each
   token's main pool.
2. **Drops obvious risks** with a safety gate: live mint/freeze
   authority, honeypot flag, thin liquidity, low volume, few holders,
   concentrated top-10 holders. Rejected tokens are listed **with the
   reason**, not hidden. Live mint authority, live freeze authority
   and the honeypot flag are hard rejects on every table, no
   exceptions.
3. **Scores survivors 0–100** on closed 4H candles only: relative
   strength vs SOL (Rate, Relative Rate, Profit Fluctuation), volume
   and buy/sell flow, liquidity, holder/security, volatility risk.
4. **Publishes three tables across two pages** so established coins
   are never compared unfairly with new ones:

   **Stable / Emerging page**
   - **Stable** — pool age ≥21 days, liquidity ≥$300k, volume 24h
     ≥$150k, ≥600 transactions/day, ≥2,000 holders, top-10 ≤40%
   - **Emerging** — pool age ≥5 days, liquidity ≥$100k, volume 24h
     ≥$50k, ≥200 transactions/day, ≥700 holders, top-10 ≤50%

   **Early Watch page**
   - **Early watch** — pool age 1–5 days, liquidity ≥$50k, volume 24h
     ≥$50k, ≥200 transactions/day, ≥300 holders, top-10 ≤60%.
     **High risk, watch only.** Early scores are not comparable with
     Stable/Emerging scores: history is shorter and long-horizon
     trend points are missing by construction.

   Grades: **A** ≥75 (worth watching), **B** 60–74, **C** <60,
   **Reject** = safety-gate failure regardless of trend score.

   The live gates above were loosened from the original design during
   live operation, after the stricter gates returned zero candidates.
   The Python implementation in this repo (`cometaz.py`) keeps the
   original stricter gates (Stable ≥30 days / ≥$500k liquidity,
   Emerging ≥5 days / ≥$150k liquidity, no Early Watch table).
5. **Explains itself**: every figure comes from an API response or a
   stated formula. A failed scan shows the error instead of fake data.

The agent is **paper-only**. It never signs or sends transactions. The
optional Phantom connection is read-only (public key display).

![Stable and emerging tables](docs/screenshot-tables.png)
![Safety gate rejections with reasons](docs/screenshot-safety-gate.png)
![Relative Rate vs SOL, log scale](docs/screenshot-relative-rate.png)
![Early Watch page: 1–5 day pools, high risk, watch only](docs/screenshot-early.png)

## Live deployment architecture

The public site is a Cloudflare Worker (deployed separately; its code
is not part of this repo) running the same screening logic in a
reduced, free-tier form:

- **Cron trigger every hour** runs the scan and stores the snapshot
  in Cloudflare KV; the two pages are **server-rendered** from that
  snapshot (chart SVG, tables, countdown, auto-reload after the next
  scan), with a JSON endpoint at `/api/cometaz`.
- **Subrequest budget:** the Workers free plan allows ~50
  subrequests per invocation, so the live scan is reduced versus the
  Python version — megafilter 5 pages instead of 15, and a
  preliminary set of 30 candidates split as 22 mature (≥5 days) + 8
  early (1–5 days) so young high-volume pools cannot crowd out
  mature candidates. Trades-flow scoring is skipped when there are
  more than 6 survivors.
- The CoinGecko API key lives only in a Worker secret, never in code
  or in this repo.

## Run it

No dependencies — Python 3.10+ standard library only.

```
cp .env.example .env   # paste your CoinGecko Analyst key
python3 app.py         # http://localhost:8787
python3 cometaz.py     # one snapshot -> results/cometaz_<ts>/ (JSON, report, chart)
python3 -m unittest discover -s tests
```

Data modes (switchable in the UI):

| Mode | Source | Key needed |
| --- | --- | --- |
| CoinGecko Pro API | megafilter + Token Info + OHLCV + trades → Cometaz tables | Yes — `COINGECKO_API_KEY` |
| Live preview | GeckoTerminal public API → sb1 paper-plan cards | No |
| Offline sample | Deterministic sample data, clearly labelled | No |

`.env` is git-ignored; never commit a real key.

## How CoinGecko API is used

- `GET /onchain/pools/megafilter` — pool discovery filtered to Solana
  with a liquidity floor (`networks=solana`, `reserve_in_usd_min`),
  volume-ranked.
- `GET /onchain/networks/solana/tokens/{mint}/info` — GT score, holder
  count and top-10 concentration, mint/freeze authority, honeypot flag
  for the safety gate.
- `GET /onchain/networks/solana/pools/{pool}/ohlcv/hour?aggregate=4` —
  4H candles for Rate, Relative Rate vs SOL, Profit Fluctuation, EMA,
  ATR and volume statistics. Only closed candles are scored.
- `GET /onchain/networks/solana/pools/{pool}/trades` — recent buy/sell
  flow and largest-trade share for the flow score.
- `GET /onchain/networks/solana/tokens/{mint}/pools` — main-pool
  selection and the SOL/USDC benchmark pool.

Preview mode calls the equivalent keyless GeckoTerminal endpoints so
judges can run the demo before adding a key; the UI labels the source
on every scan. Data attribution ("Data by CoinGecko API /
GeckoTerminal") is shown in the UI and screenshots.

## How Solana is used

- All discovery, candles, trades and token-safety data are Solana
  onchain data (network id `solana`, SPL token mints, DEX pools).
- Optional read-only Phantom wallet connection (`window.solana.connect`).
- Every candidate shows its mint address, linking to DexScreener (live
  site) or Solscan (local UI) for independent verification.

## What was built during the hackathon

The agent, Solana integration, safety gate, Cometaz 4H scoring, UI,
snapshot pipeline and the hourly Cloudflare Worker deployment with the
Stable/Emerging and Early Watch pages were built during the hackathon
window (from 1 Dec). The sb1 pending-entry rule shown in preview mode
comes from earlier backtest research; it is a paper-plan module, not
the product's core.

## Honest limits

- This is an observation screener, not a buy signal and not financial
  advice. No edge is claimed; out-of-sample checks so far do not
  support live trading.
- Top-10 holder concentration may include pool/treasury wallets, so
  some established tokens are rejected conservatively.
- LP lock/burn status is not checked directly; a pool can pass every
  gate here and still be rug-pulled by its LP holder.
- Early Watch coins are 1–5 days old: extreme volatility is normal,
  most will not survive to the Emerging table, and their scores are
  not comparable with the other tables.
- Pool age proxies token age. Scores change every closed 4H candle.
- The complimentary CoinGecko Analyst key used for the live site ends
  2026-12-31; after that the hourly scan needs a paid plan or stops.
