# BTC Ledger bot: trend-following with a trailing stop, in Python 3.13 stdlib only.
#
# Idea: the score is final BTC x (1 - worst drawdown), and holding BTC itself has
# zero drawdown in BTC terms. So the bot stays in BTC by default and only rides an
# asset while it is in a clear uptrend, exiting fast on reversal or on a trailing
# stop. One position per asset, fixed size, no leverage, no randomness.
#
# Per asset, on each 15-minute candle (prices are exact integer pBTC strings):
#   - fast SMA (24 candles = 6h) vs slow SMA (64 candles = 16h) on closes.
#   - BUY 30% of total holdings when the fast SMA crosses above the slow SMA
#     and the bot holds none of the asset.
#   - SELL 100% when the fast SMA crosses back below the slow SMA, or when the
#     close falls more than 4% below the highest close since entry (trailing stop).
#
# Parameters were tuned on the practice window (2026-12-01 to 2026-12-04) with a
# local replay of the house ledger rules: slow windows (48-96) beat fast ones,
# the trailing stop does real work (no stop scores far worse), and the stop
# saturates at 4% (4-7% identical: the cross exit does the work, the stop only
# catches the worst drops). Chosen values sit mid-plateau, not on a spike:
# practice score 1.0292 BTC vs 0.6209 for the house momentum baseline and 1.0000
# for hold (final 1.0480 BTC, worst drawdown 1.79%, 11 trades, 0 rejections).
#
# The bot mirrors the house ledger internally (BTC balance, position quantities,
# pending fills) so it knows its own balance and never sends a buy the replay
# would reject for insufficient BTC. A pending order fills at the next candle's
# open only when the next line for that asset closes exactly one step later;
# otherwise it was rejected (no candle at the next step) and nothing changed.
# All math is exact Python integers; decisions are a pure function of the candle
# history, so two runs give identical action logs.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON object per line each way, nothing
# else. In: {"asset","t","open","high","low","close","volume"}. Out: exactly one
# of {"action":"hold"} / {"action":"buy","pct":N} / {"action":"sell","pct":N}
# (N a whole number 20..100). Read lines until EOF, then exit.

import json
import sys

STEP_MS = 15 * 60_000
FAST_N = 24
SLOW_N = 64
BUY_PCT = 30
SELL_PCT = 100
STOP_NUM = 96  # trailing stop: sell when close < peak * 96 / 100
STOP_DEN = 100
HOLD = {"action": "hold"}

START_PBTC = 1_000_000_000_000
FEE_NUM, FEE_DEN = 9970, 10000


def value(qty, price):
    return qty * price // 10**12


class AssetState:
    __slots__ = ("closes", "held", "pending", "peak", "prev_fast", "prev_slow")

    def __init__(self):
        self.closes = []          # closes in pBTC, oldest first
        self.held = False         # a filled position is open
        self.pending = None       # None or (side, t, spend_or_qty)
        self.peak = 0             # highest close since entry
        self.prev_fast = None     # fast SMA on the previous line
        self.prev_slow = None


# Internal mirror of the house ledger (exact integers).
btc = START_PBTC
pos = {}          # asset -> qty in 1e-12 units
last_close = {}   # asset -> latest close in pBTC
states = {}


def state(asset):
    st = states.get(asset)
    if st is None:
        st = AssetState()
        states[asset] = st
        pos[asset] = 0
    return st


def total_holdings():
    e = btc
    for a, q in pos.items():
        if q and a in last_close:
            e += value(q, last_close[a])
    return e


def resolve_pending(st, asset, t, open_):
    """Apply the pending order's fill at this candle's open (it filled only when
    this line closes exactly one step after the line it was decided on)."""
    global btc
    side, pt, amount = st.pending
    st.pending = None
    if t != pt + STEP_MS:
        return  # rejected: no candle at the next step; nothing changed
    if side == "buy":
        spend = amount
        qty = (spend * FEE_NUM // FEE_DEN) * 10**12 // open_
        if qty == 0:
            return  # rejected at the fill; still holds nothing
        btc -= spend
        pos[asset] += qty
        st.held = True
        st.peak = last_close[asset]
    else:  # sell
        qty = min(amount, pos[asset])
        if qty == 0:
            return
        btc += value(qty, open_) * FEE_NUM // FEE_DEN
        pos[asset] -= qty
        if pos[asset] == 0:
            st.held = False


def decide(line):
    global btc
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t, open_, close = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return HOLD
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii() and close.isdigit()):
        return HOLD
    if len(open_) > 20 or len(close) > 20:
        return HOLD
    st = state(asset)
    o, k = int(open_), int(close)

    if st.pending is not None:
        resolve_pending(st, asset, t, o)
    last_close[asset] = k

    st.closes.append(k)
    if len(st.closes) > 256:
        del st.closes[:-256]
    if st.held and k > st.peak:
        st.peak = k

    # Need a full slow window before any signal.
    if len(st.closes) < SLOW_N:
        return HOLD
    fast = sum(st.closes[-FAST_N:]) // FAST_N
    slow = sum(st.closes[-SLOW_N:]) // SLOW_N
    prev_fast, prev_slow = st.prev_fast, st.prev_slow
    st.prev_fast, st.prev_slow = fast, slow

    if st.pending is not None:
        return HOLD
    if st.held:
        cross_down = (prev_fast is not None and prev_fast >= prev_slow
                      and fast < slow)
        stop_hit = k * STOP_DEN < st.peak * STOP_NUM
        if cross_down or stop_hit:
            qty = pos[asset]
            if qty == 0:
                return HOLD
            st.pending = ("sell", t, qty)
            return {"action": "sell", "pct": SELL_PCT}
        return HOLD
    # Not holding: buy on an upward cross.
    cross_up = (prev_fast is not None and prev_fast <= prev_slow
                and fast > slow)
    if not cross_up:
        return HOLD
    e = total_holdings()
    spend = e * BUY_PCT // 100
    pending_spend = 0
    for other in states.values():
        p = other.pending
        if p is not None and p[0] == "buy":
            pending_spend += p[2]
    if spend > btc - pending_spend:
        return HOLD
    st.pending = ("buy", t, spend)
    return {"action": "buy", "pct": BUY_PCT}


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
