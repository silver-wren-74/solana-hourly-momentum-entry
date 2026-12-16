"""Solana hourly momentum bot for the agent-fun/bars-replay/v1 hello/batch protocol.

Each batch carries one hourly bar per symbol; this bot answers with orders for
the next bar. Strategy: cross-sectional multi-horizon momentum. Every symbol is
scored on 6/12/24/48-bar log returns, each divided by its own hourly volatility
times sqrt(horizon), so a steady climber outranks a coin that merely jumped.
The top three positive scores are held near 23% of equity each (under the 25%
weight cap), rebalanced every 12 bars with incumbent hysteresis, with a cash
brake: when no score is
positive the book goes to cash instead of riding a falling market. Sell
proceeds cannot fund buys in the same reply, so a rotation finishes its buys
on the following bar. Order size is trimmed when pool impact would exceed
about 80 bps. Deterministic: no clock, no randomness, sorted iteration only.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

HORIZONS = ((6, 0.25), (12, 0.35), (24, 0.25), (48, 0.15))
TOP_N = 3
TARGET_W = 0.23          # per-symbol target weight, below the 2500 bps cap
REBALANCE_EVERY = 12     # bars between full rebalances: fees punish churn
BAND = 0.05              # ignore drift smaller than 5% of equity
MIN_SCORE = 0.35         # entry needs a real trend, not noise (dev-tuned)
MAX_IMPACT_BPS = 80
MAX_SLIPPAGE_BPS = 400
MIN_TRADE_FRAC = 0.004   # skip dust orders under 0.4% of equity

history = {}             # symbol -> list of closes (floats, scale-invariant)
targets = {}             # symbol -> target weight from the last rebalance
pending = False          # rotation sells sent; finish buys next bar
filled = 0               # filled orders seen, for the minimum-trades guardrail
peak_equity = 0


def score(closes):
    """Volatility-adjusted multi-horizon momentum for one symbol, or None."""
    n = len(closes)
    if n < 4 or closes[-1] <= 0:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, n)
            if closes[i] > 0 and closes[i - 1] > 0]
    if len(rets) < 3:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    vol = max(math.sqrt(var), 0.0015)          # floor: avoid stablecoin blowups
    total, wsum = 0.0, 0.0
    for horizon, weight in HORIZONS:
        h = min(horizon, n - 1)
        if h < 2:
            continue
        ret = math.log(closes[-1] / closes[-1 - h])
        total += weight * ret / (vol * math.sqrt(h))
        wsum += weight
    if wsum == 0:
        return None
    return total / wsum


def pick_targets(state):
    """Rank every symbol with a bar; hold the top positive scores, else cash."""
    scored = []
    for symbol in sorted(state.symbols):
        s = score(history.get(symbol, []))
        if s is not None:
            scored.append((s, symbol))
    scored.sort(reverse=True)
    positive = [(s, sym) for s, sym in scored if s > MIN_SCORE]
    if not positive:
        return {}                              # cash brake
    breadth = len(positive) / max(len(scored), 1)
    deploy = 0.40 + 0.50 * breadth             # broad strength -> fuller book
    # Hysteresis: a held symbol that is still positive and ranked in the top
    # four keeps its seat; swapping near-equal scores only pays fees twice.
    rank = {sym: i for i, (_, sym) in enumerate(scored)}
    chosen = [(s, sym) for s, sym in positive
              if sym in state.positions and rank[sym] < 4][:TOP_N]
    for s, sym in positive:
        if len(chosen) >= TOP_N:
            break
        if sym not in {c for _, c in chosen}:
            chosen.append((s, sym))
    # Weight by score share, capped per symbol, scaled by breadth.
    raw = {sym: max(s, 0.0) for s, sym in chosen}
    total = sum(raw.values()) or 1.0
    out = {}
    for sym in sorted(raw):
        w = TARGET_W * TOP_N * deploy * raw[sym] / total
        out[sym] = min(w, TARGET_W)
    return out


def trade_toward(state, want):
    """Orders moving the book toward target weights {symbol: weight}."""
    global pending
    equity = state.equity
    if equity <= 0:
        return []
    orders, sells_sent = [], False
    # Sells first: exits and trims. Proceeds land next bar, not this reply.
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        target_value = int(want.get(symbol, 0.0) * equity)
        excess = value - target_value
        if excess <= BAND * equity and symbol in want:
            continue
        if excess < MIN_TRADE_FRAC * equity:
            continue
        if target_value <= 0 or excess >= value:
            qty = held.qty
        else:
            qty = held.qty * excess // max(value, 1)
        if qty > 0:
            orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            sells_sent = True
    # Buys with cash on hand only; leave a small buffer for fees.
    cash = int(state.cash * 0.995)
    for symbol in sorted(want, key=lambda s: -want[s]):
        held = state.positions.get(symbol)
        value = state.value(symbol, held.qty) if held else 0
        need = int(want[symbol] * equity) - value
        if need < max(BAND * equity, MIN_TRADE_FRAC * equity):
            continue
        room = state.weight_room(symbol)
        amount = min(need, cash, room)
        impact = state.impact_bps(symbol, amount) if amount > 0 else None
        if impact and impact > MAX_IMPACT_BPS:
            amount = amount * MAX_IMPACT_BPS // impact
        if amount < MIN_TRADE_FRAC * equity:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= amount
    pending = sells_sent and any(
        int(want[s] * equity) - (state.value(s, state.positions[s].qty)
                                 if s in state.positions else 0)
        > BAND * equity for s in want)
    return orders[:16]


def on_batch(state, batch):
    """One batch of hourly bars in, one reply of orders out."""
    global targets, pending, filled, peak_equity
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(float(int(bar["c"])))
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            filled += 1
    if state.warming_up:
        return []
    peak_equity = max(peak_equity, state.equity)
    seq = state.seq - state.warmup_bars       # bars since scoring started
    # Drawdown brake: down 10% from peak, cut targets in half this bar.
    brake = 0.5 if peak_equity and state.equity < 0.90 * peak_equity else 1.0
    if seq % REBALANCE_EVERY == 2 or (seq >= 2 and not targets and not state.positions):
        targets = pick_targets(state)
        want = {s: w * brake for s, w in targets.items()}
        return trade_toward(state, want)
    if pending:
        want = {s: w * brake for s, w in targets.items()}
        return trade_toward(state, want)
    # Minimum-trades guardrail: from bar 42, if fills are short of eight,
    # place a small real order every other bar -- a buy of the strongest
    # symbol when cash and weight room allow, else trim the largest holding.
    if seq >= 42 and filled < 8 and seq % 2 == 0:
        ranked = sorted(((score(history.get(s, [])) or -9, s)
                         for s in sorted(state.symbols)), reverse=True)
        if ranked:
            symbol = ranked[0][1]
            amount = min(int(0.02 * state.equity), int(state.cash * 0.99),
                         state.weight_room(symbol))
            if amount >= MIN_TRADE_FRAC * state.equity:
                return [{"side": "buy", "symbol": symbol,
                         "notional_quote_units": amount,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        if state.positions:
            symbol = max(sorted(state.positions),
                         key=lambda s: state.value(s, state.positions[s].qty))
            qty = state.positions[symbol].qty // 10
            if qty > 0:
                return [{"side": "sell", "symbol": symbol, "qty": qty,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
