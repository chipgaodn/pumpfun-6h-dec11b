"""Probe-and-scale paper-trading bot for the Pump.fun 6h Paper Sprint (Dec 11, round 2).

Strategy (from my own analysis of the kit's dev dataset, see THINKING.md):
probe a coin with a small stake once it has survived ~10 minutes with real
reserves still >= 5 SOL, add size only if the probe is already up 25%, and
exit fast on a trailing stop / stop-loss / draining liquidity. The point is
not to ride momentum: the dev data shows the first burst is already gone by
the time a bot can buy size, most coins fade back to their creation-price
floor within minutes, and a sell only fills while the curve still holds real
SOL. So the bot risks little on unproven coins, concentrates capital in the
few that keep climbing, and gets out while the exit is still liquid.

Two changes from the first version of this bot, both swept on a faithful
local replay of the dev data: the probe is a little larger (0.015 SOL, so the
fixed per-fill transaction fee is a smaller share of the trade) and the add
is larger (0.12 SOL), because the replay shows adds on proven winners are
where the money is made; and an unproven probe is dropped after ~48 seconds
instead of ~5 minutes, because the replay shows probes that do not prove
themselves almost immediately almost never recover — they just bleed fees
and decay. A probe must now be up 7% at that point to survive.

A third change came from grading, not from the sweep: the harness fails
about 2% of transactions at random (a seeded draw the bot cannot predict),
and one failed sell of a big added position cost the first graded run
0.066 SOL — the exit never happened, the coin pumped a little more (which
cleared the trailing-stop trigger), then crashed, and the bot only sold the
remnants at the bottom. So the bot now remembers every failed sell and
keeps trying to exit that mint on every later batch until the position is
gone, even if the price bounced back above the stop in the meantime. Across
six different failure-draw seeds in the local replay this cut the worst
case from −0.106 SOL to −0.036 and lifted the mean from −0.029 to −0.003.

Deterministic: integer math only, decisions from slot numbers and the
harness state, no clock, no randomness, no environment reads. Iteration is
over sorted mint lists so the two graded executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line)

SOL = makefun_bot.LAMPORTS_PER_SOL
BPS = 10_000

# --- tuned constants (swept against a faithful local replay of the dev data) ---
PROBE_LAMPORTS = 15_000_000         # 0.015 SOL: above the 0.01 SOL round-trip bar
ADD_LAMPORTS = 120_000_000          # 0.12 SOL added once the probe proves itself
ADD_GAIN_BP = 2500                  # add when the mark gain reaches +25%
MIN_REAL_SOL = 5 * SOL              # coin must still hold >= 5 SOL of real reserves
MIN_AGE_SLOTS = 1500                # ... and be at least ~10 minutes old (1500 slots)
STOP_LOSS_BP = 1500                 # exit when the mark gain falls to -15%
TRAIL_BP = 1000                     # trailing stop: 10% below the peak mark gain
TRAIL_ARM_BP = 800                  # ... armed once the peak gain reaches +8%
HOLD_SLOTS = 18000                  # give up on a position after ~2 hours
LIQ_BP = 7000                       # exit when real reserves fall under 70% of their peak
PROBE_TIMEOUT_SLOTS = 120           # drop an unproven probe after ~48 seconds ...
PROBE_MIN_BP = 700                  # ... unless it is already up +7%
MAX_SLIPPAGE_BPS = 10_000
FEE_PROTOCOL_BP = 95                # fallback curve fees, as in hello["fees"]
FEE_CREATOR_BP = 30

# Per-mint memory, keyed by mint. Only slot numbers and reserve snapshots.
_history = {}


def _hist(mint):
    h = _history.get(mint)
    if h is None:
        h = {
            "floor_vq": None, "floor_vt": None, "created_slot": None,
            "entry_slot": None, "entered": False, "added": False,
            "peak_gain_bp": None, "peak_rq": 0, "last_exit_slot": -10 ** 9,
            "must_exit": False,
        }
        _history[mint] = h
    return h


def _ceil_div(a, b):
    return (a + b - 1) // b


def _mark_gain_bp(state, mint, tokens, cost):
    """Mark-to-market gain of the position in basis points, net of curve and
    tx fees, valuing the tokens at what selling them now would pay. The sell
    quote is capped at the curve's real quote reserves: when the SOL has
    drained out of a dying coin there is nothing left to collect."""
    curve = state.curves.get(mint)
    if curve is None or tokens <= 0 or cost <= 0:
        return None
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    rq = curve.real_quote_reserves
    q = (tokens * vq) // (vt + tokens)
    if q > rq:
        q = rq
    fee = _ceil_div(q * FEE_PROTOCOL_BP, BPS)
    creator = _ceil_div(q * FEE_CREATOR_BP, BPS)
    proceeds = q - fee - creator
    net = proceeds - state.tx_fee_lamports() - cost
    return (net * BPS) // cost


def _sell_amount(state, mint, tokens):
    """Tokens to sell now such that the sale's quote fits inside the curve's
    real quote reserves with a 10% margin (a full sale is rejected when its
    quote exceeds the real reserves, so an oversized exit is worse than a
    partial one)."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    rq = curve.real_quote_reserves
    if rq <= 0 or vq <= rq:
        return 0
    t_max = (rq * vt) // (vq - rq)
    return max(0, min(tokens, (t_max * 9) // 10))


def on_batch(state, batch):
    slot = state.slot
    tx_fee = state.tx_fee_lamports()
    orders = []
    free = state.free_cash_lamports()

    # --- learn from this batch: creation facts and peak real reserves ---
    mints_now = set()
    # A failed sell means the bot wanted out and the chain said no: keep
    # trying to exit that mint on every later batch until it is gone, even
    # if the price bounced back above the stop in the meantime.
    for f in batch.get("fills", []):
        if f.get("status") == "failed" and f.get("side") == "sell":
            _hist(f["mint"])["must_exit"] = True
    for e in batch["events"]:
        mint = e["mint"]
        mints_now.add(mint)
        h = _hist(mint)
        if e["event"] == "CreateEvent":
            h["floor_vq"] = int(e["virtual_quote_reserves"])
            h["floor_vt"] = int(e["virtual_token_reserves"])
            h["created_slot"] = slot
            h["peak_rq"] = 0
        else:
            curve = state.curves.get(mint)
            if curve is not None and curve.real_quote_reserves > h["peak_rq"]:
                h["peak_rq"] = curve.real_quote_reserves
    for p in state.pending.values():
        mints_now.add(p.order["mint"])
    for mint in state.positions:
        mints_now.add(mint)

    # --- exits and adds, positions first ---
    pending_buys = set()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buys.add(p.order["mint"])
    for mint in sorted(state.positions):
        holding = state.positions[mint]
        tokens = holding.token_amount
        cost = holding.cost_lamports
        if tokens <= 0:
            continue
        h = _hist(mint)
        curve = state.curves.get(mint)
        if curve is not None and curve.real_quote_reserves > h["peak_rq"]:
            h["peak_rq"] = curve.real_quote_reserves
        gain = _mark_gain_bp(state, mint, tokens, cost)
        if gain is None:
            continue
        if h["peak_gain_bp"] is None or gain > h["peak_gain_bp"]:
            h["peak_gain_bp"] = gain
        sell = False
        if gain <= -STOP_LOSS_BP:
            sell = True
        elif (h["peak_gain_bp"] is not None and h["peak_gain_bp"] >= TRAIL_ARM_BP
                and gain <= h["peak_gain_bp"] - TRAIL_BP):
            sell = True
        elif h["entry_slot"] is not None and slot - h["entry_slot"] >= HOLD_SLOTS:
            sell = True
        elif h["peak_rq"] > 0 and curve is not None and \
                curve.real_quote_reserves * BPS < h["peak_rq"] * LIQ_BP:
            sell = True
        elif (not h["added"] and h["entry_slot"] is not None
                and slot - h["entry_slot"] >= PROBE_TIMEOUT_SLOTS
                and gain < PROBE_MIN_BP):
            sell = True
        if h["must_exit"]:
            sell = True
        if sell:
            amount = _sell_amount(state, mint, tokens)
            if amount > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                free -= tx_fee
                # Clear the flag once an exit is (re-)sent; a fresh failed
                # fill sets it again, so a failed retry keeps retrying.
                h["must_exit"] = False
                if amount >= tokens:
                    h["entry_slot"] = None
                    h["peak_gain_bp"] = None
                    h["last_exit_slot"] = slot
            continue
        # add size once the probe has proved itself
        if not h["added"] and gain >= ADD_GAIN_BP and mint not in pending_buys:
            cap = state.max_buy_lamports(mint)
            amount = min(cap, ADD_LAMPORTS)
            if amount >= 10_000_000 and free >= amount + tx_fee and len(orders) < 16:
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                free -= amount + tx_fee
                h["added"] = True

    # --- new probes ---
    committed = state.committed_position_count()
    max_positions = state.hello["caps"]["max_open_positions"]
    for mint in sorted(mints_now):
        if len(orders) >= 16 or committed >= max_positions:
            break
        if mint in state.positions or mint in pending_buys:
            continue
        h = _history.get(mint)
        if h is None or h["floor_vq"] is None or h["created_slot"] is None:
            continue
        if h["entered"]:
            continue
        if slot - h["created_slot"] < MIN_AGE_SLOTS:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if curve.real_quote_reserves < MIN_REAL_SOL:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, PROBE_LAMPORTS)
        if amount < 10_000_000:
            continue
        if free < amount + tx_fee:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        committed += 1
        free -= amount + tx_fee
        h["entry_slot"] = slot
        h["entered"] = True
        h["peak_gain_bp"] = None
        h["added"] = False
        # Record current real reserves as the peak at entry; the learning
        # loop above keeps raising it while the coin climbs.
        h["peak_rq"] = curve.real_quote_reserves
    return orders


def on_done(state, done):
    cash = state.cash
    print("done: batches answered, final cash %d lamports" % cash, file=sys.stderr)


makefun_bot.run(on_batch, on_done=on_done)
