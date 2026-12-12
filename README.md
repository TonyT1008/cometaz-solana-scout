# Long-Tail SB1 Scout

An autonomous **research agent for Solana's long tail**, built for the
CoinGecko x Superteam **Long Tail** hackathon (AI Agents track).

Most signal bots show you a backtest profit number. This agent shows you why
that number may not survive contact with a real DEX pool. It:

1. **Discovers** Solana pools with CoinGecko onchain data (megafilter in
   live mode; trending pools in keyless preview mode), plus a small
   watchlist of established Solana tokens (Bonk, WIF, POPCAT, JUP, PYTH)
   so the signal always has candidates with real candle history —
   volume-ranked discovery alone is dominated by brand-new hype pools.
2. **Applies a safety gate** — liquidity, 24h volume, GT score, top-10 holder
   concentration, mint/freeze authority and honeypot flags from Token Info.
   Failing pools are rejected with the reason printed, not hidden.
3. **Arms the sb1 pending entry** — Bollinger Bands (20, 2) on completed 1H
   closes, pending buy at `BB lower x 0.96`, stop `-1%`, target `+4%`,
   exits judged from the second candle at close. The spec is locked and was
   backtested across 200+ coins before this hackathon; the agent, Solana
   integration and UI were built during the hackathon window.
4. **Measures gap-open risk** from the pool's own hourly candles — how often
   opens gap >= 1% away from the previous close — because model fills assume
   exits exactly at SL/TP and real gap-opens fill worse.
5. **Writes a traceable memo** per candidate: every figure in the UI comes
   from an API response or a stated formula. Nothing is invented; a failed
   scan shows the error instead of fake data.

The agent is **paper-only**. It never signs or sends transactions. The
optional Phantom connection is read-only (public key display).

## Run it

No dependencies — Python 3.10+ standard library only.

```bash
python3 app.py            # http://localhost:8787
python3 app.py --scan     # one scan as JSON
python3 -m unittest discover -s tests
```

Data modes (switchable in the UI):

| Mode | Source | Key needed |
|---|---|---|
| Live preview | GeckoTerminal public API (CoinGecko onchain data) | No |
| CoinGecko Pro API | `pro-api.coingecko.com` megafilter + OHLCV + Token Info | Yes — `COINGECKO_API_KEY` |
| Offline sample | Deterministic sample data, clearly labelled | No |

For live mode, copy `.env.example` to `.env` and paste the hackathon Analyst
key. `.env` is git-ignored; never commit a real key.

## How CoinGecko API is used

- `GET /onchain/pools/megafilter` — pool discovery filtered to Solana with
  liquidity/volume floors (`networks=solana`, `reserve_usd_min`,
  `volume_24h_usd_min`).
- `GET /onchain/networks/solana/pools/{pool}/ohlcv/hour` — 1H candles for
  BB(20,2) and gap-open statistics.
- `GET /onchain/networks/solana/tokens/{mint}/info` — GT score, holder
  distribution, mint/freeze authority, honeypot flag for the safety gate.

Preview mode calls the equivalent keyless GeckoTerminal endpoints so judges
can run the demo before adding a key; the UI labels the source on every scan.
Data attribution ("Data by CoinGecko API / GeckoTerminal") is shown in the UI.

## How Solana is used

- All discovery, candles and token safety data are Solana onchain data
  (network id `solana`, SPL token mints, DEX pools).
- Optional read-only Phantom wallet connection (`window.solana.connect`).
- Every candidate links to its mint on Solscan for independent verification.

## Agent decisions

`IN ZONE` (price at/below pending entry) · `ARMED` (within 3%) ·
`WAIT` (above entry — no chasing) · `REJECTED` (safety gate, reasons shown).
Ranking is decision first, then a transparent 0–100 score
(liquidity 25, trust 25, gap risk 20, volume 15, holders 15).

## Disclaimer

Research tool only, not financial advice. Paper plans are scenario maths:
model TP/SL assume fills at the level; the "gap stress" line shows a -3%
gap-open exit so the downside of close-judged exits is explicit.
