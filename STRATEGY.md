# STRATEGY.md — BTC Ledger bot

## The game

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY against BTC
on 15-minute candles. The score is **final BTC × (1 − worst drawdown)**, so a
trade is only worth taking if the expected gain beats the drawdown it can cause.
Holding BTC itself has zero drawdown in BTC terms, so the default position is
**all BTC, no trade**.

## The rule

Per asset, independently, on each candle (closes are exact integer pBTC):

1. **Trend filter.** Fast SMA (24 candles = 6h) vs slow SMA (64 candles = 16h)
   on closes.
2. **Buy.** When the fast SMA crosses above the slow SMA and the bot holds none
   of the asset: buy **30% of total holdings**.
3. **Sell.** When the fast SMA crosses back below the slow SMA, **or** the close
   falls more than **4% below the highest close since entry** (trailing stop):
   sell **100%** (the whole position).
4. **Otherwise hold.** One position per asset at a time; no pyramiding, no
   leverage, no randomness.

## Why this shape

- **Slow trend, not fast momentum.** On the practice window (2026-12-01 to
  2026-12-04) the house 1-candle momentum baseline lost 21% of its BTC
  (score 0.6209) to whipsaws and fees. Slow SMA crosses trade rarely (11 trades
  in 3 days) and only ride sustained moves.
- **The trailing stop does real work.** With no stop the same system scores
  0.9732; with a 4% stop it scores 1.0292. The stop only catches the worst
  drops — 4% through 7% give identical results, so 4% sits on a plateau,
  not a tuned spike.
- **Fixed 30% size.** 25% and 40% score within 0.6% of 30% on the practice
  window; 30% is the middle of that plateau and caps any single asset's
  drawdown contribution.
- **Drawdown first.** Worst drawdown on the practice window is 1.79% while
  final BTC is 1.0480, for a score of 1.0292 — above both the hold baseline
  (1.0000, but ineligible: no trades) and the momentum baseline (0.6209).

## Bookkeeping

The bot mirrors the house ledger internally (BTC balance, position quantities,
pending fills) with exact integer math, so it never sends a buy the replay
would reject for insufficient BTC. A pending order is treated as filled only
when the asset's next line closes exactly one step later, at that candle's
open; otherwise it was rejected (no candle at the next step) and nothing
changed. All decisions are a pure function of candle history — no time, no
randomness, no network — so two runs produce identical action logs.

## Limits respected

- One decision per input line, answered before the next line is read.
- `pct` is always a whole number in 20..100 (30 on buys, 100 on sells).
- Reads stdin to EOF, then exits immediately; writes nothing to stderr.
- Python standard library only (`json`, `sys`); runs as `python3 -P -s main.py`.
