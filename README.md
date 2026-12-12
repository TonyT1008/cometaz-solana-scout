# Cometaz Solana Scout

An autonomous **scout for Solana's long tail**, built for the CoinGecko ×
Superteam **Long Tail** hackathon (AI Agents track).

Thousands of Solana pools compete for attention; most are unsafe or
untradeable. This agent screens them on demand (one click or one
command; results cached 15 minutes so repeat views do not burn API
quota):

1. **Discovers** Solana pools with CoinGecko onchain data (megafilter,
   liquidity floor, volume-ranked), deduplicates by mint and picks each
   token's main pool.
2. **Drops obvious risks** with a safety gate: live mint/freeze
   authority, honeypot flag, thin liquidity, low volume, few holders,
   concentrated top-10 holders. Rejected tokens are listed **with the
   reason**, not hidden.
3. **Scores survivors 0–100** on closed 4H candles only: relative
   strength vs SOL (Rate, Relative Rate, Profit Fluctuation), volume
   and buy/sell flow, liquidity, holder/security, volatility risk.
4. **Publishes two separate tables** so established coins are never
   compared unfairly with new ones:
   - **Stable** — pool age ≥30 days, liquidity ≥$500k
   - **Emerging** — pool age ≥5 days, liquidity ≥$150k

   Grades: **A** ≥75 (worth watching), **B** 60–74, **C** <60,
   **Reject** = safety-gate failure regardless of trend score.
5. **Explains itself**: every figure comes from an API response or a
   stated formula. A failed scan shows the error instead of fake data.

The agent is **paper-only**. It never signs or sends transactions. The
optional Phantom connection is read-only (public key display).

![Stable and emerging tables](docs/screenshot-tables.png)
![Safety gate rejections with reasons](docs/screenshot-safety-gate.png)
![Relative Rate vs SOL](docs/screenshot-relative-rate.png)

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
- Every candidate links to its mint on Solscan for independent
  verification.

## What was built during the hackathon

The agent, Solana integration, safety gate, Cometaz 4H scoring, UI and
snapshot pipeline were built during the hackathon window (from 1 Dec).
The sb1 pending-entry rule shown in preview mode comes from earlier
backtest research; it is a paper-plan module, not the product's core.

## Honest limits

- This is an observation screener, not a buy signal and not financial
  advice. No edge is claimed; out-of-sample checks so far do not
  support live trading.
- Top-10 holder concentration may include pool/treasury wallets, so
  some established tokens are rejected conservatively.
- Pool age proxies token age. Scores change every closed 4H candle.
